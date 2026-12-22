import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from apply_events import apply  # noqa: E402

DAILY = "---\ntype: synthesis\nupdated: 2026-10-24\n---\n# d\n\n## 기타 일정\n- 없음\n\n## 확실도·출처\n- x\n\n← nav →\n"
WEEKLY = "---\ntype: synthesis\nupdated: 2026-10-24\n---\n# w\n\n## 이번 주 핵심 일정\n- a\n\n## 미확정·확인 필요\n- b\n"
EXAM = {"date": "2026-11-09", "time": "09:00", "title": "평가 1", "certainty": "확정",
        "provenance": [{"app": "mattermost", "container": "공지", "timestamp": "2026-11-05 10:00"}]}
MONTHLY = {"date": "2026-11-01", "title": "정기 시험", "certainty": "미정-월만", "provenance": []}


class ApplyEventsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wiki = pathlib.Path(self.tmp.name)
        syn = self.wiki / "schedules"
        syn.mkdir()
        self.daily = syn / "일정-일간-2026-11-09.md"
        self.weekly = syn / "일정-주간-2026-11-09.md"
        self.daily.write_bytes(DAILY.replace("\n", "\r\n").encode("utf-8"))  # CRLF must survive
        self.weekly.write_text(WEEKLY, encoding="utf-8", newline="\n")

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, p):
        return p.read_bytes().decode("utf-8")

    def test_insert_idempotent_and_remove(self):
        events = [dict(EXAM), dict(MONTHLY)]
        self.assertEqual(len(apply(events, self.wiki, "2026-11-08")), 3)  # daily, weekly, 일정-월간-2026-11
        d, w = self.read(self.daily), self.read(self.weekly)
        self.assertIn("\r\n## 자동 갱신 일정\r\n", d)
        self.assertIn("- 09:00 평가 1 (확정) · 출처: mattermost 공지 2026-11-05 10:00", d)
        self.assertNotIn("정기 시험", d)  # month-only stays off daily pages
        self.assertLess(d.index("자동 갱신 일정"), d.index("## 확실도"))
        self.assertIn("- 11/09(월) 09:00 평가 1", w)
        self.assertIn("- 11월 중 정기 시험 (미정-월만)", w)
        self.assertLess(w.index("자동 갱신 일정"), w.index("## 미확정"))
        self.assertIn("updated: 2026-11-08", d)

        self.assertEqual(apply(events, self.wiki, "2026-11-15"), [])  # no change, no write

        events[0]["status"] = "cancelled"
        self.assertEqual(apply(events, self.wiki, "2026-11-15"),
                         ["일정-일간-2026-11-09.md", "일정-주간-2026-11-09.md", "일정-월간-2026-11.md"])
        self.assertNotIn("자동 갱신 일정", self.read(self.daily))
        self.assertIn("정기 시험", self.read(self.weekly))

    def test_monthly_pages_and_hub_list(self):
        syn = self.wiki / "synthesis"
        syn.mkdir()
        (syn / "모임-2026-10-11-운영-타임라인.md").write_text(  # frontmatter period wins over the name
            "---\ntitle: 운영 타임라인\nperiod_start: 2026-10-28\nperiod_end: 2026-11-03\nkind: 사건\n---\n# t\n",
            encoding="utf-8")
        (syn / "모임-2026-12-커리큘럼-타임라인.md").write_text("---\ntitle: 12월\n---\n# t\n", encoding="utf-8")
        hub = self.wiki / "schedules" / "일간-일정.md"
        hub.write_text("---\nupdated: 2026-10-24\n---\n## 월간 일정\n<!-- auto:months:start x -->\n"
                       "<!-- auto:months:end -->\n", encoding="utf-8", newline="\n")
        changed = apply([dict(MONTHLY)], self.wiki, "2026-11-08")
        self.assertEqual([c for c in changed if "월간" in c or c == "일간-일정.md"],
                         ["일정-월간-2026-10.md", "일정-월간-2026-11.md", "일정-월간-2026-12.md", "일간-일정.md"])
        nov = self.read(self.wiki / "schedules" / "일정-월간-2026-11.md")
        self.assertIn("type: schedule", nov)
        self.assertIn("- [[일정-주간-2026-11-09]] — w", nov)
        self.assertIn("- 11월 중 정기 시험 (미정-월만)", nov)
        self.assertIn("### 사건\n- [[모임-2026-10-11-운영-타임라인|운영 타임라인]] (2026-10-28 ~ 2026-11-03)", nov)
        self.assertIn("← [[일정-월간-2026-10]] · [[일간-일정]] · [[일정-월간-2026-12]] →", nov)
        self.assertIn("### 운영\n- [[모임-2026-12-커리큘럼-타임라인|12월]] (2026-12-01 ~ 2026-12-31)",
                      self.read(self.wiki / "schedules" / "일정-월간-2026-12.md"))  # no kind: 운영, name month
        h = self.read(hub)
        self.assertIn("- [[일정-월간-2026-11|2026-11]] — 주간 1 · 타임라인 1\n"
                      "- [[일정-월간-2026-12|2026-12]] — 주간 0 · 타임라인 1\n<!-- auto:months:end -->", h)
        self.assertIn("updated: 2026-11-08", h)
        self.assertEqual(apply([dict(MONTHLY)], self.wiki, "2026-11-20"), [])  # idempotent


if __name__ == "__main__":
    unittest.main()
