"""生成一份演示数据，用来预览界面（不访问网络）。

    python tools/demo_seed.py data/demo.sqlite3
    python -m radar --db data/demo.sqlite3
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from radar.db import Store, now_iso  # noqa: E402


def iso(delta_minutes: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=delta_minutes)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


COMPETITIONS = [
    {
        "kaggle_id": 3136,
        "slug": "titanic",
        "title": "Titanic - Machine Learning from Disaster",
        "deadline": "2030-01-01T00:00:00Z",
        "metric_name": "Categorization Accuracy",
        "is_max": True,
        "my_score": 0.78468,
        "notebooks": [
            ("lucalullo/titanic-codadapt", "Titanic - CodAdapt", "lucalullo", 0.79425, 3),
            ("nikesasha2014/getting-started-with-titanic", "Getting Started with Titanic", "nikesasha2014", 0.79186, 40),
            ("farhanagilalmunzid/titanic-beginner-ml", "Titanic Beginner — Machine Learning from Disaster", "farhanagilalmunzid", 0.7799, 9),
            ("induwarailukkumbura/titanic-ml", "Titanic_Machine_learning", "induwarailukkumbura", 0.77511, 120),
        ],
    },
    {
        "kaggle_id": 5407,
        "slug": "house-prices-advanced-regression-techniques",
        "title": "House Prices - Advanced Regression Techniques",
        "deadline": "2030-01-01T00:00:00Z",
        "metric_name": "Root Mean Squared Logarithmic Error",
        "is_max": False,
        "my_score": 0.1284,
        "notebooks": [
            ("author/serene-lgbm-stack", "Serene LGBM + Stacking (0.1199)", "serene", 0.1199, 8),
            ("author/house-prices-eda-blend", "House Prices EDA + Blend", "kaggleuser", 0.1245, 200),
        ],
    },
    {
        "kaggle_id": 999999,
        "slug": "playground-series-s6e5",
        "title": "Playground Series S6E5",
        "deadline": "2030-01-01T00:00:00Z",
        "metric_name": "Root Mean Squared Error",
        "is_max": False,
        "my_score": None,
        "notebooks": [
            ("author/baseline-xgb", "Baseline XGBoost", "someone", 0.4421, 30),
        ],
    },
]


def main() -> int:
    db_path = sys.argv[1] if len(sys.argv) > 1 else "data/demo.sqlite3"
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    if Path(db_path).exists():
        Path(db_path).unlink()

    store = Store(db_path)
    for spec in COMPETITIONS:
        comp = store.add_competition(spec)
        store.update_competition(
            comp["id"],
            my_score=spec["my_score"],
            my_score_source="auto" if spec["my_score"] is not None else "manual",
            my_score_updated_at=now_iso(),
            baseline_done=1,
            last_scan_at=iso(12),
        )
        for ref, title, author, score, minutes_ago in spec["notebooks"]:
            nb = {
                "ref": ref,
                "title": title,
                "author": author,
                "score": score,
                "url": f"https://www.kaggle.com/code/{ref}",
                "last_run_time": iso(minutes_ago),
            }
            notebook_id, _ = store.upsert_notebook(comp["id"], nb)
            if spec["my_score"] is not None:
                better = (
                    score > spec["my_score"]
                    if spec["is_max"]
                    else score < spec["my_score"]
                )
                if better:
                    store.add_alert(comp["id"], notebook_id, score, spec["my_score"])

    print(f"演示数据已写入 {db_path}")
    print(f"启动预览: python -m radar --db {db_path}")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
