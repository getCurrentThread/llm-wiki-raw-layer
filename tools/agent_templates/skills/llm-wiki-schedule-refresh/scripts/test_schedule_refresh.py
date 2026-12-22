# -*- coding: utf-8 -*-
"""schedule_refresh: no call without the owner's files; the call gets the date and only the job's folders."""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import schedule_refresh as sr  # noqa: E402


class Main(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = pathlib.Path(tmp.name)

    def go(self, answer):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sr, "JOB", self.job), mock.patch.object(sr.mb, "claude", return_value=answer) as call, \
                contextlib.redirect_stdout(out):
            rc = sr.main()
        out.seek(0)
        return rc, json.loads(out.read()), call

    def test_without_the_owners_files_there_is_no_call(self):
        (self.job / "sources.md").write_text("x", encoding="utf-8")
        rc, log, call = self.go({"claude": "ok"})
        self.assertEqual((rc, log["status"], log["missing"]), (2, "no_sources", [str(self.job / "sources.json")]))
        call.assert_not_called()

    def test_the_call_gets_the_date_and_its_result_is_the_exit_code(self):
        for name in ("sources.md", "sources.json"):
            (self.job / name).write_text("x", encoding="utf-8")
        for answer, want in (("ok", 0), ("error", 1), ("timeout", 1)):
            rc, log, call = self.go({"claude": answer})
            self.assertEqual((rc, log["claude"]), (want, answer))
        prompt, rules, folders, _timeout = call.call_args[0]
        self.assertRegex(prompt, r"^/llm-wiki-schedule-refresh (\d{4}-\d\d-\d\d) \1T\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertIn(f"--today {prompt.split()[1]})", rules[1])
        for d in folders:
            self.assertFalse(sr.mb.TOKEN.is_relative_to(d), d)
        self.assertEqual([r for r in rules if "(" not in r], [])


if __name__ == "__main__":
    unittest.main()
