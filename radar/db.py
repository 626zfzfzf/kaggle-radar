"""SQLite 存储层（合规版）。

数据模型变了：不再存"公开 notebook"，而是存"排行榜上分数比你高的队伍"。
官方 API 不告诉你哪个 notebook 超了你，但排行榜能告诉你**谁、多少分、第几名**。

所有时间统一用 UTC ISO8601（带 Z），前端负责按本地时区显示。
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS competitions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    slug                TEXT    NOT NULL UNIQUE,
    kaggle_id           INTEGER,
    title               TEXT,
    deadline            TEXT,
    metric_name         TEXT,
    is_max              INTEGER NOT NULL DEFAULT 1,
    metric_known        INTEGER NOT NULL DEFAULT 1,
    my_score            REAL,
    my_score_source     TEXT    NOT NULL DEFAULT 'manual',
    my_score_updated_at TEXT,
    my_rank             INTEGER,
    total_teams         INTEGER,
    baseline_done       INTEGER NOT NULL DEFAULT 0,
    notify              INTEGER NOT NULL DEFAULT 1,
    last_scan_at        TEXT,
    last_scan_error     TEXT,
    created_at          TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS rivals (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL REFERENCES competitions(id) ON DELETE CASCADE,
    team           TEXT    NOT NULL,
    score          REAL,
    rank           INTEGER,
    first_seen_at  TEXT    NOT NULL,
    updated_at     TEXT,
    UNIQUE(competition_id, team)
);

CREATE TABLE IF NOT EXISTS alerts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL REFERENCES competitions(id) ON DELETE CASCADE,
    kind           TEXT    NOT NULL DEFAULT 'overtaken',
    team           TEXT,
    score          REAL,
    my_score       REAL,
    my_rank        INTEGER,
    created_at     TEXT    NOT NULL,
    read           INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_alerts_comp ON alerts(competition_id, read);
CREATE INDEX IF NOT EXISTS idx_rivals_comp ON rivals(competition_id);
"""

DEFAULT_SETTINGS = {
    "scan_interval_minutes": "60",
    "notify_desktop": "1",
    "scan_enabled": "1",
    "push_channel": "off",
    "push_target": "",
    "kaggle_token": "",
    "kaggle_username": "",
    "kaggle_valid": "",
    "kaggle_checked_at": "",
    "proxy": "",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: str, default_settings: dict[str, str] | None = None) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        seed = dict(DEFAULT_SETTINGS)
        if default_settings:
            seed.update({k: str(v) for k, v in default_settings.items()})
        with self._lock:
            self._drop_incompatible_tables()
            self.conn.executescript(SCHEMA)
            self._migrate_competitions()
            for key, value in seed.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value),
                )
            self.conn.commit()

    def _migrate_competitions(self) -> None:
        """给老库补上新增的列（SQLite 没有 ADD COLUMN IF NOT EXISTS）。"""
        columns = {
            r["name"]
            for r in self.conn.execute("PRAGMA table_info(competitions)").fetchall()
        }
        additions = {
            "metric_known": "INTEGER NOT NULL DEFAULT 1",
            "my_rank": "INTEGER",
            "total_teams": "INTEGER",
        }
        for name, ddl in additions.items():
            if name not in columns:
                self.conn.execute(f"ALTER TABLE competitions ADD COLUMN {name} {ddl}")
        self.conn.commit()

    def _drop_incompatible_tables(self) -> None:
        """老版本的 notebooks/alerts 结构和现在不兼容，空表就直接重建。"""
        tables = {
            r["name"]
            for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "alerts" in tables:
            cols = {
                r["name"]
                for r in self.conn.execute("PRAGMA table_info(alerts)").fetchall()
            }
            if "kind" not in cols:
                self.conn.execute("DROP TABLE alerts")
        if "notebooks" in tables:
            self.conn.execute("DROP TABLE IF EXISTS notebooks")
        self.conn.commit()

    # ---------- settings ----------

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def get_setting_int(self, key: str, default: int) -> int:
        raw = self.get_setting(key)
        try:
            return int(raw) if raw is not None else default
        except (TypeError, ValueError):
            return default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
            self.conn.commit()

    def all_settings(self) -> dict[str, str]:
        with self._lock:
            rows = self.conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}

    # ---------- competitions ----------

    def add_competition(self, info: dict) -> dict:
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO competitions
                    (slug, kaggle_id, title, deadline, metric_name, is_max,
                     metric_known, total_teams, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    kaggle_id    = excluded.kaggle_id,
                    title        = excluded.title,
                    deadline     = excluded.deadline,
                    metric_name  = excluded.metric_name,
                    is_max       = excluded.is_max,
                    metric_known = excluded.metric_known,
                    total_teams  = excluded.total_teams
                """,
                (
                    info["slug"],
                    info.get("kaggle_id"),
                    info.get("title"),
                    info.get("deadline"),
                    info.get("metric_name"),
                    1 if info.get("is_max", True) else 0,
                    1 if info.get("metric_known", True) else 0,
                    info.get("total_teams"),
                    now_iso(),
                ),
            )
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM competitions WHERE slug = ?", (info["slug"],)
            ).fetchone()
        return dict(row)

    def get_competition(self, comp_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (comp_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_competition_by_slug(self, slug: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM competitions WHERE slug = ?", (slug,)
            ).fetchone()
        return dict(row) if row else None

    def list_competitions(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT c.*,
                       (SELECT COUNT(*) FROM alerts a
                         WHERE a.competition_id = c.id AND a.read = 0) AS unread,
                       (SELECT COUNT(*) FROM rivals r
                         WHERE r.competition_id = c.id) AS rival_count
                  FROM competitions c
                 ORDER BY c.created_at ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_competition(self, comp_id: int) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM competitions WHERE id = ?", (comp_id,)
            )
            self.conn.commit()
        return cur.rowcount > 0

    def update_competition(self, comp_id: int, **fields: Any) -> dict | None:
        allowed = {
            "my_score",
            "my_score_source",
            "my_score_updated_at",
            "my_rank",
            "total_teams",
            "is_max",
            "metric_known",
            "notify",
            "baseline_done",
            "last_scan_at",
            "last_scan_error",
            "title",
            "deadline",
            "metric_name",
        }
        keys = [k for k in fields if k in allowed]
        if not keys:
            return self.get_competition(comp_id)
        assignments = ", ".join(f"{k} = ?" for k in keys)
        with self._lock:
            self.conn.execute(
                f"UPDATE competitions SET {assignments} WHERE id = ?",
                [fields[k] for k in keys] + [comp_id],
            )
            self.conn.commit()
        return self.get_competition(comp_id)

    # ---------- rivals ----------

    def upsert_rival(self, comp_id: int, rival: dict) -> tuple[int, bool]:
        """返回 (rival_id, 是否第一次见到)。"""
        ts = now_iso()
        team = (rival.get("team") or "").strip() or "(未命名队伍)"
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM rivals WHERE competition_id = ? AND team = ?",
                (comp_id, team),
            ).fetchone()
            if row:
                self.conn.execute(
                    "UPDATE rivals SET score = ?, rank = ?, updated_at = ? WHERE id = ?",
                    (rival.get("score"), rival.get("rank"), ts, row["id"]),
                )
                self.conn.commit()
                return row["id"], False

            cur = self.conn.execute(
                "INSERT INTO rivals (competition_id, team, score, rank, first_seen_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    comp_id,
                    team,
                    rival.get("score"),
                    rival.get("rank"),
                    ts,
                    ts,
                ),
            )
            self.conn.commit()
            return int(cur.lastrowid), True

    def list_rivals(self, comp_id: int, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM rivals WHERE competition_id = ? "
                "ORDER BY score DESC, rank ASC LIMIT ?",
                (comp_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- alerts ----------

    def add_alert(
        self,
        comp_id: int,
        kind: str,
        team: str | None = None,
        score: float | None = None,
        my_score: float | None = None,
        my_rank: int | None = None,
    ) -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO alerts (competition_id, kind, team, score, my_score, my_rank, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (comp_id, kind, team, score, my_score, my_rank, now_iso()),
            )
            self.conn.commit()
            return int(cur.lastrowid)

    def list_alerts(self, comp_id: int, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT id, kind, team, score, my_score, my_rank, created_at, read
                  FROM alerts
                 WHERE competition_id = ?
                 ORDER BY created_at DESC, id DESC
                 LIMIT ?
                """,
                (comp_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_recent_alerts(self, limit: int = 60) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT a.id, a.kind, a.team, a.score, a.my_score, a.my_rank,
                       a.created_at, a.read,
                       c.slug AS competition_slug, c.title AS competition_title,
                       c.my_rank AS current_rank
                  FROM alerts a
                  JOIN competitions c ON c.id = a.competition_id
                 ORDER BY a.created_at DESC, a.id DESC
                 LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_alert_read(self, alert_id: int, read: bool = True) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "UPDATE alerts SET read = ? WHERE id = ?", (1 if read else 0, alert_id)
            )
            self.conn.commit()
        return cur.rowcount > 0

    def mark_all_read(self, comp_id: int | None = None) -> int:
        with self._lock:
            if comp_id is None:
                cur = self.conn.execute("UPDATE alerts SET read = 1 WHERE read = 0")
            else:
                cur = self.conn.execute(
                    "UPDATE alerts SET read = 1 WHERE read = 0 AND competition_id = ?",
                    (comp_id,),
                )
            self.conn.commit()
        return cur.rowcount

    def unread_total(self) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n FROM alerts WHERE read = 0"
            ).fetchone()
        return int(row["n"])

    def close(self) -> None:
        with self._lock:
            self.conn.close()
