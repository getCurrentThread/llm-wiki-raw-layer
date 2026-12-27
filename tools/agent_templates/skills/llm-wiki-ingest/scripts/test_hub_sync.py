"""python -s -B -m unittest test_hub_sync (from this folder)"""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

import hub_sync as hs
import ingest_runner

HUB_A = """---
type: synthesis
title: 평가 허브
tags: [hub, 평가]
related: [반-허브]
created: 2026-10-25
updated: 2026-10-25
sources: []
---
# 평가 허브

소개.

## 시험 운영

- [[시험-a|시험 A]]
- [[시험-b|시험 B]]
- [[시험-c|시험 C]]
- [[시험-d|시험 D]]
- [[시험-e|시험 E]]
- [[시험-f|시험 F]]

## 채점

- [[채점-a|채점 A]]

## 출처

### Mattermost

- [[10-mattermost--old--abc|옛 출처]]

## Related

- [[반-허브|반 허브]]
- [[가상반-1기|가상반 1기]]
"""

HUB_B = """---
type: synthesis
title: 반 허브
tags: [hub, 반]
created: 2026-10-25
updated: 2026-10-25
---
# 반 허브

## 공지

- [[공지-a|공지 A]]
- [[공지-b|공지 B]]
"""


def page(kind, title, links=(), tags=(), sources=()):
    fm = [f"type: {kind}", f"title: {title}", f"tags: [{', '.join(tags)}]", f"sources: [{', '.join(sources)}]"]
    return "---\n" + "\n".join(fm) + "\n---\n# " + title + "\n\n" + " ".join(f"[[{x}]]" for x in links) + "\n"


class HubSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        self.project, self.state = root / "proj", root / "state"
        self.wiki = self.project / "wiki"
        self.project.mkdir(parents=True)
        self.state.mkdir()
        self.lock = root / "ingest.lock"
        p = mock.patch.object(hs, "held", lambda: ingest_runner.held(self.lock))
        p.start()
        self.addCleanup(p.stop)
        (self.state / "config.json").write_text(json.dumps({"settle_seconds": 0}), encoding="utf-8")
        self.write("synthesis/평가-허브.md", HUB_A)
        self.write("synthesis/반-허브.md", HUB_B.replace("\n", "\r\n"))  # CRLF hub keeps CRLF
        for s in "abcdef":
            self.write(f"concepts/시험-{s}.md", page("concept", f"시험 {s.upper()}"))
        self.write("concepts/채점-a.md", page("concept", "채점 A"))
        for s in "ab":
            self.write(f"concepts/공지-{s}.md", page("concept", f"공지 {s.upper()}"))
        self.write("sources/10-mattermost--old--abc.md", page("source", "옛 출처", ["시험-a"]))
        self.write("entities/가상반-1기.md", page("entity", "가상반 1기"))
        self.write("index.md", "# Index\n")
        self.write("log.md", "# Log\n\n## [2026-10-24] ingest | x\n")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.wiki / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))

    def read(self, rel):
        return (self.wiki / rel).read_bytes().decode("utf-8")

    def run_sync(self, force=True, dry=False):
        return hs.run(self.project, self.state, dry, force)

    def ingest(self):
        """A new source plus a concept that links to three exam pages, and a query linking to the concept."""
        self.write("concepts/새-시험-규정.md", page("concept", "새 시험 [규정]|v2", ["시험-a", "시험-b", "시험-c"]))
        self.write("queries/새-시험은-언제인가.md", page("query", "새 시험은 언제인가", ["새-시험-규정", "시험-a"]))
        self.write("sources/9-kakaotalk--room--2026-10--x1.md", page("source", "카톡 방 2026-10", ["새-시험-규정"]))

    def test_places_new_pages_and_source(self):
        self.ingest()
        rep = self.run_sync()
        got = {a["page"]: (a["hub"], a["section"]) for a in rep["added"]}
        self.assertEqual(got["concepts/새-시험-규정"], ("synthesis/평가-허브", "시험 운영"))
        self.assertEqual(got["queries/새-시험은-언제인가"][0], "synthesis/평가-허브")
        self.assertEqual(got["sources/9-kakaotalk--room--2026-10--x1"], ("synthesis/평가-허브", "출처 › 카카오톡"))
        hub = self.read("synthesis/평가-허브.md")
        self.assertIn("- [[시험-f|시험 F]]\n- [[새-시험-규정|새 시험 (규정)/v2]]\n", hub)  # alias without [ ] |
        self.assertIn("### 카카오톡\n\n- [[9-kakaotalk--room--2026-10--x1|카톡 방 2026-10]]\n\n## Related", hub)
        self.assertIn(f"updated: {rep['time'][:10]}\n", hub)
        self.assertEqual(hub.count("[[가상반-1기|"), 1)  # listed under Related only: not placed again
        self.assertIn("hub-sync | 허브 배치 3건", self.read("log.md"))
        self.assertTrue((self.state / "hubs" / "평가-허브.md").exists())

    @unittest.skipUnless(os.name == "nt", "Windows refuses to replace an open file")
    def test_a_hub_that_the_viewer_reads_is_still_written(self):
        self.ingest()
        with open(self.wiki / "synthesis/평가-허브.md", "rb"):
            self.run_sync()
        self.assertIn("[[새-시험-규정|", self.read("synthesis/평가-허브.md"))

    def test_crlf_preserved_and_no_change_skip(self):
        self.write("concepts/공지-c.md", page("concept", "공지 C", ["공지-a", "공지-b"]))
        self.run_sync()
        raw = self.read("synthesis/반-허브.md")
        self.assertIn("- [[공지-b|공지 B]]\r\n- [[공지-c|공지 C]]", raw)
        self.assertNotIn("\n", raw.replace("\r\n", ""))
        self.assertEqual(self.run_sync(force=False)["reason"], "no wiki change since last run")

    def test_ingest_run_skips(self):
        with ingest_runner.locked(self.lock):
            self.assertEqual(self.run_sync(force=False)["reason"], "an ingest run is going")
        self.assertEqual(self.run_sync(force=False)["status"], "ok")

    def test_dry_run_writes_nothing(self):
        self.ingest()
        before = self.read("synthesis/평가-허브.md")
        self.assertEqual(len(self.run_sync(dry=True)["added"]), 3)
        self.assertEqual(before, self.read("synthesis/평가-허브.md"))
        self.assertFalse((self.state / "state.json").exists())

    def test_excluded_trainee_and_weak_pages(self):
        (self.state / "config.json").write_text(json.dumps({"settle_seconds": 0, "exclude": ["concepts/새-시험-규정"]}))
        self.ingest()
        self.write("entities/홍길동.md", page("entity", "홍길동", ["시험-a", "시험-b", "시험-c"], tags=["교육생"]))
        self.write("concepts/고립.md", page("concept", "고립"))
        rep = self.run_sync()
        self.assertEqual(rep["skipped"]["concepts/새-시험-규정"], "excluded")
        self.assertEqual(rep["skipped"]["entities/홍길동"], "trainee page")
        self.assertIn("concepts/고립", rep["pending"])
        self.assertNotIn("새-시험-규정|", self.read("synthesis/평가-허브.md"))
        self.assertIn("근거 부족으로 보류", self.read("log.md"))

    def test_manual_removal_is_respected(self):
        self.run_sync()
        hub = self.read("synthesis/평가-허브.md").replace("- [[채점-a|채점 A]]\n", "")
        self.write("synthesis/평가-허브.md", hub)
        self.write("concepts/채점-b.md", page("concept", "채점 B", ["채점-a"]))  # would vote for 채점-a's hub
        rep = self.run_sync()
        self.assertEqual(rep["user_removed_new"], ["concepts/채점-a"])
        self.assertNotIn("[[채점-a|", self.read("synthesis/평가-허브.md"))
        self.assertEqual(rep["restored"], [])

    def test_damaged_hub_is_restored(self):
        self.run_sync()
        good = self.read("synthesis/평가-허브.md")
        bad = "\n".join(ln for ln in good.split("\n") if not ln.startswith("- [[시험-"))
        self.write("synthesis/평가-허브.md", bad)
        rep = self.run_sync()
        self.assertEqual(rep["restored"], ["synthesis/평가-허브"])
        self.assertEqual(self.read("synthesis/평가-허브.md"), good)
        self.assertEqual(len(list((self.state / "damaged").glob("평가-허브-*.md"))), 1)
        self.assertIn("스냅샷에서 복구한 허브", self.read("log.md"))

    def test_corrupt_state_or_config_stops_the_run(self):
        self.run_sync()
        (self.state / "state.json").write_text('{"members": {"a"', encoding="utf-8")
        self.assertEqual(hs.main(["--project", str(self.project), "--state", str(self.state), "--force"]), 1)
        self.assertIn("error", (self.state / "run.log").read_text(encoding="utf-8"))
        (self.state / "state.json").unlink()
        (self.state / "config.json").write_text('{"exclude": ["x"],}', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_sync()

    def test_multiline_title_and_ambiguous_stem(self):
        self.write("concepts/새-시험-규정.md", "---\ntype: concept\ntitle: |\n  첫 줄\n  둘째 줄\n---\n[[시험-a]] [[시험-b]]\n")
        self.write("concepts/공지-c.md", page("concept", "공지 C", ["공지-a", "공지-b"]))
        self.write("entities/공지-c.md", page("entity", "공지 C 사람", ["공지-a", "공지-b"]))
        rep = self.run_sync()
        self.assertIn("- [[새-시험-규정|첫 줄 둘째 줄]]\n", self.read("synthesis/평가-허브.md"))
        self.assertEqual(rep["skipped"]["entities/공지-c"], "ambiguous stem")

    def test_dead_lines_removed(self):
        (self.wiki / "concepts/채점-a.md").unlink()
        rep = self.run_sync()
        self.assertEqual(rep["removed_dead"], {"synthesis/평가-허브": 1})
        self.assertNotIn("채점-a", self.read("synthesis/평가-허브.md"))


class InsertTest(unittest.TestCase):
    def test_empty_section(self):
        self.assertEqual(hs.insert("## A\n\n## B\n", "A", "- x"), "## A\n\n- x\n\n## B\n")

    def test_new_sub_and_new_section(self):
        t = "## 출처\n\n### M\n\n- a\n\n## Related\n\n- r\n"
        self.assertEqual(hs.insert(t, "출처", "- k", "K"), "## 출처\n\n### M\n\n- a\n\n### K\n\n- k\n\n## Related\n\n- r\n")
        self.assertEqual(hs.insert(t, "질문", "- q"), "## 출처\n\n### M\n\n- a\n\n## 질문\n\n- q\n\n## Related\n\n- r\n")
        self.assertEqual(hs.insert("## A\n\n- a\n", "출처", "- s", "M"), "## A\n\n- a\n\n## 출처\n\n### M\n\n- s\n")

    def test_append_to_existing_sub_without_trailing_newline(self):
        t = "## 출처\n\n### M\n\n- a\n### K\n- b"
        self.assertEqual(hs.insert(t, "출처", "- m", "M"), "## 출처\n\n### M\n\n- a\n- m\n\n### K\n- b")
        self.assertEqual(hs.insert(t, "출처", "- k", "K"), "## 출처\n\n### M\n\n- a\n### K\n- b\n- k")


if __name__ == "__main__":
    unittest.main()
