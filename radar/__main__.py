"""入口：python -m radar [--scan-once | --diagnose] [--port 8765]"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
import webbrowser

from .config import DATA_DIR, ensure_dirs, is_new_token, load_config, resolve_credentials
from .db import Store
from .kaggle import KaggleClient, KaggleError
from .scanner import scan_all
from .web import Poller, ScanRunner, create_server

BANNER = r"""
  _  __          _         ____           _
 | |/ /__ _  ___| | ____ _|  _ \ __ _  __| | __ _ _ __
 | ' // _` |/ _ \ |/ / _` | |_) / _` |/ _` |/ _` | '__|
 | . \ (_| |  __/   < (_| |  _ < (_| | (_| | (_| | |
 |_|\_\__, |\___|_|\_\__, |_| \_\__,_|\__,_|\__,_|_|
      |___/          |___/   跟踪比你分高的公开 notebook
"""


def build_client_factory(cfg: dict, proxy_override: str | None = None, store=None):
    explicit = cfg.get("kaggle_credentials", "")
    proxy = proxy_override if proxy_override is not None else (cfg.get("proxy", "") or "")

    def resolve():
        # 界面上粘贴的 token 优先，其次才找文件/环境变量
        if store is not None:
            token = (store.get_setting("kaggle_token", "") or "").strip()
            user = (store.get_setting("kaggle_username", "") or "").strip()
            if token:
                return token, user
        return resolve_credentials(explicit)

    def factory():
        auth = resolve()
        if auth:
            return KaggleClient(token=auth[0], username=auth[1], proxy=proxy)
        return KaggleClient(proxy=proxy)

    factory.resolve_credentials = resolve  # type: ignore[attr-defined]
    factory.proxy = proxy  # type: ignore[attr-defined]
    return factory


def make_store(cfg: dict, db_path: str | None = None, proxy_override: str | None = None) -> Store:
    ensure_dirs()
    defaults = {
        "scan_interval_minutes": cfg.get("scan_interval_minutes", 60),
        "notify_desktop": "1" if cfg.get("notify_desktop", True) else "0",
        "proxy": proxy_override if proxy_override is not None else cfg.get("proxy", ""),
        "push_channel": cfg.get("push_channel", "off"),
        "push_target": cfg.get("push_target", ""),
    }
    path = db_path or str(DATA_DIR / "radar.sqlite3")
    return Store(path, default_settings=defaults)


def cmd_diagnose(store: Store, factory) -> int:
    cfg = load_config()
    creds = factory.resolve_credentials()
    print("== 环境自检 ==")
    print(f"  Python      : {sys.version.split()[0]}")
    print(f"  数据目录    : {DATA_DIR}")
    print(f"  代理        : {getattr(factory, 'proxy', '') or '(直连)'}")
    if creds:
        style = "Bearer / KGAT_ 新版 token" if is_new_token(creds[0]) else "Basic / 旧版 key"
        print(f"  Kaggle 凭据 : 已找到（{style}，尾号 ****{creds[0][-4:]}）")
    else:
        print("  Kaggle 凭据 : 未找到（只能手动填基准分）")

    client = factory()
    print("\n== 接口连通性（只用官方 API） ==")
    ok = True
    if creds:
        auth_ok, auth_msg = client.whoami()
        print(f"  [{'OK' if auth_ok else 'FAIL'}] Kaggle 鉴权  -> {auth_msg}")
        ok = ok and auth_ok
    try:
        comp = client.get_competition("titanic")
        print(
            f"  [OK] 比赛信息      -> id={comp['kaggle_id']} "
            f"metric={comp['metric_name']} is_max={comp['is_max']} 我的排名={comp['my_rank']}"
        )
    except KaggleError as exc:
        ok = False
        print(f"  [FAIL] 比赛信息    -> {exc}")
        return 1

    if creds:
        try:
            subs = client.my_submissions("titanic")
            print(f"  [OK] 我的提交      -> {len(subs)} 条")
        except KaggleError as exc:
            print(f"  [WARN] 我的提交    -> {exc}")

        try:
            board = client.leaderboard("titanic")
            print(
                f"  [OK] 排行榜        -> 解析出 {len(board['entries'])} 条"
                + ("（字段名对不上时这里会是 0）" if not board["entries"] else "")
            )
            if board["entries"]:
                print(f"       示例: {board['entries'][0]}")
        except KaggleError as exc:
            print(f"  [WARN] 排行榜      -> {exc}")

    print("\n结论:", "一切正常，可以启动。" if ok else "上面有 FAIL，先解决网络/代理/凭据。")
    return 0 if ok else 1


def cmd_scan_once(store: Store, factory) -> int:
    results = scan_all(store, factory())
    if not results:
        print("还没有添加任何比赛。")
        return 0
    for r in results:
        if r.get("ok") is False:
            print(f"  [FAIL] {r.get('slug')}: {r.get('error')}")
        else:
            print(
                f"  [OK] {r['slug']}: 拉取 {r['fetched']} 条，新增 {r['new']} 条，"
                f"告警 {r['alerts']} 条（基准分 {r['baseline']}）"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="radar", description="Kaggle Radar")
    parser.add_argument("--scan-once", action="store_true", help="只扫描一次然后退出")
    parser.add_argument("--diagnose", action="store_true", help="检查网络与接口连通性")
    parser.add_argument("--port", type=int, default=None, help="覆盖监听端口")
    parser.add_argument("--host", default=None, help="覆盖监听地址")
    parser.add_argument("--db", default=None, help="指定数据库文件（默认 data/radar.sqlite3）")
    parser.add_argument(
        "--proxy", default=None, help="覆盖代理，如 http://127.0.0.1:10809（留空字符串表示强制直连）"
    )
    parser.add_argument(
        "--no-open", action="store_true", help="启动后不自动打开浏览器"
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    cfg = load_config()
    store = make_store(cfg, args.db, args.proxy)
    factory = build_client_factory(cfg, args.proxy, store)

    if args.diagnose:
        return cmd_diagnose(store, factory)
    if args.scan_once:
        return cmd_scan_once(store, factory)

    host = args.host or cfg.get("host", "127.0.0.1")
    port = args.port or cfg.get("port", 8765)

    httpd = create_server(store, factory, host=host, port=port)
    runner: ScanRunner = httpd.runner
    stop_event = threading.Event()
    poller = Poller(runner, stop_event)
    poller.start()

    url = f"http://{host}:{port}"
    print(BANNER)
    print(f"  打开浏览器访问: {url}")
    print(f"  数据文件: {DATA_DIR / 'radar.sqlite3'}")
    print("  按 Ctrl+C 停止\n")

    if not args.no_open:
        def _open() -> None:
            time.sleep(1.0)
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=_open, daemon=True).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        stop_event.set()
        httpd.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
