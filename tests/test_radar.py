"""离线测试：不访问网络。数据形状来自 Kaggle 官方 v1 API 的实测结构。

合规版只碰三类官方接口：
  competitions/list（比赛 + 我的排名）
  competitions/submissions/list（我的提交分数）
  competitions/<slug>/leaderboard/view（排行榜）
"""

from __future__ import annotations

import base64
import json
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from radar.config import is_new_token, resolve_credentials  # noqa: E402
from radar.db import Store  # noqa: E402
from radar.kaggle import (  # noqa: E402
    KaggleClient,
    KaggleError,
    is_better,
    metric_is_max,
    parse_slug,
)
from radar.notify import build_request, mask_target, send_from_store  # noqa: E402
from radar.scanner import scan_all, scan_competition  # noqa: E402
from radar.web import create_server  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


COMP_INFO = {
    "kaggle_id": 3136,
    "slug": "titanic",
    "title": "Titanic - Machine Learning from Disaster",
    "deadline": "2030-01-01T00:00:00Z",
    "metric_name": "Categorization Accuracy",
    "is_max": True,
    "metric_known": True,
    "total_teams": 17000,
}

COMP_INFO_MIN = {
    "kaggle_id": 5407,
    "slug": "house-prices-advanced-regression-techniques",
    "title": "House Prices - Advanced Regression Techniques",
    "deadline": "2030-01-01T00:00:00Z",
    "metric_name": "Root Mean Squared Logarithmic Error",
    "is_max": False,
    "metric_known": True,
    "total_teams": 5000,
}


class FakeClient:
    """替身：按官方接口的语义返回数据。"""

    def __init__(
        self,
        info: dict | None = None,
        scores: list[float] | None = None,
        entries: list[dict] | None = None,
        my_rank: int | None = None,
        credentials: bool = True,
    ):
        self.info = dict(info or COMP_INFO)
        self.scores = scores if scores is not None else [0.79425, 0.78]
        self.entries = entries if entries is not None else []
        self.my_rank = my_rank
        self.has_credentials = credentials
        self.proxy = ""
        self.calls: list[str] = []

    def get_competition(self, slug: str) -> dict:
        self.calls.append("get_competition")
        return dict(self.info, slug=slug, my_rank=self.my_rank)

    def my_submissions(self, slug: str) -> list[dict]:
        self.calls.append("my_submissions")
        if not self.has_credentials:
            raise KaggleError("还没有配置 Kaggle token")
        return [{"public_score": s} for s in self.scores]

    def best_public_score(self, slug: str, is_max: bool) -> float | None:
        self.calls.append("best_public_score")
        if not self.has_credentials:
            raise KaggleError("还没有配置 Kaggle token")
        if not self.scores:
            return None
        return max(self.scores) if is_max else min(self.scores)

    def leaderboard(self, slug: str) -> dict:
        self.calls.append("leaderboard")
        return {"entries": [dict(e) for e in self.entries], "my_rank": self.my_rank}

    def whoami(self):
        return (True, "认证成功（替身）") if self.has_credentials else (False, "没有凭据")


class TestSlugParsing(unittest.TestCase):
    def test_plain_and_url(self):
        self.assertEqual(parse_slug("titanic"), "titanic")
        self.assertEqual(parse_slug("https://www.kaggle.com/competitions/titanic"), "titanic")
        self.assertEqual(
            parse_slug("https://www.kaggle.com/competitions/titanic/code?tab=x"), "titanic"
        )

    def test_invalid(self):
        for bad in ["", "!!!bad!!!", "   "]:
            with self.assertRaises(KaggleError):
                parse_slug(bad)


class TestMetricDirection(unittest.TestCase):
    def test_lower_is_better(self):
        for name in ["Root Mean Squared Logarithmic Error", "Mean Absolute Error", "Log Loss"]:
            is_max, confident = metric_is_max(name)
            self.assertFalse(is_max, name)
            self.assertTrue(confident, name)

    def test_higher_is_better(self):
        for name in ["Categorization Accuracy", "Area Under ROC Curve", "F1 Score"]:
            is_max, confident = metric_is_max(name)
            self.assertTrue(is_max, name)
            self.assertTrue(confident, name)

    def test_unknown_is_flagged(self):
        is_max, confident = metric_is_max("Exotic Metric")
        self.assertTrue(is_max)
        self.assertFalse(confident)

    def test_is_better(self):
        self.assertTrue(is_better(0.9, 0.8, True))
        self.assertFalse(is_better(0.9, 0.8, False))
        self.assertFalse(is_better(None, 0.8, True))


class TestAuthHeader(unittest.TestCase):
    def test_kgat_uses_bearer(self):
        client = KaggleClient(token="KGAT_abc123")
        self.assertTrue(client.uses_bearer)
        self.assertEqual(client._auth_header(), {"Authorization": "Bearer KGAT_abc123"})

    def test_legacy_uses_basic(self):
        client = KaggleClient(token="abc", username="alice")
        header = client._auth_header()["Authorization"]
        self.assertEqual(base64.b64decode(header[len("Basic "):]).decode(), "alice:abc")

    def test_legacy_without_username_explained(self):
        with self.assertRaises(KaggleError):
            KaggleClient(token="abc")._auth_header()

    def test_is_new_token(self):
        self.assertTrue(is_new_token("KGAT_x"))
        self.assertFalse(is_new_token("abc"))

    def test_explicit_token_passthrough(self):
        self.assertEqual(resolve_credentials("KGAT_xyz"), ("KGAT_xyz", ""))


class TestOfficialParsing(unittest.TestCase):
    def _client(self, payload):
        client = KaggleClient(token="KGAT_x")
        client._request = MagicMock(return_value=payload)
        return client

    def test_get_competition_from_search(self):
        client = self._client(load_fixture("v1_competitions_search.json"))
        info = client.get_competition("titanic")
        self.assertEqual(info["kaggle_id"], 3136)
        self.assertEqual(info["metric_name"], "Categorization Accuracy")
        self.assertTrue(info["is_max"])
        self.assertEqual(info["my_rank"], 1200)
        self.assertEqual(info["total_teams"], 17000)

    def test_get_competition_detects_lower_is_better(self):
        client = self._client(load_fixture("v1_competitions_search.json"))
        info = client.get_competition("house-prices-advanced-regression-techniques")
        self.assertFalse(info["is_max"])

    def test_get_competition_not_found(self):
        client = self._client([])
        with self.assertRaises(KaggleError) as ctx:
            client.get_competition("nope")
        self.assertIn("找不到比赛", str(ctx.exception))

    def test_my_submissions_parsing(self):
        client = self._client(load_fixture("v1_submissions.json"))
        subs = client.my_submissions("titanic")
        self.assertEqual(len(subs), 3)
        self.assertAlmostEqual(subs[0]["public_score"], 0.79425)
        self.assertIsNone(subs[2]["public_score"])

    def test_best_public_score_direction(self):
        client = KaggleClient(token="KGAT_x")
        client.my_submissions = MagicMock(
            return_value=[{"public_score": 0.5}, {"public_score": 0.9}, {"public_score": None}]
        )
        self.assertAlmostEqual(client.best_public_score("t", True), 0.9)
        self.assertAlmostEqual(client.best_public_score("t", False), 0.5)

    def test_leaderboard_parsing_from_dict(self):
        client = self._client(load_fixture("v1_leaderboard.json"))
        board = client.leaderboard("titanic")
        self.assertEqual(len(board["entries"]), 3)
        self.assertEqual(board["entries"][0]["team"], "team-alpha")
        self.assertAlmostEqual(board["entries"][0]["score"], 0.81234)
        self.assertEqual(board["my_rank"], 1200)

    def test_leaderboard_parsing_from_list(self):
        rows = [{"teamName": "x", "score": 0.7, "rank": 5}]
        client = self._client(rows)
        board = client.leaderboard("titanic")
        self.assertEqual(board["entries"], [{"team": "x", "score": 0.7, "rank": 5}])

    def test_leaderboard_skips_entries_without_score(self):
        client = self._client({"submissions": [{"teamName": "x"}, {"teamName": "y", "score": 0.6}]})
        board = client.leaderboard("titanic")
        self.assertEqual([e["team"] for e in board["entries"]], ["y"])


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        from radar import scanner as scanner_module

        scanner_module.REQUEST_DELAY = (0.0, 0.0)
        tmp_root = ROOT / "data" / "test-run"
        tmp_root.mkdir(parents=True, exist_ok=True)
        self.dir = tmp_root / f"radar-{uuid.uuid4().hex[:12]}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(str(self.dir / "test.sqlite3"))

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


class TestScanner(StoreTestCase):
    def test_first_scan_builds_baseline_without_alerts(self):
        comp = self.store.add_competition(COMP_INFO)
        client = FakeClient(
            scores=[0.78], entries=[{"team": "a", "score": 0.9, "rank": 1}], my_rank=1200
        )

        result = scan_competition(self.store, client, comp)

        self.assertEqual(result["new"], 1)
        self.assertEqual(result["alerts"], 0)
        self.assertEqual(self.store.list_alerts(comp["id"]), [])
        self.assertEqual(self.store.get_competition(comp["id"])["baseline_done"], 1)

    def test_new_rival_triggers_alert(self):
        comp = self.store.add_competition(COMP_INFO)
        self.store.update_competition(comp["id"], my_score=0.78, baseline_done=1)
        comp = self.store.get_competition(comp["id"])
        client = FakeClient(
            scores=[0.78], entries=[{"team": "a", "score": 0.9, "rank": 1}], my_rank=1200
        )

        result = scan_competition(self.store, client, comp)

        self.assertEqual(result["alerts"], 1)
        alerts = self.store.list_alerts(comp["id"])
        self.assertEqual(alerts[0]["kind"], "overtaken")
        self.assertEqual(alerts[0]["team"], "a")
        self.assertAlmostEqual(alerts[0]["score"], 0.9)

    def test_lower_scoring_rival_does_not_alert(self):
        comp = self.store.add_competition(COMP_INFO)
        self.store.update_competition(comp["id"], my_score=0.9, baseline_done=1)
        comp = self.store.get_competition(comp["id"])
        client = FakeClient(scores=[0.9], entries=[{"team": "worse", "score": 0.5, "rank": 9}])

        result = scan_competition(self.store, client, comp)

        self.assertEqual(result["alerts"], 0)

    def test_lower_is_better_competition(self):
        comp = self.store.add_competition(COMP_INFO_MIN)
        self.store.update_competition(comp["id"], my_score=0.40, baseline_done=1)
        comp = self.store.get_competition(comp["id"])
        client = FakeClient(
            info=COMP_INFO_MIN,
            scores=[0.40],
            entries=[
                {"team": "best", "score": 0.30, "rank": 1},
                {"team": "worse", "score": 0.55, "rank": 900},
            ],
        )

        result = scan_competition(self.store, client, comp)

        self.assertEqual(result["alerts"], 1)
        self.assertEqual(self.store.list_alerts(comp["id"])[0]["team"], "best")

    def test_rank_drop_alerts_even_without_leaderboard(self):
        comp = self.store.add_competition(COMP_INFO)
        self.store.update_competition(
            comp["id"], my_score=0.78, baseline_done=1, my_rank=1200
        )
        comp = self.store.get_competition(comp["id"])
        client = FakeClient(scores=[0.78], entries=[], my_rank=1350)

        result = scan_competition(self.store, client, comp)

        self.assertEqual(result["alerts"], 1)
        alert = self.store.list_alerts(comp["id"])[0]
        self.assertEqual(alert["kind"], "rank_drop")
        self.assertEqual(alert["my_rank"], 1350)

    def test_rank_improvement_does_not_alert(self):
        comp = self.store.add_competition(COMP_INFO)
        self.store.update_competition(comp["id"], my_score=0.78, baseline_done=1, my_rank=1200)
        comp = self.store.get_competition(comp["id"])
        client = FakeClient(scores=[0.78], entries=[], my_rank=900)

        result = scan_competition(self.store, client, comp)
        self.assertEqual(result["alerts"], 0)

    def test_without_token_raises_clear_error(self):
        comp = self.store.add_competition(COMP_INFO)
        client = FakeClient(credentials=False)

        with self.assertRaises(KaggleError) as ctx:
            scan_competition(self.store, client, comp)
        self.assertIn("token", str(ctx.exception))

    def test_scan_all_records_error_without_crashing(self):
        self.store.add_competition(COMP_INFO)
        results = scan_all(self.store, FakeClient(credentials=False))
        self.assertFalse(results[0]["ok"])
        self.assertIn("token", results[0]["error"])


class _CaptureHandler(BaseHTTPRequestHandler):
    captured: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        _CaptureHandler.captured.append(self.rfile.read(length).decode("utf-8", "replace"))
        payload = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class TestPush(StoreTestCase):
    def setUp(self):
        super().setUp()
        _CaptureHandler.captured = []
        self.sink = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureHandler)
        self.port = self.sink.server_address[1]
        self.thread = threading.Thread(target=self.sink.serve_forever, daemon=True)
        self.thread.start()
        self.hook = f"http://127.0.0.1:{self.port}/hook"

    def tearDown(self):
        self.sink.shutdown()
        self.sink.server_close()
        self.thread.join(timeout=5)
        super().tearDown()

    def test_serverchan_payload(self):
        url, data, headers = build_request("serverchan", "SCT123", "标\n题", "正文")
        self.assertEqual(url, "https://sctapi.ftqq.com/SCT123.send")
        self.assertIn("x-www-form-urlencoded", headers["Content-Type"])
        fields = urllib.parse.parse_qs(data.decode())
        self.assertEqual(fields["title"][0], "标 题")

    def test_wecom_payload_accepts_full_url(self):
        hook = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k"
        url, data, _ = build_request("wecom", hook, "标题", "正文")
        self.assertEqual(url, hook)
        self.assertEqual(json.loads(data)["msgtype"], "markdown")

    def test_mask_never_leaks(self):
        self.assertEqual(mask_target("SCT1234567890abcd"), "****abcd")

    def test_push_sent_once_per_round(self):
        self.store.set_setting("push_channel", "custom")
        self.store.set_setting("push_target", self.hook)
        comp = self.store.add_competition(COMP_INFO)
        self.store.update_competition(comp["id"], my_score=0.78, baseline_done=1)
        client = FakeClient(
            scores=[0.78],
            entries=[
                {"team": "a", "score": 0.9, "rank": 1},
                {"team": "b", "score": 0.85, "rank": 2},
            ],
        )

        results = scan_all(self.store, client)

        self.assertEqual(results[0]["alerts"], 2)
        self.assertEqual(len(_CaptureHandler.captured), 1, "两个告警应聚合成一条推送")
        body = _CaptureHandler.captured[0]
        self.assertIn("由「a」拿到", body)
        self.assertIn("/leaderboard", body)

    def test_push_failure_does_not_break_scan(self):
        self.store.set_setting("push_channel", "custom")
        self.store.set_setting("push_target", "http://127.0.0.1:1/nope")
        comp = self.store.add_competition(COMP_INFO)
        self.store.update_competition(comp["id"], my_score=0.78, baseline_done=1)
        client = FakeClient(scores=[0.78], entries=[{"team": "a", "score": 0.9, "rank": 1}])

        results = scan_all(self.store, client)
        self.assertEqual(results[0]["alerts"], 1)


class _Resp:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload

    def get_json(self):
        return self._payload


class HttpAdapter:
    def __init__(self, base: str) -> None:
        self.base = base

    def _req(self, method: str, path: str, payload=None) -> _Resp:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return _Resp(resp.status, json.loads(resp.read().decode("utf-8")))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return _Resp(exc.code, json.loads(raw))
            except ValueError:
                return _Resp(exc.code, {"raw": raw})

    def get(self, path, **_):
        return self._req("GET", path)

    def post(self, path, json=None, **_):
        return self._req("POST", path, json)

    def put(self, path, json=None, **_):
        return self._req("PUT", path, json)

    def patch(self, path, json=None, **_):
        return self._req("PATCH", path, json)

    def delete(self, path, **_):
        return self._req("DELETE", path)


class TestWebApi(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.client = FakeClient(
            scores=[0.78], entries=[{"team": "a", "score": 0.9, "rank": 1}], my_rank=1200
        )
        self.server = create_server(self.store, lambda: self.client, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.http = HttpAdapter(f"http://127.0.0.1:{self.port}")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        super().tearDown()

    def test_add_competition(self):
        res = self.http.post("/api/competitions", json={"input": "titanic"})
        self.assertEqual(res.status_code, 201)
        body = res.get_json()
        self.assertEqual(body["competition"]["slug"], "titanic")
        self.assertEqual(body["scan"]["my_rank"], 1200)

    def test_add_is_idempotent(self):
        self.http.post("/api/competitions", json={"input": "titanic"})
        res = self.http.post("/api/competitions", json={"input": "titanic"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["existed"])

    def test_state_shape(self):
        self.http.post("/api/competitions", json={"input": "titanic"})
        state = self.http.get("/api/state").get_json()
        self.assertEqual(len(state["competitions"]), 1)
        self.assertIn("rival_count", state["competitions"][0])
        self.assertTrue(state["settings"]["scan_enabled"])

    def test_alerts_endpoint_returns_rivals(self):
        comp = self.http.post("/api/competitions", json={"input": "titanic"}).get_json()["competition"]
        # 第二次扫描才会告警
        self.http.post(f"/api/competitions/{comp['id']}/scan")
        data = self.http.get(f"/api/competitions/{comp['id']}/alerts").get_json()
        self.assertIn("alerts", data)
        self.assertIn("rivals", data)
        self.assertGreaterEqual(len(data["rivals"]), 1)

    def test_patch_my_score(self):
        comp = self.http.post("/api/competitions", json={"input": "titanic"}).get_json()["competition"]
        res = self.http.patch(f"/api/competitions/{comp['id']}", json={"my_score": "0.8123"})
        self.assertEqual(res.status_code, 200)
        self.assertAlmostEqual(res.get_json()["competition"]["my_score"], 0.8123)

    def test_settings_interval_floor(self):
        self.assertEqual(
            self.http.put("/api/settings", json={"scan_interval_minutes": 5}).status_code, 400
        )
        self.assertEqual(
            self.http.put("/api/settings", json={"scan_interval_minutes": 60}).status_code, 200
        )

    def test_scan_enabled_blocks_auto_scan_only(self):
        comp = self.http.post("/api/competitions", json={"input": "titanic"}).get_json()["competition"]
        self.http.put("/api/settings", json={"scan_enabled": False})
        self.store.update_competition(comp["id"], last_scan_at=None)

        self.client.calls.clear()
        self.assertEqual(self.server.runner.run(only_due=True), [])
        self.assertEqual(self.client.calls, [])

        self.server.runner.run(comp_id=comp["id"])
        self.assertTrue(self.client.calls, "手动扫描不受暂停开关限制")

    def test_kaggle_token_masked(self):
        secret = "KGAT_verysecret9999"
        self.http.put("/api/settings", json={"kaggle_token": secret})
        state = self.http.get("/api/state").get_json()
        self.assertEqual(state["settings"]["kaggle_token_masked"], "****9999")
        self.assertNotIn(secret, json.dumps(state))


if __name__ == "__main__":
    unittest.main(verbosity=2)
