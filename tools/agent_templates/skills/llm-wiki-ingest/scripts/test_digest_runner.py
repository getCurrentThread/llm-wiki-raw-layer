"""python -s -B test_digest_runner.py -- digest_runner's grouping, plan, completion check and state (no engine call)."""
import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import digest_runner as D  # noqa: E402
from engine_types import Result  # noqa: E402


def worklog(project, start, end, title="x", related="[]"):
    return (f'---\ntype: worklog\ntitle: {title}\nproject: {project}\nperiod_start: {start}\nperiod_end: {end}\n'
            f'related: {related}\nsources: ["claudecode/p/{title}.md"]\n---\n# w\n')


class Fake:
    """Stands in for engines.Session: writes the digest with every worklog the prompt lists, unless told otherwise."""
    engine, model = "codex", "gpt-toy"

    def __init__(self, drop=0, stop=False, index=None, touch=()):
        self.prompts, self.drop, self.stop, self.index, self.touch = [], drop, stop, index, touch

    def __call__(self, vault, text, scope):
        assert scope is D.SCOPES["digest"]
        time.sleep(0.02)   # the runner tells a call's writes by their mtime: two in one tick of the clock look like one
        self.prompts.append(text)
        if self.stop:
            return Result("limit", engine=self.engine, model=self.model)
        pages, cur = {}, None
        for ln in text.splitlines():
            if "wiki/digests/" in ln:
                cur = ln.split("wiki/digests/", 1)[1].split(".md", 1)[0] + ".md"
                pages[cur] = []
            elif "wiki/worklogs/" in ln:
                pages[cur].append(ln.split("wiki/worklogs/", 1)[1].split(".md", 1)[0])
        d = vault / "wiki" / "digests"
        d.mkdir(exist_ok=True)
        for name, stems in pages.items():
            stems = stems[:len(stems) - self.drop]
            if "The page exists" in text:   # a later part merges into the page
                stems = [pathlib.PurePosixPath(s).stem for s in D.R.page_sources((d / name).read_text("utf-8"))] + stems
            (d / name).write_text("---\ntype: digest\nsources: " + json.dumps([f"worklogs/{s}.md" for s in stems],
                                  ensure_ascii=False) + "\n---\n## 요약\n", encoding="utf-8")
        for rel in self.touch:   # a misbehaving call: writes a page it must not
            (vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (vault / rel).write_text("changed\n", encoding="utf-8")
        if self.index is not None:
            (vault / "wiki" / "index.md").write_text(self.index, encoding="utf-8")
        return Result("ok", "ok", self.engine, self.model, 0.3)


class Noop(Fake):
    """A call that goes well and writes nothing."""

    def __call__(self, vault, text, scope):
        self.prompts.append(text)
        return Result("ok")


class DigestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.wl = self.root / "wiki" / "worklogs"
        self.wl.mkdir(parents=True)
        (self.root / "wiki" / "index.md").write_text("# Index\n\n## Digests\n", encoding="utf-8")
        (self.root / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")
        self.put("a-2026-01-x-작업기록", worklog("alpha", "2026-01-30", "2026-02-02"))   # two months
        self.put("a-2026-01-y-작업기록", worklog("alpha", "2026-01-05", "2026-01-06"))
        self.put("b-2026-02-z-작업기록", worklog("C:proj", "2026-02-10", "2026-02-11"))  # a name with ':'
        self.put("c-2026-03-q-작업기록", worklog("alpha", "2026-03-01", "2026-03-02", 'a: "b": c'))  # bad YAML
        self.put("d-none-작업기록", worklog("alpha", "", ""))                             # no period: skipped
        self.state = self.root / "jobs"
        self.state.mkdir()
        self.commit_vault = D.R.commit_vault
        p = mock.patch.object(D.R, "commit_vault")
        self.commit = p.start()
        self.addCleanup(p.stop)

    def put(self, stem, text):
        (self.wl / f"{stem}.md").write_bytes(text.encode("utf-8"))

    def go(self, fake=None, limit=10, dry=False, project=None, month=None, ingest_state=None):
        with mock.patch.object(D.R, "touched_lint", return_value={}):
            return D.run(self.root, self.state, project, month, limit, dry, fake or Fake(), ingest_state)

    def test_groups_by_project_and_overlapping_month(self):
        gs, skipped = D.groups(self.root)
        got = {k: sorted(s for s, _ in v) for k, v in gs.items()}
        self.assertEqual(got, {("alpha", "2026-01"): ["a-2026-01-x-작업기록", "a-2026-01-y-작업기록"],
                               ("alpha", "2026-02"): ["a-2026-01-x-작업기록"],
                               ("C:proj", "2026-02"): ["b-2026-02-z-작업기록"],
                               ("alpha", "2026-03"): ["c-2026-03-q-작업기록"]})
        self.assertEqual(skipped, 1)
        self.assertEqual(D.page_name("C:proj", "2026-02"), "C-proj-2026-02-월간-작업요약.md")
        self.assertIsNone(D.period({"period_start": "2026-02-02", "period_end": "2026-01-01"}))

    def test_dry_run_counts_and_writes_nothing(self):
        f = Fake()
        rep, rc = self.go(f, limit=2, dry=True)
        self.assertEqual((rc, f.prompts), (0, []))
        self.assertEqual({k: rep[k] for k in ("project_months", "remaining", "calls_expected", "parts_expected",
                                              "would_run", "skipped_worklogs", "worklogs_in_remaining")},
                         {"project_months": 4, "remaining": 4, "calls_expected": 1, "parts_expected": 0,
                          "would_run": 1, "skipped_worklogs": 1, "worklogs_in_remaining": 5})   # 4 small: one pack
        self.assertFalse((self.state / "state.json").exists())
        self.assertFalse((self.root / "wiki" / "digests").exists())
        self.assertNotIn("alpha", json.dumps(rep))                              # counts only

    def test_filters_and_order(self):
        rep, _ = self.go(dry=True, project="alpha")
        self.assertEqual(rep["remaining"], 3)
        rep, _ = self.go(dry=True, month="2026-02")
        self.assertEqual(rep["remaining"], 2)
        f = Fake()
        self.go(f, limit=1)
        heads = [ln.split(":", 1)[0] if ln[0].isdigit() else ln for ln in f.prompts[0].splitlines()[2:]
                 if ln[:1].isdigit()]
        self.assertEqual(heads, ["1. Project C", "2. Project alpha, month 2026-01", "3. Project alpha, month 2026-02",
                                 "4. Project alpha, month 2026-03"])                  # by project, then month

    def test_packs_respect_pages_and_chars(self):
        with mock.patch.object(D, "DIGEST_PAGES", 2):
            self.assertEqual(self.go(dry=True)[0]["calls_expected"], 2)
        size = len((self.wl / "a-2026-01-x-작업기록.md").read_text("utf-8"))
        with mock.patch.object(D, "DIGEST_CHARS", 3 * size):   # [C:proj] [alpha 01 (2 worklogs) + 02] [alpha 03]
            rep, _ = self.go(dry=True)
        self.assertEqual((rep["calls_expected"], rep["parts_expected"]), (3, 0))

    def test_a_large_project_month_goes_in_parts_and_resumes(self):
        size = len((self.wl / "a-2026-01-x-작업기록.md").read_text("utf-8"))
        with mock.patch.object(D, "DIGEST_CHARS", size):   # alpha|2026-01: two worklogs, one per part
            rep, _ = self.go(dry=True, project="alpha", month="2026-01")
            self.assertEqual((rep["calls_expected"], rep["parts_expected"]), (2, 2))
            f = Fake()
            rep, rc = self.go(f, limit=1, project="alpha", month="2026-01")
            self.assertIn("This is part 1", f.prompts[0])
            e = D.load_state(self.state)["digests"]["alpha|2026-01"]
            self.assertEqual((rc, rep["digests_done"], e["status"], e["parts_done"]), (0, 0, "pending", 1))
            self.assertEqual(self.go(dry=True, project="alpha", month="2026-01")[0]["calls_expected"], 1)
            f = Fake()
            rep, _ = self.go(f, project="alpha", month="2026-01")
            self.assertIn("part 2 of 2", f.prompts[0])
            self.assertIn("The page exists", f.prompts[0])
            e = D.load_state(self.state)["digests"]["alpha|2026-01"]
            self.assertEqual((rep["digests_done"], e["status"], e["parts_done"]), (1, "done", 2))
            self.assertEqual(self.go(dry=True, project="alpha", month="2026-01")[0]["remaining"], 0)

    def test_a_failed_part_holds_the_later_parts(self):
        size = len((self.wl / "a-2026-01-x-작업기록.md").read_text("utf-8"))
        with mock.patch.object(D, "DIGEST_CHARS", size):
            f = Fake(drop=1)   # part 1 writes no worklog
            rep, _ = self.go(f, project="alpha", month="2026-01")
        self.assertEqual((len(f.prompts), rep["ran"]), (1, 1))
        e = D.load_state(self.state)["digests"]["alpha|2026-01"]
        self.assertEqual((e["status"], e["attempts"], e.get("parts_done", 0)), ("pending", 1, 0))

    def test_partial_worklogs_are_marked(self):
        self.put("a-2026-01-y-작업기록", worklog("alpha", "2026-01-05", "2026-01-06", "long"))
        ing = self.root / "ingest"
        ing.mkdir()
        (ing / "state.json").write_text(json.dumps({"v": 1, "files": {
            "claudecode/p/long.md": {"status": "oversize", "parts_total": 9, "parts_done": 2},
            "claudecode/p/x.md": {"status": "done"}}}), encoding="utf-8")
        f = Fake()
        self.go(f, project="alpha", month="2026-01", ingest_state=ing)
        marked = [ln for ln in f.prompts[0].splitlines() if "(partial" in ln]
        self.assertEqual(len(marked), 1)
        self.assertIn("a-2026-01-y-작업기록.md (partial: its session is ingested 2/9 parts so far)", marked[0])

    def test_done_then_due_again_when_a_worklog_changes(self):
        rep, rc = self.go()
        self.assertEqual((rc, rep["ran"], rep["digests_done"]), (0, 1, 4))
        f = Fake()
        rep, _ = self.go(f)
        self.assertEqual((f.prompts, rep["done"], rep["remaining"]), ([], 4, 0))
        self.put("a-2026-01-y-작업기록", worklog("alpha", "2026-01-05", "2026-01-07"))   # rewritten
        self.put("a-2026-01-n-작업기록", worklog("alpha", "2026-01-20", "2026-01-21"))   # added
        f = Fake()
        rep, _ = self.go(f)
        self.assertEqual(len(f.prompts), 1)
        self.assertEqual(sum("wiki/worklogs/" in ln for ln in f.prompts[0].splitlines()), 3)
        (self.root / "wiki" / "digests" / D.page_name("C:proj", "2026-02")).unlink()   # deleted by hand: due again
        self.assertEqual(self.go(dry=True)[0]["remaining"], 1)

    def test_a_page_missing_a_worklog_is_not_done_and_fails_after_max_attempts(self):
        for i in range(D.R.MAX_ATTEMPTS):
            self.go(Fake(drop=1), project="alpha", month="2026-01")
        e = D.load_state(self.state)["digests"]["alpha|2026-01"]
        self.assertEqual((e["status"], e["attempts"]), ("failed", D.R.MAX_ATTEMPTS))
        rep, _ = self.go(dry=True, project="alpha", month="2026-01")
        self.assertEqual((rep["failed"], rep["remaining"]), (1, 0))

    def test_a_failed_digest_is_forgotten_with_its_worklogs(self):
        for i in range(D.R.MAX_ATTEMPTS):
            self.go(Fake(drop=1), project="alpha", month="2026-01")
        self.go()                                                               # the others are done
        for p in self.wl.glob("a-2026-01-*"):
            p.unlink()                                                          # alpha's 2026-01 and 2026-02
        self.go(dry=True)
        self.assertIn("alpha|2026-01", D.load_state(self.state)["digests"])
        self.go()
        self.assertEqual({k: e["status"] for k, e in D.load_state(self.state)["digests"].items()},
                         dict.fromkeys(("alpha|2026-02", "alpha|2026-03", "C:proj|2026-02"), "done"))

    def test_limit_stops_without_counting(self):
        rep, rc = self.go(Fake(stop=True))
        self.assertEqual((rc, rep["ran"], rep["engine"], rep["model"]), (75, 1, "codex", "gpt-toy"))
        rec = json.loads((self.state / "run.log").read_text("utf-8").splitlines()[0])
        self.assertEqual([rec[k] for k in ("kind", "engine", "model", "outcome", "reason")],
                         ["digest", "codex", "gpt-toy", "stop", "limit"])
        self.assertEqual(D.load_state(self.state)["digests"]["alpha|2026-01"]["attempts"], 0)

    def test_rewritten_index_is_restored(self):
        before = (self.root / "wiki" / "index.md").read_bytes()
        rep, _ = self.go(Fake(index="# Index\n"), limit=1)
        self.assertEqual(rep["digests_done"], 0)
        self.assertEqual((self.root / "wiki" / "index.md").read_bytes(), before)

    def test_writes_outside_its_pages_are_undone_and_fail_the_call(self):
        wl = self.wl / "a-2026-01-x-작업기록.md"
        before = wl.read_bytes()
        stub = self.root / "wiki" / "concepts" / "s.md"
        stub.parent.mkdir()
        stub.write_text("stub\n", encoding="utf-8")
        f = Fake(touch=["wiki/worklogs/a-2026-01-x-작업기록.md", "wiki/concepts/s.md", "wiki/concepts/new.md",
                        "wiki/entities/alpha.md"])   # the last one is allowed: alpha's entity page
        rep, _ = self.go(f, project="alpha", month="2026-01")
        self.assertEqual((wl.read_bytes(), stub.read_text("utf-8")), (before, "stub\n"))
        self.assertFalse((self.root / "wiki" / "concepts" / "new.md").exists())
        self.assertEqual(sorted(p.name for p in (self.state / "rejected").rglob("*.md")),
                         ["a-2026-01-x-작업기록.md", "new.md", "s.md"])   # what the call wrote there is kept
        self.assertEqual((self.root / "wiki" / "entities" / "alpha.md").read_text("utf-8"), "changed\n")
        e = D.load_state(self.state)["digests"]["alpha|2026-01"]
        self.assertEqual((rep["digests_done"], rep["outcomes"], e["status"]), (1, {"error": 1}, "done"))
        self.assertEqual(self.go(dry=True)[0]["remaining"], 3)   # the bundle did not change: no loop

    def test_a_project_page_under_another_name_may_be_written_but_not_a_stub(self):
        ents = self.root / "wiki" / "entities"
        ents.mkdir()
        (ents / "알파-프로젝트.md").write_text("---\ntype: entity\ntags: [grpc-stubs]\n---\n", encoding="utf-8")
        (ents / "사람.md").write_text("---\ntype: entity\ntags: [stub]\n---\n", encoding="utf-8")
        self.put("a-2026-01-y-작업기록", worklog("alpha", "2026-01-05", "2026-01-06", related="[알파-프로젝트, 사람]"))
        rep, _ = self.go(Fake(touch=["wiki/entities/알파-프로젝트.md"]), project="alpha", month="2026-01")
        self.assertEqual((rep["digests_done"], rep["outcomes"]), (1, {"ok": 1}))
        gs, _ = D.groups(self.root)
        item = [("alpha", "2026-01", sorted(s for s, _ in gs[("alpha", "2026-01")]), "x", "n.md")]
        ok = D.writable(self.root, item)
        self.assertIn(ents / "알파-프로젝트.md", ok)
        self.assertNotIn(ents / "사람.md", ok)   # related, but a stub

    def test_colliding_names_get_distinct_pages(self):
        self.put("e-1-작업기록", worklog("a b", "2026-04-01", "2026-04-02", "e1"))
        self.put("e-2-작업기록", worklog("A-B", "2026-04-03", "2026-04-04", "e2"))
        names = D.bases(["a b", "A-B", "alpha"])
        self.assertEqual(names["alpha"], "alpha")
        self.assertNotEqual(names["a b"].casefold(), names["A-B"].casefold())
        rep, _ = self.go(month="2026-04")
        self.assertEqual((rep["digests_done"], len(list((self.root / "wiki" / "digests").glob("*.md")))), (2, 2))
        self.assertEqual(self.go(dry=True, month="2026-04")[0]["remaining"], 0)

    def test_a_page_written_just_before_is_not_taken_for_this_call(self):
        self.go(project="alpha", month="2026-03")                                # done, page written now
        self.put("c-2026-03-q-작업기록", worklog("alpha", "2026-03-01", "2026-03-04"))   # same stem, new content
        with mock.patch.object(D.R, "touched_lint", return_value={}):
            rep, _ = D.run(self.root, self.state, "alpha", "2026-03", 1, False, Noop())
        self.assertEqual((rep["digests_done"], D.load_state(self.state)["digests"]["alpha|2026-03"]["status"]),
                         (0, "pending"))

    def test_a_retry_takes_a_page_an_earlier_call_of_the_same_bundle_completed(self):
        rep, _ = self.go(Fake(index="# Index\n"), project="alpha", month="2026-03")   # page complete, index damaged
        e = D.load_state(self.state)["digests"]["alpha|2026-03"]
        self.assertEqual((rep["digests_done"], e["status"], "page_ns" in e), (0, "pending", True))
        with mock.patch.object(D.R, "touched_lint", return_value={}):          # the retry writes nothing
            rep, _ = D.run(self.root, self.state, "alpha", "2026-03", 1, False, Noop())
        self.assertEqual((rep["digests_done"], D.load_state(self.state)["digests"]["alpha|2026-03"]["status"]),
                         (1, "done"))

    def test_a_lost_page_restarts_its_parts(self):
        size = len((self.wl / "a-2026-01-x-작업기록.md").read_text("utf-8"))
        with mock.patch.object(D, "DIGEST_CHARS", size):
            self.go(project="alpha", month="2026-01")                            # both parts: done
            (self.root / "wiki" / "digests" / D.page_name("alpha", "2026-01")).unlink()
            f = Fake()
            rep, _ = self.go(f, project="alpha", month="2026-01")
        self.assertIn("This is part 1", f.prompts[0])
        self.assertEqual((len(f.prompts), rep["digests_done"]), (2, 1))

    def test_a_pack_waiting_before_a_large_one_goes_first(self):
        size = len((self.wl / "a-2026-01-x-작업기록.md").read_text("utf-8"))
        with mock.patch.object(D, "DIGEST_CHARS", size + 5):   # C:proj small; alpha 01 (two worklogs) large
            f = Fake()
            self.go(f, limit=2)
        self.assertIn("1. Project C:proj", f.prompts[0])
        self.assertIn("part 1 of", f.prompts[1])

    def test_a_run_commits_the_vault_before_its_calls_and_after_each(self):
        noop = Noop()
        self.go(dry=True)
        self.commit.assert_not_called()
        self.go(noop, limit=0)
        self.assertEqual([c[0][2] for c in self.commit.call_args_list], ["before a digest run"])
        self.commit.side_effect = RuntimeError("git")
        with self.assertRaises(RuntimeError):
            self.go(noop)
        self.assertEqual(noop.prompts, [])                                       # no call without a commit
        with mock.patch.object(D, "DIGEST_PAGES", 1):                            # four calls
            self.commit.side_effect = [None, None, RuntimeError("git")]
            f = Fake()
            with self.assertRaises(RuntimeError):
                self.go(f)
            self.assertEqual(len(f.prompts), 2)                                  # a failed commit ends the run
            self.assertEqual([e["status"] for e in D.load_state(self.state)["digests"].values()], ["done"] * 2)
            self.commit.reset_mock(side_effect=True)
            self.go(noop)
        self.assertEqual([c[0][2] for c in self.commit.call_args_list],
                         ["before a digest run", "after digest call 1", "after digest call 2"])

    def test_the_history_is_the_one_of_the_dev_ingest(self):
        """So a dev ingest call that was killed is undone before a digest run plans or commits: after that commit its
        damage would be the text to go back to."""
        self.commit.side_effect = self.commit_vault                              # the real one
        vault, state, ing = self.root / "dev-brain", self.root / "data-jobs" / "digest", self.root / "data-jobs" / "ing"
        vault.mkdir()
        (self.root / "wiki").rename(vault / "wiki")
        for p in (state, ing):
            p.mkdir(parents=True)
        wl = vault / "wiki" / "worklogs" / "c-2026-03-q-작업기록.md"
        before = wl.read_bytes()
        with mock.patch.object(D.R, "touched_lint", return_value={}):
            D.run(vault, state, None, None, 1, False, Fake())
            wl.write_bytes(b"cut")
            (ing / "call.json").write_text('{"batch": ["claudecode/p/s.md"], "part": null}', encoding="utf-8")
            self.assertEqual(D.run(vault, state, None, None, 1, True, Fake(), ing)[0]["skipped_worklogs"], 2)
            self.assertEqual(wl.read_bytes(), b"cut")                            # a dry run changes nothing
            rep, _ = D.run(vault, state, None, None, 1, False, Fake(), ing)
        self.assertEqual((wl.read_bytes(), rep["skipped_worklogs"], rep["remaining"]), (before, 1, 0))
        self.assertIn('"kind": "recover"', (ing / "run.log").read_text("utf-8"))
        out = subprocess.run(["git", f"--git-dir={state.parent / 'vault-history' / 'dev-brain.git'}", "log",
                              "--format=%s"], capture_output=True, check=True, creationflags=D.R.NO_WINDOW).stdout
        self.assertEqual(out.decode().splitlines(), ["after digest call 1", "before a digest run"])

    def test_main_dry_run_and_lock(self):
        args = ["--vault", str(self.root)]
        ing = self.root / "ingest-dev"
        with mock.patch.object(D, "STATE", self.state), mock.patch.object(D, "INGEST_STATE", ing):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(D.main(args + ["--dry-run"]), 0)
            self.assertEqual(json.loads(out.getvalue())["remaining"], 4)
            with D.R.locked(ing / "ingest.lock"), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(D, "run", side_effect=AssertionError("must not run")):
                self.assertEqual(D.main(args), 75)
            with contextlib.redirect_stdout(io.StringIO()) as out:                    # no settings of this vault
                self.assertEqual(D.main(args + ["--engine", "codex"]), 2)
            self.assertEqual(json.loads(out.getvalue())["reason"], "not-allowed")
            last = json.loads((self.state / "run.log").read_text("utf-8").splitlines()[-1])
            self.assertEqual((last["kind"], last["status"], last["engine"]), ("run", "refused", "codex"))
            self.commit.assert_not_called()
            self.assertFalse((self.state / "state.json").exists())
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                D.main(args + ["--month", "2026-13", "--dry-run"])

    def test_a_dry_run_that_fails_leaves_no_run_in_the_log(self):
        (self.state / "state.json").write_text("{", encoding="utf-8")
        ing = self.root / "ingest-dev"
        args = ["--vault", str(self.root), "--state", str(self.state)]
        with mock.patch.object(D, "INGEST_STATE", ing):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(D.main([*args, "--dry-run"]), 1)
            self.assertIn("JSONDecodeError", json.loads(out.getvalue())["traceback"])
            self.assertEqual(((self.state / "run.log").exists(), ing.exists()), (False, False))
            with mock.patch.object(D.engines, "open_session", return_value=Fake()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(D.main(args), 1)
        self.assertTrue((self.state / "run.log").exists())

    def test_main_takes_a_state_folder(self):
        own = self.root / "digest-own"
        ing = self.root / "ingest-dev"
        run = mock.Mock(return_value=({}, 0))                                   # no call: only where the state goes
        with mock.patch.object(D, "STATE", self.state), mock.patch.object(D, "INGEST_STATE", ing), \
                mock.patch.object(D.engines, "open_session", return_value=Fake()), \
                mock.patch.object(D, "run", run), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(D.main(["--vault", str(self.root), "--state", str(own)]), 0)
            self.assertEqual(run.call_args[0][1], own)
            self.assertTrue(own.is_dir())
            D.main(["--vault", str(self.root)])
            self.assertEqual(run.call_args[0][1], self.state)                   # default unchanged
            run.side_effect = RuntimeError("x")
            self.assertEqual(D.main(["--vault", str(self.root), "--state", str(own)]), 1)
        self.assertIn("RuntimeError", (own / "run.log").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
