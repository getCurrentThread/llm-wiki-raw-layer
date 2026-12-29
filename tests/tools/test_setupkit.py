# -*- coding: utf-8 -*-
"""bootstrap.py elevated, protect and vault (tools/setupkit.py, tools/elevate.py) in a made-up data folder. No UAC
prompt: the administrator's process is started for real without the verb runas, or its command runs in this process. No
task store: `manage.py schedule` is a stand-in or an answer of schtasks is made up. icacls works on temp folders."""
import contextlib
import ctypes
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import collect, schedule
from rawlayer.capture import fsio, paths, precheck
from rawlayer.commands import setup
from rawlayer.registry import default_config
from tests.tools.test_bootstrap import icacls, run, windows
from tools import bootstrap as B
from tools import elevate, setupkit
from wikiview import server
from wikiview import vault as V

import hub_sync
import ingest_runner
import lint_structural
from engine_types import Result

ASK = elevate.ask
# bootstrap.py of a checkout in a folder of another name: the real commands, with that folder's data and manage.py, and
# without a look at the machine's tasks
STAND_IN = r'''
import sys
from pathlib import Path
from unittest import mock
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, {repo!r})
from rawlayer import schedule
from rawlayer.capture import paths
from tools import bootstrap as B
with mock.patch.object(B, "PROJECT", PROJECT), mock.patch.object(paths, "DATA_PARENT", PROJECT / "data"), \
        mock.patch.object(schedule, "schtasks", lambda *a: (1, "", "ERROR: no such task")):
    sys.exit(B.main(sys.argv[1:]))
'''
MANAGE = 'import json, sys\nprint("schedule: " + json.dumps(sys.argv[1:], ensure_ascii=False))\nprint("  runs: C:/x")\n'


class Folder(unittest.TestCase):
    def setUp(self):
        windows(self)
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-kit-"))).resolve()
        self.enterContext(mock.patch.object(paths, "DATA_PARENT", self.data))
        B._MASKS = None
        self.addCleanup(setattr, B, "_MASKS", None)


@unittest.skipUnless(os.name == "nt", "UAC")
class RealChild(Folder):
    def test_a_folder_with_a_space_an_apostrophe_and_korean_letters(self):
        """what the child gets, runs and answers, through ShellExecuteExW without runas."""
        home = self.data / "홍 길동 O'Brien"
        (home / "tools").mkdir(parents=True)
        (home / "tools" / "bootstrap.py").write_text(STAND_IN.format(repo=str(B.PROJECT)), encoding="utf-8")
        (home / "manage.py").write_text(MANAGE, encoding="utf-8")
        self.enterContext(mock.patch.object(B, "PROJECT", home))
        self.enterContext(mock.patch.object(elevate, "ask", lambda argv: ASK(argv, verb="open")))
        rc, out, err = run("elevated", "install", "gmail", "notion")
        self.assertEqual((rc, err), (0, ""))
        said = json.loads(out)
        self.assertEqual((said["elevated"], list(said["apps"])), ("done", ["gmail", "notion"]))
        gmail = said["apps"]["gmail"]
        self.assertEqual([gmail[k] for k in ("was", "install", "status", "run")], ["absent", 0, 0, 0])
        config = str(home / "data" / "raw" / "gmail" / "config.json")
        mine = {config: "<CFG>", sys.executable: "<PY>"}
        got = [json.loads(ln.partition(" ")[2]) for ln in gmail["lines"]]
        shown = {B.mask(k): v for k, v in mine.items()}
        self.assertEqual([[shown.get(x, x) for x in argv] for argv in got],
                         [["schedule", "install", "gmail", "--config", "<CFG>", "--python", "<PY>"],
                          ["schedule", "status", "gmail", "--config", "<CFG>"], ["schedule", "run", "gmail"]])
        self.assertNotIn("길동", out)

    def test_a_long_answer_and_none(self):
        def child(code):
            return ASK([sys.executable, "-s", "-B", "-c", f"import sys; sys.path.insert(0, {str(B.PROJECT)!r})\n"
                        f"from tools import elevate\n{code}"], verb="open")
        self.assertEqual(child("elevate.answer(sys.argv[-1], ['가' * 100_000])"), ("done", ["가" * 100_000]))
        self.assertEqual(child("pass"), ("failed", None))

    def test_no_is_declined_and_a_program_that_does_not_start_has_failed(self):
        gone = [str(self.data / "none.exe")]
        self.assertEqual(ASK(gone, verb="open"), ("failed", None))
        with mock.patch.object(ctypes, "get_last_error", return_value=1223):       # what Windows sets after "No"
            self.assertEqual(ASK(gone, verb="open"), ("declined", None))


class Elevated(Folder):
    """The command in this process: `store` is what is registered, `ran` the schedule commands."""
    APPS = ("discord", "gmail", "notion")

    def setUp(self):
        super().setUp()
        self.store, self.never_ran, self.ran, self.rcs, self.silent = {}, set(), [], {}, set()
        for target, name, value in ((elevate, "ask", self.ask), (B, "_run", self.schedule),
                                    (schedule, "schtasks", self.schtasks)):
            self.enterContext(mock.patch.object(target, name, value))

    def ask(self, argv):
        with mock.patch.object(elevate, "answer") as answer:
            B.main([*argv[argv.index("_elevated"):], "--answer", "x"])
        return "done", json.loads(json.dumps(answer.call_args.args[1]))

    def schedule(self, argv, timeout):
        _py, _s, _b, _manage, _schedule, step, app, *_options = argv
        self.ran.append(f"{step} {app}")
        return self.rcs.get((step, app), 0), f"schedule: {step}\n  runs: {self.data}\n", ""

    def schtasks(self, _query, _tn, task, *how):
        app = task.rpartition("\\")[2].removesuffix("-capture")
        if app in self.silent:
            return 1, "", "schtasks could not run (TimeoutExpired)"
        if app not in self.store:
            return 1, "", "ERROR: The system cannot find the file specified."
        if how == ("/XML",):
            return 0, self.store[app], ""
        last = 0x41303 if app in self.never_ran else 0
        return 0, f'"PC","{task}","tomorrow","Ready","Interactive only","today","{last}","N/A"', ""

    def register(self, app, python=sys.executable, **change):
        s = schedule.task_settings(app)._replace(**change)
        self.store[app] = schedule.task_xml(s, python, schedule._project(), app, default_config(app).resolve())

    def go(self, *argv):
        self.ran.clear()
        rc, out, _err = run("elevated", *argv)
        return rc, {app: e["was"] for app, e in json.loads(out)["apps"].items()}, self.ran

    def test_every_install_then_every_status_then_every_run(self):
        rc, was, ran = self.go("install", "gmail", "notion")
        self.assertEqual((rc, was), (0, {"gmail": "absent", "notion": "absent"}))
        self.assertEqual(ran, ["install gmail", "install notion", "status gmail", "status notion",
                               "run gmail", "run notion"])

    def test_kakaotalk_is_an_app_like_the_others(self):
        self.assertEqual(self.go("install", "gmail", "kakaotalk"),
                         (0, {"gmail": "absent", "kakaotalk": "absent"},
                          ["install gmail", "install kakaotalk", "status gmail", "status kakaotalk",
                           "run gmail", "run kakaotalk"]))
        self.register("kakaotalk")
        self.assertEqual(self.go("install", "kakaotalk"), (0, {"kakaotalk": "current"}, ["status kakaotalk"]))
        self.assertEqual(self.go("status", "kakaotalk"), (0, {"kakaotalk": "current"}, ["status kakaotalk"]))

    def test_what_is_there_is_replaced_only_when_told(self):
        self.register("discord")
        self.register("gmail", limit_hours=2)
        self.assertEqual(self.go("install", *self.APPS),
                         (3, {"discord": "current", "gmail": "differs", "notion": "absent"},
                          ["install notion", "status discord", "status gmail", "status notion", "run notion"]))
        self.never_ran.add("discord")
        self.assertEqual(self.go("install", "discord"), (0, {"discord": "current"}, ["status discord", "run discord"]))
        self.assertEqual(self.go("install", "gmail", "--replace", "gmail")[2],
                         ["install gmail", "status gmail", "run gmail"])
        self.store["discord"] = re.sub(r"<Enabled>true(</Enabled>\s+<Exec)", r"<Enabled>false\1", self.store["discord"])
        self.assertEqual(self.go("install", "discord")[1:], ({"discord": "disabled"}, ["status discord"]))
        self.register("notion", python=str(self.data / "old" / "python.exe"))
        self.assertEqual(self.go("install", "notion")[1:], ({"notion": "differs"}, ["status notion"]))     # it is gone

    def test_a_task_that_differs_says_in_what(self):
        def differs(app):
            return json.loads(run("elevated", "status", app)[1])["apps"][app]["differs"]
        self.assertEqual(differs("gmail"), [])          # there is none
        self.register("gmail")
        self.assertEqual(differs("gmail"), [])
        self.register("gmail", limit_hours=2, start="04:44")
        self.assertEqual(sorted(differs("gmail")), ["start", "time_limit"])
        self.register("gmail", python=str(self.data / "old" / "python.exe"))
        self.assertEqual(differs("gmail"), ["command"])
        self.store["gmail"] = self.store["gmail"].replace("manage.py", "other.py")
        self.assertEqual(differs("gmail"), ["arguments"])

    def test_an_install_that_failed_starts_nothing(self):
        self.rcs["install", "gmail"] = 2
        self.assertEqual(self.go("install", "gmail", "notion"),
                         (3, {"gmail": "absent", "notion": "absent"},
                          ["install gmail", "install notion", "status notion", "run notion"]))

    def test_a_task_store_that_does_not_answer_is_no_empty_one(self):
        self.silent.add("gmail")
        rc, was, ran = self.go("install", "gmail")
        self.assertEqual((was, ran), ({"gmail": None}, ["status gmail"]))
        self.assertEqual(rc, 3)

    def test_the_other_steps_run_that_command_only(self):
        self.register("gmail")
        for step in ("status", "run", "remove"):
            self.assertEqual(self.go(step, "gmail"), (0, {"gmail": "current"}, [f"{step} gmail"]))
        self.rcs["status", "gmail"] = 3
        self.assertEqual(self.go("status", "gmail")[0], 3)

    def test_a_task_that_is_not_this_projects_is_not_started(self):
        """it could run another program, as SYSTEM: it is left alone, and the others are started."""
        self.register("gmail", limit_hours=2)
        self.register("notion")
        self.silent.add("discord")
        self.assertEqual(self.go("run", *self.APPS), (3, {"discord": None, "gmail": "differs", "notion": "current"},
                                                      ["run notion"]))
        self.assertEqual(self.go("run", "kakaotalk"), (3, {"kakaotalk": "absent"}, []))

    def test_a_refused_request_asks_nobody(self):
        with mock.patch.object(elevate, "ask", side_effect=AssertionError):
            for argv in (["install", "chat.host.invalid"], ["install", "gmail", "--replace", "notion"],
                         ["status", "gmail", "--replace", "gmail"]):
                rc, out, err = run("elevated", *argv)
                self.assertEqual((rc, out), (2, ""))
                self.assertNotIn("host", err)

    def test_declined_and_an_error_of_the_child(self):
        for how, sent, want in (("declined", None, "declined"), ("done", {"error": "ValueError"}, "failed")):
            with mock.patch.object(elevate, "ask", return_value=(how, sent)):
                rc, out, _err = run("elevated", "install", "gmail")
            self.assertEqual((rc, json.loads(out)), (3, {"elevated": want, "apps": {}}))
        with mock.patch.object(setupkit, "_schedule_all", side_effect=ValueError(SECRET := "C:\\Users\\someone")):
            rc, out, err = run("elevated", "install", "gmail")
        self.assertEqual((rc, json.loads(out)["elevated"]), (3, "failed"))
        self.assertNotIn(SECRET, out + err)


@unittest.skipUnless(os.name == "nt", "Windows' ACLs")
class Protect(Folder):
    def setUp(self):
        super().setUp()
        (self.data / "raw" / "gmail").mkdir(parents=True)
        self.file = self.data / "raw" / "gmail" / "config.json"
        self.file.write_text("{}", encoding="utf-8")
        icacls(self.data, "/reset")     # tempfile makes a protected folder: this one is as one made by hand

    def go(self):
        rc, out, err = run("protect")
        return rc, json.loads(out) if out else err

    def test_the_acl_is_that_of_a_new_data_folder(self):
        icacls(self.data, "/grant", "*S-1-1-0:(R)")
        with mock.patch.object(elevate, "ask", side_effect=AssertionError):         # this account may: nobody is asked
            self.assertEqual(self.go(), (0, {"elevated": None, "acl": "ok"}))
            rc, err = self.go()
        self.assertEqual(rc, 2)
        self.assertIn("as setup makes it", err)
        new = self.data / "new"
        new.mkdir()
        setup.protect(new)
        acl = precheck.acl_info([self.data, new, self.file])
        entries = {k: sorted((r["sid"], r["rights"], r["type"]) for r in v["rules"]) for k, v in acl.items()}
        self.assertEqual(entries[str(self.data)], entries[str(new)])
        self.assertEqual(entries[str(self.file)], entries[str(new)])          # the files below have it from the folder
        self.assertEqual(self.file.read_text(encoding="utf-8"), "{}")

    def test_a_folder_that_this_account_may_not_read(self):
        """Its ACL can be as a new one's in all that capture asks for, and it is still of another account."""
        setup.protect(self.data)
        self.addCleanup(icacls, self.data, "/reset")
        icacls(self.data, "/deny", f"*{fsio.token_user_sid()}:(OI)(CI)(RD)")
        self.assertEqual((setup.acl_problem(self.data), B.locked(self.data)), (None, True))
        self.assertEqual(self.go(), (0, {"elevated": None, "acl": "ok"}))
        self.assertEqual((B.locked(self.data), self.file.read_text(encoding="utf-8")), (False, "{}"))
        self.assertFalse(B.locked(self.data / "none"))
        icacls(self.data, "/deny", f"*{fsio.token_user_sid()}:(OI)(CI)(RD)")
        with mock.patch.object(setup, "protect"), mock.patch.object(subprocess, "run"), \
                mock.patch.object(precheck, "acl_defect", return_value=(None, {"protected": True})), \
                mock.patch.object(elevate, "ask", return_value=("declined", None)):
            rc, said = self.go()
        self.assertEqual((rc, said["elevated"]), (3, "declined"))
        self.assertIn("may not read", said["acl"])

    def test_without_the_right_to_an_administrator_does_it(self):
        protect = setup.protect

        def ask(argv):
            self.assertEqual(argv[-2:], ["_elevated", "protect"])
            with mock.patch.object(setup, "protect", protect), mock.patch.object(elevate, "answer"):
                B.main([*argv[-2:], "--answer", "x"])
            return "done", {"acl": None}
        with mock.patch.object(setup, "protect", side_effect=PermissionError):
            with mock.patch.object(elevate, "ask", return_value=("declined", None)):
                rc, said = self.go()
            self.assertEqual((rc, said["elevated"]), (3, "declined"))
            self.assertNotEqual(said["acl"], "ok")
            with mock.patch.object(elevate, "ask", ask):
                self.assertEqual(self.go(), (0, {"elevated": "done", "acl": "ok"}))

    def test_no_data_folder(self):
        with mock.patch.object(paths, "DATA_PARENT", self.data / "none"):
            self.assertEqual(self.go()[0], 2)
        self.assertFalse((self.data / "none").exists())


class Vaults(Folder):
    TODAY = datetime.date.today().isoformat()

    def make(self, name):
        rc, out, err = run("vault", name)
        self.assertEqual((rc, out, err), (0, f"vault: made <DATA_PARENT>{os.sep}{name}\n", ""))
        return self.data / name

    def test_what_reads_a_vault_takes_a_new_one(self):
        """lint, collect, the viewer, hub_sync: and the schema has a row for each type of page, the index a section."""
        for name in setupkit.VAULTS:
            with self.subTest(name):
                root = self.make(name)
                self.assertEqual(lint_structural.lint(root), {"pages": 3, "findings": []})
                self.assertEqual(collect.target(str(root), self.data), root)
                pages = V.load(name, self.data).pages
                self.assertEqual({k: p.broken for k, p in pages.items()}, {"index": (), "log": (), "overview": ()})
                self.assertEqual((pages["overview"].type, pages["overview"].updated), ("overview", self.TODAY))
                self.assertEqual([f for f in root.rglob("*.md") if "{{" in f.read_text(encoding="utf-8")], [])
                schema = (root / "schema.md").read_text(encoding="utf-8")
                rows = dict(re.findall(r"^\| `(\w+)` \| `wiki/(\w+)/` \|", schema, re.M))
                folders = {p.name for p in (root / "wiki").iterdir() if p.is_dir()}
                self.assertEqual(rows, {V.TYPES[f]: f for f in folders})
                self.assertEqual(re.findall(r"^## (.+)$", pages["index"].text, re.M),
                                 [f.capitalize() for f in rows.values()])
        with mock.patch.object(hub_sync, "held", return_value=False):
            self.assertEqual(hub_sync.run(self.data / "second-brain", self.data / "hub", False, True)["status"], "ok")

    def test_the_sections_the_skills_send_a_call_to(self):
        for name, sections in (("second-brain", ("Timelines", "Contradiction Handling")),
                               ("dev-brain", ("Worklogs", "Digests", "Stubs", "Contradiction Handling"))):
            schema = (self.make(name) / "schema.md").read_text(encoding="utf-8")
            for section in sections:
                self.assertIn(f"\n## {section}\n", schema)

    def test_draft_uses_only_relevant_rules_unless_the_schema_changed(self):
        schema = (self.make("second-brain") / "schema.md").read_text("utf-8")
        rules = ingest_runner.source_draft.source_rules
        self.assertNotIn("## File names", rules(schema))
        for section in ("- A source page:", "## Pages", "## Contradiction Handling", "Never write a phone number"):
            self.assertIn(section, rules(schema))
        custom = schema + "\nCustom rule"
        self.assertEqual(rules(custom), custom)

    def test_the_first_ingest(self):
        """a run of the runner whose engine is a stand-in that writes what the schema asks for."""
        source = "mattermost/개발 › 공지 (1a2b3c4d)/2026-01.md"
        slug = "mattermost-개발-공지-1a2b3c4d-2026-01"
        root, state = self.make("second-brain"), self.data / "jobs" / "ingest"
        self.assertIn(f"`wiki/sources/{slug}.md`", (root / "schema.md").read_text(encoding="utf-8"))
        (root / "raw" / "sources" / source).parent.mkdir(parents=True)
        (root / "raw" / "sources" / source).write_text("# 공지\n", encoding="utf-8")
        state.mkdir(parents=True)

        def page(type, title, sources):
            return (f"---\ntype: {type}\ntitle: {title}\ncreated: {self.TODAY}\nupdated: {self.TODAY}\ntags: []\n"
                    f"related: []\nsources: {json.dumps(sources, ensure_ascii=False)}\n---\n# {title}\n\n")

        class Session:
            engine, model = "claude-code", "toy"

            def __call__(self, vault, text, scope):
                time.sleep(0.02)            # a write in the same tick of the clock as the run's start is not seen
                wiki = vault / "wiki"
                for path, text in ((f"sources/{slug}.md", page("source", "개발 공지", [source]) + "[[개발-팀]]\n"),
                                   ("entities/개발-팀.md", page("entity", "개발 팀", [source]) + f"[[{slug}]]\n")):
                    (wiki / path).write_text(text, encoding="utf-8")
                index = (wiki / "index.md").read_text(encoding="utf-8")
                for section, line in (("Sources", f"[[sources/{slug}|개발 공지]]"), ("Entities", "[[entities/개발-팀|개발 팀]]")):
                    index = index.replace(f"## {section}\n", f"## {section}\n\n- {line}\n")
                (wiki / "index.md").write_text(index, encoding="utf-8")
                with (wiki / "log.md").open("a", encoding="utf-8") as fh:
                    fh.write(f"\n## [2026-01-31] ingest | 개발 공지\n\n- [[{slug}]]\n")
                return Result("ok", "ok", self.engine, self.model, 0.1)
        report, rc = ingest_runner.run(root, state, (), 5, ingest_runner.OVERSIZE, False, Session())
        self.assertEqual((rc, report["ran"], report["files_done"], report["outcomes"]), (0, 1, 1, {"ok": 1}))
        self.assertEqual(lint_structural.lint(root)["findings"], [])
        self.assertEqual(len(V.load("second-brain", self.data).pages), 5)

    def test_a_vault_that_is_there_is_left_alone(self):
        root = self.make("dev-brain")
        (root / "schema.md").write_text("mine", encoding="utf-8")
        before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
        self.assertEqual(run("vault", "dev-brain")[0], 2)
        self.assertEqual({p: p.stat().st_mtime_ns for p in root.rglob("*")}, before)

    def test_a_folder_that_is_no_vault_is_left_alone_and_named_so(self):
        for rel in ("second-brain/note.md", "dev-brain/wiki/index.md"):         # wiki/ alone is none either
            (self.data / rel).parent.mkdir(parents=True)
            (self.data / rel).write_text("mine", encoding="utf-8")
        before = sorted(self.data.rglob("*"))
        for name in setupkit.VAULTS:
            rc, _out, err = run("vault", name)
            self.assertEqual(rc, 2)
            self.assertIn("no vault", err)
            self.assertNotIn(name, server.Site(self.data).names())
        self.assertEqual(sorted(self.data.rglob("*")), before)

    def test_a_stop_half_way_leaves_no_vault_and_the_next_one_finishes(self):
        with mock.patch.object(Path, "rename", side_effect=PermissionError), contextlib.suppress(AssertionError):
            self.make("second-brain")
        self.assertFalse((self.data / "second-brain").exists())
        self.assertEqual(lint_structural.lint(self.make("second-brain"))["findings"], [])
        self.assertEqual([p.name for p in self.data.iterdir()], ["second-brain"])
