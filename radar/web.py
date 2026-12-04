"""HTTP 服务：纯标准库（http.server），不依赖 Flask。

对本地单用户工具来说这足够，而且避免"Flask 版本与 Werkzeug 不匹配"这类环境地雷。
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from .config import WEB_DIR
from .db import Store, now_iso
from .kaggle import KaggleClient, KaggleError, parse_slug
from .notify import CHANNEL_LABELS, CHANNELS, mask_target, send_from_store
from .scanner import scan_all

log = logging.getLogger(__name__)

ClientFactory = Callable[[], KaggleClient]


class ScanRunner:
    """串行化扫描：定时任务和手动刷新不会同时打 Kaggle。"""

    def __init__(self, store: Store, client_factory: ClientFactory) -> None:
        self.store = store
        self.client_factory = client_factory
        self._lock = threading.Lock()

    def run(self, only_due: bool = False, comp_id: int | None = None) -> list[dict]:
        # 自动扫描可以被"总开关"停掉；你手动点按钮时不受限制
        if only_due and (self.store.get_setting("scan_enabled", "1") or "1") != "1":
            return []
        if not self._lock.acquire(blocking=False):
            return [{"ok": False, "error": "已有扫描在进行中，请稍候"}]
        client = self.client_factory()
        try:
            return scan_all(self.store, client, only_due=only_due, comp_id=comp_id)
        finally:
            # 浏览器客户端必须在同一次调用里关掉，否则会留下僵尸 Chromium
            closer = getattr(client, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    log.exception("关闭取数客户端失败")
            self._lock.release()


class Poller(threading.Thread):
    def __init__(self, runner: ScanRunner, stop_event: threading.Event) -> None:
        super().__init__(daemon=True, name="kaggle-radar-poller")
        self.runner = runner
        self.stop_event = stop_event

    def run(self) -> None:
        self._verify_credentials_once()
        while not self.stop_event.wait(60):
            try:
                for r in self.runner.run(only_due=True):
                    if r.get("alerts"):
                        log.info("%s: 新增 %s 条提醒", r.get("slug"), r["alerts"])
            except Exception:
                log.exception("定时扫描失败")

    def _verify_credentials_once(self) -> None:
        """启动时验证一次 token，让界面能区分"配了"和"配了但已失效"。"""
        try:
            if (self.runner.store.get_setting("kaggle_valid", "") or "") != "":
                return
            client = self.runner.client_factory()
            if not client.has_credentials:
                return
            ok, detail = client.whoami()
            self.runner.store.set_setting("kaggle_valid", "1" if ok else "0")
            self.runner.store.set_setting("kaggle_checked_at", now_iso())
            log.info("启动时校验 Kaggle 凭据: %s", "有效" if ok else f"无效（{detail[:80]}）")
        except Exception:
            log.debug("启动时校验凭据失败", exc_info=True)


class RadarHandler(BaseHTTPRequestHandler):
    server: "RadarServer"
    server_version = "KaggleRadar/1.0"
    protocol_version = "HTTP/1.1"

    # ---------- 基础设施 ----------

    def log_message(self, fmt: str, *args) -> None:  # 静默默认的 stderr 访问日志
        log.debug("%s - %s", self.address_string(), fmt % args)

    def handle_one_request(self) -> None:
        """浏览器预连接/中途关页面会重置连接，这不该在控制台打出一坨堆栈。"""
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("请求体不是合法 JSON")
        return data if isinstance(data, dict) else {}

    def _serve_static(self, rel_path: str) -> None:
        rel_path = rel_path or "index.html"
        # 防目录穿越
        candidate = (WEB_DIR / rel_path).resolve()
        try:
            candidate.relative_to(WEB_DIR.resolve())
        except ValueError:
            return self._json({"error": "forbidden"}, 403)
        if not candidate.is_file():
            return self._json({"error": "not found"}, 404)

        body = candidate.read_bytes()
        ctype = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    # ---------- 路由 ----------

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        path = urllib.parse.urlsplit(self.path).path
        store = self.server.store

        if method == "GET" and (path == "/" or path == "/index.html"):
            return self._serve_static("index.html")
        if method == "GET" and path.startswith("/static/"):
            return self._serve_static(path[len("/static/"):])

        try:
            body = (
                self._read_json() if method in ("POST", "PUT", "PATCH") else {}
            )
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)

        try:
            # ---- 状态 ----
            if method == "GET" and path == "/api/state":
                settings = store.all_settings()
                push_target = settings.get("push_target", "") or ""
                kaggle_token = settings.get("kaggle_token", "") or ""
                return self._json(
                    {
                        "competitions": store.list_competitions(),
                        "alerts": store.list_recent_alerts(limit=60),
                        "unread_total": store.unread_total(),
                        "settings": {
                            "scan_interval_minutes": store.get_setting_int(
                                "scan_interval_minutes", 30
                            ),
                            "max_pages": store.get_setting_int("max_pages", 5),
                            "notify_desktop": settings.get("notify_desktop", "1") == "1",
                            "scan_enabled": settings.get("scan_enabled", "1") == "1",
                            "push_channel": settings.get("push_channel", "off"),
                            "push_configured": bool(push_target),
                            "push_masked": mask_target(push_target),
                            "kaggle_username": settings.get("kaggle_username", "") or "",
                            "kaggle_token_masked": mask_target(kaggle_token) if kaggle_token else "",
                            "kaggle_valid": settings.get("kaggle_valid", "") or "",
                            "kaggle_checked_at": settings.get("kaggle_checked_at", "") or "",
                        },
                        "push_channels": [
                            {"value": value, "label": CHANNEL_LABELS[value]}
                            for value in CHANNELS
                        ],
                        "kaggle_configured": self.server.client_factory().has_credentials,
                    }
                )

            if method == "POST" and path == "/api/push/test":
                return self._test_push()

            if method == "POST" and path == "/api/kaggle/verify":
                ok, detail = self.server.client_factory().whoami()
                # 记住验证结果：界面才能区分"配了"和"配了但已失效"
                store.set_setting("kaggle_valid", "1" if ok else "0")
                store.set_setting("kaggle_checked_at", now_iso())
                return self._json({"ok": ok, "detail": detail})

            if method == "GET" and path == "/api/diagnostics":
                return self._json(self._diagnostics())

            # ---- 比赛 ----
            if method == "POST" and path == "/api/competitions":
                return self._add_competition(body)

            if method == "POST" and path == "/api/scan":
                return self._json({"results": self.server.runner.run(only_due=False)})

            m = re.fullmatch(r"/api/competitions/(\d+)", path)
            if m:
                comp_id = int(m.group(1))
                if store.get_competition(comp_id) is None:
                    return self._json({"error": "比赛不存在"}, 404)
                if method == "DELETE":
                    store.delete_competition(comp_id)
                    return self._json({"ok": True})
                if method == "PATCH":
                    return self._patch_competition(comp_id, body)

            m = re.fullmatch(r"/api/competitions/(\d+)/scan", path)
            if m and method == "POST":
                comp_id = int(m.group(1))
                if store.get_competition(comp_id) is None:
                    return self._json({"error": "比赛不存在"}, 404)
                return self._json({"results": self.server.runner.run(comp_id=comp_id)})

            m = re.fullmatch(r"/api/competitions/(\d+)/refresh-score", path)
            if m and method == "POST":
                return self._refresh_score(int(m.group(1)))

            m = re.fullmatch(r"/api/competitions/(\d+)/alerts", path)
            if m and method == "GET":
                comp_id = int(m.group(1))
                return self._json(
                    {
                        "alerts": store.list_alerts(comp_id),
                        "rivals": store.list_rivals(comp_id),
                    }
                )

            # ---- 告警 ----
            m = re.fullmatch(r"/api/alerts/(\d+)/read", path)
            if m and method == "POST":
                ok = store.mark_alert_read(int(m.group(1)), bool(body.get("read", True)))
                return self._json({"ok": ok})

            if method == "POST" and path == "/api/alerts/read_all":
                return self._json({"updated": store.mark_all_read(body.get("competition_id"))})

            # ---- 设置 ----
            if method == "PUT" and path == "/api/settings":
                return self._update_settings(body)

            return self._json({"error": "not found"}, 404)

        except KaggleError as exc:
            return self._json({"error": str(exc)}, 400)
        except Exception as exc:  # 任何未预期异常都要变成 JSON，别再崩掉连接
            log.exception("处理 %s %s 时出错", method, path)
            return self._json({"error": f"服务器内部错误: {exc}"}, 500)

    # ---------- 具体动作 ----------

    def _diagnostics(self) -> dict:
        client = self.server.client_factory()
        info: dict = {
            "kaggle_configured": client.has_credentials,
            "proxy": client.proxy or "(直连)",
            "mode": "官方 API（合规）",
        }
        try:
            comp = client.get_competition("titanic")
            info["competition_api"] = "ok"
            info["sample_competition"] = {
                "id": comp["kaggle_id"],
                "metric": comp["metric_name"],
                "is_max": comp["is_max"],
            }
            board = client.leaderboard("titanic")
            info["leaderboard_api"] = "ok" if board["entries"] else "可达但没解析出条目"
            info["leaderboard_entries"] = len(board["entries"])
            if board["entries"]:
                info["sample_entry"] = board["entries"][0]
        except KaggleError as exc:
            info["competition_api"] = f"失败: {exc}"
        return info

    def _add_competition(self, body: dict):
        store = self.server.store
        raw = body.get("input") or body.get("slug") or ""
        slug = parse_slug(raw)
        info = self.server.client_factory().get_competition(slug)
        existed = store.get_competition_by_slug(info["slug"]) is not None
        comp = store.add_competition(info)

        result = self.server.runner.run(comp_id=comp["id"])
        return self._json(
            {
                "competition": store.get_competition(comp["id"]),
                "existed": existed,
                "scan": result[0] if result else None,
            },
            200 if existed else 201,
        )

    def _patch_competition(self, comp_id: int, body: dict):
        store = self.server.store
        fields: dict = {}
        if "my_score" in body:
            raw = body["my_score"]
            if raw is None or raw == "":
                fields["my_score"] = None
            else:
                try:
                    fields["my_score"] = float(raw)
                except (TypeError, ValueError):
                    return self._json({"error": "分数必须是数字"}, 400)
            fields["my_score_source"] = "manual"
            fields["my_score_updated_at"] = now_iso()
        if "is_max" in body:
            fields["is_max"] = 1 if body["is_max"] else 0
            # 用户手动确认过方向，就不算"推断"了
            fields["metric_known"] = 1
        if "notify" in body:
            fields["notify"] = 1 if body["notify"] else 0
        return self._json({"competition": store.update_competition(comp_id, **fields)})

    def _refresh_score(self, comp_id: int):
        """只做一件事：用你的账号读这个比赛的提交分数，写进基准分。"""
        store = self.server.store
        comp = store.get_competition(comp_id)
        if comp is None:
            return self._json({"error": "比赛不存在"}, 404)
        client = self.server.client_factory()
        try:
            best = client.best_public_score(comp["slug"], bool(comp["is_max"]))
            count = len(client.my_submissions(comp["slug"]))
        except KaggleError as exc:
            return self._json({"ok": False, "detail": str(exc)})

        if best is None:
            return self._json(
                {
                    "ok": False,
                    "detail": f"接口通了（拿到 {count} 条提交），"
                    "但里面没有公开分数——可能还没提交成功，或尚未评分。",
                }
            )

        store.update_competition(
            comp_id,
            my_score=best,
            my_score_source="auto",
            my_score_updated_at=now_iso(),
        )
        return self._json(
            {
                "ok": True,
                "score": best,
                "count": count,
                "detail": f"已读取 {count} 条提交，最佳公开分数 {best}",
            }
        )

    def _update_settings(self, body: dict):
        store = self.server.store
        if "scan_interval_minutes" in body:
            try:
                minutes = int(body["scan_interval_minutes"])
            except (TypeError, ValueError):
                return self._json({"error": "扫描间隔必须是正整数分钟"}, 400)
            # 下限 15 分钟：再快就是在给 Kaggle 添麻烦，也更容易触发风控
            if minutes < 15:
                return self._json(
                    {"error": "扫描间隔建议不低于 15 分钟（默认 30~60 分钟足够）"}, 400
                )
            store.set_setting("scan_interval_minutes", minutes)
        if "notify_desktop" in body:
            store.set_setting("notify_desktop", "1" if body["notify_desktop"] else "0")
        if "scan_enabled" in body:
            store.set_setting("scan_enabled", "1" if body["scan_enabled"] else "0")
        if "push_channel" in body:
            channel = str(body["push_channel"] or "").strip()
            if channel not in CHANNELS:
                return self._json({"error": "未知的推送渠道"}, 400)
            store.set_setting("push_channel", channel)
        if "push_target" in body:
            store.set_setting("push_target", str(body["push_target"] or "").strip())
        if "proxy" in body:
            store.set_setting("proxy", str(body["proxy"] or "").strip())
        if "kaggle_token" in body:
            store.set_setting("kaggle_token", str(body["kaggle_token"] or "").strip())
        if "kaggle_username" in body:
            store.set_setting("kaggle_username", str(body["kaggle_username"] or "").strip())
        return self._json({"ok": True, "settings": store.all_settings()})

    def _test_push(self):
        store = self.server.store
        channel = (store.get_setting("push_channel", "off") or "off").strip()
        if channel in ("", "off"):
            return self._json(
                {"ok": False, "detail": "还没选推送渠道：选一个、填好密钥并保存，再回来点测试"}
            )
        body = "如果你在微信里看到这条，说明推送通道打通了 ✅\n\n（来自 Kaggle Radar 的测试按钮）"
        ok, detail = send_from_store(store, "Kaggle Radar 测试消息", body)
        return self._json({"ok": ok, "detail": detail})


class RadarServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 会让第二个实例"绑定成功"却收不到请求，
    # 结果是旧进程继续服务、新代码永远不生效。这里禁止，让冲突当场报错。
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        address: tuple[str, int],
        store: Store,
        client_factory: ClientFactory,
    ) -> None:
        self.store = store
        self.client_factory = client_factory
        self.runner = ScanRunner(store, client_factory)
        super().__init__(address, RadarHandler)


def create_server(
    store: Store,
    client_factory: ClientFactory,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> RadarServer:
    return RadarServer((host, port), store, client_factory)
