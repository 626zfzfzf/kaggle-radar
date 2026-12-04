"""Kaggle 数据访问层 —— **只使用官方 API**。

设计前提：这个工具不能有任何封号风险，所以只调用 Kaggle 官方开放的 v1 REST 接口：

    GET /api/v1/competitions/list?search=<slug>              比赛信息 + 我的排名
    GET /api/v1/competitions/submissions/list/<slug>          我的提交与分数
    GET /api/v1/competitions/<slug>/leaderboard/view          公开排行榜

这些接口就是 `kaggle` 官方 CLI 用的同一批接口，带你自己的 token 正常使用，
不存在"抓取页面"或"绕过机器人检测"的行为。

刻意不做的事（都会触碰 Kaggle 条款里禁止 automated scraping 的那条）：
  * 不请求任何网页内部接口（/api/i/...）
  * 不解析 HTML 页面
  * 不模拟浏览器、不伪装指纹
  * 不提交、不下载比赛数据、不写任何东西
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

log = logging.getLogger(__name__)

BASE = "https://www.kaggle.com"
UA = "KaggleRadar/2.0 (official-api-only)"

ACCEPTED_TOKEN_PREFIX = "KGAT_"

_SLUG_RE = re.compile(r"kaggle\.com/(?:competitions|c)/([a-zA-Z0-9][a-zA-Z0-9\-_]*)")

# 指标名 → 方向。官方接口只给名字、不给 isMax，只能按名字判断。
_LOWER_IS_BETTER = re.compile(
    r"error|rmse|rmsle|\bmae\b|\bmse\b|mape|smape|log\s*loss|logloss|\bloss\b"
    r"|perplexity|mean\s+absolute|mean\s+squared|deviation",
    re.IGNORECASE,
)
_HIGHER_IS_BETTER = re.compile(
    r"accuracy|\bf1\b|\bauc\b|\broc\b|precision|recall|\br2\b|r\^2|kappa"
    r"|correlation|area\s+under|mean\s+average\s+precision|\bmap\b|ndcg|spearman",
    re.IGNORECASE,
)


class KaggleError(RuntimeError):
    """面向用户的、可直接展示的错误。"""


def parse_slug(raw: str) -> str:
    """从 "titanic" / 完整 URL / 带子路径的 URL 里取出比赛 slug。"""
    text = (raw or "").strip()
    if not text:
        raise KaggleError("请填写比赛 slug 或链接")
    m = _SLUG_RE.search(text)
    if m:
        return m.group(1)
    text = text.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9\-_]*", text):
        raise KaggleError(f"无法识别的比赛标识: {raw!r}")
    return text


def metric_is_max(metric_name: str | None, default: bool = True) -> tuple[bool, bool]:
    """返回 (是否越高越好, 是否有把握)。"""
    name = (metric_name or "").strip()
    if not name:
        return default, False
    # 先判"越低越好"：因为 "Root Mean Squared Error" 里也含 "squared"
    if _LOWER_IS_BETTER.search(name):
        return False, True
    if _HIGHER_IS_BETTER.search(name):
        return True, True
    return default, False


def is_better(score: float | None, baseline: float | None, is_max: bool) -> bool:
    if score is None or baseline is None:
        return False
    return score > baseline if is_max else score < baseline


def _first(row: dict, keys: list[str]) -> Any:
    """官方接口的字段名常带 Nullable 后缀，统一取第一个存在的。"""
    for key in keys:
        if row.get(key) is not None:
            return row[key]
    return None


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class KaggleClient:
    def __init__(
        self,
        token: str = "",
        username: str = "",
        proxy: str = "",
        timeout: int = 25,
    ) -> None:
        self.token = (token or "").strip()
        self.username = (username or "").strip()
        self.timeout = timeout
        self.proxy = proxy
        handlers: list[urllib.request.BaseHandler] = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        self.opener = urllib.request.build_opener(*handlers)

    # ---------- 基础 ----------

    @property
    def has_credentials(self) -> bool:
        return bool(self.token)

    @property
    def uses_bearer(self) -> bool:
        return self.token.startswith(ACCEPTED_TOKEN_PREFIX)

    def _auth_header(self) -> dict[str, str]:
        if not self.token:
            return {}
        if self.uses_bearer:
            return {"Authorization": "Bearer " + self.token}
        if not self.username:
            raise KaggleError(
                "这是旧版 key，必须同时提供 Kaggle 用户名（或改用 KGAT_ 开头的新版 token）。"
            )
        raw = f"{self.username}:{self.token}".encode("utf-8")
        return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}

    def _request(self, path: str, with_auth: bool = True) -> Any:
        headers = {
            "User-Agent": UA,
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if with_auth:
            headers.update(self._auth_header())

        url = BASE + path
        last_error = ""
        for attempt in range(2):
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with self.opener.open(req, timeout=self.timeout) as resp:
                    body = resp.read()
                    status = resp.status
            except urllib.error.HTTPError as exc:
                status = exc.code
                try:
                    body = exc.read()
                except Exception:
                    body = b""
            except urllib.error.URLError as exc:
                raise KaggleError(
                    f"连接 Kaggle 失败（检查网络或代理设置）: {exc.reason}"
                ) from exc
            except TimeoutError as exc:
                raise KaggleError("连接 Kaggle 超时") from exc

            if status == 200:
                try:
                    return json.loads(body.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as exc:
                    raise KaggleError(
                        f"Kaggle 返回了非 JSON 内容（这不是官方 API 的正常行为）: {body[:150]!r}"
                    ) from exc

            message = self._extract_error(body)
            if status in (429, 500, 502, 503, 504) and attempt == 0:
                last_error = f"HTTP {status}: {message}"
                time.sleep(3)
                continue
            if status == 401:
                raise KaggleError(
                    "Kaggle 返回 401：token 无效或已过期。\n"
                    "去 Kaggle → Settings → API 重新生成一个，粘到设置里再试。"
                )
            if status == 404:
                raise KaggleError(f"找不到该资源: {message}")
            raise KaggleError(f"Kaggle 请求失败 HTTP {status}: {message}")

        raise KaggleError(f"Kaggle 请求失败: {last_error}")

    @staticmethod
    def _extract_error(body: bytes) -> str:
        try:
            data = json.loads(body.decode("utf-8"))
            if isinstance(data, dict):
                if isinstance(data.get("error"), dict):
                    return str(data["error"].get("message", data["error"]))
                if "message" in data:
                    return str(data["message"])
        except (ValueError, UnicodeDecodeError):
            pass
        text = body.decode("utf-8", errors="replace").strip()
        return text[:200] or "无错误信息"

    def whoami(self) -> tuple[bool, str]:
        if not self.has_credentials:
            return False, "还没有配置 Kaggle 凭据"
        try:
            self._request("/api/v1/competitions/list?page=1")
        except KaggleError as exc:
            return False, str(exc)
        style = "Bearer（KGAT_ 新版 token）" if self.uses_bearer else "Basic（旧版 key）"
        return True, f"认证成功，用的 {style}"

    # ---------- 比赛 ----------

    def get_competition(self, slug: str) -> dict:
        """只用官方 v1：搜索比赛并挑出 slug 完全匹配的那条。"""
        path = "/api/v1/competitions/list?search=" + urllib.parse.quote(slug, safe="") + "&page=1"
        data = self._request(path)
        rows = data if isinstance(data, list) else (data.get("competitions") or [])

        pick = None
        for row in rows:
            ref = str(_first(row, ["ref", "url", "urlNullable"]) or "").rstrip("/")
            if ref.endswith("/" + slug):
                pick = row
                break
        if pick is None and rows:
            pick = rows[0]
        if pick is None:
            raise KaggleError(f"找不到比赛「{slug}」：搜索没有结果，确认 slug 是否正确。")

        metric = _first(pick, ["evaluationMetric", "evaluationMetricNullable"])
        is_max, confident = metric_is_max(metric)
        return {
            "kaggle_id": pick.get("id"),
            "slug": slug,
            "title": _first(pick, ["title", "titleNullable"]) or slug,
            "deadline": pick.get("deadline"),
            "metric_name": metric,
            "is_max": is_max,
            "metric_known": confident,
            "joined": pick.get("userHasEntered"),
            "my_rank": _to_int(pick.get("userRank")),
            "total_teams": _to_int(pick.get("teamCount")),
        }

    # ---------- 我的提交 ----------

    def my_submissions(self, slug: str) -> list[dict]:
        if not self.has_credentials:
            raise KaggleError("还没有配置 Kaggle token，无法读取你的分数。")
        path = "/api/v1/competitions/submissions/list/" + urllib.parse.quote(slug, safe="")
        data = self._request(path)

        rows = data if isinstance(data, list) else None
        if rows is None and isinstance(data, dict):
            for key in ("submissions", "items", "results"):
                if isinstance(data.get(key), list):
                    rows = data[key]
                    break
        if rows is None:
            raise KaggleError(f"提交列表的结构和预期不同: {str(data)[:150]}")

        parsed = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            parsed.append(
                {
                    "date": row.get("date") or row.get("submissionDate"),
                    "status": row.get("status"),
                    "description": row.get("description"),
                    "public_score": _to_float(row.get("publicScore")),
                    "private_score": _to_float(row.get("privateScore")),
                }
            )
        return parsed

    def best_public_score(self, slug: str, is_max: bool) -> float | None:
        scores = [
            s["public_score"]
            for s in self.my_submissions(slug)
            if s.get("public_score") is not None
        ]
        if not scores:
            return None
        return max(scores) if is_max else min(scores)

    # ---------- 排行榜 ----------

    def leaderboard(self, slug: str, page: int = 1) -> dict:
        """公开排行榜。返回 {entries, my_rank}。

        字段名在不同比赛里可能略有差别，所以这里对候选键名做了容错；
        实在解析不出分数时返回空列表，由上层降级为"仅按排名判断"。
        """
        path = (
            "/api/v1/competitions/"
            + urllib.parse.quote(slug, safe="")
            + f"/leaderboard/view?page={int(page)}"
        )
        data = self._request(path)

        rows: list[dict] = []
        my_rank = None
        if isinstance(data, list):
            rows = [r for r in data if isinstance(r, dict)]
        elif isinstance(data, dict):
            for key in ("submissions", "entries", "items", "leaderboard", "rows"):
                if isinstance(data.get(key), list):
                    rows = [r for r in data[key] if isinstance(r, dict)]
                    break
            my_rank = _to_int(
                _first(data, ["userRank", "myRank", "rank", "userPosition"])
            )

        entries = []
        for row in rows:
            score = _to_float(
                _first(row, ["score", "publicScore", "scoreNullable", "publicScoreNullable"])
            )
            if score is None:
                continue
            entries.append(
                {
                    "team": str(
                        _first(row, ["teamName", "team", "name", "teamNameNullable"])
                        or ""
                    ).strip()
                    or "(未命名队伍)",
                    "score": score,
                    "rank": _to_int(_first(row, ["rank", "position", "place"])),
                }
            )
        return {"entries": entries, "my_rank": my_rank}
