# -*- coding: utf-8 -*-
"""The lint and progress answers: on the toy folder their counts are those lint_structural.py --json and
ingest_runner.py --dry-run print; what a log of killed, failed and running calls reads as; when an ingest needs a look;
files that are missing, cut off or replaced meanwhile; and that no name leaves the state folder."""
import collections
import contextlib
import datetime
import inspect
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.wikiview import fixtures
from wikiview import server, status, vault

import digest_runner
import engines
import ingest_runner as runner
import lint_structural
from engine_types import ENDS, Result

CALL = {"kind": "batch", "outcome": "ok", "files": 2, "done": 2, "restored": [], "restored_pages": 0, "cost_usd": 0.25,
        "seconds": 60}
STOP = {**CALL, "outcome": "stop", "done": 0}           # as when the sign-in expired
OLD = [{"name": "Claude Code", "model": "", "billed": False}]       # by a record from before there was a choice
UNREAD = "second-brain/raw/sources/gdrive/읽지 못한 문서 (0f0f0f0f).md"      # the toy source that failed
ROUTES = server.ROUTES | status.ROUTES


class Session:
    """Stands in for engines.Session: each call is `call()`."""
    engine, model = "claude-code", "sonnet"

    def __init__(self, call):
        self.call = call

    def __call__(self, vault, text, scope):
        return self.call()


def printed(main, *argv):
    """The JSON a command prints."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch("sys.argv", ["", *map(str, argv)]):
        main()
    return json.loads(out.getvalue())


class Status(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-status-")))
        self.site = server.Site(self.data)

    def ask(self, path, name="second-brain"):
        code, answer = ROUTES["GET", path](self.site, {"vault": name}, None)
        self.assertEqual(code, 200)
        return json.loads(json.dumps(answer))

    def row(self, name="second-brain"):
        """The `ingest` of the vault in /api/vaults."""
        return next(v["ingest"] for v in self.ask("/api/vaults")["vaults"] if v["name"] == name)

    def state(self, name="second-brain"):
        """row(), and that the progress answer says the same."""
        state = self.ask("/api/progress", name)["state"]
        self.assertEqual(state, self.row(name))
        return state

    def write(self, *records, folder="ingest"):
        """A run.log that holds these records."""
        log = self.data / "jobs" / folder / "run.log"
        log.write_text("".join(json.dumps({"time": f"2026-12-01T03:{i:02d}:00", **r}, ensure_ascii=False) + "\n"
                               for i, r in enumerate(records)), encoding="utf-8")
        # a real log only grows; of two of one length in one tick of the clock the second would look like the first
        self.written = getattr(self, "written", time.time_ns()) + 10**6
        os.utime(log, ns=(self.written, self.written))
        return log

    def runs(self, *records, held=False):
        """The runs of a run.log that holds these records."""
        log = self.write(*records)
        lock = runner.locked(log.with_name("ingest.lock")) if held else contextlib.nullcontext()
        with lock:
            return self.ask("/api/progress")["ingest"]["runs"]

    def test_counts_are_those_the_scripts_print(self):
        self.agree()
        (self.data / UNREAD).unlink()   # state.json keeps it
        self.agree()

    def agree(self):
        for name, state in vault.STATES.items():
            with self.subTest(name):
                root = self.data / name
                lint = printed(lint_structural.main, "--project", root, "--json")
                answer = self.ask("/api/lint", name)
                self.assertEqual(answer, {k: lint[k] for k in ("pages", "findings")})
                self.assertEqual(collections.Counter(f["type"] for f in answer["findings"]), lint["counts"])
                dry = printed(runner.main, "--vault", root, "--state", self.data / "jobs" / state, "--dry-run")
                found = self.ask("/api/progress", name)["ingest"]
                self.assertEqual(found["statuses"], {
                    "done": dry["done"], "pending": dry["pending_files"], "failed": len(dry["failed"]),
                    "oversize": dry["oversize"]["files"] - dry["oversize"]["files_done"]})
                self.assertEqual(found["parts"], {"files": dry["oversize"]["files"], "total": dry["oversize"]["parts"],
                                                  "done": dry["oversize"]["parts_done"]})

    def test_runs_of_the_toy_log(self):
        first, second, third = self.ask("/api/progress")["ingest"]["runs"]
        self.assertEqual(first, {"time": "2026-11-20T03:04:05", "end": "ended", "error": "", "failed": False,
                                 "calls": 1, "outcomes": {"ok": 1}, "done": 2, "parts": 0, "cost_usd": 0.31,
                                 "unpriced": 0, "seconds": 58, "restored": 0, "engines": OLD})
        self.assertEqual(second, {"time": "2026-11-21T03:20:00", "end": "ended", "error": "", "failed": False,
                                  "calls": 2, "outcomes": {"ok": 1, "error": 1}, "done": 0, "parts": 1,
                                  "cost_usd": 0.62, "unpriced": 0, "seconds": 116, "restored": 1,
                                  "engines": OLD})
        self.assertEqual((third["end"], third["error"], third["failed"], third["calls"]), ("error", "OSError", True, 0))

    def test_a_run_names_its_engines_and_how_each_call_ended(self):
        by = {"engine": "openai-api", "model": "gpt-toy", "reason": ""}
        run = self.runs({**CALL, **by}, {**CALL, **by, "outcome": "error"},      # what it wrote was put back
                        {**CALL, **by, "outcome": "error", "reason": "timeout"},
                        {**CALL, "engine": "gone", "model": "m"}, {**STOP, **by, "reason": "cap"},
                        {"kind": "run", "ran": 5, "engine": "openai-api", "model": "asked for"})[0]
        self.assertEqual(run["engines"], [{"name": "OpenAI API", "model": "gpt-toy", "billed": True},
                                          {"name": "gone", "model": "m", "billed": False}])
        self.assertEqual(run["outcomes"], {"ok": 2, "error": 1, "timeout": 1, "cap": 1})
        for end in (end for end, stops in ENDS.items() if stops):
            with self.subTest(end):
                run = self.runs({**STOP, **by, "reason": end}, {"kind": "run", "ran": 1})[0]
                self.assertEqual((run["outcomes"], run["failed"], self.state()), ({end: 1}, True, "failed"))
        last = self.runs({**STOP, **by, "reason": "signin"}, held=True)[-1]["last"]
        self.assertEqual(last["outcome"], "signin")
        idle = self.runs({"kind": "run", "ran": 0, "engine": "codex", "model": "gpt-toy"})[0]  # no call: who would have
        self.assertEqual(idle["engines"], [{"name": "Codex", "model": "gpt-toy", "billed": False}])

    def test_a_refused_run_needs_a_look_and_says_which_refusal(self):
        """The real runner, a scheduled run that nobody watches."""
        (self.data / UNREAD).unlink()
        root, state = self.data / "second-brain", self.data / "jobs/ingest"
        self.write(CALL)                                                        # of a run that was killed
        engines.allow(self.data, "second-brain", "codex", "OpenAI")
        engines.use(self.data, "second-brain", "codex")
        engines.deny(self.data, "second-brain", "codex")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.main(["--vault", str(root), "--state", str(state)]), 2)
        killed, refused = self.ask("/api/progress")["ingest"]["runs"]
        self.assertEqual((killed["end"], killed["calls"], refused["calls"]), ("killed", 1, 0))
        self.assertEqual((refused["end"], refused["error"], refused["engines"]),
                         ("refused", "not-allowed", [{"name": "Codex", "model": "", "billed": False}]))
        self.assertEqual(self.state(), "failed")
        (self.data / "jobs/engines.json").write_text("{", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            runner.main(["--vault", str(root), "--state", str(state)])
        refused = self.ask("/api/progress")["ingest"]["runs"][-1]
        self.assertEqual((refused["error"], refused["engines"]), ("settings", []))
        self.assertNotIn(self.data.name, json.dumps(self.ask("/api/progress")))  # the text of a refusal names the file

    def test_the_screen_has_words_for_every_end_and_every_refusal(self):
        """A new one of engine_types.ENDS or engines.Refused fails here until runs.js says it in Korean."""
        js = (Path(status.__file__).parent / "static/views/runs.js").read_text(encoding="utf-8")

        def words(table):
            body = re.search(rf"^(?:export )?const {table} = \{{(.*?)\}};", js, re.S | re.M)[1]
            return {a or b for a, b, _ in re.findall(r'(?:"([\w-]+)"|(\w+)): "([^"]*[가-힣][^"]*)"', body)}
        self.assertEqual(set(ENDS) - words("OUTCOMES"), set())
        codes = set(re.findall(r'Refused\(\s*"([\w-]+)"', inspect.getsource(engines)))
        self.assertIn("not-allowed", codes)
        self.assertEqual(codes - {"cap"} - words("REFUSALS"), set())            # "cap" refuses a setting, not a run
        self.assertIn("refused", words("ENDS"))

    def test_a_killed_run_ends_where_the_next_one_begins(self):
        killed, recover = {**CALL, "cost_usd": None}, {"kind": "recover", "restored": ["log.md"], "restored_pages": 2}
        run = {"kind": "run", "ran": 1}

        def seen(*records, **kw):
            return [(r["end"], r["calls"], r["cost_usd"], r["restored"]) for r in self.runs(*records, **kw)]
        self.assertEqual(seen(killed, recover, CALL, run), [("recovered", 1, 0, 3), ("ended", 1, .25, 0)])
        self.assertEqual(seen(killed, CALL, run), [("killed", 1, 0, 0), ("ended", 1, .25, 0)])  # between two calls
        self.assertEqual(seen(run, CALL, CALL), [("killed", 2, .5, 0)])     # the first run's call rolled out of the log
        self.assertEqual(seen(recover, CALL, held=True), [("recovered", 0, 0, 3), ("running", 1, .25, 0)])

    def test_a_cost_that_no_engine_told_is_no_cost_of_zero(self):
        untold = {**CALL, "cost_usd": None}
        [run] = self.runs(CALL, untold, untold, {"kind": "run", "ran": 3})
        self.assertEqual((run["cost_usd"], run["unpriced"]), (.25, 2))

    def test_an_ingest_needs_a_look_when_its_newest_run_failed(self):
        (self.data / UNREAD).unlink()
        error, recover = {**CALL, "outcome": "error"}, {"kind": "recover", "restored": [], "restored_pages": 0}

        def run(*calls):
            return *calls, {"kind": "run", "ran": len(calls)}
        for name, state, *records in (
                ("no run yet", ""),
                ("no call", "", *run()),
                ("some calls failed", "", *run(*[error] * 7, *[CALL] * 102)),
                ("every call failed", "failed", *run(*[{**error, "done": 0}] * 2)),
                ("every call failed, and one finished a file", "", *run({**error, "done": 0}, error)),
                ("every call failed, and one finished a part", "", *run({**error, "done": 0, "part_done": 1})),
                ("a call that was well and finished nothing", "failed", *run({**CALL, "done": 0})),
                ("one call, which stopped", "failed", *run(STOP)),
                ("an error", "failed", CALL, {"kind": "run", "status": "error", "traceback": ""}),
                ("killed", "failed", *run(CALL), CALL),
                ("killed, and what it left was checked", "failed", CALL, recover),
                ("an older one failed", "", *run(STOP), *run())):
            with self.subTest(name):
                log = self.write(*records)
                self.assertEqual(self.state(), state)
                with runner.locked(log.with_name("ingest.lock")):
                    self.assertEqual(self.state(), "running")

    def test_a_run_killed_in_its_first_call(self):
        """No record tells of it, only the file that the runner keeps during a call."""
        (self.data / UNREAD).unlink()
        log = self.write(CALL, {"kind": "run", "ran": 1})
        mark = log.with_name(runner.CALL)
        self.assertEqual(self.state(), "")
        mark.write_text('{"batch": [], "part": null, "engine": "codex", "model": "gpt-toy"}', encoding="utf-8")
        os.utime(mark, (0, datetime.datetime(2026, 12, 2, 3).timestamp()))
        self.assertEqual(self.state(), "failed")
        ends = [(r["time"], r["end"], r["calls"]) for r in self.ask("/api/progress")["ingest"]["runs"]]
        self.assertEqual(ends, [("2026-12-01T03:00:00", "ended", 1), ("2026-12-02T03:00:00", "killed", 0)])
        self.assertEqual(self.ask("/api/progress")["ingest"]["runs"][-1]["engines"],
                         [{"name": "Codex", "model": "gpt-toy", "billed": False}])
        with runner.locked(log.with_name("ingest.lock")):           # then it is of the call that goes
            self.assertEqual(self.state(), "running")
            self.assertNotIn("killed", [r["end"] for r in self.ask("/api/progress")["ingest"]["runs"]])
        runner.log(log.parent, {**CALL, "time": "2026-12-02T02:59:00"})             # killed in its second call: one run
        self.assertEqual([(r["end"], r["calls"]) for r in self.ask("/api/progress")["ingest"]["runs"]],
                         [("ended", 1), ("killed", 1)])
        log.unlink()                                                # the first run of all
        self.assertEqual((self.state(), len(self.ask("/api/progress")["ingest"]["runs"])), ("failed", 1))
        mark.unlink()
        self.assertEqual(self.state(), "")

    def test_a_call_that_raised_is_an_error_not_a_killed_run(self):
        """The real runner: it leaves the file of the call there, as a kill does."""
        root, state = self.data / "second-brain", self.data / "jobs/ingest"
        fixtures.write(root / "raw/sources/gdrive/새 문서 (0b0b0b0b).md", "가" * 100)
        with (contextlib.redirect_stdout(io.StringIO()),
              mock.patch.object(engines, "open_session",
                                lambda *_: Session(mock.Mock(side_effect=FileNotFoundError("claude"))))):
            self.assertEqual(runner.main(["--vault", str(root), "--state", str(state)]), 1)
        self.assertTrue((state / runner.CALL).exists())
        last = self.ask("/api/progress")["ingest"]["runs"][-1]
        self.assertEqual((self.state(), last["end"], last["error"]), ("failed", "error", "FileNotFoundError"))
        # in the second call, which began after the commit of the first one
        log = self.write(CALL, {"kind": "run", "status": "error", "traceback": ""})         # 03:00 and 03:01
        began = datetime.datetime(2026, 12, 1, 3, 0, 30).timestamp()
        os.utime(log.with_name(runner.CALL), (began, began))
        self.assertEqual([(r["end"], r["calls"]) for r in self.ask("/api/progress")["ingest"]["runs"]], [("error", 1)])

    def test_the_progress_names_the_vaults_that_need_a_look(self):
        self.assertEqual(self.ask("/api/progress")["failed"], ["second-brain", "dev-brain"])
        (self.data / UNREAD).unlink()
        self.write(CALL, {"kind": "run", "ran": 1})
        self.assertEqual(self.ask("/api/progress")["failed"], ["dev-brain"])

    def test_an_ingest_needs_a_look_when_a_source_used_up_its_tries(self):
        lock = self.write(CALL, {"kind": "run", "ran": 1}).with_name("ingest.lock")
        self.assertEqual(self.state(), "failed")
        with runner.locked(lock):
            self.assertEqual(self.state(), "running")
        (self.data / UNREAD).unlink()
        self.assertEqual(self.state(), "")

    def test_the_digests_count_for_dev_brain(self):
        (self.data / UNREAD).unlink()
        digest, well = self.data / "jobs/digest", (CALL, {"kind": "run", "ran": 1})
        digest.mkdir()
        lock = self.write(*well, folder="ingest-dev").with_name("ingest.lock")
        self.write(*well)
        self.assertEqual(self.state("dev-brain"), "")
        for entry, call, state in (("failed", CALL, "failed"), ("done", STOP, "failed"), ("done", CALL, "")):
            with self.subTest(entry, outcome=call["outcome"]):
                runner.save_state(digest, {"v": 1, "digests": {"책장-도구|2026-11": {"status": entry}}})
                self.write({**call, "kind": "digest"}, well[1], folder="digest")
                self.assertEqual((self.state("dev-brain"), self.state()), (state, ""))
                with runner.locked(lock):
                    self.assertEqual((self.state("dev-brain"), self.state()), ("running", ""))

    def test_the_vaults_are_answered_whatever_the_files_are(self):
        """No screen opens without /api/vaults. What the log says counts also beside a state.json that is cut off."""
        log = self.write(STOP, {"kind": "run", "ran": 1})
        state = log.with_name("state.json")
        state.write_bytes(state.read_bytes()[:40])
        self.assertEqual(self.row(), "failed")
        self.write(CALL, {"kind": "run", "ran": 1})
        self.assertEqual(self.row(), "")
        for error in (FileNotFoundError, PermissionError):      # replaced since its size was read; held by somebody
            with mock.patch.object(Path, "open", side_effect=error), mock.patch("time.sleep"):
                runner.log(log.parent, {"kind": "batch"})
                self.assertEqual(self.row(), "")
        self.assertEqual(self.row(), "")        # and with records no runner of today writes
        for path in (state, log):
            path.unlink()
        self.assertEqual(self.row(), "")

    def test_the_vaults_open_a_file_only_when_it_changed(self):
        real, opened = Path.open, []
        (self.data / UNREAD).unlink()
        logs = [self.write(CALL, {"kind": "run", "ran": 1}, folder=folder) for folder in ("ingest", "ingest-dev")]

        def look(path, *args, **kwargs):
            opened.append(path)
            return real(path, *args, **kwargs)
        with mock.patch.object(Path, "open", look):
            for _ in range(3):
                self.assertEqual((self.row(), self.row("dev-brain")), ("", ""))
            self.assertCountEqual(opened, [*logs, *(log.with_name("state.json") for log in logs)])
            opened.clear()
            runner.log(logs[1].parent, {**STOP, "time": "2026-12-01T04:00:00"})
            self.assertEqual((self.row(), self.row("dev-brain"), opened), ("", "failed", [logs[1]]))

    def test_running_and_idle(self):
        last = self.runs(CALL, {**CALL, "outcome": "error", "seconds": 7}, held=True)[-1]["last"]
        self.assertEqual(last, {"time": "2026-12-01T03:01:00", "outcome": "error", "seconds": 7, "cost_usd": 0.25})
        with runner.locked(self.data / "jobs/ingest/ingest.lock"):
            self.assertEqual((self.state(), self.state("dev-brain")), ("running", "failed"))

    def test_two_looks_at_once_do_not_take_each_other_for_a_run(self):
        gate, seen = threading.Barrier(2), []

        def look():
            for _ in range(500):
                gate.wait(20)
                seen.append(status.held(self.data, "second-brain"))
        (self.data / "jobs/ingest/ingest.lock").touch()
        other = threading.Thread(target=look)
        other.start()
        look()
        other.join(20)
        self.assertEqual((len(seen), any(seen)), (1000, False))

    def test_a_killed_run_is_not_the_one_that_goes_now(self):
        """The two runners share the lock. The real ingest runner goes here, with calls that end in an error, after an
        ingest and a digest that were killed between two calls."""
        root, state, digest = self.data / "dev-brain", self.data / "jobs/ingest-dev", self.data / "jobs/digest"
        fixtures.write(root / "raw/sources/claudecode/긴 대화 (0a0a0a0a)/2026-12.md", "가" * runner.BATCH_CHARS)
        digest.mkdir()
        call = {**CALL, "time": "2026-12-01T03:00:00"}
        runner.log(state, call)
        runner.log(digest, {**call, "kind": "digest"})
        seen = []

        def look(*_):
            answer = self.ask("/api/progress", "dev-brain")
            newest = [answer[part]["runs"][-1] for part in ("ingest", "digest")]
            seen.append([(run["end"], "last" in run) for run in newest])
            return Result("error")
        with runner.locked(state / "ingest.lock"):
            runner.run(root, state, (), 2, runner.OVERSIZE, False, Session(look))
        runner.log(digest, {**call, "kind": "digest"})
        with runner.locked(state / "ingest.lock"):
            look()
        killed, running = ("killed", False), ("running", True)
        self.assertEqual(seen, [[killed, killed], [running, killed], [("ended", False), running]])

    def test_the_last_runs_only(self):
        runs = self.runs(*({"kind": "run", "ran": 0} for _ in range(20)))
        self.assertEqual([r["time"][14:16] for r in runs], [f"{i:02d}" for i in range(6, 20)])

    def test_lines_that_are_no_record(self):
        log = self.data / "jobs/ingest/run.log"
        whole = self.ask("/api/progress")
        with log.open("a", encoding="utf-8") as fh:
            fh.write('{"kind": "run", "ran": 0, "time": "2026-11-2')
        self.assertEqual(self.ask("/api/progress"), whole)
        # a line separator that JSON leaves alone inside a string does not end a line of the log
        self.assertEqual(len(self.runs({**CALL, "result": "a\u2028b\x85c"}, {"kind": "run", "ran": 1})), 1)

    def test_no_file_yet(self):
        for name in ("state.json", "run.log"):
            (self.data / "jobs/ingest" / name).unlink()
        self.assertEqual(self.ask("/api/progress"), {"state": "", "failed": ["dev-brain"], "ingest": {
            "statuses": {"done": 0, "pending": 0, "oversize": 0, "failed": 0},
            "parts": {"files": 0, "total": 0, "done": 0}, "runs": []}})

    def test_state_replaced_while_it_is_read(self):
        """The one moment of the runner's os.replace is waited out; and the file is opened again only when it changed,
        since an open one makes that os.replace fail."""
        state, real, opened = self.data / "jobs/ingest/state.json", Path.open, []

        def look(path, *args, **kwargs):
            if path == state:
                opened.append(path)
                if len(opened) == 1:
                    raise PermissionError(13, "in use")
            return real(path, *args, **kwargs)
        with mock.patch.object(Path, "open", look), mock.patch("time.sleep"):
            before = self.ask("/api/progress")["ingest"]["statuses"]
            self.ask("/api/progress")
            self.assertEqual(len(opened), 2)
            s = runner.load_state(state.parent)
            s["files"][fixtures.GUIDE]["status"] = "failed"
            runner.save_state(state.parent, s)
            after = self.ask("/api/progress")["ingest"]["statuses"]
        self.assertEqual((after["done"], after["failed"]), (before["done"] - 1, before["failed"] + 1))

    def test_digests_are_dev_brains(self):
        digest = self.data / "jobs/digest"
        self.assertNotIn("digest", self.ask("/api/progress", "dev-brain"))
        digest.mkdir()
        runner.save_state(digest, {"v": 1, "digests": {
            "책장-도구|2026-11": {"status": "done", "parts": 3, "parts_done": 3}, "책장-도구|2026-12": {"status": "pending"}}})
        self.assertEqual(sorted(digest_runner.load_state(digest)["digests"]), ["책장-도구|2026-11", "책장-도구|2026-12"])
        for rec in ({"kind": "digest", "keys": ["책장-도구|2026-11"], "part": "3/3", "part_done": 1, "outcome": "error",
                     "done": 1, "restored": [], "outside_writes_undone": 2, "cost_usd": 0.5, "seconds": 9},
                    {"kind": "run", "ran": 1, "digests_done": 1}):
            runner.log(digest, {"time": "2026-12-01T04:00:00", **rec})
        found = self.ask("/api/progress", "dev-brain")["digest"]
        self.assertEqual(found["statuses"], {"done": 1, "pending": 1, "oversize": 0, "failed": 0})
        self.assertEqual(found["parts"], {"files": 1, "total": 3, "done": 3})
        self.assertEqual([(r["done"], r["parts"], r["restored"]) for r in found["runs"]], [(1, 1, 2)])
        self.assertNotIn("digest", self.ask("/api/progress"))

    def test_no_name_leaves_the_state_folder(self):
        trace = ("Traceback (most recent call last):\n  File \"C:\\x.py\", line 1, in run\n    f()\n    ~^^\n"
                 "subprocess.TimeoutExpired: 비밀 방\nsecond: 비밀 줄\n")
        self.runs({**CALL, "not_done": ["kakaotalk/비밀 방/2026-10.md"], "result": "비밀", "part": "1/2"},
                  {"kind": "run", "status": "error", "traceback": trace})
        answer = self.ask("/api/progress")
        self.assertEqual(answer["ingest"]["runs"][-1]["error"], "subprocess.TimeoutExpired")
        text = json.dumps(answer, ensure_ascii=False)
        self.assertTrue(text.isascii(), text)
        for rel in runner.load_state(self.data / "jobs/ingest")["files"]:
            self.assertNotIn(rel.split("/")[0], text)

    def test_lint_is_kept_until_a_page_changes(self):
        with mock.patch.object(lint_structural, "lint", wraps=lint_structural.lint) as lint:
            before = self.ask("/api/lint")
            self.assertEqual(self.ask("/api/lint"), before)
            self.assertEqual(lint.call_count, 1)
            fixtures.write(self.data / "second-brain/wiki/concepts/새-쪽.md", "[[어디에도-없는-쪽]]\n")
            after = self.ask("/api/lint")
        self.assertEqual(after["pages"], before["pages"] + 1)
        self.assertIn("어디에도-없는-쪽", [f.get("brokenTarget") for f in after["findings"]])

    def test_no_such_vault(self):
        for path in ("/api/lint", "/api/progress"):
            for query in ({"vault": "jobs"}, {}):
                with self.assertRaises(LookupError):
                    status.ROUTES["GET", path](self.site, query, None)


if __name__ == "__main__":
    unittest.main()
