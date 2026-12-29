import contextlib
import csv
import hashlib
import io
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import project_vaults as P  # noqa: E402
from lint_structural import lint  # noqa: E402


def h8(sid):
    return hashlib.sha256(sid.encode("utf-8")).hexdigest()[:8]


def src(sid, month="2026-01"):
    return f"claudecode/label, with [comma] ({h8(sid)})/{month}.md"   # commas and brackets: as real labels


def page(kind, title, body="", sources=(), **fm):
    head = [f"type: {kind}", f"title: {title}", "tags: []"] + [f"{k}: {v}" for k, v in fm.items()]
    if sources:
        head.append("sources: " + json.dumps(list(sources), ensure_ascii=False))
    return "---\n" + "\n".join(head) + "\n---\n# " + title + "\n\n" + body + "\n"


def git(*a):
    subprocess.run(["git", *a], check=True, capture_output=True)


def private(folder):
    """No other account gets in: nothing inherited on Windows, no bit for the group and the others elsewhere."""
    if os.name != "nt":
        return folder.stat().st_mode & 0o777 == 0o700
    return "(I)" not in subprocess.run(["icacls", str(folder)], capture_output=True, text=True).stdout


class ProjectVaultsTest(unittest.TestCase):
    """A synthetic dev-brain, fake repositories (git init) and a fake claudecode index."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        r = pathlib.Path(self.tmp.name).resolve()       # as git says it
        home, data = r / "home", r / "home" / "data"
        self.home, self.data = home, data
        self.db = data / "dev-brain"
        job = data / "jobs" / "project-vaults"
        patches = {"HOME": home, "DATA": data, "DB": self.db, "JOB": job, "INGEST_DEV": data / "jobs" / "ingest-dev",
                   "DIGEST": data / "jobs" / "digest", "INDEX": data / "index.sqlite",
                   "ATTIC": data / "_attic" / "trash", "TEMP": P.by_path(r"\\faketemp(\\|$)"),
                   "GENERIC": [home, home / "Downloads"]}
        for k, val in patches.items():
            p = mock.patch.object(P, k, val)
            p.start()
            self.addCleanup(p.stop)
        self.job = job
        # folders
        self.repoA, self.repoB = home / "repoA", home / "repoB"
        for d in (self.repoA, self.repoB, home / "pkg", home / "priv", home / "Dropbox" / "x",
                  home / ".claude" / "skills" / "s", data / "proj", home / "served" / "site"):
            d.mkdir(parents=True)
            git("init", "-q", str(d))
        (self.repoB / "src").mkdir()
        (home / "plain").mkdir()
        (home / "pkg" / "package.json").write_text('{"name": "x"}', "utf-8")
        (home / "priv" / "package.json").write_text('{"private": true}', "utf-8")
        (home / "wt").mkdir()
        (home / "wt" / ".git").write_text(f"gitdir: {self.repoA.as_posix()}/.git/worktrees/wt\n", "utf-8")
        (self.repoA / ".git" / "modules" / "sub").mkdir(parents=True)
        (self.repoA / "sub").mkdir()
        (self.repoA / "sub" / ".git").write_text("gitdir: ../.git/modules/sub\n", "utf-8")
        job.mkdir(parents=True)
        (job / "served.json").write_text(json.dumps([str(home / "served")]), "utf-8")
        (job / "moved.json").write_text(json.dumps({"moved": {str(home / "old" / "repoB"): str(self.repoB)},
                                                    "hold": [str(home / "kb")]}), "utf-8")
        # sessions
        self.cwd = {"a1": self.repoA, "a2": home / "wt", "a3": self.repoA / "sub", "b1": home / "old" / "repoB" / "src",
                    "b2": self.repoB, "pk": home / "pkg", "pv": home / "priv", "pl": home / "plain", "ge": home,
                    "dr": home / "Dropbox" / "x", "cl": home / ".claude" / "skills" / "s", "da": data / "proj",
                    "se": home / "served" / "site", "kb": home / "kb", "te": home / "faketemp" / "x",
                    "go": home / "gone", "ov": self.repoA}
        con = sqlite3.connect(data / "index.sqlite")
        con.execute("CREATE TABLE sessions(session_id TEXT PRIMARY KEY, label TEXT, project TEXT, n INT, first INT, "
                    "last INT)")
        con.executemany("INSERT INTO sessions VALUES(?,?,?,0,0,0)", [(s, "x", str(c)) for s, c in self.cwd.items()])
        con.commit()
        con.close()
        # the vault
        w = self.db / "wiki"
        for d in ("worklogs", "sources", "entities", "concepts", "digests"):
            (w / d).mkdir(parents=True)
        (self.db / "schema.md").write_text("# Wiki Schema (dev-brain)\n\n## Digests\n\nrules\n", "utf-8")
        (self.db / "purpose.md").write_text(
            "# Project Purpose\n\nIntro. 위키 소유자는 someone이고, X 계정 `someone.id`도 본인이다. 소스에서 두 이름은 "
            "[[person]] 한 사람으로 확정해 쓴다(\"guess\" no). Keep this.\n", "utf-8")
        (self.db / ".obsidian").mkdir()
        (self.db / ".obsidian" / "app.json").write_text("{}", "utf-8")
        (self.db / ".obsidian" / "workspace.json").write_text("{}", "utf-8")
        self.wl = {}
        for sid in self.cwd:
            proj = {"b1": "Beta_Proj", "go": "gamma", "te": "gamma"}.get(
                sid, "alpha" if sid in ("a1", "a2", "a3", "b2", "ov") else "misc")
            body = "[[alpha]] [[shared]] [[person]]" if proj == "alpha" else "[[shared]]" if proj == "misc" \
                else f"[[{P.key(proj)}]] [[shared]]"
            body += " [[gamma]]" if sid == "a1" else ""      # gamma goes to the attic: a stub answers the link
            self.put(f"worklogs/{proj}-{sid}-작업기록.md", page("worklog", sid, body, [src(sid)], project=proj,
                                                                 period_start="2026-01-02", period_end="2026-01-03"))
            self.put(f"sources/{sid}.md", page("source", sid, f"[[{proj}-{sid}-작업기록]]", [src(sid)]))
            self.wl[sid] = f"{proj}-{sid}-작업기록"
        # two sessions in one worklog: same target -> moves, two targets -> central
        self.put("worklogs/alpha-two-same-작업기록.md", page("worklog", "t1", "[[alpha]]", [src("a1"), src("a2", "2026-02")],
                                                           project="alpha", period_start="2026-01-05",
                                                           period_end="2026-01-06"))
        self.put("worklogs/alpha-two-split-작업기록.md", page("worklog", "t2", "[[alpha]]", [src("a1"), src("b1")],
                                                            project="alpha", period_start="2026-01-05",
                                                            period_end="2026-01-06"))
        self.put("entities/alpha.md", page("entity", "alpha", "## 월간 작업요약\n- [[alpha-2026-01-월간-작업요약|2026-01]]"))
        self.put("entities/beta-proj.md", page("entity", "beta", "[[shared]]"))   # project Beta_Proj, kebab name
        self.put("entities/gamma.md", page("entity", "gamma", "x"))
        self.put("entities/shared.md", page("entity", "shared", "[[alpha]] [[beta-proj]]"))
        self.put("entities/person.md", "---\ntype: entity\ntitle: person\ntags: [stub]\n---\n# person\n\n[open]"
                                       "(obsidian://open?vault=second-brain&file=wiki%2Fentities%2Fperson)\n")
        self.put("concepts/c.md", page("concept", "c", f"[[{self.wl['a1']}]] [[{self.wl['go']}]] [[shared]]"))
        alpha = sorted(s for s in self.wl.values() if s.startswith("alpha")) + ["alpha-two-same-작업기록",
                                                                               "alpha-two-split-작업기록"]
        self.put("digests/alpha-2026-01-월간-작업요약.md", page(
            "digest", "alpha 2026-01", "\n".join(f"- [[{s}]]" for s in alpha),
            [f"worklogs/{s}.md" for s in alpha], project="alpha", month="2026-01"))
        for pr, sids in (("Beta_Proj", ("b1",)), ("gamma", ("go", "te"))):
            self.put(f"digests/{pr}-2026-01-월간-작업요약.md", page(
                "digest", f"{pr} 2026-01", "\n".join(f"- [[{self.wl[s]}]]" for s in sids),
                [f"worklogs/{self.wl[s]}.md" for s in sids], project=pr, month="2026-01"))
        idx = ["# Index", "", "## Worklogs"] + [f"- [[{s}]] — x" for s in sorted(self.wl.values())] + \
              ["", "## Entities", "- [[alpha]] — x", "- [[shared]] — x", "", "## Digests",
               "- [[alpha-2026-01-월간-작업요약]] — x", ""]
        self.put("index.md", "\n".join(idx))
        self.put("log.md", f"# Log\n\n## [2026-01-03] ingest | a\n\n- [[{self.wl['a1']}]] [[a1]]\n\n"
                           f"## [2026-01-04] ingest | mixed\n\n- [[{self.wl['a1']}]] [[shared]]\n")
        self.put("overview.md", "# Overview\n")
        # the oversize source of session ov: 1 of 3 parts done
        (data / "jobs" / "ingest-dev").mkdir(parents=True)
        P.R.save_state(data / "jobs" / "ingest-dev", {"v": 1, "files": {
            src("ov"): {"sha256": "x", "status": "oversize", "parts_total": 3, "parts_done": 1},
            src("a1"): {"sha256": "y", "status": "done", "parts_total": 2, "parts_done": 2}}})
        # the digests are done centrally
        (data / "jobs" / "digest").mkdir(parents=True)
        gs, _ = P.D.groups(self.db)
        P.R.save_state(data / "jobs" / "digest", {"v": 1, "digests": {
            f"{pr}|{mo}": {"sha256": P.D.bundle(rows), "status": "done"} for (pr, mo), rows in gs.items()}})

    def put(self, rel, text):
        p = self.db / "wiki" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))

    def main(self, *a):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = P.main(list(a))
        return rc, json.loads(out.getvalue())

    def tree(self, root):
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
                and ".git" not in p.relative_to(root).parts}

    def vault(self, repo):
        return repo / ".dev-brain" / "wiki"

    # ---------- targets ----------

    def test_targets_follow_the_rules(self):
        rules = json.loads((self.job / "moved.json").read_text("utf-8"))
        got = {s: P.classify([str(c)], rules, {})[str(c)] for s, c in self.cwd.items()}
        A, B = P.pid(self.repoA), P.pid(self.repoB)
        self.assertEqual({s: (t[0], t[2]) for s, t in got.items()}, {
            "a1": (A, "repo"), "a2": (A, "repo"), "a3": (A, "repo"), "b1": (B, "repo"), "b2": (B, "repo"),
            "ov": (A, "repo"), "pk": ("central", "package"), "pv": (P.pid(self.home / "priv"), "repo"),
            "pl": ("central", "nonrepo"), "ge": ("central", "generic"), "dr": ("central", "cloud"),
            "cl": ("central", "claude-home"), "da": ("central", "data"), "se": ("central", "served"),
            "kb": ("central", "hold"), "te": ("attic", "temp"), "go": ("attic", "missing")})
        self.assertTrue(got["b1"][3])   # through the moved-folder table
        # a gone orca workspace or worktree folder: the one known repo of that name
        orca = str(self.home / "orca" / "workspaces" / "repoA" / "feature")
        wt = str(self.home / "x" / "repoB" / ".claude" / "worktrees" / "y")
        got = P.classify([orca, wt, str(self.repoA), str(self.repoB)], rules, {})
        self.assertEqual((got[orca][0], got[wt][0]), (A, B))
        # the registry is the reference: a recorded decision is not recomputed
        reg = {"targets": {"zz": {"folder": str(self.repoB), "aliases": [str(self.repoA)]}},
               "fixed": {str(self.home / "plain"): "attic"}}
        got = P.classify([str(self.repoA), str(self.home / "plain")], rules, reg)
        self.assertEqual((got[str(self.repoA)][0], got[str(self.home / "plain")][0]), ("zz", "attic"))
        # a checkout of the raw layer is central whatever its folder is called
        raw = self.home / "another name"
        (raw / "tools" / "agent_templates" / "skills" / "llm-wiki-raw-layer").mkdir(parents=True)
        git("init", "-q", str(raw))
        self.assertEqual(P.target(str(raw / "tools"), set(), rules, {})[:3], ("central", None, "data"))
        # a Docker build context (Dockerfile* within depth 4, outside node_modules etc.) is central unless
        # its root .dockerignore lists .dev-brain
        dock = self.home / "dock"
        (dock / "node_modules" / "x").mkdir(parents=True)
        git("init", "-q", str(dock))
        (dock / "node_modules" / "x" / "Dockerfile").write_text("", "utf-8")
        (dock / "a" / "b" / "c" / "d").mkdir(parents=True)
        (dock / "a" / "b" / "c" / "d" / "Dockerfile").write_text("", "utf-8")       # depth 5
        self.assertEqual(P.target(str(dock), set(), rules, {})[2], "repo")
        (dock / "a" / "b" / "c" / "Dockerfile.dev").write_text("", "utf-8")         # depth 4
        self.assertEqual(P.target(str(dock), set(), rules, {})[:3], ("central", None, "docker"))
        (dock / ".dockerignore").write_text("node_modules\n/.dev-brain/\n", "utf-8")
        self.assertEqual(P.target(str(dock), set(), rules, {})[2], "repo")

    def move_repo_a(self):
        """repoA in another folder, its worktree repaired (git worktree repair) and the registry corrected by hand."""
        new = self.home / "work" / "repoA"
        new.parent.mkdir()
        self.repoA.rename(new)
        (self.home / "wt" / ".git").write_text(f"gitdir: {new.as_posix()}/.git/worktrees/wt\n", "utf-8")
        reg = json.loads((self.job / "registry.json").read_text("utf-8"))
        reg["targets"][P.pid(self.repoA)]["folder"] = str(new)
        (self.job / "registry.json").write_text(json.dumps(reg), "utf-8")
        return new

    def test_a_folder_table_that_does_not_parse_stops_a_plan_and_no_hook(self):
        self.main("apply")
        (self.job / "served.json").write_text("[", "utf-8")
        run = subprocess.run([sys.executable, "-s", "-B", P.__file__, "hook"], input="{}", text=True,
                             capture_output=True, env={**os.environ, "USERPROFILE": str(self.elsewhere())})
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", ""))
        with self.assertRaises(ValueError):
            P.excluded(self.repoA, self.repoA, [])

    def elsewhere(self):
        """A home folder whose served.json does not parse."""
        job = self.home / "other" / "llm-wiki-data" / "jobs" / "project-vaults"
        job.mkdir(parents=True)
        (job / "served.json").write_text("[", "utf-8")
        return self.home / "other"

    def test_no_table_of_moved_folders_is_an_empty_one(self):
        (self.job / "moved.json").unlink()
        self.assertEqual(self.main("apply")[0], 0)
        self.assertTrue((self.repoA / ".dev-brain").is_dir())

    def test_a_tag_that_only_holds_the_word_is_no_stub(self):
        self.put("concepts/rpc.md", page("concept", "rpc").replace("tags: []", "tags: [grpc-stubs]"))
        self.put("concepts/moved.md", page("concept", "moved").replace("tags: []", "tags: [stub]"))
        v = P.Vault(self.db)
        self.assertEqual([v.is_stub(f"concepts/{x}.md") for x in ("rpc", "moved")], [False, True])
        self.assertEqual([P.is_stub_file(self.db / "wiki" / f"concepts/{x}.md") for x in ("rpc", "moved")], [False, True])

    @unittest.skipUnless(os.name == "nt", "Windows refuses to replace an open file")
    def test_a_page_that_the_viewer_reads_is_still_written(self):
        p = self.home / "page.md"
        P.write(p, "old")
        with open(p, "rb"):
            P.write(p, "new")
        self.assertEqual(p.read_text("utf-8"), "new")

    @unittest.skipUnless(os.name == "nt", "Windows refuses to delete an open file")
    def test_a_move_waits_for_the_viewer_to_let_go_of_a_page(self):
        page = open(self.db / "wiki" / f"worklogs/{self.wl['a1']}.md", "rb")
        unlink, tries = pathlib.Path.unlink, []

        def let_go(p, *a, **kw):
            if p.name == pathlib.Path(page.name).name:
                tries.append(p)
                if len(tries) == 3:
                    page.close()
            return unlink(p, *a, **kw)
        self.addCleanup(page.close)
        with mock.patch.object(pathlib.Path, "unlink", let_go):
            self.assertEqual(self.main("apply")[0], 0)
        self.assertEqual(len(tries), 3)

    def test_a_moved_repository_keeps_its_id(self):
        A = P.pid(self.repoA)
        self.vault(self.repoA).mkdir(parents=True)
        (self.vault(self.repoA) / "index.md").write_text("# Index\n", "utf-8")
        (self.job / "registry.json").write_text(json.dumps(
            {"targets": {A: {"folder": str(self.repoA), "aliases": [str(self.repoA)]}}}), "utf-8")
        new = self.move_repo_a()
        (new / "src").mkdir()
        rules, reg = [json.loads((self.job / f).read_text("utf-8")) for f in ("moved.json", "registry.json")]
        cwds = [str(c) for c in (new, new / "src", new / "sub", self.home / "wt", str(new).upper(), self.repoA)]
        got = P.classify(cwds + [str(self.repoB / "src")], rules, reg)
        self.assertEqual([got[c][0] for c in cwds], [A] * 6)   # also a submodule, a worktree, the old folder
        self.assertEqual(got[str(self.repoB / "src")][0], P.pid(self.repoB))     # no target names it
        for c in cwds[:5]:
            self.assertIn(f"{new / '.dev-brain'} ", P.announce(c), c)
        self.assertEqual(P.announce(str(self.repoB)), "")
        (self.repoA / ".git").mkdir(parents=True)                       # another repository at the old path
        self.assertNotIn(P.id_of(self.repoA, reg["targets"]), reg["targets"])
        self.assertEqual(P.announce(str(self.repoA)), "")

    # ---------- plan ----------

    def test_plan_writes_only_its_report(self):
        before = self.tree(self.data)
        rc, rep = self.main("plan")
        after = self.tree(self.data)
        self.assertEqual(rc, 0)
        self.assertEqual(set(after) - set(before), {"jobs/project-vaults/plan-run.json"})
        self.assertEqual({k: after[k] for k in before}, before)
        self.assertNotIn(self.wl["a1"], json.dumps(rep, ensure_ascii=False))     # counts and folders only
        g = rep["gate"]
        self.assertEqual((g["worklogs"], g["digests"]), (19, 3))
        self.assertEqual(sum(g["worklogs_by_place"].values()), 19)
        self.assertEqual(g["worklogs_by_place"], {"vault": 7, "central": 10, "attic": 2})   # priv: private package
        self.assertEqual(rep["counts"]["held_oversize_worklogs"], 1)
        self.assertEqual(rep["counts"]["split_sessions_worklogs"], 1)
        self.assertEqual((rep["counts"]["digests_split"], rep["counts"]["digests_to_write_again"]), (1, 2))
        self.assertEqual(rep["counts"]["unmapped_h8"], 0)
        # Beta_Proj finds entities/beta-proj.md by key; misc has no entity page
        self.assertEqual((rep["counts"]["entity_by_key"], rep["counts"]["entity_key_none"],
                          rep["counts"]["projects_with_entity"]), (3, 1, 3))
        self.put("entities/gamma_.md", page("entity", "gamma_", "[[shared]]"))   # same key as gamma: ambiguous
        n = self.main("plan")[1]["counts"]
        self.assertEqual((n["entity_by_key"], n["entity_key_ambiguous"], n["entity_by_name_fallback"],
                          n["projects_with_entity"]), (2, 1, 1, 3))           # gamma falls back to its file name
        self.assertEqual(rep["central"]["dangling_links"], 0)
        self.assertFalse(any(t.get("dangling_links") for t in rep["targets"].values()))

    # ---------- apply ----------

    def test_apply_moves_bytes_and_builds_the_vaults(self):
        before = {rel: (self.db / "wiki" / rel).read_bytes() for rel in
                  [p.relative_to(self.db / "wiki").as_posix() for p in (self.db / "wiki").rglob("*.md")]}
        rc, rep = self.main("apply")
        self.assertEqual(rc, 0, rep)
        A, B = self.vault(self.repoA), self.vault(self.repoB)
        # pages, byte for byte
        for s in ("a1", "a2", "a3", "b2"):
            self.assertEqual((A if s != "b2" else B).joinpath(f"worklogs/{self.wl[s]}.md").read_bytes(),
                             before[f"worklogs/{self.wl[s]}.md"])
            self.assertEqual((self.db / "wiki" / f"worklogs/{self.wl[s]}.md").exists(), s == "a1")   # a1: a stub
            self.assertTrue(((A if s != "b2" else B) / f"sources/{s}.md").exists())
        self.assertEqual((B / f"worklogs/{self.wl['b1']}.md").read_bytes(), before[f"worklogs/{self.wl['b1']}.md"])
        self.assertTrue((A / "worklogs/alpha-two-same-작업기록.md").exists())
        for kept in ("worklogs/alpha-two-split-작업기록.md", f"worklogs/{self.wl['ov']}.md", "sources/ov.md",
                     f"worklogs/{self.wl['go']}.md", f"worklogs/{self.wl['pk']}.md", "entities/shared.md"):
            self.assertTrue((self.db / "wiki" / kept).exists(), kept)          # central (attic waits for --attic)
        # the project entity goes where most of its worklogs go; digests follow their worklogs
        self.assertEqual((A / "entities/alpha.md").read_bytes(), before["entities/alpha.md"])
        self.assertEqual((B / "entities/beta-proj.md").read_bytes(), before["entities/beta-proj.md"])
        self.assertTrue((A / "digests/alpha-2026-01-월간-작업요약.md").exists())
        self.assertTrue((B / "digests/Beta_Proj-2026-01-월간-작업요약.md").exists())
        # stubs: central entity in a vault (vault=), a second-brain stub copied, another vault's page (path=)
        self.assertIn("tags: [stub]", (A / "entities/shared.md").read_text("utf-8"))
        self.assertIn("vault=dev-brain&file=wiki%2Fentities%2Fshared", (A / "entities/shared.md").read_text("utf-8"))
        self.assertEqual((A / "entities/person.md").read_bytes(), before["entities/person.md"])
        self.assertIn("obsidian://open?path=", (B / "entities/alpha.md").read_text("utf-8"))
        # central stubs: a moved page a remaining page links to, and a moved project entity
        for rel in (f"worklogs/{self.wl['a1']}.md", "entities/alpha.md", "entities/beta-proj.md"):
            t = (self.db / "wiki" / rel).read_text("utf-8")
            self.assertIn("tags: [stub]", t)
            self.assertIn("obsidian://open?path=", t)
        # index lines and log entries
        ai = (A / "index.md").read_text("utf-8")
        self.assertIn(f"[[{self.wl['a1']}]]", ai)
        self.assertIn("## Digests", ai)
        ci = (self.db / "wiki" / "index.md").read_text("utf-8")
        self.assertNotIn(f"[[{self.wl['a2']}]]", ci)
        self.assertIn(f"[[{self.wl['pk']}]]", ci)
        al, cl = (A / "log.md").read_text("utf-8"), (self.db / "wiki" / "log.md").read_text("utf-8")
        self.assertIn("ingest | a\n", al)
        self.assertIn("relocate", al)
        self.assertIn("ingest | mixed", cl)
        self.assertNotIn(f"[[{self.wl['a1']}]]", cl)                             # plain text in a mixed entry
        self.assertIn("relocate", cl)
        # the vault folder
        vd = self.repoA / ".dev-brain"
        self.assertEqual((vd / ".npmignore").read_text("utf-8"), "*\n")
        self.assertTrue((vd / ".git").is_dir())
        self.assertIn("## Digests\n\nrules", (vd / "schema.md").read_text("utf-8"))
        self.assertIn("## Project vault", (vd / "schema.md").read_text("utf-8"))
        self.assertEqual(sorted(p.name for p in (vd / ".obsidian").iterdir()), ["app.json"])
        self.assertFalse((vd / "raw").exists())
        self.assertEqual((self.repoA / ".git" / "info" / "exclude").read_text("utf-8").count(".dev-brain/"), 1)
        self.assertTrue(private(vd))
        st = subprocess.run(["git", "-C", str(self.repoA), "status", "--porcelain"], capture_output=True,
                            text=True).stdout
        self.assertNotIn(".dev-brain", st)
        for d in ("pkg", "plain", "served/site", "Dropbox/x", ".claude/skills/s", "data/proj"):
            self.assertFalse((self.home / d / ".dev-brain").exists(), d)
        self.assertTrue((self.home / "priv" / ".dev-brain").exists())             # "private": true is allowed
        # registry, manifest, digest states
        reg = json.loads((self.job / "registry.json").read_text("utf-8"))
        self.assertEqual(set(reg["targets"]), {P.pid(self.repoA), P.pid(self.repoB), P.pid(self.home / "priv")})
        self.assertEqual(sorted(reg["targets"][P.pid(self.repoA)]["aliases"]),
                         sorted(str(self.cwd[s]) for s in ("a1", "a2", "a3")))
        self.assertEqual(reg["fixed"][str(self.home / "gone")], "attic")
        self.assertEqual(reg["entities"]["entities/alpha.md"], P.pid(self.repoA))
        man = json.loads(pathlib.Path(rep["done"]["manifest"]).read_text("utf-8"))
        for m in man["moves"]:
            self.assertEqual(hashlib.sha256(pathlib.Path(m["to"]).read_bytes()).hexdigest(), m["sha256"])

        def remaining(root, state):
            return P.D.run(root, state, None, None, 9, True, P.D.engines.Session("", ""))[0]["remaining"]
        self.assertEqual(remaining(self.repoA / ".dev-brain", P.DIGEST / P.pid(self.repoA)), 0)
        # beta's digest moved with all its worklogs; alpha 2026-01 in repoB and central is written again (counted 2)
        self.assertEqual(remaining(self.repoB / ".dev-brain", P.DIGEST / P.pid(self.repoB)), 1)
        self.assertEqual(remaining(self.db, P.DIGEST), 2)     # alpha (split) and misc (never written)
        # broken links: the count apply (and plan) gave
        got = {repo: sum(f["type"] == "broken-link" for f in lint(repo / ".dev-brain")["findings"])
               for repo in (self.repoA, self.repoB)}
        self.assertEqual(got, {repo: rep["targets"][f"{repo} [{P.pid(repo)}]"].get("dangling_links", 0)
                               for repo in (self.repoA, self.repoB)})
        self.assertEqual(got[self.repoA], 0)
        gs = (A / "entities/gamma.md").read_text("utf-8")                      # attic page: a stub with its place
        self.assertIn("tags: [stub]", gs)
        self.assertIn("_attic", gs)
        self.assertIn("obsidian://open?path=", gs)
        pu = (self.repoA / ".dev-brain" / "purpose.md").read_text("utf-8")
        self.assertNotIn("someone", pu)
        self.assertNotIn("두 이름", pu)
        self.assertIn("Intro. 위키 소유자는 [[person]]이고, 소스에서 소유자를 가리키는 이름은 모두 이 한 페이지 링크로 "
                      "쓴다(\"guess\" no). Keep this.", pu)
        self.assertIn("someone.id", (self.db / "purpose.md").read_text("utf-8"))
        if os.name == "nt":      # the owner keeps full control (the account by its SID, not the environment)
            name = next(csv.reader([subprocess.run([str(P.WHOAMI), "/user", "/fo", "csv", "/nh"], capture_output=True,
                                                   text=True).stdout.strip()]))[0]
            acl = subprocess.run(["icacls", str(vd)], capture_output=True, text=True).stdout
            self.assertIn(f"{name}:(OI)(CI)(F)".casefold(), acl.casefold())

    def test_apply_twice_changes_nothing_and_attic_comes_last(self):
        self.main("apply")
        snap = (self.tree(self.data), self.tree(self.repoA / ".dev-brain"), self.tree(self.repoB / ".dev-brain"))
        rc, rep = self.main("apply")
        self.assertEqual((rc, rep.get("done")), (0, None))
        snap2 = (self.tree(self.data), self.tree(self.repoA / ".dev-brain"), self.tree(self.repoB / ".dev-brain"))
        self.assertEqual(snap[1:], snap2[1:])
        self.assertEqual({k: v for k, v in snap2[0].items() if "registry" not in k},
                         {k: v for k, v in snap[0].items() if "registry" not in k})
        rc, rep = self.main("apply", "--attic")
        self.assertEqual(rep["done"]["moved"], 6)   # te, go: worklog + source each; gamma entity and digest
        trash = P.ATTIC / "wiki"
        for rel in (f"worklogs/{self.wl['go']}.md", f"worklogs/{self.wl['te']}.md", "entities/gamma.md",
                    "digests/gamma-2026-01-월간-작업요약.md"):
            self.assertTrue((trash / rel).exists(), rel)
            c = self.db / "wiki" / rel
            self.assertTrue(not c.exists() or "tags: [stub]" in c.read_text("utf-8"), rel)   # gone, or a stub
        self.assertTrue((trash / "index.md").exists())
        c = (self.db / "wiki" / f"worklogs/{self.wl['go']}.md").read_text("utf-8")   # concept c links it
        self.assertIn("tags: [stub]", c)
        self.assertIn("_attic", c)
        self.assertNotRegex(c, r"\d{4}-\d\d-\d\d")   # the day of the move is in log.md
        self.assertEqual(rep["central"]["dangling_links"], 0)
        self.assertEqual(sum(f["type"] == "broken-link" for f in lint(self.db)["findings"]), 0)

    def test_a_session_in_a_moved_repository_joins_its_target(self):
        self.main("apply")
        self.main("mirror")
        A = P.pid(self.repoA)
        before = json.loads((self.job / "registry.json").read_text("utf-8"))["targets"]
        new = self.move_repo_a()
        (new / "src").mkdir()
        con = sqlite3.connect(P.INDEX)
        con.execute("INSERT INTO sessions VALUES('new','x',?,0,0,0)", (str(new / "src"),))
        con.commit()
        con.close()
        late = "worklogs/alpha-late-작업기록.md"
        self.put(late, page("worklog", "late", "[[alpha]]", [src("new")], project="alpha", period_start="2026-03-01",
                            period_end="2026-03-01"))
        rc, rep = self.main("apply")
        self.assertEqual((rc, rep["warnings"], rep["registry_targets"]), (0, {}, len(before)))
        self.assertTrue((self.vault(new) / late).exists())
        after = json.loads((self.job / "registry.json").read_text("utf-8"))["targets"]
        self.assertEqual(set(after), set(before))
        self.assertEqual(after[A]["aliases"], sorted(before[A]["aliases"] + [str(new / "src")]))
        self.main("mirror")
        self.assertTrue((self.job / "mirror" / A / "wiki" / late).exists())

    def test_only_one_target_then_the_rest(self):
        B = P.pid(self.repoB)
        rc, rep = self.main("apply", "--only", B)
        self.assertEqual(rc, 0)
        self.assertTrue((self.repoB / ".dev-brain").exists())
        self.assertFalse((self.repoA / ".dev-brain").exists())
        self.assertIn("obsidian://open?path=", (self.vault(self.repoB) / "entities/alpha.md").read_text("utf-8"))
        rc, rep = self.main("apply")
        self.assertTrue((self.vault(self.repoA) / "entities/alpha.md").exists())
        self.assertEqual(sum(f["type"] == "broken-link" for f in lint(self.repoB / ".dev-brain")["findings"]), 0)

    def test_a_gone_target_folder_is_skipped_with_a_warning(self):
        self.main("apply")
        new = "worklogs/beta-late-작업기록.md"
        self.put(new, page("worklog", "late", "[[beta-proj]]", [src("b2", "2026-03")], project="Beta_Proj",
                           period_start="2026-03-01", period_end="2026-03-01"))
        (self.repoB / ".dev-brain").rename(self.home / "moved-away")
        self.repoB.rename(self.home / "repoB-gone")
        rc, rep = self.main("apply")
        self.assertEqual(rep["warnings"]["target_folder_gone_pages"], 1)
        self.assertTrue((self.db / "wiki" / new).exists())

    def test_a_page_the_vault_already_has_stays_central(self):
        self.main("apply")
        again = f"worklogs/{self.wl['a1']}.md"
        (self.db / "wiki" / again).unlink()      # central stub of the moved page
        self.put(again, page("worklog", "re-ingested", "[[alpha]]", [src("a1")], project="alpha",
                             period_start="2026-01-02", period_end="2026-01-03"))
        rc, rep = self.main("apply")
        self.assertEqual((rc, rep["counts"]["stem_collisions"], rep["warnings"]["stem_collisions"]), (1, 1, 1))
        self.assertTrue((self.db / "wiki" / again).exists())

    def test_a_held_page_replaces_its_stub_in_the_vault(self):
        self.main("apply")
        held = f"worklogs/{self.wl['ov']}.md"
        before = (self.db / "wiki" / held).read_bytes()
        self.assertIn("tags: [stub]", (self.vault(self.repoA) / held).read_text("utf-8"))   # the alpha digest links it
        P.R.save_state(P.INGEST_DEV, {"v": 1, "files": {
            src("ov"): {"sha256": "x", "status": "done", "parts_total": 3, "parts_done": 3}}})
        rc, rep = self.main("apply")
        self.assertEqual((rc, rep["counts"].get("stem_collisions", 0), rep["warnings"]), (0, 0, {}))
        self.assertEqual((self.vault(self.repoA) / held).read_bytes(), before)

    def test_a_digest_follows_once_its_worklogs_are_central_stubs(self):
        sids = ("a2", "a3", "b2", "pk")   # A 2, B 1, central 1
        self.put("digests/delta-2026-01-월간-작업요약.md", page(
            "digest", "delta", "\n".join(f"- [[{self.wl[s]}]]" for s in sids),
            [f"worklogs/{self.wl[s]}.md" for s in sids], project="delta", month="2026-01"))
        rel = "digests/delta-2026-01-월간-작업요약.md"
        self.main("apply", "--only", P.pid(self.repoB))   # b2 moves, a central stub answers the digest's link
        self.assertIn("tags: [stub]", (self.db / "wiki" / f"worklogs/{self.wl['b2']}.md").read_text("utf-8"))
        self.assertNotIn("tags: [stub]", (self.db / "wiki" / rel).read_text("utf-8"))
        self.main("apply")
        self.assertNotIn("tags: [stub]", (self.vault(self.repoA) / rel).read_text("utf-8"))   # not central 2 : A 2

    def test_a_deleted_vault_is_not_made_again(self):
        self.main("apply")
        self.main("mirror")
        m = self.job / "mirror" / P.pid(self.repoA) / "wiki" / "index.md"
        before = m.read_bytes()
        (self.repoA / ".dev-brain").rename(self.home / "vault-away")
        new = "worklogs/alpha-late-작업기록.md"
        self.put(new, page("worklog", "late", "[[alpha]]", [src("a1", "2026-03")], project="alpha",
                           period_start="2026-03-01", period_end="2026-03-01"))
        rc, rep = self.main("apply")
        self.assertEqual((rc, rep["warnings"].get("vault_gone")), (1, 1))
        self.assertFalse((self.repoA / ".dev-brain").exists())
        self.assertTrue((self.db / "wiki" / new).exists())
        rc, rep = self.main("mirror")
        self.assertEqual((rc, rep["vault_gone"], m.read_bytes()), (1, 1, before))

    def test_an_unprotected_vault_gets_nothing_until_repaired(self):
        real, close = subprocess.run, P.close

        def icacls_fails_for_a(cmd, *a, **k):
            if cmd[0] == "icacls" and str(self.repoA) in cmd[1]:
                return subprocess.CompletedProcess(cmd, 5, b"", b"")
            return real(cmd, *a, **k)
        fails = mock.patch.object(P.subprocess, "run", icacls_fails_for_a) if os.name == "nt" else \
            mock.patch.object(P, "close", lambda vd: vd.parent != self.repoA and close(vd))
        with fails:
            rc, rep = self.main("apply")
        self.assertEqual(rc, 1)
        self.assertEqual(list(rep["unprotected"].values()), [["acl"]])
        self.assertGreater(rep["warnings"]["vault_unprotected_pages"], 0)
        self.assertTrue((self.db / "wiki" / f"worklogs/{self.wl['a2']}.md").exists())         # stayed central
        self.assertTrue((self.vault(self.repoB) / f"worklogs/{self.wl['b2']}.md").exists())  # the others went on
        self.assertNotIn(P.pid(self.repoA), json.loads((self.job / "registry.json").read_text("utf-8"))["targets"])
        # the next run repairs what is missing (here also a deleted exclude line and .npmignore), then moves
        vd = self.repoA / ".dev-brain"
        (self.repoA / ".git" / "info" / "exclude").write_text("# x\n", "utf-8")
        (vd / ".npmignore").unlink()
        rc, rep = self.main("apply")
        self.assertEqual((rc, rep.get("unprotected"), rep["warnings"]), (0, None, {}))
        self.assertTrue((self.vault(self.repoA) / f"worklogs/{self.wl['a2']}.md").exists())
        self.assertEqual(P.make_vault(self.repoA, P.pid(self.repoA), "d"), [])
        self.assertTrue(private(vd))
        st = subprocess.run(["git", "-C", str(self.repoA), "status", "--porcelain"], capture_output=True, text=True)
        self.assertNotIn(".dev-brain", st.stdout)

    def crash_then_resume(self, patcher):
        listed = (self.db / "wiki" / "index.md").read_text("utf-8")
        with patcher, self.assertRaises(OSError):
            self.main("apply")
        rc, rep = self.main("apply")
        self.assertEqual((rc, rep["warnings"]), (0, {}))
        self.assertGreater(rep["resumed"], 0)
        self.assertEqual(sum(f["type"] == "broken-link" for f in lint(self.db)["findings"]), 0)
        ci = (self.db / "wiki" / "index.md").read_text("utf-8")
        for repo in (self.repoA, self.repoB):
            self.assertEqual(sum(f["type"] == "broken-link" for f in lint(repo / ".dev-brain")["findings"]), 0)
            w = self.vault(repo)
            vi = (w / "index.md").read_text("utf-8")
            for p in (w / "worklogs").glob("*.md"):
                if "tags: [stub]" not in p.read_text("utf-8") and f"[[{p.stem}]]" in listed:
                    self.assertEqual(vi.count(f"[[{p.stem}]]"), 1, p.stem)   # its index line, once
                    self.assertNotIn(f"[[{p.stem}]]", ci)
        man = json.loads(pathlib.Path(rep["done"]["manifest"]).read_text("utf-8"))
        self.assertTrue(man["complete"])

    def test_a_page_another_program_reads_does_not_stop_a_move(self):
        """Windows does not replace a file that is open, as the viewer opens a page to show it."""
        index = self.db / "wiki" / "index.md"
        with open(index, "rb"), mock.patch.object(P.R.time, "sleep"):
            rc, rep = self.main("apply")
        self.assertEqual((rc, rep["warnings"]), (0, {}))
        self.assertNotIn(f"[[{self.wl['a2']}]]", index.read_text("utf-8"))
        self.assertEqual([p.name for p in self.db.rglob("*") if p.name.endswith("tmp")], [])

    def test_a_crash_after_some_copies_is_finished_by_the_next_run(self):
        real, n = P.shutil.copy2, [0]

        def flaky(a, b, *x, **k):
            if pathlib.Path(a).is_relative_to(self.db / "wiki"):
                n[0] += 1
                if n[0] == 4:
                    raise OSError("simulated")
            return real(a, b, *x, **k)
        self.crash_then_resume(mock.patch.object(P.shutil, "copy2", flaky))

    def test_a_crash_before_the_index_is_finished_by_the_next_run(self):
        self.crash_then_resume(mock.patch.object(P, "merge_index", side_effect=OSError("simulated")))

    def test_the_lock_and_mirror(self):
        with P.R.locked(P.INGEST_DEV / "ingest.lock"):
            rc, rep = self.main("apply")
        self.assertEqual((rc, rep["status"]), (75, "busy"))
        self.main("apply")
        rc, rep = self.main("mirror")
        self.assertEqual((rc, rep["vaults"], rep["copied"], rep.get("gone_from_vault", 0)), (0, 3, rep["files"], 0))
        rc, rep = self.main("mirror")
        self.assertEqual((rc, rep.get("copied", 0)), (0, 0))                     # only changed files
        (self.vault(self.repoA) / f"worklogs/{self.wl['a1']}.md").unlink()
        rc, rep = self.main("mirror")
        self.assertEqual((rc, rep["gone_from_vault"]), (1, 1))
        self.assertTrue((self.job / "mirror" / P.pid(self.repoA) / "wiki" / f"worklogs/{self.wl['a1']}.md").exists())

    def hook(self, cwd):
        stdin = mock.Mock(isatty=lambda: False, buffer=io.BytesIO(json.dumps({"cwd": str(cwd)},
                                                                             ensure_ascii=False).encode("utf-8")))
        with mock.patch.object(P.sys, "stdin", stdin), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(P.main(["hook"]), 0)
        return out.getvalue()

    def test_the_hook_names_the_vault_of_a_registered_repository_only(self):
        self.assertEqual(self.hook(self.repoA), "")                              # no registry yet: silent, exit 0
        self.main("apply")
        kor = self.repoB / "한글 폴더"
        kor.mkdir()
        for cwd, repo in ((self.repoA, self.repoA), (self.home / "wt", self.repoA), (self.repoA / "sub", self.repoA),
                          (kor, self.repoB)):                                    # itself, worktree, submodule, subfolder
            out = self.hook(cwd)
            self.assertTrue(out.isascii())
            ctx = json.loads(out)["hookSpecificOutput"]
            self.assertEqual(ctx["hookEventName"], "SessionStart")
            self.assertIn(str(repo / ".dev-brain") + " ", ctx["additionalContext"])
        for cwd in (self.home / "pkg", self.home / "plain", self.repoA / ".dev-brain", self.home / "nowhere"):
            self.assertEqual(self.hook(cwd), "", cwd)                            # excluded, no repo, the vault itself
        (self.repoA / ".dev-brain").rename(self.home / "vault-away")
        self.assertEqual(self.hook(self.repoA), "")


if __name__ == "__main__":
    unittest.main()
