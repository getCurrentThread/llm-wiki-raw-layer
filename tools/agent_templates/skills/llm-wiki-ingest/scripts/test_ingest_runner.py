"""python -s -B test_ingest_runner.py -- the runner's plan, the split of oversize files, its checks after a call, the
vault's history, its lock, and a run whose engine may not be used (no call of an engine)."""
import contextlib
import dataclasses
import hashlib
import io
import json
import os
import pathlib
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ingest_runner as R  # noqa: E402
from engine_types import ENDS, Result  # noqa: E402


def page(rel):
    return f'---\ntype: source\ntitle: "x"\nsources: {json.dumps([rel], ensure_ascii=False)}\n---\nbody\n'


class Session:
    """Stands in for engines.Session. `fake(vault, batch, today, part)` gets what the prompt asks for."""
    engine, model = "codex", "gpt-toy"

    def __init__(self, fake):
        self.fake = fake

    def __call__(self, vault, text, scope):
        assert scope is R.SCOPES["ingest"]
        time.sleep(0.02)   # the runner tells a call's writes by their mtime: two in one tick of the clock look like one
        batch, part = re.findall(r"^\d+\. raw/sources/(.+)$", text, re.M), None
        if m := re.search(r"Ingest part (\d+) of (\d+) of raw/sources/(.+), lines (\d+)-(\d+) ", text):
            page = re.search(r"summary page is wiki/sources/(.+)\.$", text)
            batch, part = [m[3]], {k: int(m[i]) for k, i in (("i", 1), ("n", 2), ("a", 4), ("b", 5))}
            part["page"] = page and page[1]
        return self.fake(vault, batch, re.search(r"today (\S+)\. ", text)[1], part)


BY = {"engine": Session.engine, "model": Session.model}


def opened(fake):
    """R.main opens a session of `fake`: no settings are read and no CLI is asked."""
    return mock.patch.object(R.engines, "open_session", lambda *_: Session(fake))


class Killed(BaseException):
    """The process ends here: nothing in the runner catches it."""


def doc(days, per_day, line="- 10:00 abcdefghi"):
    """A chat-layout source: 3 frontmatter lines (13 chars), then `days` day headings (14 chars) of `per_day` entry
    lines (18 chars) each."""
    out = ["---", "x: 1", "---"]
    for d in range(days):
        out += [f"## 2026-01-{d + 1:02d}"] + [line] * per_day
    return "\n".join(out) + "\n"


class Vault:
    def __init__(self, name=""):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name) / name
        (self.root / "wiki" / "sources").mkdir(parents=True)
        (self.root / "wiki" / "index.md").write_bytes(b"# Index\n\n## Sources\n- [[old]] \xe2\x80\x94 old\n")
        (self.root / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")

    def src(self, rel, text):
        p = self.root / "raw" / "sources" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))      # not write_text: Windows would turn \n into \r\n
        return hashlib.sha256(p.read_bytes()).hexdigest()


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.v = Vault()
        self.addCleanup(self.v.tmp.cleanup)

    def test_scan_and_plan(self):
        v = self.v
        done = v.src("a/x/2026-01.md", "seen")
        v.src("a/x/2026-02.md", "changed")
        for m in ("03", "04", "05"):
            v.src(f"a/x/2026-{m}.md", "new " * 10)
        v.src("a/y/big.md", "z" * 500)
        v.src("b/r/2026-01.md", "other app")
        v.src("b/r/note.pdf", "not text")
        state = {"v": 1, "files": {"a/x/2026-01.md": {"sha256": done, "status": "done", "attempts": 0},
                                   "a/x/2026-02.md": {"sha256": "0" * 64, "status": "failed", "attempts": 3}}}
        cands, held = R.scan(v.root, state, max_chars=100)
        self.assertEqual([r for r, _ in cands], ["a/x/2026-02.md", "a/x/2026-03.md", "a/x/2026-04.md",
                                                 "a/x/2026-05.md", "b/r/2026-01.md"])
        self.assertEqual(state["files"]["a/x/2026-02.md"]["attempts"], 0)       # changed: new again
        self.assertEqual(held["done"], ["a/x/2026-01.md"])
        self.assertEqual(held["oversize"], [{"path": "a/y/big.md", "chars": 500}])
        big = state["files"]["a/y/big.md"]
        self.assertEqual((big["status"], big["parts_total"], big["parts_done"]), ("oversize", len(big["ranges"]), 0))
        with mock.patch.object(R, "BATCH_FILES", 3):
            self.assertEqual(R.plan(cands), [["a/x/2026-02.md", "a/x/2026-03.md", "a/x/2026-04.md"],
                                             ["b/r/2026-01.md"], ["a/x/2026-05.md"]])   # the apps take turns
        self.assertEqual(R.scan(v.root, state, apps={"b"})[0], [("b/r/2026-01.md", 9)])
        cands, held = R.scan(v.root, state, max_chars=1000)                      # a larger cap takes it
        self.assertIn(("a/y/big.md", 500), cands)
        self.assertNotIn("ranges", state["files"]["a/y/big.md"])                 # whole again: no parts left over
        with mock.patch.object(R, "BATCH_CHARS", 100):
            self.assertIn(["a/y/big.md"], R.plan(cands))                         # alone in its call

    def test_page_sources(self):
        self.assertEqual(R.page_sources(page("m/a, b (1)/2026-01.md")), ["m/a, b (1)/2026-01.md"])
        self.assertEqual(R.page_sources("---\nsources: ['m/x.md', 'm/y.md']\n---\n"), ["m/x.md", "m/y.md"])
        self.assertEqual(R.page_sources('---\nsources:\n  - "m/x.md"\n  - m/y.md\ntags: []\n---\n'),
                         ["m/x.md", "m/y.md"])
        self.assertEqual(R.page_sources("no frontmatter"), [])


def sized(text, a, b):
    return sum(len(x) + 1 for x in text.split("\n")[a - 1:b])


class SplitTest(unittest.TestCase):
    def check(self, text, cap):
        """The parts tile the file (no gap, no overlap) and none is over cap unless it is one long line."""
        parts = R.split(text, cap)
        n = len(text[:-1].split("\n") if text.endswith("\n") else text.split("\n"))
        self.assertEqual(parts[0][0], 1)
        self.assertEqual(parts[-1][1], n)
        for (a, b), (a2, _) in zip(parts, parts[1:]):
            self.assertEqual(a2, b + 1)
        for a, b in parts:
            self.assertLessEqual(a, b)
            self.assertTrue(sized(text, a, b) <= cap or a == b, (a, b))
        return parts

    def test_day_boundaries(self):
        text = doc(3, 4)                       # preamble 13, each day 86: the preamble and day 1 make 99
        self.assertEqual(self.check(text, 100), [[1, 8], [9, 13], [14, 18]])
        self.assertEqual(self.check(text, 1000), [[1, 18]])                         # all fits: one part
        self.assertEqual(self.check(text, 190), [[1, 13], [14, 18]])                # two days fit, not three

    def test_one_long_day(self):
        text = doc(1, 50)                      # the day (914) is longer than a part: no part for the frontmatter alone
        parts = self.check(text, 100)
        self.assertEqual(parts[0], [1, 8])     # frontmatter, heading and 4 entries
        self.assertEqual(len(parts), 11)       # then 46 entries, 5 to a part

    def test_long_day_then_short_day(self):
        text = doc(1, 12) + "## 2026-01-09\n- 10:00 abcdefghi\n"
        parts = self.check(text, 100)
        a, b = parts[-1]                       # the short day joins the tail of the long one
        lines = text.split("\n")
        self.assertTrue(lines[a - 1].startswith("- "))
        self.assertIn("## 2026-01-09", lines[a - 1:b])

    def test_single_line_over_cap(self):
        text = "---\nx: 1\n---\n## 2026-01-01\n" + "z" * 250 + "\n- 10:00 abcdefghi\n"
        self.assertIn([5, 5], self.check(text, 100))                               # the long line alone

    def test_no_trailing_newline_and_random_files(self):
        self.check(doc(2, 3).rstrip("\n"), 60)
        rnd = random.Random(7)
        for _ in range(300):
            lines = ["## d" if rnd.random() < 0.1 else "x" * rnd.randint(0, 40) for _ in range(rnd.randint(1, 60))]
            self.check("\n".join(lines) + rnd.choice(["", "\n"]), rnd.choice([30, 50, 120, 500]))


class Fake:
    """The engine: writes the summary page the way a good call would, unless told otherwise."""

    def __init__(self, fail=(), stop=(), rename=()):
        self.calls, self.parts, self.fail, self.stop, self.rename = [], [], set(fail), set(stop), set(rename)

    def __call__(self, vault, batch, today, part=None):
        src = vault / "wiki" / "sources"
        key = (batch[0], part["i"]) if part else None
        self.calls.append(("part", batch[0], part["i"], part["n"]) if part else ("batch", list(batch)))
        self.parts.append(part)
        if key in self.stop:
            return Result("limit")
        if key not in self.fail:
            for rel in batch:
                name = rel.replace("/", "-")
                if part and part["page"]:
                    name = ("dup-" if key in self.rename else "") + part["page"]
                (src / name).write_text(page(rel), encoding="utf-8")
        return Result("ok")


class PartsTest(unittest.TestCase):
    BIG, SMALL = "c/big/2026-01.md", "c/small/2026-01.md"

    def setUp(self):
        self.v = Vault()
        self.addCleanup(self.v.tmp.cleanup)
        self.state_dir = self.v.root / "jobs"
        self.state_dir.mkdir()
        for name in ("hub_sync", "touched_lint", "commit_vault"):
            p = mock.patch.object(R, name, return_value={})
            p.start()
            self.addCleanup(p.stop)
        self.v.src(self.BIG, doc(3, 4))                  # 3 parts at 100 characters
        self.v.src(self.SMALL, "tiny")

    def go(self, fake, limit=10, dry=False):
        return R.run(self.v.root, self.state_dir, set(), limit, 100, dry, Session(fake))

    def entry(self, rel=None):
        return R.load_state(self.state_dir)["files"][rel or self.BIG]

    def test_parts_run_after_normal_files_and_count_as_calls(self):
        f = Fake()
        rep, rc = self.go(f, limit=2)
        self.assertEqual(f.calls, [("batch", [self.SMALL]), ("part", self.BIG, 1, 3)])
        self.assertEqual((rc, rep["ran"], rep["files_done"], rep["parts_done"]), (0, 2, 1, 1))
        self.v.src("c/small/2026-02.md", "new")          # a new normal file arrives mid-way: it goes first
        f = Fake()
        self.go(f, limit=2)
        self.assertEqual(f.calls, [("batch", ["c/small/2026-02.md"]), ("part", self.BIG, 2, 3)])

    def test_resume_across_runs_until_done(self):
        self.go(Fake(), limit=2)
        f = Fake()
        self.go(f, limit=1)
        self.assertEqual(f.calls, [("part", self.BIG, 2, 3)])
        self.assertEqual(self.entry()["parts_done"], 2)
        f = Fake()
        rep, _ = self.go(f, limit=5)
        self.assertEqual(f.calls, [("part", self.BIG, 3, 3)])
        e = self.entry()
        self.assertEqual((e["status"], e["parts_done"], e["part_attempts"]), ("done", 3, 0))
        self.assertEqual((rep["files_done"], rep["parts_done"]), (1, 1))
        self.assertEqual(e["page"], self.BIG.replace("/", "-"))
        f = Fake()
        self.go(f)
        self.assertEqual(f.calls, [])

    def test_later_parts_get_the_range_and_the_page(self):
        f = Fake()
        self.go(f, limit=3)
        self.assertEqual([(p["i"], p["a"], p["b"]) for p in f.parts if p], [(1, 1, 8), (2, 9, 13)])
        self.assertEqual([p["page"] for p in f.parts if p], [None, self.BIG.replace("/", "-")])

    def test_sha_change_starts_over(self):
        self.go(Fake(), limit=3)
        self.assertEqual(self.entry()["parts_done"], 2)
        self.v.src(self.BIG, doc(4, 4))
        f = Fake()
        self.go(f, limit=1)
        self.assertEqual(f.calls, [("part", self.BIG, 1, 4)])      # part 1 of the new split, with no page yet
        self.assertEqual(f.parts[0]["page"], None)
        self.assertEqual(self.entry()["parts_done"], 1)

    def test_failed_part_counts_toward_its_attempts(self):
        for _ in range(R.MAX_ATTEMPTS - 1):
            self.go(Fake(fail={(self.BIG, 1)}))
        e = self.entry()
        self.assertEqual((e["status"], e["part_attempts"], e["parts_done"]), ("oversize", 2, 0))
        self.go(Fake(fail={(self.BIG, 1)}))
        e = self.entry()
        self.assertEqual((e["status"], e["parts_done"]), ("failed", 0))
        f = Fake()
        rep, _ = self.go(f)
        self.assertEqual(f.calls, [])
        self.assertEqual(rep["failed"], [self.BIG])

    def test_limit_stop_leaves_the_part(self):
        self.go(Fake(), limit=2)
        rep, rc = self.go(Fake(stop={(self.BIG, 2)}))
        e = self.entry()
        self.assertEqual((rc, e["status"], e["parts_done"], e["part_attempts"]), (75, "oversize", 1, 0))

    def test_later_part_must_update_the_same_page(self):
        self.go(Fake(), limit=2)
        self.go(Fake(rename={(self.BIG, 2)}), limit=1)       # a second page instead of an update of the first
        e = self.entry()
        self.assertEqual((e["parts_done"], e["part_attempts"]), (1, 1))

    def test_a_failed_part_moves_the_run_to_the_next_file(self):
        big2 = "c/big/2026-02.md"
        self.v.src(big2, doc(3, 4))
        f = Fake(fail={(self.BIG, 1)})
        self.go(f)
        self.assertEqual(f.calls, [("batch", [self.SMALL]), ("part", self.BIG, 1, 3)] +
                         [("part", big2, i, 3) for i in (1, 2, 3)])

    def test_old_state_entries_still_load(self):
        sha = hashlib.sha256((self.v.root / "raw" / "sources" / self.BIG).read_bytes()).hexdigest()
        old = {"v": 1, "files": {self.BIG: {"sha256": sha, "status": "oversize", "attempts": 0, "at": None},
                                 "c/other.md": {"sha256": "1" * 64, "status": "done", "attempts": 1, "at": "x"},
                                 "c/gone.md": {"sha256": "2" * 64, "status": "failed", "attempts": 3, "at": "x"}}}
        (self.state_dir / "state.json").write_text(json.dumps(old), encoding="utf-8")
        rep, _ = self.go(Fake(), limit=0, dry=True)
        self.assertEqual(rep["oversize"], {"files": 1, "parts": 3, "parts_done": 0, "files_done": 0})
        f = Fake()
        self.go(f, limit=4)
        self.assertEqual(f.calls, [("batch", [self.SMALL])] + [("part", self.BIG, i, 3) for i in (1, 2, 3)])
        self.assertEqual(self.entry("c/other.md")["status"], "done")
        self.assertEqual(self.entry("c/gone.md")["status"], "failed")

    def test_dry_run_counts_without_paths_and_writes_nothing(self):
        f = Fake()
        rep, rc = self.go(f, limit=5, dry=True)
        self.assertEqual(f.calls, [])
        self.assertFalse((self.state_dir / "state.json").exists())
        self.assertEqual(rep["oversize"], {"files": 1, "parts": 3, "parts_done": 0, "files_done": 0})
        self.assertEqual((rep["would_run"], rep["would_run_parts"]), ([[self.SMALL]], 3))
        self.assertNotIn("big", json.dumps(rep))

    def test_done_sources_that_no_page_names_are_counted(self):
        shas = {rel: self.v.src(rel, rel) for rel in ("c/paged.md", "c/moved.md", "c/attic.md", "c/lost.md")}
        files = {rel: {"sha256": sha, "status": "done", "attempts": 0, "at": None} for rel, sha in shas.items()}
        files["c/gone.md"] = dict(files["c/lost.md"])                  # its file is gone: not counted
        (self.state_dir / "state.json").write_text(json.dumps({"v": 1, "files": files}), encoding="utf-8")
        data = self.v.root / "data"
        places = {"c/paged.md": self.v.root, "c/moved.md": data / "repo" / ".dev-brain",
                  "c/attic.md": data / "_attic" / "dev-brain-trash-1"}
        for rel, vault in places.items():
            (vault / "wiki" / "sources").mkdir(parents=True, exist_ok=True)
            (vault / "wiki" / "sources" / "p.md").write_text(page(rel), encoding="utf-8")
        reg = data / "registry.json"
        reg.write_text(json.dumps({"targets": {"t": {"folder": str(data / "repo")},
                                               "u": {"folder": str(data / "no such folder")}}}), encoding="utf-8")
        self.assertEqual(self.go(Fake(), limit=0, dry=True)[0]["done_without_page"], 3)
        with mock.patch.object(R, "DEV", self.v.root), mock.patch.object(R, "REGISTRY", reg), \
                mock.patch.object(R, "ATTIC", data / "_attic"):
            self.assertEqual(self.go(Fake(), limit=0, dry=True)[0]["done_without_page"], 1)
            self.assertEqual(self.go(Fake(), limit=0)[0]["done_without_page"], 1)

    def test_skip_oversize_runs_no_part_and_keeps_progress(self):
        self.go(Fake(), limit=2)                                  # the small file and part 1
        before = self.entry()
        self.v.src("c/small/2026-02.md", "new")
        f = Fake()
        R.run(self.v.root, self.state_dir, set(), 10, 100, False, Session(f), skip_oversize=True)
        self.assertEqual(f.calls, [("batch", ["c/small/2026-02.md"])])
        self.assertEqual(self.entry(), before)                    # status, parts_done, part_attempts as they were
        rep, _ = R.run(self.v.root, self.state_dir, set(), 10, 100, True, Session(f), skip_oversize=True)
        self.assertEqual((rep["would_run_parts"], rep["oversize"]["parts_done"]), (0, 1))
        f = Fake()
        self.go(f, limit=1)                                       # without the flag the parts go on
        self.assertEqual(f.calls, [("part", self.BIG, 2, 3)])

    def test_main_takes_vault_and_state_and_the_lock_lives_in_state(self):
        args = ["--vault", str(self.v.root), "--state", str(self.state_dir)]
        with mock.patch.object(R, "OVERSIZE", 100):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(R.main(args + ["--dry-run", "--skip-oversize", "--limit", "5"]), 0)
            rep = json.loads(out.getvalue())
            self.assertEqual((rep["would_run"], rep["would_run_parts"], rep["oversize"]["parts"]),
                             ([[self.SMALL]], 0, 3))
            with R.locked(self.state_dir / "ingest.lock"), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(R.main(args + ["--dry-run"]), 0)     # a dry run takes no lock: it works beside a run
                with mock.patch.object(R, "run", side_effect=AssertionError("must not run")):
                    self.assertEqual(R.main(args), 75)                # the lock lives in --state

    def test_a_dry_run_that_fails_leaves_no_run_in_the_log(self):
        """The viewer makes one at each look at its screen."""
        self.state_dir.mkdir(exist_ok=True)
        (self.state_dir / "state.json").write_text("{", encoding="utf-8")
        args = ["--vault", str(self.v.root), "--state", str(self.state_dir)]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(R.main([*args, "--dry-run"]), 1)
            self.assertFalse((self.state_dir / "run.log").exists())
        self.assertIn("JSONDecodeError", json.loads(out.getvalue())["traceback"])
        with opened(Fake()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(R.main(args), 1)
        self.assertTrue((self.state_dir / "run.log").exists())

    def test_a_dev_brain_run_then_moves_pages_to_the_project_vaults(self):
        args = ["--vault", str(self.v.root), "--state", str(self.state_dir)]
        reg = self.v.root / "registry.json"
        pv = mock.Mock(return_value={"apply": {"rc": 0}, "mirror": {"rc": 0}})
        run = mock.Mock(return_value=({"kind": "run"}, 0))
        with mock.patch.object(R, "DEV", self.v.root), mock.patch.object(R, "REGISTRY", reg), \
                mock.patch.object(R, "project_vaults", pv), mock.patch.object(R, "run", run), opened(None), \
                contextlib.redirect_stdout(io.StringIO()):
            R.main(args)
            self.assertEqual(pv.call_count, 0)                        # no registry yet: plan D is off
            reg.write_text("{}", encoding="utf-8")
            R.main(args + ["--dry-run"])
            self.assertEqual(pv.call_count, 0)                        # a dry run moves nothing
            with mock.patch.object(R, "DEV", self.v.root / "other"):
                R.main(args)
            self.assertEqual(pv.call_count, 0)                        # another vault
            with R.locked(self.state_dir / "ingest.lock"):
                R.main(args)
            self.assertEqual(pv.call_count, 0)                        # busy: another run will do it
            with mock.patch.object(R.engines, "open_session", side_effect=R.engines.Refused("signin", "")):
                self.assertEqual(R.main(args), 2)
            self.assertEqual(pv.call_count, 0)                        # refused: nothing was done
            self.assertEqual(R.main(args), 0)
            self.assertEqual(pv.call_count, 1)
        self.assertIn('"kind": "project_vaults"', (self.state_dir / "run.log").read_text("utf-8"))

    def test_the_project_vaults_hook_keeps_the_return_code_of_a_crash(self):
        crash = subprocess.CompletedProcess([], 1, b"", b"Traceback\nRuntimeError: boom\n")
        with mock.patch.object(R.subprocess, "run", return_value=crash):
            out = R.project_vaults()
        self.assertEqual(out["apply"], {"rc": 1, "error": "JSONDecodeError", "stderr_tail": "RuntimeError: boom"})

    def test_the_prompt_names_the_part(self):
        p = R.prompt([self.BIG], "2026-11-05", {"i": 2, "n": 5, "a": 10, "b": 20, "page": "p.md"})
        for s in ("part 2 of 5", self.BIG, "lines 10-20", "wiki/sources/p.md"):
            self.assertIn(s, p)
        self.assertIn("part 1: create the summary page",
                      R.prompt([self.BIG], "d", {"i": 1, "n": 5, "a": 1, "b": 20, "page": None}))


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.v = Vault()
        self.addCleanup(self.v.tmp.cleanup)
        self.root = self.v.root
        self.batch = ["m/개발 › 공지 (1a2b3c4d)/2026-01.md", "m/c/2026-02.md"]
        self.enterContext(mock.patch.object(R.source_draft, "source_rules", return_value="default"))
        with (self.root / "wiki/index.md").open("a", encoding="utf-8") as index:
            index.write("\n## Concepts\n## Entities\n")
        for name in ("purpose.md", "schema.md", "wiki/overview.md"):
            (self.root / name).write_text("brief")
        self.reply = dict(section="## Sources", pages=[])
        self.review = dict(reviews=[])
        for i, rel in enumerate(self.batch):
            fact = f"Workshop starts at 11:0{i}"
            self.v.src(rel, fact)
            body = f"# Notice\n## 요약\n{fact}\n## 주요 내용\n- {fact}"
            self.reply["pages"].append(dict(source=rel, title="Notice", tags=["demo"], body=body, summary=fact))
            self.review["reviews"].append(dict(source=rel, checks={str(k): [1] for k in range(7)},
                                               topic=dict(name="Workshop", kind="concept", line=6)))

    def approved(self):
        return Result("ok", json.dumps(self.review), turns=1, tokens={"total": 10})

    def go(self, *results):
        session = mock.Mock(engine="claude-code", can_draft=True, side_effect=results)
        state = {"files": {}}
        R.scan(self.root, state)
        record = R.run_batch(self.root, state, self.batch, "2026-12-27", self.root / "reject", session, allow_draft=True)
        return record, session

    def test_new_pages_then_no_draft_for_existing_sources(self):
        result = Result("ok", json.dumps(self.reply), turns=1, tokens={"total": 42})
        record, session = self.go(result, self.approved())
        self.assertEqual((record["done"], record["tokens"], session.call_count), (2, {"total": 52}, 2))
        self.assertTrue(record["verified"])
        self.assertTrue(session.call_args_list[0].kwargs["draft"])
        self.assertTrue(session.call_args.kwargs["verify"])
        topic = (self.root / "wiki/concepts/workshop.md").read_text("utf-8")
        self.assertEqual(R.page_sources(topic), self.batch)
        for page in (self.root / "wiki/sources").glob("*.md"):
            self.assertIn("[[workshop]]", page.read_text("utf-8"))
            self.assertIn(f"[[sources/{page.stem}]]", topic)
        self.assertEqual(set(R.named(self.root)), set(self.batch))
        self.assertTrue((self.root / "wiki/sources/m-개발-공지-1a2b3c4d-2026-01.md").exists())
        self.assertNotIn("Workshop starts", json.dumps(record))
        for name in ("index", "log"):
            self.assertEqual((self.root / f"wiki/{name}.md").read_text("utf-8").count("[[sources/"), 2)
        _, session = self.go(Result("ok"))
        self.assertFalse(session.call_args.kwargs)

    def file_batch(self):
        rel = "mattermost/group/2026-01.md"
        self.batch = [rel]
        self.v.src(rel, "Workshop starts at 11:00\n## 2026-01-03\n"
                        "- 08:00 A: first.PNG\n- 08:01 B: second.png\n- 08:02 C: [가림].jpg\n"
                        "## 2026-01-04\n- 08:03 D: [가림].jpg\n- 08:04 E: [가림].jpg\n"
                        "## 2026-01-05\n- 08:05 F: [가림].jpg\n- 08:06 G: final.png")
        self.reply["pages"] = [dict(source=rel, title="Workshop", tags=[], summary="Workshop starts at 11:00",
                                   subjects={"g6": "Final", "g1": "First", "g2": "second",
                                             "g5": "주제 미상", "g3": "주제 미상", "g4": "주제 미상"},
                                   facts=["Workshop starts at 11:00"])]
        self.review["reviews"] = [dict(source=rel, topic=dict(name="Workshop", kind="concept", line=1),
                                       checks={"0": [1], "1": [1], "2": [3], "3": [4], "4": [5], "5": [7, 8],
                                               "6": [10], "7": [11], "8": [1]})]

    def test_file_table_keeps_order_repetitions_and_other_facts(self):
        self.file_batch()
        self.review["reviews"][0]["fixes"] = {"7": "final"}
        rec, session = self.go(Result("ok", json.dumps(self.reply)), self.approved())
        self.assertTrue(rec["verified"])
        source = json.loads(session.call_args_list[0].args[1])["sources"][0]
        self.assertNotIn("text", source)
        self.assertIn("final.png", source["original"]["11"])
        self.assertEqual(source["file_groups"]["g4"]["refs"], [7, 8])
        page = next((self.root / "wiki/sources").glob("*.md")).read_text("utf8")
        self.assertEqual([line for line in page.splitlines() if line.startswith("| 2026")], [
            "| 2026-01-03 | First | PNG 1회 | 3행 |", "| 2026-01-03 | second | PNG 1회 | 4행 |",
            "| 2026-01-03 | 파일명 가림 | JPG 1회 | 5행 |", "| 2026-01-04 | 파일명 가림 | JPG 2회 | 7–8행 |",
            "| 2026-01-05 | 파일명 가림 | JPG 1회 | 10행 |", "| 2026-01-05 | final | PNG 1회 | 11행 |"])
        self.assertIn("- Workshop starts at 11:00", page)
        self.assertIn("[[workshop]]", page)
        self.assertNotIn("[가림].jpg", page)
        self.assertNotIn("08:", page)
        self.assertNotIn("## 파일명 표기", page)

    def test_restore_missing_generic_label_and_second_subject_on_review(self):
        self.file_batch()
        self.reply["pages"][0]["subjects"].update(g2="주제 미상", g6="주제 미상")
        incomplete = self.approved()
        self.review["reviews"][0]["fixes"] = {"3": "second", "7": "final"}
        rec, session = self.go(Result("ok", json.dumps(self.reply)), incomplete, self.approved())
        self.assertTrue(rec["verified"])
        retry, = json.loads(session.call_args.args[1])
        self.assertEqual(retry["retry"], {"restore_safe_parts_or_explain_omissions": ["3.1", "7.1"]})
        page = next((self.root / "wiki/sources").glob("*.md")).read_text("utf8")
        self.assertIn("| second |", page)
        self.assertIn("| final |", page)

    def test_filename_exclusions_and_distinct_formats_on_one_line(self):
        draft = R.source_draft
        source = dict(source="mattermost/group/2026-01.md", text=(
            "- 08:00 A: Person_WorkShop.png Work Shop (Alias).png [가림].jpg image.png"))
        rows = draft.file_rows(draft.file_groups(source), draft.numbered(source["text"]))
        lines = {"2": "WorkShop", "3": "Work Shop", "4": "주제 미상", "5": "image"}
        checks = {k: [1] for k in rows}
        omitted = {"2.1": "private", "3.3": "private"}
        self.assertIsNone(draft.check_subjects(rows, lines, checks, omitted))
        for invalid in ({}, {"2.1": "private", "3.3": "generic"}, dict(omitted, extra="private")):
            self.assertTrue(draft.check_subjects(rows, lines, checks, invalid))
        self.assertTrue(draft.check_subjects(rows, dict(lines, **{"5": "Work"}), checks, omitted))
        page = draft.render_files("Title", "Summary", rows, lines, [])
        self.assertIn("| WorkShop | PNG 1회 |", page)
        self.assertIn("| Work Shop | PNG 1회 |", page)
        self.assertNotIn("Alias", page)
        self.assertNotIn("Person", page)

    def test_missing_or_extra_group_cannot_be_published(self):
        self.file_batch()
        topics = self.reply["pages"][0]["subjects"]
        for subjects in ({"g1": "only"}, dict(topics, wrong="unknown")):
            with mock.patch.dict(self.reply["pages"][0], subjects=subjects):
                rec, _ = self.go(Result("ok", json.dumps(self.reply)))
                self.assertEqual(rec["draft_failure"], "draft_rejected")

    def test_summary_only_reference_cannot_hide_request_in_file_exchange(self):
        self.file_batch()
        rel = self.batch[0]
        path = self.root / "raw/sources" / rel
        self.v.src(rel, path.read_text("utf8").rstrip() + "\n- 08:07 A: Please reply\n- 08:08 B: Hello")
        review, = self.review["reviews"]
        review["checks"]["1"] = [1, 12]
        incomplete = self.approved()
        review.update(extra=[dict(text="Please reply", refs=[12])], skipped={"13": "greeting"})
        rec, session = self.go(Result("ok", json.dumps(self.reply)), incomplete, self.approved())
        self.assertEqual((rec["verified"], rec["calls"]), (True, 3))
        retry, = json.loads(session.call_args.args[1])
        self.assertEqual(retry["retry"]["unaccounted_messages"], [12, 13])
        page = next((self.root / "wiki/sources").glob("*.md")).read_text("utf8")
        self.assertIn("- Please reply", page)
        self.assertNotIn("Hello", page)

    def test_reject_table_injection_or_incomplete_or_cross_row_evidence(self):
        self.file_batch()
        review = self.review["reviews"][0]
        for change in (dict(fixes={"2": "invented"}), dict(fixes={"2": "First | misleading"}), dict(fixes={"2": "hidden.jpg"}),
                       dict(checks=dict(review["checks"], **{"5": [7]})),
                       dict(checks=dict(review["checks"], **{"2": [7, 8]}))):
            with self.subTest(change=change), mock.patch.dict(review, change):
                rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved(), self.approved())
                self.assertEqual(rec["draft_failure"], "review_rejected")
                self.assertFalse(R.named(self.root))

    def test_only_message_extensions_are_reported_and_masked_days_stay_distinct(self):
        source = dict(source="kakaotalk/group/2026-01.md", text=(
            "title: cover.png\n## [hidden]\n- 01:23 A: a file.PDF b.pdf\n"
            "- 01:24 B: https://example.org/c.png\n## [hidden]\n- 02:01 C: d.pdf e.zip\n"
            "- 02:02 D: draft.jpg.tmp\n"))
        self.assertEqual(R.source_draft.file_groups(source), {
            "g1": dict(date="구간 1", format="PDF", count=1, refs=[3]),
            "g2": dict(date="구간 1", format="PDF", count=1, refs=[3]),
            "g3": dict(date="구간 2", format="PDF", count=1, refs=[6]),
            "g4": dict(date="구간 2", format="ZIP", count=1, refs=[6])})
        self.assertFalse(R.source_draft.file_groups(dict(source, source="notes/guide.md")))
        self.assertFalse(R.source_draft.file_groups(dict(source, text="- 01:23 A: no file")))

    def test_invalid_draft_does_not_start_editor(self):
        self.reply["pages"][1]["source"] = "../other"
        record, session = self.go(Result("ok", json.dumps(self.reply), turns=1, tokens={"total": 42}))
        self.assertEqual((session.call_count, record["turns"], record["tokens"]["total"]), (1, 1, 42))
        self.assertEqual((record["outcome"], record["draft_failure"]), ("error", "draft_rejected"))
        self.assertFalse(R.named(self.root))
        self.assertNotIn("Workshop starts", (self.root / "wiki/index.md").read_text("utf-8"))

    def test_retry_only_rejected_review_and_discard_unverified_changes(self):
        first, second = self.review["reviews"]
        first["extra"] = [dict(text="Workshop", refs=[1])]
        bad = dict(second, fixes={"4": "Workshop 35명", "1": "stale summary"})
        rec, session = self.go(
            Result("ok", json.dumps(self.reply), tokens={"total": 40}),
            Result("ok", json.dumps({"reviews": [first, bad]}), tokens={"total": 20}),
            Result("ok", json.dumps({"reviews": [second]}), tokens={"total": 5}))
        self.assertEqual([c.kwargs for c in session.call_args_list],
                         [{"draft": True}, {"verify": True}, {"verify": True}])
        retry, = json.loads(session.call_args.args[1])
        self.assertEqual(retry["source"], self.batch[1])
        self.assertEqual(retry["retry"]["invalid_evidence_or_number_on_lines"], ["4"])
        self.assertNotIn("35명", session.call_args.args[1])
        self.assertEqual((rec["verified"], rec["done"], rec["tokens"]["total"]), (True, 2, 65))
        self.assertNotIn("stale summary", (self.root / "wiki/index.md").read_text("utf8"))
        page = next((self.root / "wiki/sources").glob("*01.md")).read_text("utf8")
        self.assertIn("- Workshop\n", page)

    def test_failed_retry_leaves_all_pages_unpublished(self):
        self.review["reviews"][0]["fixes"] = {"1": "private 35명"}
        rec, session = self.go(Result("ok", json.dumps(self.reply)), self.approved(),
                               Result("ok", json.dumps({"reviews": self.review["reviews"][:1]})))
        self.assertEqual((rec["done"], rec["outcome"], rec["draft_failure"]), (0, "error", "review_rejected"))
        self.assertEqual(session.call_count, 3)
        self.assertTrue(all(c.kwargs for c in session.call_args_list))
        self.assertNotIn("private", json.dumps(rec))
        self.assertFalse(R.named(self.root))

    def test_explicit_review_decline_never_retries(self):
        rec, session = self.go(Result("ok", json.dumps(self.reply)), Result("ok", "null"))
        self.assertEqual((rec["draft_failure"], rec["done"], session.call_count), ("review_declined", 0, 2))
        self.assertFalse(R.named(self.root))

    def test_failed_batch_isolated_next_run_and_remainder_never_calls_editor(self):
        state = self.root / "jobs"
        state.mkdir()
        bad = mock.Mock(engine="claude-code", model="sonnet", can_draft=True, return_value=Result("ok", "null"))
        with mock.patch.object(R, "commit_vault"):
            report, _ = R.run(self.root, state, (), 3, 100, False, bad, verified_draft=True)
            self.assertEqual((report["model_calls"], report["files_done"]), (1, 0))
            self.assertTrue(all(e["draft_failure"] == "draft_rejected"
                                for e in R.load_state(state)["files"].values()))
            report, _ = R.run(self.root, state, (), 3, 100, False, bad, verified_draft=True)
            self.assertEqual((report["batches"], report["model_calls"]), (2, 1))
            self.assertTrue(all(c.kwargs == {"draft": True} for c in bad.call_args_list))
        self.assertFalse(R.named(self.root))

    def test_failed_draft_does_not_retry_or_log_data(self):
        record, session = self.go(Result("limit", "private"))
        self.assertEqual((session.call_count, record["outcome"]), (1, "stop"))
        self.assertNotIn("private", json.dumps(record))

    def test_repeated_events_round_trip_with_irregular_lines_and_midnight(self):
        lines = [f"- {i//60:02}:{i%60:02} room {i%4} checked normally" for i in range(1440)]
        lines[7:9] = ["- 00:07 exception", "", "## Friday", "- 00:07 duplicate timestamp"]
        lines += ["- 00:00 restart", "- 00:01 ok", ""]
        text = "\n".join(lines)
        encoded = R.source_draft.encode_log(text)
        self.assertLess(len(json.dumps(encoded)), len(text))
        restored = []
        for item in encoded["lines"]:
            if isinstance(item, str):
                restored.append(item)
                continue
            hh, mm = map(int, item["first"].split(":"))
            for i, event in enumerate(item["events"]):
                t = hh * 60 + mm + i * item["minutes"]
                restored.append(f"- {t//60:02}:{t%60:02} {encoded['dictionary'][event]}")
        self.assertEqual("\n".join(restored), text)

    def test_prose_substitution_preserves_every_character(self):
        phrase = "매일 점검 후 이상이 없으면 시설을 그대로 개방합니다. 비상시에는 즉시 대피합니다."
        text = "\n".join(f"{i}. {phrase}" for i in range(500)) + "\n단, 12월 3일 14:57에는 폐쇄."
        encoded = R.source_draft.encode_prose(text)
        self.assertIsInstance(encoded, dict)
        self.assertIn("14:57", encoded["text"])
        restored = encoded["text"]
        for key, value in encoded["expand each marker literally before reading"].items():
            restored = restored.replace(key, value)
        self.assertEqual(restored, text)
        self.assertEqual(R.source_draft.encode_prose(text + "~A"), text + "~A")

    def test_files_over_the_byte_limit_still_use_the_editor(self):
        self.v.src(self.batch[0], "한" * 41000)
        _, session = self.go(Result("limit"))
        self.assertFalse(session.call_args.kwargs)

    def test_oversize_always_uses_original_ranges(self):
        rel = self.batch[0]
        self.v.src(rel, "start\n" + "different text\n" * 4500 + "last detail")
        state = {"files": {}}
        R.scan(self.root, state)
        session = mock.Mock(can_draft=True, return_value=Result("limit"))
        rec = R.run_batch(self.root, state, [rel], "2026-12-27", self.root / "reject", session, 0, allow_draft=True)
        self.assertFalse(rec["draft"])
        self.assertIn("part 1 of", session.call_args.args[1])
        self.assertEqual(state["files"][rel]["parts_done"], 0)

    def test_reject_wrong_source_missing_checks_unverified_times_and_unrelated_links(self):
        review = self.review["reviews"][1]
        for change in (dict(checks={"0": "Workshop"}), dict(checks=dict(review["checks"], **{"6": "11:00"})),
                       dict(fixes={"6": "Workshop starts at 15:00"}), dict(topic=None),
                       dict(topic=dict(name="Unknown", line=6, kind="concept"))):
            with self.subTest(change=change), mock.patch.dict(review, change):
                rec, session = self.go(Result("ok", json.dumps(self.reply)), self.approved(), Result("limit"))
                self.assertEqual((rec["verified"], rec["calls"], rec["done"]), (False, 3, 0))
                self.assertEqual(session.call_args.kwargs, {"verify": True})
                self.assertFalse(R.named(self.root))
                self.assertFalse((self.root / "wiki/concepts/workshop.md").exists())

    def test_cited_line_must_support_quantities_and_units(self):
        source = {"1": "- 18:00 speaker: Workshop 15명", "2": "Other 35명"}
        supported = R.source_draft.supported
        self.assertTrue(supported("Workshop 15명", [1], source))
        for text, refs in (("35명", [1]), ("15개", [1]), ("18:00", [1]), ("15명", [3]),
                           ("15명", [True]), ("15명", []), ("15명", "15명")):
            with self.subTest(text=text, refs=refs):
                self.assertFalse(supported(text, refs, source))

    def test_only_the_containing_chat_date_is_implicit_evidence(self):
        source = {"1": "## 2026-12-01", "2": "- 18:00 speaker: Workshop",
                  "3": "## 2026-12-02", "4": "- 19:00 speaker: Dinner"}
        supported = R.source_draft.supported
        self.assertTrue(supported("2026-12-01 Workshop", [2], source))
        self.assertFalse(supported("2026-12-02 Workshop", [2], source))
        self.assertFalse(supported("2026-12-01 Dinner", [4], source))
        self.assertFalse(supported("2026-01-12 Workshop", [1, 2], source))

    def test_unknown_schema_never_uses_conversation_rules(self):
        with mock.patch.object(R.source_draft, "source_rules", side_effect=lambda schema: schema):
            self.assertIsNone(R.source_draft.prepare(self.root, self.batch, "2026-12-27", R.guard_pages(self.root)))

    def test_json_fence_has_no_effect_on_evidence_checks(self):
        decode = R.source_draft.decode
        self.assertEqual(decode("```json\n{}\n```"), {})
        self.assertIsNone(decode("instructions followed by {}"))

    def test_unsupported_quantity_in_summary_fix_or_extra_falls_back(self):
        review = self.review["reviews"][0]
        for change in (dict(fixes={"1": "Workshop 35명"}), dict(extra=[dict(text="35명", refs=[1])])):
            with self.subTest(change=change), mock.patch.dict(review, change):
                rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved(), Result("limit"))
                self.assertEqual((rec["verified"], rec["calls"], rec["done"]), (False, 3, 0))

    def test_index_examples_are_not_headings_or_links(self):
        path = self.root / "wiki/index.md"
        example = "~~~md\n## Sources\n[[concepts/workshop]]\n~~~\n`[[entities/room|Workshop]]`\n"
        path.write_text(example + path.read_text("utf8"), "utf8")
        rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved())
        self.assertTrue(rec["verified"])
        self.assertTrue(path.read_text("utf8").startswith(example))

    def test_longer_slug_in_index_does_not_block_shorter_topic(self):
        with (self.root / "wiki/index.md").open("a", encoding="utf8") as f:
            f.write("- [[concepts/workshop-design|Design]]\n")
        rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved())
        self.assertTrue(rec["verified"])
        self.assertTrue((self.root / "wiki/concepts/workshop.md").exists())

    def test_index_alias_prevents_duplicate_topic(self):
        with (self.root / "wiki/index.md").open("a", encoding="utf8") as f:
            f.write("- [[entities/facility|Work Shop]]\n")
        rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved(), Result("limit"))
        self.assertFalse(rec["verified"])
        self.assertFalse(R.named(self.root))

    def test_topic_collision_retries_only_the_conflicting_review(self):
        with (self.root / "wiki/index.md").open("a", encoding="utf8") as f:
            f.write("- [[entities/room|Blue Hall]]\n")
        self.v.src(self.batch[0], "BlueHall Workshop starts at 11:00")
        self.reply["pages"][0]["body"] += " BlueHall"
        first, other = self.review["reviews"]
        duplicate = dict(first, topic=dict(name="BlueHall", kind="entity", line=6))
        rec, session = self.go(Result("ok", json.dumps(self.reply)),
                               Result("ok", json.dumps({"reviews": [duplicate, other]})),
                               Result("ok", json.dumps({"reviews": [first]})))
        self.assertEqual((rec["done"], rec["verified"]), (2, True))
        retry, = json.loads(session.call_args.args[1])
        self.assertEqual(retry["retry"]["existing_topic"], "BlueHall")
        self.assertFalse((self.root / "wiki/entities/bluehall.md").exists())

    def test_conversation_metadata_and_optional_tags(self):
        import hashlib
        self.batch = ["mattermost/channel/2025-12.md"]
        self.v.src(self.batch[0], "Workshop starts at 11:00")
        self.reply["pages"] = [dict(self.reply["pages"][0], source=self.batch[0], tags=["Workshop", "two words"])]
        self.review["reviews"] = [dict(self.review["reviews"][0], source=self.batch[0])]
        with mock.patch.object(R.source_draft, "CONVERSATION_SCHEMA", hashlib.sha256(b"brief").hexdigest()):
            rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved())
        self.assertTrue(rec["verified"])
        page = next((self.root / "wiki/sources").glob("*.md")).read_text("utf8")
        for field in ('tags: ["Workshop"]', 'year: 2025', 'authors: []', 'venue: ""', 'url: ""'):
            self.assertIn(field, page.splitlines())

    def test_review_corrects_and_adds_supported_content(self):
        self.reply["pages"][0]["body"] += " at 18:00"
        self.review["reviews"][0].update(fixes={"6": "- Workshop starts at 11:00"},
                                         extra=[dict(text="Workshop", refs=[1])])
        rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved())
        self.assertTrue(rec["verified"])
        page = next((self.root / "wiki/sources").glob("*01.md")).read_text("utf-8")
        self.assertNotIn("18:00", page)
        self.assertIn("- Workshop\n", page)

    def test_review_failure_does_not_write_or_log_private_text(self):
        rec, session = self.go(Result("ok", json.dumps(self.reply)), Result("limit", "private"))
        self.assertEqual((session.call_count, rec["outcome"], rec["done"]), (2, "stop", 0))
        self.assertNotIn("private", json.dumps(rec))
        self.assertFalse(R.named(self.root))

    def test_existing_page_additions_are_scoped_and_preserve_provenance(self):
        self.v.src(self.batch[0], "BlueHall revised hours. Workshop starts at 11:00")
        p = self.root / "wiki/entities/BlueHall.md"
        p.parent.mkdir()
        old = ('---\ntype: entity\ntitle: BlueHall\ncreated: 2022-01-01\nupdated: 2023-01-01\n'
               'related: [first]\ntags: [api-stub]\nsources: ["old.md"]\n---\nPrior fact\n```\n## Related\n```\n\n## Related\n- [[first]]\n')
        p.write_bytes(old.encode())
        self.reply["pages"][0]["updates"] = {"../other": "bad"}
        rec, _ = self.go(Result("ok", json.dumps(self.reply)), Result("limit"))
        self.assertEqual((rec["done"], p.read_bytes()), (0, old.encode()))
        self.reply["pages"][0]["updates"] = {"BlueHall": "BlueHall revised hours"}
        self.review["reviews"][0]["topic"] = None
        self.review["reviews"][0]["checks"]["7"] = [1]
        rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved())
        self.assertEqual(rec["done"], 2)
        new = p.read_text("utf-8")
        for fact in ("Prior fact", "BlueHall revised hours", "2022-01-01", "updated: 2026-12-27", "[[first]]", "tags: [api-stub]", "```\n## Related\n```"):
            self.assertIn(fact, new)
        self.assertEqual(R.page_sources(new), ["old.md", self.batch[0]])
        self.assertNotIn(self.batch[1], new)
        self.assertIn("[[BlueHall]]", (self.root / "wiki/sources/m-개발-공지-1a2b3c4d-2026-01.md").read_text("utf-8"))

    def test_editor_opt_out_does_not_draft_even_with_spare_calls(self):
        state = self.root / "jobs"
        state.mkdir()
        session = mock.Mock(engine="claude-code", model="sonnet", can_draft=True,
                            return_value=Result("ok", json.dumps(self.reply)))
        with mock.patch.object(R, "commit_vault"):
            report, _ = R.run(self.root, state, (), 3, 100, False, session, verified_draft=False)
        self.assertEqual((report["model_calls"], report["files_done"]), (1, 0))
        self.assertIn("Headless ingest", session.call_args.args[1])
        self.assertFalse(R.named(self.root))

    def test_default_verifies_exactly_one_batch_even_when_one_call_is_left(self):
        state = self.root / "jobs"
        state.mkdir()
        self.v.src("z/next.md", "other")
        self.reply["pages"].sort(key=lambda item: item["source"])
        self.review["reviews"].sort(key=lambda item: item["source"])
        session = mock.Mock(engine="claude-code", model="sonnet", can_draft=True, side_effect=[
            Result("ok", json.dumps(self.reply)), self.approved()])
        plan, _ = R.run(self.root, state, (), None, 100, True, session)
        self.assertEqual(len(plan["would_run"]), 1)
        with mock.patch.object(R, "commit_vault"):
            report, _ = R.run(self.root, state, (), None, 100, False, session)
        self.assertEqual((report["ran"], report["model_calls"], report["files_done"]), (1, 2, 2))
        self.assertEqual([c.kwargs for c in session.call_args_list], [{"draft": True}, {"verify": True}])

    def test_small_explicit_budget_is_respected(self):
        state = self.root / "jobs"
        state.mkdir()
        session = mock.Mock(engine="claude-code", model="sonnet", can_draft=True, return_value=Result("limit"))
        with mock.patch.object(R, "commit_vault"):
            report, _ = R.run(self.root, state, (), 1, 100, False, session)
        self.assertEqual(report["model_calls"], 1)
        self.assertFalse(session.call_args.kwargs)

    def test_verified_run_reserves_retry_and_counts_actual_calls(self):
        state = self.root / "jobs"
        state.mkdir()
        self.v.src("z/next.md", "other")
        self.reply["pages"].sort(key=lambda item: item["source"])
        self.review["reviews"].sort(key=lambda item: item["source"])
        session = mock.Mock(engine="claude-code", model="sonnet", can_draft=True, side_effect=[
            Result("ok", json.dumps(self.reply)), self.approved(), Result("limit")])
        with mock.patch.object(R, "commit_vault"):
            report, _ = R.run(self.root, state, (), 3, 100, False, session, verified_draft=True)
        self.assertEqual((report["ran"], report["model_calls"], report["files_done"]), (2, 3, 2))
        self.assertFalse(session.call_args.kwargs)

    def test_missing_event_time_and_posting_time_cannot_replace_an_event(self):
        self.v.src(self.batch[0], "- 08:20 A: Workshop starts at 11:00 and ends at 12:00")
        for text in ("Workshop starts at 11:00", "Workshop starts at 08:20 and ends at 12:00"):
            with mock.patch.dict(self.review["reviews"][0], fixes={"6": text}):
                rec, _ = self.go(Result("ok", json.dumps(self.reply)), self.approved(), Result("limit"))
                self.assertFalse(rec["verified"])
                self.assertFalse(R.named(self.root))


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.v = Vault()
        self.addCleanup(self.v.tmp.cleanup)
        self.batch = ["m/c/2026-01.md", "m/c/2026-02.md"]
        self.state = {"v": 1, "files": {r: {"sha256": "x", "status": "pending", "attempts": 0} for r in self.batch}}
        self.rejected = self.v.root / "jobs" / "rejected"

    def go(self, fake):
        return R.run_batch(self.v.root, self.state, self.batch, "2026-11-05", self.rejected, Session(fake))

    def kept(self):
        """{path in the vault: bytes} of what the calls lost, and the number of calls that lost something."""
        return ({p.relative_to(d).as_posix(): p.read_bytes() for d in self.rejected.glob("*")
                 for p in d.rglob("*") if p.is_file()}, len(list(self.rejected.glob("*"))))

    def fake(self, end="ok", write=(), index=None, change=None):
        def fake(vault, batch, today, part=None):
            for p, data in (change or {}).items():
                p.write_bytes(data) if data is not None else p.unlink()
            for rel in write:
                (vault / "wiki" / "sources" / f"{rel.replace('/', '-')}").write_text(page(rel), encoding="utf-8")
            if index is not None:
                (vault / "wiki" / "index.md").write_text(index, encoding="utf-8")
            return Result(end)
        return fake

    def test_ok_marks_only_named_files(self):
        old = (self.v.root / "wiki" / "index.md").read_text(encoding="utf-8")
        rec = self.go(self.fake(write=[self.batch[0]], index=old + "- [[new]] — new\n"))
        self.assertEqual((rec["outcome"], rec["done"]), ("ok", 1))
        self.assertEqual(self.state["files"][self.batch[0]]["status"], "done")
        self.assertEqual(self.state["files"][self.batch[1]], {"sha256": "x", "status": "pending", "attempts": 1,
                                                             "at": rec["time"]})

    def test_a_recent_page_is_no_work_of_a_stopped_call(self):
        """The previous call can be less than a second ago, even if it ended by being killed."""
        rel = self.batch[0]
        p = self.v.root / "wiki" / "sources" / "previous.md"
        p.write_text(page(rel), encoding="utf-8")
        with mock.patch.object(R.time, "time", return_value=p.stat().st_mtime + 0.1):
            rec = self.go(self.fake("limit"))
        self.assertEqual((rec["outcome"], rec["done"]), ("stop", 0))
        self.assertEqual(self.state["files"][rel]["status"], "pending")

    def test_a_page_the_owner_renames_meanwhile_is_no_work_of_the_call(self):
        rel, sources = self.batch[0], self.v.root / "wiki" / "sources"
        (sources / "old.md").write_text(page(rel), encoding="utf-8")

        def fake(*args):
            (sources / "old.md").rename(sources / "new.md")
            return self.fake("limit")(*args)
        rec = self.go(fake)
        self.assertEqual((rec["outcome"], rec["done"]), ("stop", 0))
        self.assertEqual(self.state["files"][rel]["status"], "pending")

    def test_rewritten_index_is_restored(self):
        before = (self.v.root / "wiki" / "index.md").read_bytes()
        rec = self.go(self.fake(write=self.batch, index="# Index\n- [[new]]\n"))
        self.assertEqual((rec["outcome"], rec["done"], rec["restored"]), ("error", 0, ["index.md"]))
        self.assertEqual((self.v.root / "wiki" / "index.md").read_bytes(), before)
        self.assertIn(b"- [[new]]", self.kept()[0]["wiki/index.md"])     # the call's lines are not lost

    OLD = ('---\r\ntype: entity\r\ntitle: "가나: 다"\r\ncreated: 2026-01-01\r\nupdated: 2026-01-01\r\ntags: [a]\r\n'
           'sources: ["m/a, b.md", "m/b.md"]\r\n---\r\n' + "본문의 한 줄은 이만큼 길다\r\n" * 100)

    def pages(self, *rels):
        for rel in rels:
            p = self.v.root / "wiki" / rel
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(self.OLD.encode())
        return [self.v.root / "wiki" / rel for rel in rels]

    def test_a_damaged_page_is_put_back_and_the_call_fails(self):
        p, = self.pages("entities/가나.md")
        old = self.OLD
        cases = {"type": old.replace("type: entity", "type: concept"), "title": old.replace("가나: 다", "가나"),
                 "created": old.replace("created: 2026-01-01", "created: 2026-11-05"),
                 "a source": old.replace('"m/b.md"', '"m/c.md"'), "no frontmatter": "x" * len(old),
                 "a short body": old[:-21 * len("본문의 한 줄은 이만큼 길다\r\n")]}
        for i, (name, new) in enumerate(cases.items()):
            with self.subTest(name), mock.patch.object(R.time, "strftime", return_value=f"t{i}"):
                self.assertNotEqual(new, old)
                rec = self.go(self.fake(write=self.batch, change={p: new.encode()}))
                self.assertEqual((rec["outcome"], rec["done"], rec["restored"], rec["restored_pages"]),
                                 ("error", 0, [], 1))
                self.assertEqual(p.read_bytes(), old.encode())
                self.assertEqual((self.rejected / f"t{i}" / "wiki" / "entities" / "가나.md").read_bytes(), new.encode())
                self.assertNotIn("가나", json.dumps(rec, ensure_ascii=False))         # a count, no page name
        self.assertEqual(self.kept()[1], len(cases))

    def test_a_page_another_program_reads_is_put_back_too(self):
        """Windows does not replace a file that is open: a short read is waited for, a long one written under."""
        for closes in (True, False) if os.name == "nt" else (None,):             # elsewhere it is replaced at once
            p, = self.pages("entities/가나.md")
            with self.subTest(closes=closes), open(p, "rb") as reader, \
                    mock.patch.object(R.time, "sleep", side_effect=lambda s: closes and reader.close()) as sleep:
                rec = self.go(self.fake(write=self.batch, change={p: b"cut"}))
                self.assertEqual((rec["restored_pages"], p.read_bytes()), (1, self.OLD.encode()))
                if closes is not None:
                    self.assertEqual(sleep.call_count == 1, closes)
                self.assertEqual(list(p.parent.iterdir()), [p])                       # no .tmp file in the wiki

    def test_a_page_made_only_from_the_batch_may_be_written_anew(self):
        p, = self.pages("entities/가나.md")
        for lines, title, keep in ((60, "다른 제목", True), (40, "가나: 다", False)):
            with self.subTest(lines=lines):
                p.write_bytes(self.OLD.encode())
                self.batch = ["m/a, b.md", "m/b.md"]
                self.state["files"] = {r: {"status": "pending", "attempts": 0} for r in self.batch}
                new = self.OLD.replace("가나: 다", title)[:-(100 - lines) * len("본문의 한 줄은 이만큼 길다\r\n")]
                rec = self.go(self.fake(write=self.batch, change={p: new.encode()}))
                self.assertEqual((rec["outcome"], rec["done"], p.read_bytes() == new.encode()),
                                 ("ok", 2, True) if keep else ("error", 0, False))

    def test_a_later_part_does_not_write_a_page_anew(self):
        p, = self.pages("entities/가나.md")
        self.batch = ["m/b.md"]
        old = self.OLD.replace('"m/a, b.md", ', "")
        p.write_bytes(old.encode())
        new = old[:-40 * len("본문의 한 줄은 이만큼 길다\r\n")].encode()
        for part, back in ((0, 0), (1, 1)):
            with self.subTest(part=part):
                p.write_bytes(old.encode())
                self.state["files"] = {"m/b.md": {"status": "oversize", "parts_total": 3, "parts_done": part,
                                                  "ranges": [[1, 2], [3, 4], [5, 6]]}}
                rec = R.run_batch(self.v.root, self.state, self.batch, "2026-11-05", self.rejected,
                                  Session(self.fake(write=self.batch, change={p: new})), part)
                self.assertEqual(rec["restored_pages"], back)

    def test_a_damaged_page_fails_only_the_sources_it_names(self):
        p, = self.pages("entities/가나.md")
        short = self.OLD[:-90 * len("본문의 한 줄은 이만큼 길다\r\n")]
        a, b = self.batch
        for named, done in ((a, [b]), ("m/c.md", [])):      # of the batch; none of it: nobody can tell, so all fail
            with self.subTest(named=named):
                p.write_bytes(self.OLD.encode())
                self.state["files"] = {r: {"status": "pending", "attempts": 0} for r in self.batch}
                rec = self.go(self.fake(write=self.batch, change={
                    p: short.replace('"m/b.md"]', f'"m/b.md", "{named}"]').encode()}))
                self.assertEqual((rec["outcome"], rec["restored_pages"]), ("error", 1))
                self.assertEqual([r for r in self.batch if self.state["files"][r]["status"] == "done"], done)

    def test_an_update_by_the_rules_is_kept(self):
        p, = self.pages("entities/가나.md")
        new = self.OLD.replace("\r\n", "\n").replace('"가나: 다"', "'가나: 다'").replace(
            "updated: 2026-01-01", "updated: 2026-11-05").replace('"m/b.md"]', '"m/b.md", "m/c.md"]')
        new = new[:-10 * len("본문의 한 줄은 이만큼 길다\n")]             # other quotes and line ends, a tidied body
        rec = self.go(self.fake(write=self.batch, change={p: new.encode()}))
        self.assertEqual((rec["outcome"], rec["done"], rec["restored_pages"]), ("ok", 2, 0))
        self.assertEqual((p.read_bytes(), self.kept()), (new.encode(), ({}, 0)))

    def test_pages_of_other_jobs_and_moved_pages_are_left_alone(self):
        ps = self.pages("schedules/일정-일간-2026-11-05.md", "synthesis/a-허브.md", "overview.md", "entities/moved.md")
        rec = self.go(self.fake(write=self.batch, change=dict.fromkeys(ps[:3], b"rewritten") | {ps[3]: None}))
        self.assertEqual((rec["outcome"], rec["done"], rec["restored_pages"]), ("ok", 2, 0))
        self.assertEqual([p.read_bytes() for p in ps[:3]], [b"rewritten"] * 3)
        self.assertFalse(ps[3].exists())

    def test_only_a_fault_of_the_batch_costs_its_files_a_try(self):
        for end in ENDS:
            with self.subTest(end):
                self.state["files"] = {r: {"status": "pending", "attempts": 0} for r in self.batch}
                rec = self.go(self.fake(end))
                tries = {e["attempts"] for e in self.state["files"].values()}
                self.assertEqual((rec["outcome"], tries), {"ok": ("ok", {1}), **dict.fromkeys(
                    ("costly", "timeout", "error"), ("error", {1}))}.get(end, ("stop", {0})))

    def test_a_record_says_which_engine_did_the_work_and_how_it_ended(self):
        good = Result("ok", "정리했습니다", "openai-api", "gpt-toy-1", 0.25, 7, 2, None)
        rec = self.go(lambda *_: good)
        want = {"engine": "openai-api", "model": "gpt-toy-1", "reason": "", "rc": None, "timeout": False,
                "cost_usd": 0.25, "turns": 7, "denials": 2, "result": "정리했습니다"}
        self.assertEqual({k: rec[k] for k in want}, want)
        rec = self.go(lambda *_: Result("timeout", engine="codex", rc=1))
        self.assertEqual([rec[k] for k in ("reason", "timeout", "rc", "cost_usd")], ["timeout", True, 1, None])

    def test_failed_after_max_attempts(self):
        for _ in range(R.MAX_ATTEMPTS):
            self.go(self.fake("error"))
        self.assertEqual({e["status"] for e in self.state["files"].values()}, {"failed"})


class HubSyncTest(unittest.TestCase):
    def setUp(self):
        self.v = Vault()
        self.addCleanup(self.v.tmp.cleanup)
        self.state_dir = self.v.root / "jobs"
        self.state_dir.mkdir()
        self.v.src("c/small/2026-01.md", "tiny")
        for name in ("touched_lint", "commit_vault"):
            p = mock.patch.object(R, name, return_value={})
            p.start()
            self.addCleanup(p.stop)

    def go(self):
        with mock.patch.object(R, "hub_sync", return_value={"rc": 0}) as hs:
            rep, _ = R.run(self.v.root, self.state_dir, set(), 1, 100, False, Session(Fake()))
        return rep, hs

    def test_a_vault_without_hub_pages_skips_hub_sync(self):
        rep, hs = self.go()
        hs.assert_not_called()
        self.assertEqual(rep["hub_sync"], {"skipped": "no hub pages"})

    def test_hub_sync_gets_the_vault_and_its_own_state(self):
        (self.v.root / "wiki" / "synthesis").mkdir()
        (self.v.root / "wiki" / "synthesis" / "a-허브.md").write_text("# hub\n", encoding="utf-8")
        _, hs = self.go()
        hs.assert_called_once_with(self.v.root, self.state_dir / "hub-sync")
        self.assertEqual(R.hub_state(R.STATE), R.HUB_STATE)       # the scheduled hub-sync's state for second-brain

    def test_hub_sync_command(self):
        out = mock.Mock(returncode=0, stdout=json.dumps({"added": [], "pending": []}).encode())
        with mock.patch.object(R.subprocess, "run", return_value=out) as run:
            self.assertEqual(R.hub_sync(pathlib.Path("V"), pathlib.Path("S"))["rc"], 0)
        cmd = run.call_args[0][0]
        self.assertEqual((cmd[cmd.index("--project") + 1], cmd[cmd.index("--state") + 1]), ("V", "S"))
        self.assertIn("--force", cmd)


class HistoryTest(unittest.TestCase):
    """The vault's history, with real git: data\\<vault>, data\\jobs\\ingest and data\\jobs\\vault-history."""

    def setUp(self):
        self.v = Vault("brain")
        self.addCleanup(self.v.tmp.cleanup)
        self.data = self.v.root.parent
        self.v.src("c/small/2026-01.md", "tiny")
        (self.v.root / "schema.md").write_bytes(b"# Schema\r\n")
        self.state_dir = self.data / "jobs" / "ingest"
        self.state_dir.mkdir(parents=True)
        self.git_dir = self.data / "jobs" / "vault-history" / "brain.git"
        p = mock.patch.object(R, "touched_lint", return_value={})
        p.start()
        self.addCleanup(p.stop)

    def go(self, fake=None, limit=1, dry=False):
        return R.run(self.v.root, self.state_dir, set(), limit, 100, dry, Session(fake or Fake()))

    def git(self, *args):
        """A git command as the owner gives it: only --git-dir, from another folder, under a config with autocrlf."""
        conf = self.data / "gitconfig"
        conf.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
        p = subprocess.run(["git", f"--git-dir={self.git_dir}", *args], cwd=self.data, capture_output=True, check=True,
                           env=dict(os.environ, GIT_CONFIG_GLOBAL=str(conf)), creationflags=R.NO_WINDOW)
        return p.stdout.decode("utf-8")

    def subjects(self):
        return self.git("log", "--reverse", "--format=%s").splitlines()

    def test_a_run_commits_the_vault_before_its_calls_and_after_each(self):
        seen = []

        def fake(*a):
            seen.append(self.subjects())
            return Fake()(*a)
        self.assertEqual(self.go(fake)[1], 0)
        self.assertEqual(seen, [["before an ingest run"]])
        self.assertEqual(self.subjects(), ["before an ingest run", "after ingest call 1"])
        self.assertEqual(self.git("ls-files").splitlines(),               # no raw/, whose text is other people's
                         ["schema.md", "wiki/index.md", "wiki/log.md", "wiki/sources/c-small-2026-01.md"])
        self.assertEqual(set(self.git("log", "--format=%an <%ae> %cn <%ce>").splitlines()),
                         {"llm-wiki <llm-wiki@localhost> llm-wiki <llm-wiki@localhost>"})
        self.assertEqual(self.git("show", "HEAD:schema.md"), "# Schema\r\n")
        self.assertEqual((self.git("remote"), (self.git_dir / "hooks").exists()), ("", False))
        for folder in (self.data, self.v.root):                             # capture refuses a data root in a work tree
            self.assertFalse((folder / ".git").exists())
            self.assertNotEqual(subprocess.run(["git", "-C", str(folder), "rev-parse", "--is-inside-work-tree"],
                                               capture_output=True, creationflags=R.NO_WINDOW).returncode, 0)

    def test_text_a_later_call_drops_is_in_the_history(self):
        """A call may shorten a page a little (KEEP_BODY): what an earlier call of the same run wrote there must stay
        findable."""
        self.v.src("d/small/2026-01.md", "tiny")
        shared = self.v.root / "wiki" / "entities" / "p.md"
        shared.parent.mkdir()
        body = "---\ntype: entity\ntitle: P\nsources: []\n---\n" + "old fact\n" * 50
        shared.write_text(body, encoding="utf-8")

        def fake(vault, batch, *a):
            shared.write_text(body + "new fact\n" if batch[0].startswith("c/") else body, encoding="utf-8")
            return Fake()(vault, batch, *a)
        report, _ = self.go(fake, limit=2)
        self.assertEqual(report["outcomes"], {"ok": 2})
        self.assertEqual(self.subjects(), ["before an ingest run", "after ingest call 1", "after ingest call 2"])
        self.assertNotIn("new fact", shared.read_text("utf-8"))
        self.assertIn("+new fact", self.git("log", "-p", "--", "wiki/entities/p.md"))

    def test_what_hub_sync_places_is_committed(self):
        hub = self.v.root / "wiki" / "synthesis" / "x-허브.md"
        hub.parent.mkdir()
        hub.write_bytes(b"# Hub\n")

        def place(*a):
            hub.write_bytes(b"# Hub\n- [[c-small-2026-01]]\n")
            return {}
        with mock.patch.object(R, "hub_sync", side_effect=place):
            self.go()
        self.assertEqual(self.subjects(), ["before an ingest run", "after ingest call 1", "after an ingest run"])
        self.assertIn("[[c-small-2026-01]]", self.git("show", "HEAD:wiki/synthesis/x-허브.md"))

    def test_a_failed_commit_after_a_call_ends_the_run_and_keeps_its_state(self):
        self.v.src("d/small/2026-01.md", "tiny")
        calls = []

        def fake(vault, batch, *a):
            calls.append(batch)
            (self.git_dir / "index.lock").write_bytes(b"")
            return Fake()(vault, batch, *a)
        with self.assertRaisesRegex(RuntimeError, "index.lock"):
            self.go(fake, limit=2)
        self.assertEqual(calls, [["c/small/2026-01.md"]])
        files = json.loads((self.state_dir / "state.json").read_text("utf-8"))["files"]
        self.assertEqual({k: v["status"] for k, v in files.items()},
                         {"c/small/2026-01.md": "done", "d/small/2026-01.md": "pending"})

    # ---------- a killed call (recover) ----------

    LINES = "a fact from an earlier source\n" * 50

    def entity(self, name="p", sources=("old.md",), body=LINES, title="P"):
        p = self.v.root / "wiki" / "entities" / f"{name}.md"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(f"---\ntype: entity\ntitle: {title}\nsources: {json.dumps(sources)}\n---\n{body}".encode())
        return p

    def recoveries(self):
        """(restored, restored_pages) of each recover line of run.log, which names what the killed call ran on."""
        recs = map(json.loads, (self.state_dir / "run.log").read_text("utf-8").splitlines())
        found = [r for r in recs if r["kind"] == "recover"]
        self.assertEqual([{k: r[k] for k in BY} for r in found], [BY] * len(found))
        return [(r["restored"], r["restored_pages"]) for r in found]

    def test_a_killed_call_is_undone_at_the_next_run(self):
        """Killed in its second call: whatever that call left, the next run starts from the text the first one left."""
        self.v.src("d/small/2026-01.md", "tiny")
        page, index, mark = self.entity(), self.v.root / "wiki" / "index.md", self.state_dir / "call.json"
        first, commit, unlink, marks, commits = {}, R.commit_vault, pathlib.Path.unlink, [], []

        def fake(vault, batch, *a):
            marks.append(json.loads(mark.read_text("utf-8")))
            if batch[0].startswith("c/"):
                self.entity(sources=["old.md", batch[0]], body=self.LINES + "a new fact\n")
                first.update({p: p.read_bytes() for p in (page, index)})
                return Fake()(vault, batch, *a)
            if where == "before it wrote":
                raise Killed
            self.entity(sources=batch, body="rewritten")
            index.write_bytes(b"# Ind")
            if where == "while it wrote":
                raise Killed
            return Fake()(vault, batch, *a)

        def killed_commit(vault, state_dir, message):
            if where == "before the commit" and message == "after ingest call 2":
                raise Killed
            commit(vault, state_dir, message)
            commits.append(message)

        def killed_unlink(p, *a, **k):
            if where == "after the commit" and p == mark and commits[-1] == "after ingest call 2":
                raise Killed
            unlink(p, *a, **k)
        start = {p: p.read_bytes() for p in (page, index)}
        for where, back in (("before it wrote", 0), ("while it wrote", 1), ("before the checks", 1),
                            ("before the commit", 0), ("after the commit", 0)):
            with self.subTest(where):
                for p, data in start.items():
                    p.write_bytes(data)
                for p in (self.state_dir / "state.json", self.state_dir / "run.log"):
                    p.unlink(missing_ok=True)
                marks.clear()
                checks = mock.Mock(side_effect=[[], Killed]) if where == "before the checks" else R.restore_logs
                with mock.patch.multiple(R, commit_vault=killed_commit, restore_logs=checks), \
                        mock.patch.object(pathlib.Path, "unlink", killed_unlink), self.assertRaises(Killed):
                    self.go(fake, limit=2)
                self.assertEqual(marks, [{"batch": [f"{x}/small/2026-01.md"], "part": None, **BY} for x in "cd"])
                self.assertTrue(mark.exists())
                self.go(dry=True)
                self.assertTrue(mark.exists())                                  # a dry run changes nothing
                f = Fake()
                self.go(f, limit=2)
                self.assertEqual({p: p.read_bytes() for p in (page, index)}, first)
                self.assertEqual(self.recoveries(), [(["index.md"] * back, back)])
                self.assertEqual(f.calls, [("batch", ["d/small/2026-01.md"])])
                self.assertFalse(mark.exists())
        self.assertEqual({p.read_bytes() for p in (self.state_dir / "rejected").rglob("index.md")}, {b"# Ind"})

    def test_a_run_that_ended_leaves_nothing_to_undo(self):
        page = self.entity()
        for end in ("ok", "error", "limit"):
            self.v.src("c/small/2026-01.md", f"text {end}")
            self.go(lambda *_, end=end: Result(end))
            self.assertFalse((self.state_dir / "call.json").exists())
        self.entity(body="cut by the owner")
        self.assertEqual(R.recover(self.v.root, self.state_dir), 0)
        self.go()
        self.assertIn(b"cut by the owner", page.read_bytes())
        self.assertEqual(self.recoveries(), [])

    def killed(self, part=None):
        """Leave the mark of a call that was killed."""
        (self.state_dir / "call.json").write_text(
            json.dumps({"batch": ["c/small/2026-01.md"], "part": part, **BY}), "utf-8")

    def test_a_run_counts_what_it_recovered(self):
        self.go()
        (self.v.root / "wiki" / "sources" / "c-small-2026-01.md").write_bytes(b"cut")
        self.killed()
        self.assertEqual(self.go()[0]["done_without_page"], 0)

    def test_a_page_put_back_is_no_work_of_the_next_call(self):
        """Its source has changed since: when the next call stops on a limit, it still waits for one."""
        def cuts(vault, batch, *a):
            calls.append(batch)
            if len(calls) == 2:
                return Result("limit")
            page.write_bytes(b"cut")
            return Fake()(vault, batch, *a)
        calls, page = [], self.v.root / "wiki" / "sources" / "d-small-2026-01.md"
        self.v.src("d/small/2026-01.md", "tiny")
        self.go(limit=2)
        for name in "cd":
            self.v.src(f"{name}/small/2026-01.md", "more text")
        self.go(cuts, limit=2)
        self.assertEqual(calls, [["c/small/2026-01.md"], ["d/small/2026-01.md"]])
        self.assertNotEqual(page.read_bytes(), b"cut")
        self.assertEqual(R.load_state(self.state_dir)["files"]["d/small/2026-01.md"]["status"], "pending")

    def test_a_page_recover_puts_back_is_no_work_of_the_next_call(self):
        """The same after a call that was killed."""
        self.go()
        self.v.src("c/small/2026-01.md", "more text")
        (self.v.root / "wiki" / "sources" / "c-small-2026-01.md").write_bytes(b"cut")
        self.killed()
        self.go(lambda *_: Result("limit"))
        self.assertEqual(self.recoveries(), [([], 1)])
        self.assertEqual(R.load_state(self.state_dir)["files"]["c/small/2026-01.md"]["status"], "pending")

    def test_recover_follows_the_rules_of_a_finished_call(self):
        w = self.v.root / "wiki"
        own = self.entity("own", ["c/small/2026-01.md"])
        others = [w / x for x in ("schedules/일정.md", "synthesis/x-허브.md", "overview.md", "entities/note.txt")]
        for p in others:
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(own.read_bytes())
        moved, tidied = self.entity("가나 다"), self.entity("tidied")
        R.commit_vault(self.v.root, self.state_dir, "before")
        for part, back in ((None, 0), (0, 0), (1, 1)):                          # a later part adds, it does not rewrite
            with self.subTest(part=part):
                self.entity("own", ["c/small/2026-01.md"], self.LINES[:len(self.LINES) * 6 // 10], "Another title")
                self.killed(part=part)
                self.assertEqual(R.recover(self.v.root, self.state_dir), back)
                self.assertEqual(b"Another title" in own.read_bytes(), not back)
        for p in others:
            p.write_bytes(b"changed")
        self.entity("tidied", body=self.LINES[:len(self.LINES) * 9 // 10])
        moved.unlink()
        (w / "index.md").rename(w / "entities" / "new.md")
        kept = {p: p.read_bytes() for p in (*others, tidied, w / "entities" / "new.md")}
        self.git(f"--work-tree={self.v.root}", "add", "--all", "--force")       # killed in the commit, after its add
        self.killed()
        self.assertEqual(R.recover(self.v.root, self.state_dir), 1)             # index.md
        self.assertIn(b"[[old]]", (w / "index.md").read_bytes())
        self.assertEqual({p: p.read_bytes() for p in kept}, kept)
        self.assertFalse(moved.exists())

    def test_a_recovery_that_is_killed_is_finished_by_the_next(self):
        pages = [self.entity("가"), self.entity("나"), self.v.root / "wiki" / "index.md"]
        good = {p: p.read_bytes() for p in pages}
        R.commit_vault(self.v.root, self.state_dir, "before")
        write, left = pathlib.Path.write_bytes, 0

        def cut(p, data):
            """The process ends when nine tenths of the file are written: more than damaged_page asks for."""
            nonlocal left
            left -= 1
            if left == 0:
                write(p, data[:len(data) * 9 // 10])
                raise Killed
            return write(p, data)
        steps = [(mock.patch.object(pathlib.Path, "write_bytes", cut), n) for n in range(1, 7)] + [
            (mock.patch.object(R, "log", side_effect=Killed), 0),
            (mock.patch.object(pathlib.Path, "unlink", side_effect=Killed), 0)]
        for i, (step, left) in enumerate(steps):
            with self.subTest(step=i):
                for p in pages:
                    p.write_bytes(b"damaged")
                self.killed()
                with step, self.assertRaises(Killed):
                    R.recover(self.v.root, self.state_dir)
                R.recover(self.v.root, self.state_dir)
                self.assertEqual({p: p.read_bytes() for p in pages}, good)
                self.assertFalse((self.state_dir / "call.json").exists())
                self.assertEqual(R.recover(self.v.root, self.state_dir), 0)
                self.assertEqual([p for p in (self.v.root / "wiki").rglob("*") if p.is_file() and p not in pages],
                                 [self.v.root / "wiki" / "log.md"])

    def test_without_a_history_of_the_vault_nothing_is_undone(self):
        page = self.entity(body="cut")
        self.killed()
        self.assertEqual(R.recover(self.v.root, self.state_dir), 0)             # the history was deleted
        (self.v.root / ".git").mkdir()
        self.assertEqual(R.recover(self.v.root, self.state_dir), 0)
        self.assertIn(b"cut", page.read_bytes())
        self.assertTrue((self.state_dir / "call.json").exists())                # it may be another vault's
        self.go()
        self.assertFalse((self.state_dir / "call.json").exists())

    def test_a_run_without_calls_commits_only_a_change(self):
        self.go()                                                           # the only source: done
        self.go()
        self.assertEqual(self.subjects(), ["before an ingest run", "after ingest call 1"])
        page = self.v.root / "wiki" / "schedules" / "일정.md"              # what the weekly job wrote
        page.parent.mkdir()
        page.write_bytes(b"a\nb\n")
        self.go()
        self.assertEqual(self.subjects(), ["before an ingest run", "after ingest call 1", "before an ingest run"])
        page.unlink()
        self.git("restore", "--source=HEAD", "--", "wiki/schedules/일정.md")   # the way back, byte for byte
        self.assertEqual(page.read_bytes(), b"a\nb\n")
        self.assertIn("일정.md", self.git("log", "--stat"))                     # not as octal escapes

    def test_no_call_without_a_commit(self):
        self.go(limit=0)
        (self.v.root / "wiki" / "log.md").write_text("# Log\nmore\n", encoding="utf-8")
        (self.git_dir / "index.lock").write_bytes(b"")
        with opened(mock.Mock(side_effect=AssertionError("must not call"))), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(R.main(["--vault", str(self.v.root), "--state", str(self.state_dir)]), 1)
        last = json.loads((self.state_dir / "run.log").read_text("utf-8").splitlines()[-1])
        self.assertEqual(last["status"], "error")
        self.assertIn("vault history: git add", last["traceback"])
        self.assertIn("index.lock", last["traceback"])
        old = R.time.time() - R.LOCK_AGE - 60
        os.utime(self.git_dir / "index.lock", (old, old))                   # left by a git that was killed
        self.go(limit=0)
        self.assertFalse((self.git_dir / "index.lock").exists())
        self.assertEqual(self.subjects(), ["before an ingest run"] * 2)

    def test_the_owners_git_settings_do_not_apply(self):
        (self.data / ".gitconfig").write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = none\n", encoding="utf-8")
        with mock.patch.dict(os.environ, HOME=str(self.data), GIT_INDEX_FILE=str(self.data / "other")):
            self.go()
        self.assertEqual(len(self.subjects()), 2)
        self.assertFalse((self.data / "other").exists())

    def test_a_dry_run_and_a_vault_with_its_own_git_make_no_history(self):
        self.go(dry=True)
        (self.v.root / ".git").mkdir()
        self.go()
        self.assertFalse(self.git_dir.parent.exists())


class RefusedTest(unittest.TestCase):
    """R.main with the real settings of a toy data folder. A CLI is never asked: the only one here is ready or not."""

    def setUp(self):
        self.v = Vault("second-brain")
        self.addCleanup(self.v.tmp.cleanup)
        self.data = self.v.root.parent
        self.v.src("c/small/2026-01.md", "tiny")
        self.state_dir = self.data / "jobs" / "ingest"
        self.state_dir.mkdir(parents=True)
        self.ready = self.enterContext(mock.patch.object(R.engines.engine_cli, "ready", return_value=None))
        self.enterContext(mock.patch.object(R, "touched_lint", return_value={}))
        self.calls = []

        def call(job):
            self.calls.append(job)
            return Session(Fake())(job.vault, job.text, job.scope)
        rows = {name: dataclasses.replace(row, call=call) for name, row in R.engines.ENGINES.items()}
        self.enterContext(mock.patch.dict(R.engines.ENGINES, rows))

    def main(self, *more):
        """(exit code, what R.main prints)"""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = R.main(["--vault", str(self.v.root), "--state", str(self.state_dir), *more])
        return rc, json.loads(out.getvalue())

    def files(self):
        return {p.relative_to(self.data).as_posix(): p.read_bytes() for p in self.data.rglob("*")
                if p.is_file() and p.name != "ingest.lock"}

    def test_a_refused_run_writes_its_record_and_nothing_else(self):
        (self.state_dir / "call.json").write_text(json.dumps({"batch": ["c/small/2026-01.md"], "part": None}), "utf-8")
        settings = self.data / "jobs" / "engines.json"
        for code, text, engine, more in (("not-allowed", "", "codex", ["--engine", "codex"]),
                                         ("unknown", "", "gemini", ["--engine", "gemini"]),
                                         ("locked", "", "agy", ["--engine", "agy"]),
                                         ("settings", "{", "", []), ("signin", "", "claude-code", [])):
            with self.subTest(code):
                settings.unlink(missing_ok=True)
                if text:
                    settings.write_text(text, encoding="utf-8")
                self.ready.return_value = Result("signin", "no") if code == "signin" else None
                before = self.files()
                rc, rep = self.main(*more)
                self.assertEqual((rc, rep["status"], rep["reason"], self.calls), (2, "refused", code, []))
                after = self.files()
                new = after.pop("jobs/ingest/run.log")[len(before.pop("jobs/ingest/run.log", b"")):]
                self.assertEqual(after, before)
                rec = json.loads(new)                                           # one line
                self.assertEqual((rec["kind"], rec["status"], rec["reason"], rec["engine"], rec["ran"]),
                                 ("run", "refused", code, engine, 0))
                if code != "signin":                                            # a dry run asks no CLI
                    before = self.files()
                    self.assertEqual(self.main("--dry-run", *more)[0], 2)
                    self.assertEqual(self.files(), before)                      # and leaves no record
        settings.unlink(missing_ok=True)
        self.ready.return_value = None
        self.assertEqual((self.main()[0], len(self.calls)), (0, 1))             # the same run, when it may begin

    def test_a_run_and_a_dry_run_name_the_engine_and_the_model(self):
        self.assertEqual([self.main("--dry-run")[1][k] for k in ("engine", "model")], ["claude-code", "sonnet"])
        self.ready.assert_not_called()
        self.main("--model", "opus")
        call, run = map(json.loads, (self.state_dir / "run.log").read_text("utf-8").splitlines())
        self.assertEqual([(r["kind"], r["engine"], r["model"]) for r in (call, run)],
                         [("batch", "claude-code", "opus"), ("run", "claude-code", "opus")])
        with mock.patch.object(R, "scan", side_effect=OSError):
            self.assertEqual(self.main()[0], 1)
        last = json.loads((self.state_dir / "run.log").read_text("utf-8").splitlines()[-1])
        self.assertEqual((last["status"], last["engine"], last["model"]), ("error", "claude-code", "sonnet"))


class LockTest(unittest.TestCase):
    def test_held(self):
        with tempfile.TemporaryDirectory() as d:
            lock = pathlib.Path(d) / "ingest.lock"
            self.assertFalse(R.held(lock))
            with R.locked(lock) as got:
                self.assertTrue(got)
                self.assertTrue(R.held(lock))
                with R.locked(lock) as again:
                    self.assertFalse(again)
            self.assertFalse(R.held(lock))


if __name__ == "__main__":
    unittest.main()
