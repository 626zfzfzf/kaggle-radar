"""启动期配置 + Kaggle 凭据解析。

Kaggle 现在有两套 token，本模块把两者统一成 (token, username)：

  新版  KGAT_ 开头的字符串        → Authorization: Bearer <token>   （不需要用户名）
  旧版  kaggle.json 里的 key      → Authorization: Basic base64(username:key)

查找优先级（前者覆盖后者）：
  1. 界面上粘贴的 token（存在本地数据库里）
  2. config.json 的 kaggle_credentials（可以是 kaggle.json 路径，也可以是 token 本身）
  3. 环境变量 KAGGLE_API_TOKEN / KAGGLE_KEY
  4. %USERPROFILE%\\.kaggle\\access_token   （新版规范的文件）
  5. %USERPROFILE%\\.kaggle\\kaggle.json    （旧版）
"""

from __future__ import annotations

import json
import os
import pathlib

APP_DIR = pathlib.Path(__file__).resolve().parent.parent
WEB_DIR = APP_DIR / "web"
DATA_DIR = APP_DIR / "data"
CONFIG_FILE = APP_DIR / "config.json"

DEFAULTS: dict = {
    # Web 服务
    "host": "127.0.0.1",
    "port": 8765,
    # Kaggle 凭据：留空则自动按上面的顺序查找
    "kaggle_credentials": "",
    # 网络代理，例如 "http://127.0.0.1:10809"；留空表示直连（沿用系统代理设置）
    "proxy": "",
    # 首次运行时写入数据库的默认值（之后可在界面里改）
    "scan_interval_minutes": 30,
    "max_pages": 5,
    "page_size": 100,
    "top_n_without_baseline": 30,
    "notify_desktop": True,
    "push_channel": "off",
    "push_target": "",
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception as exc:  # 配置坏了不能让程序起不来
            print(f"[warn] config.json 解析失败，使用默认值: {exc}")
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def is_new_token(token: str) -> bool:
    """新版 token 用 Bearer，旧版 key 用 Basic。"""
    return (token or "").strip().startswith("KGAT_")


def _from_kaggle_json(path: pathlib.Path) -> tuple[str, str] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    # 新版有时也把 KGAT_ token 放在 key 字段里
    token = (data.get("key") or data.get("token") or "").strip()
    username = (data.get("username") or "").strip()
    if token:
        return token, username
    return None


def resolve_credentials(explicit: str = "") -> tuple[str, str] | None:
    """返回 (token, username)；username 只对旧版 key 有意义。"""
    explicit = (explicit or "").strip()
    if explicit:
        path = pathlib.Path(os.path.expanduser(explicit))
        if path.is_file():
            got = _from_kaggle_json(path)
            if got:
                return got
            text = path.read_text(encoding="utf-8", errors="ignore").strip()
            if text:
                return text, ""
        else:
            return explicit, ""  # 直接就是 token 本身

    token = (
        os.environ.get("KAGGLE_API_TOKEN") or os.environ.get("KAGGLE_KEY") or ""
    ).strip()
    if token:
        return token, os.environ.get("KAGGLE_USERNAME", "").strip()

    home = pathlib.Path(os.path.expanduser("~")) / ".kaggle"

    access = home / "access_token"
    if access.is_file():
        text = access.read_text(encoding="utf-8", errors="ignore").strip()
        if text:
            return text, ""

    legacy = home / "kaggle.json"
    if legacy.is_file():
        got = _from_kaggle_json(legacy)
        if got:
            return got

    return None
