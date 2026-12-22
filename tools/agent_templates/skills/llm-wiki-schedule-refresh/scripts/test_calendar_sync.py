# -*- coding: utf-8 -*-
"""calendar_sync: entry checks, KST->UTC events, the create/update/delete plan, the state after calls."""
import contextlib
import datetime as dt
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import calendar_sync as cs  # noqa: E402

T = dt.date(2026, 11, 2)
CATS = ["시험", "행사"]
EVENT = {"date": "2026-11-07", "start": "13:00", "end": "17:00", "category": "행사", "title": "행사 1"}
EXAM = {"date": "2026-11-09", "category": "시험", "title": "시험 1", "detail": "시간 미확인"}
STATE = {"2026-11-09|시험": {"event_id": "e1", "date": "2026-11-09", "sent": cs.event(EXAM)},
         "2026-11-23|시험": {"event_id": "e2", "date": "2026-11-23", "sent": {}},
         "2026-10-30|행사": {"event_id": "e0", "date": "2026-10-30", "sent": {}}}


class Plan(unittest.TestCase):
    def test_check(self):
        for change, why in (({}, None), ({"category": "기타"}, "category not in the list"),
                            ({"start": "19:00", "end": "20:00"}, "not within 09:00-18:00"),
                            ({"start": "17:30", "end": None}, "not within 09:00-18:00"),     # default end 18:30
                            ({"start": "13:03"}, "time not in 5-minute steps"),
                            ({"date": "2026-11-01"}, "outside today..+30 days"),
                            ({"date": "2026-12-03"}, "outside today..+30 days"), ({"date": "2026-12-02"}, None)):
            self.assertEqual(cs.check({**EVENT, **change}, T, CATS), why, change)
        self.assertIsNone(cs.check(EXAM, T, CATS))

    def test_event_is_utc_or_all_day(self):
        self.assertEqual(cs.event(EVENT)["time"], {"start_at": "2026-11-07T04:00:00Z", "end_at": "2026-11-07T08:00:00Z",
                                                   "time_zone": "Asia/Seoul", "all_day": False})
        self.assertEqual(cs.event(EXAM), {"title": "시험 1", "description": "시간 미확인",
                                          "time": {"start_at": "2026-11-09T00:00:00Z", "end_at": "2026-11-10T00:00:00Z",
                                                   "time_zone": "Asia/Seoul", "all_day": True}})

    def test_plan(self):
        late = {**EVENT, "start": "19:00", "end": "20:00", "date": "2026-11-08"}
        acts, skipped, orphans = cs.plan([EVENT, EXAM, late], STATE, T, CATS)
        self.assertEqual([(op, k) for op, k, _, _ in acts], [("create", "2026-11-07|행사")])   # EXAM unchanged: no call
        self.assertEqual(skipped, [{"key": "2026-11-08|행사", "reason": "not within 09:00-18:00"}])
        self.assertEqual(orphans, ["2026-11-23|시험"])                                        # past ones are none
        for change, op in (({"start": "09:00", "end": "10:00"}, "update"), ({"status": "cancelled"}, "delete")):
            self.assertEqual([a[0] for a in cs.plan([{**EXAM, **change}], STATE, T, CATS)[0]], [op])


class Main(unittest.TestCase):
    """main() on a temporary folder against a fake Kakao."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d, self.calls = pathlib.Path(tmp.name), []
        brief = types.SimpleNamespace(access_token=lambda: "t", kakao=self.kakao)
        for p in (mock.patch.dict(sys.modules, morning_brief=brief), mock.patch.object(cs, "WANTED", self.d / "w.json"),
                  mock.patch.object(cs, "STATE", self.d / "s.json"), mock.patch.object(cs, "SOURCES", self.d / "c.json")):
            p.start()
            self.addCleanup(p.stop)
        cs.STATE.write_text(json.dumps(STATE), encoding="utf-8")
        cs.WANTED.write_text(json.dumps([EVENT, {**EXAM, "title": "바뀐 제목"}]), encoding="utf-8")

    def kakao(self, url, _fields, _token=None, method="POST"):
        self.calls.append((url.rsplit("/", 2)[-2:], method))
        return (200, {"event_id": "new1"}) if "create" in url else (400, {"msg": "bad"})

    def go(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with contextlib.redirect_stdout(out):
            rc = cs.main(["--today", "2026-11-02"])
        out.seek(0)
        return rc, json.loads(out.read())

    def test_state_keeps_a_created_id_and_not_a_failed_update(self):
        cs.SOURCES.write_text(json.dumps({"categories": CATS}), encoding="utf-8")
        self.assertEqual(self.go()[0], 1)                                                     # the update failed
        saved = json.loads(cs.STATE.read_text(encoding="utf-8"))
        self.assertEqual(saved["2026-11-07|행사"]["event_id"], "new1")
        self.assertEqual(saved["2026-11-09|시험"]["sent"], cs.event(EXAM))
        self.assertEqual(self.calls, [(["create", "event"], "POST"), (["event", "host"], "POST")])

    def test_without_categories_nothing_is_called(self):
        rc, out = self.go()
        self.assertEqual((rc, out["status"], out["file"]), (2, "no_sources", str(cs.SOURCES)))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
