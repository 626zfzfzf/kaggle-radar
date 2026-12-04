"""推送到微信的几种渠道。

个人微信没有官方 API，实际可行的是下面几条"借道"的路子：

  serverchan  Server酱  https://sctapi.ftqq.com/<SendKey>.send   title / desp
  pushplus   PushPlus  https://www.pushplus.plus/send            token / title / content
  wecom      企业微信群机器人  https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...
  custom     任意 webhook，POST {"title","body","url"}

设计要点：
  * build_request() 是纯函数，不碰网络 → 好测试；
  * 出错只返回 (False, 原因)，绝不抛异常打断扫描；
  * 消息正文统一用 Markdown，三家渠道都吃。
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

UA = "KaggleRadar/1.0 (+local)"

CHANNELS = ("off", "serverchan", "pushplus", "wecom", "custom")

CHANNEL_LABELS = {
    "off": "关闭",
    "serverchan": "Server酱（微信）",
    "pushplus": "PushPlus（微信）",
    "wecom": "企业微信群机器人",
    "custom": "自定义 Webhook",
}


class PushError(RuntimeError):
    pass


def build_request(
    channel: str, target: str, title: str, body: str, url: str | None = None
) -> tuple[str, bytes, dict[str, str]]:
    """把一条通知编成 (请求地址, 请求体, 请求头)。纯函数。"""
    target = (target or "").strip()
    if not target:
        raise PushError("没有填写密钥或地址")

    if channel == "serverchan":
        endpoint = f"https://sctapi.ftqq.com/{urllib.parse.quote(target, safe='')}.send"
        # Server酱 的 title 不允许换行
        payload = {"title": title.replace("\n", " ")[:100], "desp": body}
        return (
            endpoint,
            urllib.parse.urlencode(payload).encode("utf-8"),
            {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        )

    if channel == "pushplus":
        payload = {
            "token": target,
            "title": title.replace("\n", " ")[:100],
            "content": body,
            "template": "markdown",
        }
        return (
            "https://www.pushplus.plus/send",
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
        )

    if channel == "wecom":
        # 群里复制来的通常就是完整 Webhook 地址；只给 key 也能用
        if target.startswith("http"):
            endpoint = target
        else:
            endpoint = (
                "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="
                + urllib.parse.quote(target, safe="")
            )
        content = title if not body else f"{title}\n{body}"
        payload = {"msgtype": "markdown", "markdown": {"content": content[:4000]}}
        return (
            endpoint,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
        )

    if channel == "custom":
        payload = {"title": title, "body": body, "url": url}
        return (
            target,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
        )

    raise PushError(f"不认识的推送渠道: {channel}")


def _interpret(channel: str, text: str) -> tuple[bool, str]:
    """不同渠道的成功标志不一致，统一收敛成 (成功?, 说明)。"""
    try:
        data = json.loads(text)
    except ValueError:
        return True, "已发送（对方返回非 JSON）"

    if channel == "serverchan":
        code = data.get("code")
        return code == 0, str(data.get("message") or data.get("info") or f"code={code}")
    if channel == "pushplus":
        code = data.get("code")
        return code == 200, str(data.get("msg") or f"code={code}")
    if channel == "wecom":
        errcode = data.get("errcode")
        return errcode == 0, str(data.get("errmsg") or f"errcode={errcode}")
    if isinstance(data, dict) and data.get("ok") is False:
        return False, str(data.get("error") or "对方拒绝了这条消息")
    return True, "已发送"


def send(
    channel: str,
    target: str,
    title: str,
    body: str,
    url: str | None = None,
    proxy: str = "",
    timeout: int = 12,
) -> tuple[bool, str]:
    if channel in ("", "off"):
        return False, "推送未开启"
    try:
        endpoint, data, headers = build_request(channel, target, title, body, url)
    except PushError as exc:
        return False, str(exc)

    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    headers["User-Agent"] = UA
    req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
    try:
        with opener.open(req, timeout=timeout) as resp:
            text = resp.read(2000).decode("utf-8", errors="replace")
            return _interpret(channel, text)
    except urllib.error.HTTPError as exc:
        text = ""
        try:
            text = exc.read(500).decode("utf-8", errors="replace")
        except Exception:
            pass
        return False, f"HTTP {exc.code} {text[:200]}".strip()
    except urllib.error.URLError as exc:
        return False, f"连接推送服务失败: {exc.reason}"
    except TimeoutError:
        return False, "推送超时"
    except Exception as exc:  # 推送失败不能影响扫描
        log.exception("推送时出现未预期错误")
        return False, f"推送出错: {exc}"


def send_from_store(store, title: str, body: str, url: str | None = None) -> tuple[bool, str]:
    """按数据库里的配置发一条消息。"""
    channel = (store.get_setting("push_channel", "off") or "off").strip()
    target = (store.get_setting("push_target", "") or "").strip()
    proxy = (store.get_setting("proxy", "") or "").strip()
    return send(channel, target, title, body, url=url, proxy=proxy)


def mask_target(target: str) -> str:
    """界面回显用：绝不把完整密钥送回前端。"""
    target = (target or "").strip()
    if not target:
        return ""
    if target.startswith("http"):
        if "key=" in target:
            base, _, key = target.partition("key=")
            return f"{base}key=****{key[-4:]}" if len(key) > 4 else f"{base}key=****"
        return target[:18] + "…" if len(target) > 18 else target
    if len(target) <= 6:
        return "****"
    return f"****{target[-4:]}"
