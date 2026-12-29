# -*- coding: utf-8 -*-
"""An ingest from the screen, in a toy home: the installed runner is a copy of the template, Claude Code a stand-in that
waits as long as the test wants. What a run would do and may cost, what starts it and what does not, two starts at once,
a run that outlives its server, how a start ended; and that no answer names a source."""
import contextlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import schedule
from tests.wikiview import fixtures
from wikiview import ingest, machine, server, status

import engines
import ingest_runner

PROJECT = Path(__file__).resolve().parents[2]
SKILLS = PROJECT / "tools/agent_templates/skills"
ASK = {"vault": "second-brain", "engine": "claude-code", "model": "sonnet"}
CALL = {"time": "2026-12-01T03:00:00", "kind": "batch", "outcome": "ok", "done": 1, "cost_usd": 0.4, "seconds": 80}
# In place of what engine_cli.py asks Claude Code. In <home>/play: `calls` gets a line per call; a call waits while
# there is a file `wait`, and ends as `end` says; with `signedout` nobody is signed in, with `vanish` the run dies.
STUB = r'''

def claude_plan(fake=None):
    if (PLAY / "vanish").exists():
        os._exit(9)
    if (PLAY / "signedout").exists():
        raise Ended("signin", "not signed in")


def claude_code(job, fake=None):
    import time
    with (PLAY / "calls").open("a") as fh:
        fh.write(job.model + "\n")
    until = time.monotonic() + 60
    while (PLAY / "wait").exists() and time.monotonic() < until:
        time.sleep(0.02)
    end = (PLAY / "end").read_text() if (PLAY / "end").exists() else "ok"
    for n, rel in enumerate(re.findall(r"^\d+\. raw/sources/(.+)$", job.text, re.M) if end == "ok" else ()):
        page = f"---\ntype: source\ntitle: x\nsources: {json.dumps([rel], ensure_ascii=False)}\n---\nx\n"
        (job.vault / "wiki/sources" / f"new-{n}.md").write_text(page, encoding="utf-8")
    return result("claude-code", end, "", model="claude-sonnet-5-6", cost_usd=0.2, turns=1)


PLAY = pathlib.Path.home() / "play"
'''


class Ingest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-ing-", ignore_cleanup_errors=True)))
        self.scripts = home / ".claude/skills/llm-wiki-ingest/scripts"
        for skill in ("llm-wiki-ingest", "llm-wiki-lint"):
            shutil.copytree(SKILLS / skill, home / ".claude/skills" / skill)
        with (self.scripts / "engine_cli.py").open("a", encoding="utf-8") as fh:
            fh.write(STUB)
        self.play = home / "play"
        self.play.mkdir()
        self.data = fixtures.make(home / "llm-wiki-data")
        self.state = self.data / "jobs/ingest"
        self.site = server.Site(self.data)
        self.enterContext(mock.patch.dict(os.environ, {fixtures.HOME: str(home)}))
        self.admin = schedule.elevated()
        self.enterContext(mock.patch.object(schedule, "elevated", return_value=False))
        self.addCleanup(self.finish)

    def finish(self):
        """Every run ends before the folder goes."""
        (self.play / "wait").unlink(missing_ok=True)
        for started in self.site.started.values():
            started.child.wait(60)
        self.until(lambda: not status.held(self.data, "second-brain"))

    def until(self, there):
        end = time.monotonic() + 60
        while not (got := there()):
            self.assertLess(time.monotonic(), end, "it did not come to that")
            time.sleep(0.02)
        return got

    def answer(self, handler, *args):
        code, answer = handler(self.site, *args)
        text = json.dumps(answer, ensure_ascii=False)
        for name in {name for file in self.data.glob("*/raw/sources/**/*.md") for name in (
                     *file.relative_to(self.data).parts[3:-1], file.stem)} - {"2026-10", "2026-11", "2026-12"}:
            self.assertNotIn(name.split(" (")[0], text)
        return code, json.loads(text)

    def look(self, name="second-brain"):
        code, answer = self.answer(ingest.look, {"vault": name}, None)
        self.assertEqual((code, list(answer)), (200, ["by", "plan", "refused", "per_call", "started"]))
        return answer

    def start(self, calls=1, **other):
        code, answer = self.answer(ingest.start, {}, {**ASK, "calls": calls, **other})
        return code, answer.get("error", "")

    def made(self):
        """The calls that were made, by their models."""
        calls = self.play / "calls"
        return calls.read_text().split() if calls.exists() else []

    def ended(self):
        """The row of the run that was started, once it has ended."""
        return self.until(lambda: not (got := self.look())["by"] and got)["started"]["run"]

    def log(self, folder, *records):
        (self.data / "jobs" / folder / "run.log").write_text(
            "".join(json.dumps({**CALL, **r}) + "\n" for r in records), encoding="utf-8")

    def choose(self, engine, model=None):
        engines.allow(self.data, "second-brain", engine, engines.ENGINES[engine].company)
        engines.use(self.data, "second-brain", engine, model)

    def test_the_plan(self):
        self.assertEqual(self.look(), {
            "by": "", "refused": None, "started": None,
            "plan": {"engine": "claude-code", "model": "sonnet", "label": "Claude Code", "company": "Anthropic",
                     "country": "미국", "billed": False, "calls": 2, "files": 1, "parts": 1},
            "per_call": {"usd": 0.31, "seconds": 58, "basis": "vault", "calls": 2}})
        self.assertFalse((self.state / "ingest.lock").exists() and status.held(self.data, "second-brain"))
        self.assertEqual(self.made(), [])
        self.assertRaises(LookupError, self.look, "none")

    def test_what_a_call_is_expected_to_cost(self):
        seen = set()

        def expected(**plan):
            got = self.look()
            seen.add(got["per_call"]["basis"])
            self.assertEqual({k: got["plan"].get(k) for k in plan}, plan)
            return tuple(got["per_call"][k] for k in ("usd", "seconds", "basis", "calls"))
        sonnet = {"engine": "claude-code", "model": "claude-sonnet-5-6"}
        self.log("ingest-dev", CALL)                    # from before there was a choice: Claude Code's sonnet
        self.log("ingest", *({**sonnet, "cost_usd": i, "seconds": i} for i in range(21)),
                 {**sonnet, "outcome": "stop", "cost_usd": 0, "seconds": 1}, {**sonnet, "model": "claude-opus-5-6"},
                 {**sonnet, "engine": "codex"}, {"kind": "run", "ran": 24})
        self.assertEqual(expected(model="sonnet"), (10.5, 10.5, "vault", 20))      # of 1 to 20, the last that went well
        self.log("ingest", {**sonnet, "cost_usd": None})
        self.assertEqual(expected(), (None, 80, "vault", 1))
        self.log("ingest")
        self.assertEqual(expected(), (0.4, 80, "other", 1))
        self.log("ingest-dev")
        self.assertEqual(expected(billed=False, cap_usd=None), (0.19, 47, "trial", 0))
        self.choose("claude-code", "opus")
        self.assertEqual(expected(model="opus"), (0.38, 47, "model", 0))            # at twice the price of sonnet
        self.choose("claude-code", "toy")
        self.assertEqual(expected(model="toy"), (None, 47, "unknown", 0))
        self.choose("codex")
        self.assertEqual(expected(company="OpenAI"), (0.09, 100, "trial", 0))
        fixtures.write(self.data / "keys/claude-api.txt", "toy")
        self.choose("claude-api", "claude-opus-5-6")                                # twice the price of gpt-6.2-sol
        engines.set_cap(self.data, 2.5)
        self.assertEqual(expected(billed=True, cap_usd=2.5), (0.18, 100, "codex", 0))
        js = (PROJECT / "wikiview/static/views/ingest.js").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"^  (\w+): (?:n|\(\)) =>", js, re.M)), seen)       # each has its words there

    def test_a_refusal(self):
        """What the runner refuses, or that there is none that can be asked; and then nothing starts."""
        settings, state = self.data / "jobs/engines.json", self.state / "state.json"
        runner = self.scripts / "ingest_runner.py"
        log, old = (self.state / "run.log").read_bytes(), 'print(\'{"pending_files": 1, "batches": 1}\')'
        for code, path, text in (("not-allowed", settings, '{"v": 1, "vaults": {"second-brain": {"engine": "codex", '
                                                           '"allowed": []}}}'),
                                 ("settings", settings, "{"), ("plan", state, "{"), ("not-installed", runner, old),
                                 ("not-installed", runner, "import none"), ("not-installed", runner, None)):
            with self.subTest(code, text=text):
                before = path.read_bytes() if path.exists() else None
                path.unlink(missing_ok=True) if text is None else path.write_text(text, encoding="utf-8")
                got = self.look()
                self.assertEqual((got["plan"], got["per_call"], got["refused"]["code"]), (None, None, code))
                self.assertRegex(got["refused"]["text"], "[가-힣]")
                said = self.answer(ingest.start, {}, {**ASK, "calls": 1})
                self.assertEqual(said, (409, {"error": "refused", "message": got["refused"]["text"]}))
                path.unlink(missing_ok=True) if before is None else path.write_bytes(before)
        for code, broken in (("git", mock.patch.object(machine, "path", return_value="")),
                             ("elevated", mock.patch.object(schedule, "elevated", return_value=True))):
            with self.subTest(code), broken:
                self.assertEqual(self.look()["refused"]["code"], code)
                self.assertEqual(self.start(1), (409, "refused"))
        self.assertEqual(self.site.started, {})
        self.assertEqual((self.state / "run.log").read_bytes(), log)                # a look that fails is no run

    def test_a_run(self):
        (self.play / "wait").touch()
        self.assertEqual(self.start(1), (202, ""))
        self.until(self.made)
        got = self.look()
        self.assertEqual((got["by"], got["plan"], got["started"]), ("screen", None, {"calls": 1, "run": None}))
        self.assertEqual(self.start(1), (409, "busy"))
        self.assertEqual(self.look("dev-brain")["by"], "")
        (self.play / "wait").unlink()
        run = self.ended()
        self.assertEqual((run["end"], run["failed"], run["calls"], run["done"]), ("ended", False, 1, 1))
        self.assertEqual(self.made(), ["sonnet"])
        plan = self.look()["plan"]
        self.assertEqual((plan["calls"], plan["files"], plan["parts"]), (1, 0, 1))
        ingest_runner.log(self.state, {**CALL, "time": "2099-01-01T03:00:00"})      # another run since then
        self.assertIsNone(self.look()["started"])

    def test_only_what_was_confirmed_starts(self):
        for calls in (0, -1, 3, 10**9):
            self.assertEqual(self.start(calls), (409, "changed"))
        for other in ({"model": "opus"}, {"engine": "codex"}, {"engine": "x\" --vault y"}, {"model": "--dry-run"}):
            self.assertEqual(self.start(**other), (409, "changed"))
        engines.use(self.data, "second-brain", "claude-code", "opus")               # between the look and the start
        self.assertEqual(self.start(), (409, "changed"))
        for body in ({"calls": "1"}, {"calls": True}, {"calls": None}, {"calls": 1.0}, {"engine": None}, {"model": []}):
            self.assertEqual(self.start(**body), (400, "request"))
        for vault in ("none", "../second-brain", ""):
            self.assertRaises(LookupError, self.start, vault=vault)
        self.assertEqual((self.site.started, self.made()), ({}, []))
        self.assertEqual(self.start(model="opus"), (202, ""))
        self.ended()
        self.assertEqual(self.made(), ["opus"])
        fixtures.write(self.data / "keys/claude-api.txt", "toy")
        self.choose("claude-api")
        engines.set_cap(self.data, 100)                                             # it was 2.5 on the screen
        for cap in ({"cap_usd": 2.5}, {}):
            self.assertEqual(self.start(1, engine="claude-api", model=engines.ENGINES["claude-api"].model, **cap),
                             (409, "changed"))

    def test_nothing_to_do(self):
        shutil.rmtree(self.data / "second-brain/raw/sources")
        self.assertEqual(self.look()["plan"]["calls"], 0)
        self.assertEqual(self.start(1), (409, "nothing"))
        self.assertEqual(self.site.started, {})

    def test_another_run_has_the_lock(self):
        """as the scheduled task does: the installed runner, not started here."""
        (self.play / "wait").touch()
        with subprocess.Popen([sys.executable, "-s", "-B", str(self.scripts / "ingest_runner.py")],
                              stdout=subprocess.DEVNULL) as other:
            self.until(self.made)
            got = self.look()
            self.assertEqual((got["by"], got["plan"], got["refused"], got["started"]), ("other", None, None, None))
            self.assertEqual(self.start(), (409, "busy"))
            (self.play / "wait").unlink()
            other.wait(60)
        self.assertEqual((self.look()["by"], len(self.made()), self.site.started), ("", 1, {}))

    def test_two_starts_at_once(self):
        gate, got = threading.Barrier(2), []

        def go():
            gate.wait(20)
            got.append(self.start(2))
        both = [threading.Thread(target=go) for _ in range(2)]
        for thread in both:
            thread.start()
        for thread in both:
            thread.join(60)
        self.assertEqual(sorted(got), [(202, ""), (409, "busy")])
        self.ended()
        self.assertEqual(sum(json.loads(x)["kind"] == "run" for x in
                             (self.state / "run.log").read_text(encoding="utf-8").splitlines()), 4)    # 3 were there

    def test_how_a_start_ended(self):
        def go(**play):
            self.log("ingest")                          # a run of the same second would read as this one
            for name, text in play.items():
                (self.play / name).write_text(text)
            self.assertEqual(self.start(), (202, ""))
            run = self.ended()
            for name in play:
                (self.play / name).unlink()
            return run["end"], run["error"], run["outcomes"], run["failed"]
        self.assertEqual(go(signedout=""), ("refused", "signin", {}, True))
        self.assertEqual(go(end="limit"), ("ended", "", {"limit": 1}, True))
        self.assertEqual(go(vanish=""), ("error", "", {}, True))                    # it left no word
        with ingest_runner.locked(self.state / "ingest.lock"), mock.patch.object(status, "held", return_value=False):
            self.assertEqual(go(), ("busy", "", {}, True))                          # another one was a moment faster

    def test_a_killed_run(self):
        (self.play / "wait").touch()
        self.assertEqual(self.start(2), (202, ""))
        self.until(self.made)
        self.site.started["second-brain"].child.kill()
        run = self.ended()
        self.assertEqual((run["end"], run["failed"]), ("killed", True))
        self.assertEqual(self.look()["plan"]["calls"], 2)

    def test_a_run_outlives_its_server(self):
        if self.admin:
            self.skipTest("the viewer is a process of its own here, and as administrator it starts no run")
        (self.play / "wait").touch()
        with self.view() as ask:
            self.assertEqual(ask("POST", {**ASK, "calls": 1}), (202, {"started": True}))
            self.until(self.made)
            self.assertEqual(ask("GET")[1]["by"], "screen")
        self.assertTrue(status.held(self.data, "second-brain"))
        with self.view() as ask:
            self.assertEqual(ask("GET")[1]["by"], "other")
            (self.play / "wait").unlink()
            after = self.until(lambda: not (got := ask("GET")[1])["by"] and got)
            self.assertEqual((after["plan"]["files"], after["started"]), (0, None))
        self.assertEqual(len(self.made()), 1)

    @contextlib.contextmanager
    def view(self):
        """`manage.py view` as a process, killed at the end; gives ask(method, body) -> (status, answer)."""
        with subprocess.Popen([sys.executable, "-s", "-B", "manage.py", "view", "--no-open", "--port", "0", "--data",
                               str(self.data)], cwd=PROJECT, stdout=subprocess.PIPE, text=True) as p:
            try:
                port, token = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/#t=(\S+)\n", p.stdout.readline()).groups()

                def ask(method, body=None):
                    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", int(port), timeout=60)) as con:
                        con.request(method, "/api/ingest?vault=second-brain", body and json.dumps(body),
                                    {"X-Wiki-Token": token, "Content-Type": "application/json"})
                        answer = con.getresponse()
                        return answer.status, json.loads(answer.read())
                yield ask
            finally:
                p.kill()


if __name__ == "__main__":
    unittest.main()
