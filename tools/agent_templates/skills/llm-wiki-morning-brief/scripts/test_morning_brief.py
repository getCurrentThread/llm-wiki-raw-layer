# -*- coding: utf-8 -*-
"""morning_brief: plain text, block boundaries, the message limit, send outcomes, the refusal without sources.md, what the
Claude call may reach."""
import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import morning_brief as mb  # noqa: E402
from morning_brief import LIMIT, clean, pack, size  # noqa: E402

OK = (200, {"result_code": 0})


class Text(unittest.TestCase):
    def test_clean(self):
        for typed, shown in (("**굵게** [[타임라인-1|타임라인]] `x` [[일간-일정]]", "굵게 타임라인 x 일간-일정"),
                             ("- [ ] 08:50 공지", "- 08:50 공지"), ("## 할 일", "할 일"),
                             ("| 09:00 | Live | DI |", "09:00 Live DI"), ("|---|---|", "")):
            self.assertEqual(clean(typed), shown)

    def test_one_message(self):
        self.assertEqual(pack("11/2(월) 18W\n09:00 Live DI\n\n마감·일정\n09:30 신청\n\n할 일\n- [ ] 공지"),
                         ["[아침 브리핑] 11/2(월) 18W\n09:00 Live DI\n\n마감·일정\n09:30 신청\n\n할 일\n- 공지"])

    def test_a_block_that_does_not_fit_starts_a_message(self):
        big = "가" * (LIMIT - 100)
        self.assertEqual(pack(big + "\n\n" + "나" * 100), ["[아침 브리핑 1/2] " + big, "[아침 브리핑 2/2] " + "나" * 100])

    def test_every_message_is_within_the_limit(self):
        long = pack("할 일\n" + "\n".join(f"- 환경 점검과 지원 {i}" for i in range(LIMIT // 10))
                    + "\n\n" + "가" * (LIMIT + 100))
        self.assertGreater(len(long), 2)
        self.assertLessEqual(max(map(size, long)), LIMIT)
        for i, m in enumerate(long, 1):
            self.assertTrue(m.startswith(f"[아침 브리핑 {i}/{len(long)}] "))
        self.assertTrue(long[-1].endswith("…"))
        many = pack("\n\n".join(f"블록 {i} " + "가" * (LIMIT // 2) for i in range(12)))   # two-digit n/N
        self.assertEqual(len(many), 12)
        self.assertTrue(many[-1].startswith("[아침 브리핑 12/12] 블록 11 "))
        self.assertLessEqual(max(map(size, many)), LIMIT)

    def test_an_emoji_counts_two(self):
        self.assertEqual(size("가😀"), 3)
        self.assertLessEqual(size(mb.cut("😀" * 150, 200)), 200)


class Send(unittest.TestCase):
    def exits(self, *answers):
        with mock.patch.object(mb, "kakao", side_effect=answers), mock.patch.object(mb.time, "sleep"), \
                mock.patch.object(mb, "access_token", return_value="t"):
            return [r["exit"] for r in mb.send(["a", "b", "c"], False)]

    def test_stops_at_the_first_message_that_did_not_go(self):
        self.assertEqual(self.exits(OK, OK, OK), [0, 0, 0])
        self.assertEqual(self.exits(OK, (400, {"code": -2})), [0, 2])     # Kakao refused: not sent
        self.assertEqual(self.exits((502, {})), [1])                      # a 5xx may have gone out
        self.assertEqual(self.exits(OK, TimeoutError()), [0, 1])          # no answer: may have gone out

    def test_no_token_sends_nothing(self):
        with mock.patch.object(mb, "access_token", side_effect=RuntimeError("refresh failed")):
            self.assertEqual([r["exit"] for r in mb.send(["a"], False)], [2])


class Call(unittest.TestCase):
    def test_start_failure_is_logged(self):
        with mock.patch.object(mb, "checkout", return_value=mb.OUT), \
                mock.patch.object(mb.subprocess, "run", side_effect=FileNotFoundError("claude.exe")):
            self.assertEqual(mb.summarize("2026-11-02"), {"claude": "not_started", "error": "FileNotFoundError"})

    def test_usage(self):
        usage = dict(input_tokens=3, cache_read_input_tokens=200, cache_creation_input_tokens=45, output_tokens=7)
        done = subprocess.CompletedProcess([], 0, json.dumps(dict(usage=usage, num_turns=4)), "")
        with mock.patch.object(mb, "checkout", return_value=pathlib.Path("C:/demo")), \
                mock.patch.object(mb.subprocess, "run", return_value=done):
            result = mb.summarize("2026-12-27")
        self.assertEqual((result["tokens"]["total"], result["turns"]), (255, 4))

    def test_the_call_cannot_reach_the_kakao_files(self):
        done = subprocess.CompletedProcess([], 0, json.dumps({"result": "r", "permission_denials": [{}]}), "")
        with mock.patch.object(mb, "checkout", return_value=pathlib.Path("C:/any name")), \
                mock.patch.object(mb.subprocess, "run", return_value=done) as run:
            self.assertEqual(mb.summarize("2026-11-02"),
                             {"claude": "ok", "cost_usd": None, "denied": 1, "claude_result": "r"})
        self.assertEqual(run.call_args[1]["cwd"], pathlib.Path("C:/any name"))
        cmd = run.call_args[0][0]
        rules = cmd[cmd.index("--allowedTools") + 1:cmd.index("--add-dir")]
        folders = cmd[cmd.index("--add-dir") + 1:cmd.index("--output-format")]
        self.assertEqual([r for r in rules if "(" not in r], [])              # a bare tool name opens every file
        for secret in (mb.APP, mb.TOKEN):
            for d in [*folders, run.call_args[1]["cwd"]]:
                self.assertFalse(secret.is_relative_to(d), d)
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(run.call_args[1]["env"][mb.INSIDE], "1")
        out = mb.OUT.as_posix()                                                # C:/... is //c/... in a rule
        out = f"/{out[0].lower()}{out[2:]}" if mb.OUT.drive else out
        self.assertEqual([r for r in rules if r.startswith("Edit(")], [f"Edit(/{out}/2026-11-02.txt)"])

    def test_the_checkout_is_the_recorded_one_whatever_its_name(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mb, "MANIFEST", pathlib.Path(d, "manifest.json")), \
                mock.patch.object(mb.subprocess, "run") as run:
            project = pathlib.Path(d, "다른 이름")
            self.assertIsNone(mb.checkout())                                      # nothing installed
            mb.MANIFEST.write_text(json.dumps({"project": None}), encoding="utf-8")
            self.assertIsNone(mb.checkout())                                      # uninstalled
            mb.MANIFEST.write_text(json.dumps({"project": str(project)}), encoding="utf-8")
            self.assertEqual(mb.summarize("2026-11-02")["claude"], "no_checkout")  # renamed since the install
            run.assert_not_called()
            project.mkdir()
            (project / "manage.py").touch()
            self.assertEqual(mb.checkout(), project)


class Main(unittest.TestCase):
    """main() on a temporary data folder with a fake Claude and a fake Kakao."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out, pages = pathlib.Path(tmp.name, "out"), pathlib.Path(tmp.name, "schedules")
        self.out.mkdir()
        pages.mkdir()
        (pages / "일정-일간-2026-11-02.md").write_text("page", encoding="utf-8")
        self.asked, self.sent = [], []
        for name, value in (("OUT", self.out), ("PAGES", pages), ("SOURCES", self.out / "sources.md"),
                            ("summarize", self.summarize), ("send", self.send)):
            p = mock.patch.object(mb, name, value)
            p.start()
            self.addCleanup(p.stop)

    def summarize(self, date):
        self.asked.append(date)
        (self.out / f"{date}.txt").write_text("11/2(월)", encoding="utf-8")
        return {"claude": "ok"}

    def send(self, messages, _dry_run):
        self.sent += messages
        return [{"exit": 0} for _ in messages]

    def go(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with contextlib.redirect_stdout(out):
            rc = mb.main(["--date", "2026-11-02"])
        out.seek(0)
        return rc, json.loads(out.read())

    def test_without_sources_md_nothing_is_asked_or_sent(self):
        rc, log = self.go()
        self.assertEqual((rc, log["status"], log["missing"]), (2, "no_sources", str(self.out / "sources.md")))
        self.assertEqual((self.asked, self.sent), ([], []))

    def test_the_call_does_not_start_another_call(self):
        (self.out / "sources.md").write_text("x", encoding="utf-8")
        with mock.patch.dict(mb.os.environ, {mb.INSIDE: "1"}):
            self.assertEqual((self.go()[1]["status"], self.asked, self.sent), ("no_brief", [], []))

    def test_one_send_per_date(self):
        (self.out / "sources.md").write_text("x", encoding="utf-8")
        self.assertEqual(self.go()[1]["status"], "sent")
        self.assertEqual(self.go()[1]["status"], "already_sent")
        self.assertEqual((self.asked, self.sent), (["2026-11-02"], ["[아침 브리핑] 11/2(월)"]))


if __name__ == "__main__":
    unittest.main()
