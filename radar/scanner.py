"""扫描逻辑（合规版）：只用官方 API，比较"排行榜上谁比你高"。

每轮对每个比赛做三件事：
  1. 官方 API 读你的最佳公开分数
  2. 官方排行榜读别人的分数与名次
  3. 找出"分数比你高、之前没见过"的队伍 → 生成提醒；顺带盯排名有没有下滑

全程只发 GET 请求给 Kaggle 官方 REST API，与 `kaggle` 官方 CLI 行为一致。
"""

from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timedelta, timezone

from .db import Store
from .kaggle import KaggleClient, KaggleError, is_better
from .notify import send_from_store

log = logging.getLogger(__name__)

# 两次请求之间的停顿（秒）。测试里会设成 (0, 0)。
REQUEST_DELAY: tuple[float, float] = (0.8, 1.8)

# 每次最多记多少个"超过你的队伍"
MAX_RIVALS = 30


def _pause() -> None:
    low, high = REQUEST_DELAY
    if high > 0:
        time.sleep(random.uniform(low, high))


def scan_competition(store: Store, client: KaggleClient, comp: dict) -> dict:
    slug = comp["slug"]
    is_max = bool(comp["is_max"])
    summary: dict = {
        "slug": slug,
        "ok": True,
        "error": None,
        "requests": 0,
        "new": 0,
        "alerts": 0,
        "baseline": comp["my_score"],
        "my_rank": comp["my_rank"],
        "items": [],
        "competition_title": comp.get("title") or slug,
    }

    if not client.has_credentials:
        raise KaggleError(
            "合规模式必须用官方 API，需要有效的 Kaggle token。\n"
            "去 Kaggle → Settings → API 生成一个，粘到设置里再试。"
        )

    # 1) 官方比赛信息（含我的排名、指标名）
    info = client.get_competition(slug)
    summary["requests"] += 1
    comp = store.add_competition(info) or comp
    my_score = comp["my_score"]
    my_rank = info.get("my_rank") or comp["my_rank"]

    # 2) 我的最佳公开分数
    _pause()
    try:
        best = client.best_public_score(slug, is_max)
        summary["requests"] += 1
    except KaggleError as exc:
        log.info("读取 %s 的提交分数失败，沿用已有基准分: %s", slug, exc)
        if "401" in str(exc):
            store.set_setting("kaggle_valid", "0")
        best = None

    if best is not None:
        my_score = best

    # 3) 公开排行榜
    _pause()
    entries: list[dict] = []
    try:
        board = client.leaderboard(slug)
        summary["requests"] += 1
        entries = board.get("entries") or []
        if board.get("my_rank"):
            my_rank = board["my_rank"]
    except KaggleError as exc:
        # 排行榜拿不到不算致命：还能靠排名变化提醒
        log.info("读取 %s 的排行榜失败: %s", slug, exc)

    # 4) 谁比我高
    rivals = []
    if my_score is not None:
        rivals = [e for e in entries if is_better(e["score"], my_score, is_max)]
        rivals.sort(key=lambda e: e["score"], reverse=is_max)
        rivals = rivals[:MAX_RIVALS]

    first_scan = not comp["baseline_done"]
    new_items: list[dict] = []
    for rival in rivals:
        _id, is_new = store.upsert_rival(comp["id"], rival)
        if not is_new:
            continue
        summary["new"] += 1
        if first_scan:
            continue
        store.add_alert(
            comp["id"],
            kind="overtaken",
            team=rival["team"],
            score=rival["score"],
            my_score=my_score,
            my_rank=my_rank,
        )
        summary["alerts"] += 1
        new_items.append(rival)

    # 5) 排名下滑也算一条（有时排行榜拿不到，这条仍能触发）
    prev_rank = comp["my_rank"]
    if (
        not first_scan
        and prev_rank is not None
        and my_rank is not None
        and my_rank > prev_rank
    ):
        store.add_alert(
            comp["id"],
            kind="rank_drop",
            team=None,
            score=None,
            my_score=my_score,
            my_rank=my_rank,
        )
        summary["alerts"] += 1
        summary["rank_drop"] = [prev_rank, my_rank]

    # 6) 收尾
    store.update_competition(
        comp["id"],
        my_score=my_score,
        my_score_source="auto" if best is not None else comp["my_score_source"],
        my_score_updated_at=_now() if best is not None else comp["my_score_updated_at"],
        my_rank=my_rank,
        total_teams=info.get("total_teams") or comp["total_teams"],
        baseline_done=1,
        last_scan_at=_now(),
        last_scan_error=None,
    )

    summary["baseline"] = my_score
    summary["my_rank"] = my_rank
    summary["items"] = new_items[:5]
    summary["first_scan"] = first_scan
    summary["entries_seen"] = len(entries)
    return summary


def scan_all(
    store: Store,
    client: KaggleClient,
    only_due: bool = False,
    comp_id: int | None = None,
) -> list[dict]:
    interval = store.get_setting_int("scan_interval_minutes", 60)

    comps = store.list_competitions()
    if comp_id is not None:
        comps = [c for c in comps if c["id"] == comp_id]

    results: list[dict] = []
    for comp in comps:
        if only_due and not _is_due(comp, interval):
            continue
        try:
            results.append(scan_competition(store, client, comp))
        except KaggleError as exc:
            store.update_competition(
                comp["id"], last_scan_at=_now(), last_scan_error=str(exc)
            )
            results.append(
                {"slug": comp["slug"], "ok": False, "error": str(exc), "alerts": 0}
            )
        except Exception as exc:  # 一个比赛炸了不能拖垮整轮
            log.exception("扫描 %s 时出现未预期错误", comp["slug"])
            store.update_competition(
                comp["id"], last_scan_at=_now(), last_scan_error=f"内部错误: {exc}"
            )
            results.append(
                {"slug": comp["slug"], "ok": False, "error": str(exc), "alerts": 0}
            )

    _push_round(store, results)
    return results


def _push_round(store: Store, results: list[dict]) -> None:
    """一轮里所有比赛的新告警聚合成一条消息推出去。"""
    updated = [r for r in results if r.get("alerts") and r.get("items")]
    if not updated:
        return
    if (store.get_setting("push_channel", "off") or "off").strip() in ("", "off"):
        return

    total = sum(int(r["alerts"]) for r in updated)
    lines = [f"共 **{total}** 条被超越提醒", ""]
    for r in updated:
        lines.append(f"### {r.get('competition_title') or r['slug']}")
        if r.get("my_rank"):
            lines.append(f"我当前第 {r['my_rank']} 名，分数 {_fmt(r.get('baseline'))}")
        for item in r["items"]:
            lines.append(
                f"- **{_fmt(item['score'])}** 由「{item['team']}」拿到"
                + (f"（第 {item['rank']} 名）" if item.get("rank") else "")
            )
        lines.append(
            "去排行榜看看：" f"https://www.kaggle.com/competitions/{r['slug']}/leaderboard"
        )
        lines.append("")

    title = f"Kaggle Radar：{total} 条被超越提醒"
    try:
        ok, detail = send_from_store(store, title, "\n".join(lines))
    except Exception:
        log.exception("推送消息时出错")
        return
    if ok:
        log.info("已推送到微信：%s", detail)
    else:
        log.warning("推送失败：%s", detail)


def _is_due(comp: dict, interval_minutes: int) -> bool:
    """到点没有？间隔加 ±15% 抖动，避免固定节奏。"""
    last = _parse_ts(comp.get("last_scan_at"))
    if last is None:
        return True
    jittered = max(1, interval_minutes) * random.uniform(0.85, 1.15)
    return datetime.now(timezone.utc) - last >= timedelta(minutes=jittered)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _fmt(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.6g}"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
