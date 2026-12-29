# -*- coding: utf-8 -*-
"""appkit/images.py: which pictures a run sends, what it keeps of them, and how a call to Claude ends. Claude and the
pictures are fakes; nothing is sent."""
import contextlib
import io
import json
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from appkit import archive, images
from rawlayer import registry
from rawlayer.commands import images as command
from tests.core import toyfix as T
import wikiview  # noqa: F401 -- puts the skill's scripts on sys.path

import engine_cli

PNG = b"\x89PNG\r\n\x1a\n"


def picture(i):
    return images.Picture(f"pic:{i}", f"msg:{i}", 0, ("room",), i, None)


class TestRun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls = []             # the picture bytes of each call to Claude

    def store(self):
        return archive.load(self.root / images.STORE, {})

    def run_step(self, pictures, data, answer=lambda n, call: (0, {i: f"text {i}" for i in range(1, n + 1)}, 0.5), **kw):
        """images.run with fetch(p) = data[p.id] (an exception is raised) and Claude answering answer(n, call)."""
        def fetch(p):
            got = data.get(p.id, PNG + p.id.encode())
            if isinstance(got, Exception):
                raise got
            return got

        def claude(blocks):
            self.calls.append([b for b in blocks if b["type"] == "image"])
            return answer(len(self.calls[-1]), len(self.calls))
        with mock.patch.object(images, "claude", claude):
            return images.run(self.root, "toy_images", pictures, fetch, **{"limit": 100, **kw})

    def test_each_picture_gets_one_outcome_and_is_not_sent_again(self):
        pics = [picture(i) for i in range(1, 7)]
        data = {"pic:1": b"<svg/>", "pic:2": PNG + bytes(images.MAX_BYTES), "pic:3": None,
                "pic:4": archive.FetchError("api_error", 404)}
        rc, counts = self.run_step(pics, data, lambda n, call: (  # leaves pic:6 out, and again when it comes alone
            0, {1: " 공지 " + "가" * images.MAX_CHARS} if n == 2 else {}, 0.5))
        self.assertEqual((rc, counts), (0, {"candidates": 6, "new": 6, "text": 1, "empty": 0, "unread": 1, "failed": 0,
                                            "unsupported": 1, "too_large": 2, "not_fetched": 1, "left": 1,
                                            "cost_usd": 1.0}))
        self.assertEqual({k: v["outcome"] for k, v in self.store().items()},
                         {"pic:1": "unsupported", "pic:2": "too_large", "pic:3": "too_large", "pic:5": "text",
                          "pic:6": "unread"})
        self.assertEqual(self.store()["pic:5"], {"message": "msg:5", "n": 0, "outcome": "text",
                                                 "text": ("공지 " + "가" * images.MAX_CHARS)[:images.MAX_CHARS]})
        rc, counts = self.run_step(pics, {}, lambda n, call: (0, {1: ""}, 0.1))     # only the one not fetched is left
        self.assertEqual((rc, counts["new"], counts["empty"], [len(c) for c in self.calls]), (0, 1, 1, [2, 1, 1]))
        rc, counts = self.run_step(pics, {})
        self.assertEqual((rc, counts["new"], len(self.calls), len(self.store())), (0, 0, 3, 6))

    def test_limit_and_batches_take_the_oldest_first(self):
        rc, counts = self.run_step([picture(i) for i in range(40, 0, -1)], {}, limit=5)
        self.assertEqual((rc, counts["left"], [len(c) for c in self.calls]), (0, 35, [2, 2, 1]))
        self.assertEqual(set(self.store()), {f"pic:{i}" for i in range(1, 6)})

    def test_claude_out_of_reach_ends_the_run_and_keeps_what_was_read(self):
        for code, calls in ((75, 2), (1, 9)):       # 1: a pair, then each of it alone, until GIVE_UP failed alone
            with self.subTest(code):
                self.calls.clear()
                (self.root / images.STORE).unlink(missing_ok=True)
                rc, counts = self.run_step([picture(i) for i in range(30)], {}, lambda n, call: (
                    (0, {i: "x" for i in range(1, n + 1)}, 0.5) if call == 1 else (code, {}, 0.0)))
                self.assertEqual((rc, counts["text"], counts["failed"], counts["left"], len(self.calls), len(self.store())),
                                 (code, 2, 0, 28, calls, 2))

    def test_a_picture_claude_fails_on_does_not_hold_up_the_others(self):
        for bad, rc1, failed in ((7, 0, 1), (29, 1, 0)):    # the last one: no good call after it says it is the picture
            with self.subTest(bad=bad):
                self.calls.clear()
                (self.root / images.STORE).unlink(missing_ok=True)
                broken = PNG + f"pic:{bad}".encode()

                def answer(n, call):
                    hit = any(b["source"]["data"] == images.base64.b64encode(broken).decode() for b in self.calls[-1])
                    return (1, {}, 0.0) if hit else (0, {i: "x" for i in range(1, n + 1)}, 0.0)
                rc, counts = self.run_step([picture(i) for i in range(30)], {}, answer)
                self.assertEqual((rc, counts["text"], counts["failed"], counts["left"]), (rc1, 29, failed, 1 - failed))
                calls = len(self.calls)
                self.run_step([picture(i) for i in range(30)], {}, answer)
                self.assertEqual(len(self.calls) - calls, 1 - failed)

    def test_an_expired_sign_in_ends_the_run(self):
        rc, counts = self.run_step([picture(1), picture(2)], {"pic:1": archive.FetchError("auth_required", 401)})
        self.assertEqual((rc, counts["left"], self.calls, self.store()), (2, 2, [], {}))

    def test_dry_run_only_counts(self):
        rc, counts = self.run_step([picture(1)], {"pic:1": AssertionError("fetched")}, dry_run=True)
        self.assertEqual((rc, counts, self.calls, self.store()), (0, {"candidates": 1, "new": 1}, [], {}))

    def test_a_second_run_at_the_same_time_is_refused(self):
        with archive.locked(self.root), self.assertRaises(archive.FetchError) as e:
            self.run_step([picture(1)], {})
        self.assertEqual((e.exception.category, self.calls), ("collector_busy", []))


class TestClaude(unittest.TestCase):
    def call(self, result, code=0, stderr=b""):
        """images.claude with a fake claude.exe that prints result as its last event -> (the return, the run's kwargs)."""
        out = b"\n".join(json.dumps(e).encode() for e in ({"type": "system"}, {"type": "result", **result}))
        done = subprocess.CompletedProcess([], code, out + b"\nnot json\n", stderr)
        with mock.patch.dict("os.environ", {"CLAUDECODE": "1"}), \
                mock.patch.object(images.subprocess, "run", return_value=done) as run:
            return images.claude([{"type": "text", "text": "hi"}]), run.call_args

    def test_a_good_answer(self):
        got, (args, kw) = self.call({"is_error": False, "total_cost_usd": 0.02, "structured_output": {
            "images": [{"file": 1, "text": "안내"}, {"file": 2, "text": ""}]}})
        self.assertEqual(got, (0, {1: "안내", 2: ""}, 0.02))
        self.assertEqual(json.loads(kw["input"])["message"]["content"], [{"type": "text", "text": "hi"}])
        self.assertNotIn("CLAUDECODE", kw["env"])
        after = lambda flag: args[0][args[0].index(flag) + 1]   # noqa: E731
        self.assertEqual((after("--tools"), after("--model"), after("--effort")), ("", "haiku", "low"))

    def test_a_usage_limit_is_told_from_a_failure(self):
        for result, code, stderr, rc in (
                ({"is_error": True, "result": "You've hit your session limit"}, 1, b"", 75),
                ({"is_error": True, "result": "You're out of extra usage · resets 3pm"}, 1, b"", 75),
                ({"is_error": True, "result": "You've hit your team’s shared budget · x"}, 1, b"", 75),
                ({}, 1, b"API Error: 529 overloaded", 75),
                ({"is_error": True, "result": "Could not process image"}, 0, b"", 1),
                ({"is_error": False, "result": "The picture shows a disk quota page."}, 0, b"", 1),
                ({"is_error": False, "result": "done"}, 0, b"", 1)):
            with self.subTest(result):
                self.assertEqual(self.call(result, code, stderr)[0], (rc, {}, 0.0))

    def test_the_ingest_and_the_pictures_know_the_same_limits(self):
        self.assertTrue(images.LIMIT.pattern.startswith(dict(engine_cli.SAYS)["limit"].pattern))


class TestPieces(unittest.TestCase):
    def test_an_app_without_pictures_is_refused(self):
        with registry.use([T.TOY]), mock.patch.object(command, "is_system", return_value=False), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            rc = command.main([T.TOY, "--config", "none.json"])
        self.assertEqual((rc, "has no pictures to read" in err.getvalue()), (2, True))

    def test_a_missing_claude_is_told_before_a_picture_is_fetched(self):
        app = types.SimpleNamespace(INCLUDE="inc", ORIGIN="toy_images", pictures=lambda *a: [], fetcher=lambda cfg: None)
        cfg = types.SimpleNamespace(inc=["room"], data_root=None)
        for argv, there, want in (([], False, 2), ([], True, 0), (["--dry-run"], False, 0)):
            with self.subTest(argv=argv, there=there), registry.use([T.TOY]), \
                    mock.patch.object(command, "is_system", return_value=False), \
                    mock.patch.object(command, "importlib", mock.Mock(import_module=lambda name: app)), \
                    mock.patch.object(command, "Config", lambda path: cfg), \
                    mock.patch.object(command.s, "open_search", return_value=(mock.Mock(), None, None)), \
                    mock.patch.object(images, "CLAUDE", Path(__file__) if there else Path(__file__, "none")), \
                    mock.patch.object(images, "run", return_value=(0, {})) as step, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                rc = command.main(["toy", "--config", "none.json", *argv])
                self.assertEqual((rc, step.called, "Claude Code is not" in err.getvalue()), (want, want == 0, want == 2))

    def test_media_type_reads_the_first_bytes(self):
        for data, kind in ((PNG + b"..", "image/png"), (b"\xff\xd8\xff\xe0..", "image/jpeg"), (b"GIF89a", "image/gif"),
                           (b"RIFF\0\0\0\0WEBPVP8 ", "image/webp"), (b"RIFF\0\0\0\0WAVEfmt ", None), (b"<svg/>", None),
                           (b"", None)):
            self.assertEqual(images.media_type(data), kind, data)

    def test_compose(self):
        mark = images.MARK
        self.assertEqual(images.compose("글", ["첫\n줄", "둘째"]), f"글\n{mark}첫 줄\n{mark}둘째")
        self.assertEqual((images.compose("", ["표"]), images.compose("글", [])), (mark + "표", "글"))


if __name__ == "__main__":
    unittest.main()
