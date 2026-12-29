# -*- coding: utf-8 -*-
"""tools/bootstrap.py: ties to llm.md (steps, gates), config command refusals and masking, no typed name echoed, a
config that came from another PC, kakaotalk's steps (llm.md 6.5)."""
import contextlib
import datetime
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from config.apps import APPS
from rawlayer import conf, registry, schedule
from rawlayer.capture import fsio, paths, precheck
from rawlayer.commands.setup import config_for, placeholders
from rawlayer.registry import Option, boolean, identifiers, text
from tools import bootstrap as B

SECRET = "s3cr3t-Value-That-Must-Not-Print"
OK_INDEX = {"state": "ok", "total": 10}
TASK = {"registered": True, "enabled": True, "definition": "current", "result_ok": True, "last_result": "0 (ok)"}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = B.main([os.fspath(a) for a in argv])
    return rc, out.getvalue(), err.getvalue()


def windows(test):
    """The project takes the PC for Windows in this test, on a Mac too: what it needs of that is made up."""
    for where, name, value in ((B, "MAC", False), (schedule, "_windows", lambda: True),
                               (registry, "unsupported", lambda _app: "")):
        test.enterContext(mock.patch.object(where, name, value))


def icacls(folder, *args):
    subprocess.run([str(conf.system_dir() / "icacls.exe"), str(folder), *args], check=True, capture_output=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def probe(**over):
    """A doctor probe of a live gmail-like app, with `over` merged into its config."""
    c = {"exists": True, "readable": True, "placeholders": [], "valid": True, "sync_key": "gm_sync", "sync": True,
         "files": {"sources.gm_archive": "there", "gm_imap_password_file": "there"},
         "values_set": ["gm_imap_user", "gm_imap_password_file"], "task_problems": []}
    top = {k: over.pop(k) for k in ("task", "log", "checkpoints") if k in over}
    return {"config": dict(c, **over), "task": dict(TASK), "checkpoints": {}, "log": {
        "steps": [{"at": "t", "step": "capture", "rc": 0}, {"at": "t", "step": "index", "rc": 0}],
        "complete": True, "newer_started": False}, **top}


class NextStep(unittest.TestCase):
    def test_state_leads_to_the_llm_md_step(self):
        cases = [
            ("no config", {"config": {"exists": False}}, None, "5.1"),
            ("genesis", probe(sync=False), OK_INDEX, "6.1.5"),
            ("no task", probe(task={"registered": False}), OK_INDEX, "5.7"),
            ("bad step", probe(log={"steps": [{"at": "t", "step": "capture", "rc": 75}]}), OK_INDEX, "9"),
            ("live", probe(checkpoints={"5.10": {"at": "2026-10-01T00:00:00Z"}}), OK_INDEX, "8"),
        ]
        for name, p, idx, want in cases:
            with self.subTest(name):
                self.assertEqual(B.next_step("gmail", p, idx)[0], want)

    def test_a_task_of_launchd_which_forgets_its_runs_at_each_sign_in(self):
        done, never = {"5.10": {"at": "2026-10-01T00:00:00Z"}}, TASK | {"never_ran": True}
        self.enterContext(mock.patch.object(B, "_of_windows", return_value=None))
        with mock.patch.object(B, "MAC", True):
            for name, over, want in (("installed", {"task": never}, "5.8"), ("ran", {}, "5.10"),
                                     ("recorded", {"checkpoints": done}, "8"),
                                     ("signed in again", {"task": never, "checkpoints": done}, "8"),
                                     ("turned off", {"task": TASK | {"enabled": False}, "checkpoints": done}, "5.7")):
                with self.subTest(name):
                    self.assertEqual(B.next_step("gmail", probe(**over), OK_INDEX)[0], want)
        with mock.patch.object(B, "MAC", False):
            self.assertEqual(B.next_step("gmail", probe(task=never, checkpoints=done), OK_INDEX)[0], "5.8")

    def test_the_gates_of_another_windows_count_for_nothing(self):
        """The 5.10 that came with copied data says nothing of this Windows' task; one recorded before `pc` does."""
        genesis = {"at": "t", "pc": "elsewhere"}                # of the data, not of the PC: it counts anywhere
        for of, step in (({"pc": "here"}, "8"), ({}, "8"), ({"pc": "elsewhere"}, "5.7")):
            with self.subTest(of), mock.patch.object(B, "pc", return_value="here"):
                over = {"task": {"registered": "unknown"},
                        "checkpoints": {"genesis_complete": genesis, "5.10": {"at": "t", **of}}}
                self.assertEqual(B.next_step("gmail", probe(**over), OK_INDEX)[0], step)
                self.assertEqual(B.next_step("gmail", probe(sync=False, **over), OK_INDEX)[0], "6.1.6")

    def test_a_mark_without_a_pc_is_as_old_as_it_says(self):
        """It was made before marks named one: not on this Windows when that was installed later."""
        installed = int(datetime.datetime(2026, 12, 18, 12, tzinfo=datetime.timezone.utc).timestamp())
        for since, at, pc, here in (
                (installed, "2026-12-18T11:59:59Z", {}, False), (installed, "2026-12-18T12:00:00Z", {}, True),
                (installed, "2026-10-01T00:00:00Z", {"pc": "here"}, True),      # its own word counts first
                (installed, "2026-12-24T00:00:00Z", {"pc": "elsewhere"}, False),
                (None, "2026-10-01T00:00:00Z", {}, True)):                      # Windows does not say since when
            with self.subTest(since=since, at=at, pc=pc), mock.patch.object(B, "pc", return_value="here"), \
                    mock.patch.object(B, "_of_windows", return_value=since):
                self.assertIs(B.of_this_pc({"at": at, **pc}), here)
                p = probe(task={"registered": "unknown"}, checkpoints={"5.10": {"at": at, **pc}})
                self.assertEqual(B.next_step("gmail", p, OK_INDEX)[0], "8" if here else "5.7")

    def test_every_step_and_gate_is_in_llm_md(self):
        doc = (B.PROJECT / "llm.md").read_text(encoding="utf-8")
        for g in B.GATES:
            num = ".".join(x for x in g.split(".") if x.isdigit())
            if num and not any(s in doc for s in (f"**{num} ", f"**{num}**", f"### {num} ", f"## {num}. ")):
                with self.subTest(gate=g):
                    card, _, n = num.rpartition(".")           # 6.<card>.<n>: step <n> of a card's numbered list
                    self.assertTrue(card.startswith("6.") and f"### {card} " in doc, g)
                    body = re.split(r"\n#{2,3} ", doc[doc.index(f"### {card} "):], maxsplit=1)[0]
                    self.assertIn(f"\n{n}. ", body[body.index("\nSteps:\n") + 7:], g)
        for needs in B.NEEDS.values():
            for _k, _kind, step, _w in needs:
                self.assertIn(step, doc)
        section = doc[doc.index("**5.0 "):doc.index("**5.1 ")]       # 5.0 lists every id `checkpoint mark` takes
        for g in B.GATES:
            self.assertIn(f"`{g}`", section)


class WikiTasks(unittest.TestCase):
    """doctor's wiki part over a made-up answer of schtasks to its one query of the folder."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-boot-")))
        (self.tmp / "second-brain").mkdir()
        self.enterContext(mock.patch.object(paths, "DATA_PARENT", self.tmp))
        windows(self)
        self.enterContext(mock.patch.object(B, "in_scope_apps", return_value=[]))
        self.enterContext(mock.patch.object(B, "machine", return_value=({}, [])))

    def doctor(self, results, *argv):
        """(rc, report, how often schtasks ran) of `doctor --json` with the tasks {name: last result} registered."""
        rows = [f'"PC","\\llm-wiki\\{name}","tomorrow","Ready","Interactive only","today","{code}","N/A","a "b" c"'
                for name, code in results.items()]
        with mock.patch.object(schedule, "schtasks", return_value=(0, "\r\n".join(rows), "")) as asked:
            rc, out, err = run("doctor", "--json", *argv)
        self.assertEqual(err, "")
        return rc, json.loads(out), asked.call_count

    OK = {"hub-sync": 0, "images": 0, "morning-brief": 0, "schedule-refresh": 0, "wiki-ingest": 0}

    def test_a_missing_or_failed_task_needs_attention_and_a_stopped_or_new_one_does_not(self):
        never = 0x41303
        cases = [
            ("all ok", self.OK, []),
            ("75 and never ran", {**self.OK, "wiki-ingest": 75, "images": never}, []),
            ("1", {**self.OK, "hub-sync": 1}, ["wiki 13.10: \\llm-wiki\\hub-sync: last result 1 (error)"]),
            ("the optional one is not missed, but its failure counts", {**self.OK, "wiki-ingest-dev": 2},
             ["wiki 13.10: \\llm-wiki\\wiki-ingest-dev: last result 2 (refused)"]),
            ("missing", {k: v for k, v in self.OK.items() if k not in ("hub-sync", "images")},
             ["wiki 13.10: \\llm-wiki\\hub-sync: not registered, or not readable from this prompt: tools/bootstrap.py "
              "tasks install hub-sync", "wiki 6.7: \\llm-wiki\\images: not registered, or not readable from this prompt"]),
        ]
        for name, results, attention in cases:
            with self.subTest(name):
                rc, report, asked = self.doctor(results)
                self.assertEqual((rc, report["attention"], asked), (3 if attention else 0, attention, 1))
                self.assertEqual([k for k, t in report["wiki"].items() if t["registered"]], list(results))
        _rc, report, _n = self.doctor({**self.OK, "wiki-ingest": 75, "images": never})
        self.assertEqual({k: (t["last_result"], t["last_run"], t["never_ran"]) for k, t in report["wiki"].items()
                          if k in ("hub-sync", "images", "wiki-ingest")},
                         {"hub-sync": ("0 (ok)", "today", False),
                          "images": ("0x00041303 (has not run yet)", "today", True),
                          "wiki-ingest": ("75 (stopped on a limit or a lock)", "today", False)})

    def test_no_vault_or_a_named_app_has_no_wiki_part(self):
        with mock.patch.object(B, "in_scope_apps", return_value=["gmail"]), \
                mock.patch.object(B, "_probe_child", return_value=probe()), \
                mock.patch.object(B, "index_state", return_value=OK_INDEX):
            _rc, report, asked = self.doctor({}, "--app", "gmail")
        self.assertEqual(("wiki" in report, asked), (False, 0))
        (self.tmp / "second-brain").rmdir()
        rc, report, asked = self.doctor({})
        self.assertEqual((rc, "wiki" in report, asked), (0, False, 0))

    def test_the_table(self):
        tasks = {"hub-sync": {"registered": True, "state": "Ready", "last_result": "0 (ok)", "last_run": "today",
                              "never_ran": False},
                 "images": {"registered": True, "state": "Ready", "last_result": "0x00041303 (has not run yet)",
                            "last_run": "1999", "never_ran": True},
                 "wiki-ingest": {"registered": False}}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            B._print_wiki(tasks)
        self.assertEqual(out.getvalue().splitlines()[1:], [
            "  hub-sync          registered (Ready); last result 0 (ok); last run today",
            "  images            registered (Ready); last result 0x00041303 (has not run yet); last run never",
            "  wiki-ingest       not registered, or not readable from this prompt"])

    def test_every_step_is_in_llm_md_and_names_its_task(self):
        doc = (B.PROJECT / "llm.md").read_text(encoding="utf-8")
        for name, step in B.WIKI_TASKS.items():
            section = re.split(r"\n(?:#{2,3} |\*\*[0-9])", re.split(rf"\n(?:### |\*\*){re.escape(step)}\b", doc)[1])[0]
            with self.subTest(name):
                self.assertIn(name, section)


class ConfigWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-boot-")))
        self.path = self.tmp / "config.json"

    def test_format_as_setup_writes_it(self):
        cfg = {"v": 1, "data_root": "C:\\d\\x", "sources": {"k": "C:\\a\\b"}, "name": "한글"}
        ref = self.tmp / "ref.json"
        ref.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")   # setup's write
        self.path.write_bytes(b'{"v": 1}')
        self.assertTrue(B.write_config(self.path, cfg))
        self.assertEqual(self.path.read_bytes(), ref.read_bytes())
        self.assertEqual((self.tmp / "config.json.prev").read_bytes(), b'{"v": 1}')
        self.assertFalse((self.tmp / "config.json.part").exists())
        self.assertFalse(B.write_config(self.path, dict(cfg)))          # unchanged: nothing written, .prev kept
        self.path.write_bytes(b"\xef\xbb\xbf" + self.path.read_bytes())      # the BOM that a Windows editor adds
        self.assertFalse(B.write_config(self.path, dict(cfg)))
        self.assertEqual((self.tmp / "config.json.prev").read_bytes(), b'{"v": 1}')

    def test_keeps_accepted(self):             # the real _keeps_accepted over a Config that accepts {"ok": true}
        from rawlayer.capture import config as capture_config

        class Stub:
            def __init__(self, path):
                if json.loads(Path(path).read_text(encoding="utf-8")).get("ok") is not True:
                    raise capture_config.ConfigError("not ok")
        p = self.path
        with mock.patch.object(capture_config, "Config", Stub):
            p.write_text('{"ok": true}', encoding="utf-8")
            before = p.read_bytes()
            with self.assertRaises(B.Refused):
                B.write_config(p, {"ok": False}, B._keeps_accepted(p))
            self.assertEqual(p.read_bytes(), before)
            self.assertEqual(sorted(x.name for x in self.tmp.iterdir()), ["config.json"])   # no .part, no .prev
            self.assertTrue(B.write_config(p, {"ok": True, "more": 1}, B._keeps_accepted(p)))
            p.write_text('{"ok": false}', encoding="utf-8")            # not accepted yet: any step is written
            self.assertIsNone(B._keeps_accepted(p))
            self.assertTrue(B.write_config(p, {"ok": False, "more": 1}, B._keeps_accepted(p)))


class ConfigCommands(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-boot-")))
        self.app = SimpleNamespace(label="fake", source_keys=("fk_archive",), setup_defaults=lambda cfg, note: None,
                                   options=(Option("fk_sync", False, boolean), Option("fk_token_file", "", text)))
        self.path = self.tmp / "config.json"
        self.cfg = {"v": 1, "impl": "x", "data_root": str(self.tmp), "sources": {"fk_archive": "<abs dir>"},
                    "fk_sync": False}
        self.path.write_text(json.dumps(self.cfg), encoding="utf-8")
        for target, value in (("_app_config", lambda app: (self.app, self.path, json.loads(self.path.read_text(encoding="utf-8")))),
                              ("_validate", lambda a, path, cfg: 0),
                              ("_keeps_accepted", lambda path: None)):
            self.enterContext(mock.patch.object(B, target, value))

    def test_set_never_prints_values_and_refusals_write_nothing(self):
        (self.tmp / "archive").mkdir()
        rc, out, err = run("config", "set", "fake", "sources.fk_archive", str(self.tmp / "archive"),
                           "fk_sync", "true", "fk_token_file", SECRET)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["fk_token_file"], SECRET)
        self.assertNotIn(SECRET, out)
        self.assertNotIn(str(self.tmp), out)
        before = self.path.read_bytes()
        for argv in (["fk_sync"], ["nope", "1"], ["data_root", "C:\\x"], ["fk_sync", "yes"],
                     ["fk_token_file", "<DATA_ROOT>\\token.txt"], ["sources.fk_archive", "relative\\archive"],
                     ["sources.fk_archive", str(self.tmp / "none")]):
            with self.subTest(argv=argv):
                rc, out, err = run("config", "set", "fake", *argv)
                self.assertEqual(rc, 2, err)
                self.assertIn("refused", err)
                self.assertEqual(self.path.read_bytes(), before)

    def test_a_whole_label_is_no_placeholder(self):
        """A room or a session is named by "=" and its label (rawlayer/collect.py), which can hold any letters."""
        self.app.options += (Option("fk_wiki_include", [], identifiers),)
        rc, _out, err = run("config", "set", "fake", "fk_wiki_include", '["=fix the <title> tag"]')
        self.assertEqual((rc, err), (0, ""))
        cfg = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((cfg["fk_wiki_include"], placeholders(cfg)), (["=fix the <title> tag"], ["sources.fk_archive"]))
        self.assertEqual(run("config", "set", "fake", "fk_wiki_include", '["<room>"]')[0], 2)

    def test_stdin_is_utf8_whatever_the_code_page(self):
        def pipe(data):
            with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(data), encoding="cp949")):
                return run("config", "set", "fake", "-")
        rc, _out, err = pipe(json.dumps({"fk_token_file": "개발 채널"}, ensure_ascii=False).encode("utf-8"))
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["fk_token_file"], "개발 채널")
        before = self.path.read_bytes()
        rc, _out, err = pipe('{"fk_token_file": "개발"}'.encode("cp949"))
        self.assertEqual(rc, 2)
        self.assertIn("not UTF-8", err)
        self.assertEqual(self.path.read_bytes(), before)

    def test_get_prints_states_only(self):
        self.cfg.update(fk_token_file=SECRET, sources={"fk_archive": str(self.tmp / "a")})
        self.path.write_text(json.dumps(self.cfg), encoding="utf-8")
        rc, out, _err = run("config", "get", "fake")
        keys = dict(ln.strip().split(None, 1) for ln in out.splitlines() if ln.startswith("  "))
        self.assertEqual((rc, keys["fk_token_file"], keys["fk_sync"]), (0, "set", "false"))
        self.assertNotIn(SECRET, out)


class Home(unittest.TestCase):
    """The project's real apps over a home folder of its own: nothing outside it is read, and no task is asked for."""

    def setUp(self):
        windows(self)
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-home-"))).resolve()
        for where, name, value in ((paths, "DATA_PARENT", self.home / "llm-wiki-data"),
                                   (conf.settings(), "HOME_DIR", self.home),
                                   (schedule, "schtasks", lambda *a: (1, "", "")), (schedule, "elevated", lambda: False)):
            self.enterContext(mock.patch.object(where, name, value))
        self.enterContext(mock.patch.dict(os.environ, LOCALAPPDATA=str(self.home / "AppData/Local")))
        self.enterContext(mock.patch.multiple(registry, _current=None, _selected=None))

    def put(self, rel, data=b"x"):
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def command(self, *argv):
        with mock.patch.multiple(registry, _current=None, _selected=None):          # a process works on one app
            return run(*argv)

    def probe(self, app):
        with mock.patch.multiple(registry, _current=None, _selected=None):
            return B.probe(app)

    def config(self, app):
        return json.loads((paths.data_root(app) / "config.json").read_text(encoding="utf-8"))

    def write(self, app, cfg):
        self.put(f"llm-wiki-data/raw/{app}/config.json", json.dumps(cfg, ensure_ascii=False).encode("utf-8"))

    def made(self, app):
        """The config `setup` writes in this home."""
        paths.data_root(app).mkdir(parents=True, exist_ok=True)
        cfg = config_for(app, json.loads((B.PROJECT / app / "config.example.json").read_text(encoding="utf-8")))
        APPS[app].setup_defaults(cfg, lambda msg: None)
        return cfg


@unittest.skipUnless(os.name == "nt", "the paths are Windows'")
class Moved(Home):
    """`config moved`: the data folder was copied here from a PC where it lay in another home."""
    OLD = ("C:\\Users\\someone", "Q:\\Users\\someone", "Q:\\Homes\\some one")        # a user name, a drive, both

    def programs(self):
        """What the apps read in place, kakaotalk's keystore and the wiki vault."""
        for rel in ("AppData/Roaming/discord/x", "AppData/Roaming/Notion/notion.db", ".claude/x",
                    "AppData/Local/Kakao/KakaoTalk/users/0a1b/appstate.dat",
                    "llm-wiki-data/raw/kakaotalk/keys/keystore.json", "llm-wiki-data/second-brain/x"):
            self.put(rel)

    def old(self, cfg, home):
        return json.loads(json.dumps(cfg).replace(json.dumps(str(self.home))[1:-1], json.dumps(home)[1:-1]))

    def test_a_config_of_another_home_becomes_the_one_setup_makes_here(self):
        self.programs()
        for app, home in itertools.product(APPS, self.OLD):
            with self.subTest(app=app, home=home):
                here = {**self.made(app), APPS[app].wiki[0] + "_wiki_project": str(paths.DATA_PARENT / "second-brain")}
                self.write(app, self.old(here, home))
                before = (paths.data_root(app) / "config.json").read_bytes()
                self.assertTrue(self.probe(app)["config"]["moved"])
                self.assertEqual(B.next_step(app, self.probe(app), {"state": "not_configured"})[0], "5.3")
                rc, out, err = self.command("config", "moved", app)
                self.assertEqual((rc, err, self.config(app)), (3 if placeholders(here) else 0, "", here))
                self.assertNotRegex(out, "(?i)some ?one|Users")             # no path, the old user name least of all
                self.assertEqual((paths.data_root(app) / "config.json.prev").read_bytes(), before)
                self.assertFalse(self.probe(app)["config"]["moved"])
                self.assertEqual(self.command("config", "moved", app)[0], 2)        # nothing moved: refused
                self.assertEqual(self.config(app), here)

    def test_what_is_not_here_is_unset_and_what_lay_elsewhere_stays(self):
        self.write("discord", {**self.made("discord"), "data_root": "C:/USERS/Someone/LLM-wiki-data/raw/discord",
                               "sources": {"dc_archive": "c:\\users\\someone\\llm-wiki-data\\raw\\discord\\archive"},
                               "dc_desktop_path": "C:\\Users\\someone\\AppData\\Roaming\\discord",
                               "dc_wiki_project": "C:\\Users\\someone-else\\vault",
                               "dc_exclude_patterns": ["C:\\Users\\someone\\x"], "dc_wiki_since": "2026-01"})
        rc, out, _err = self.command("config", "moved", "discord")
        root = paths.data_root("discord")
        self.assertEqual((rc, self.config("discord")), (0, {
            **self.made("discord"), "data_root": str(root), "sources": {"dc_archive": str(root / "archive")},
            "dc_desktop_path": "", "dc_wiki_project": "C:\\Users\\someone-else\\vault",
            "dc_exclude_patterns": ["C:\\Users\\someone\\x"], "dc_wiki_since": "2026-01"}))
        self.assertIn("dc_desktop_path unset", out)
        self.assertEqual(B.next_step("discord", self.probe("discord"), None)[0], "6.2")
        self.programs()                                         # Discord is installed: the default takes over
        self.assertEqual(self.command("config", "defaults", "discord")[0], 0)
        self.assertEqual(self.config("discord")["dc_desktop_path"], str(self.home / "AppData/Roaming/discord"))

    def test_a_config_of_this_pc_is_refused(self):
        other = paths.data_root("another-name")                 # a data root the owner chose inside the data parent
        other.mkdir(parents=True)
        for root in (paths.data_root("notion"), other, "<DATA_PARENT>\\raw\\notion", None):
            with self.subTest(root):
                self.write("notion", {**self.made("notion"), "data_root": root and str(root)})
                before = self.config("notion")
                self.assertFalse(self.probe("notion")["config"]["moved"])
                self.assertEqual(self.command("config", "moved", "notion")[0], 2)
                self.assertEqual(self.config("notion"), before)


class Pc(Home):
    def test_a_mark_and_doctors_machine_block_name_the_same_windows(self):
        self.write("gmail", self.made("gmail"))
        with mock.patch.object(B, "_run", return_value=(0, "", "")), \
                mock.patch.object(B, "in_scope_apps", return_value=[]):
            this = json.loads(self.command("doctor", "--json")[1])["machine"]["pc"]
        self.assertEqual(self.command("checkpoint", "mark", "gmail", "5.8", "--field", "rc=0")[0], 0)
        with mock.patch.object(B, "pc", return_value=None):         # it cannot be read
            self.assertEqual(self.command("checkpoint", "mark", "gmail", "5.9")[0], 0)
        gates = B.read_checkpoints(paths.data_root("gmail"))
        self.assertEqual((gates["5.8"].get("pc"), gates["5.8"]["rc"], "pc" in gates["5.9"]), (this, 0, False))
        self.assertEqual(this is not None, os.name == "nt")
        self.assertEqual([B.of_this_pc(gates[gate]) for gate in ("5.8", "5.9")], [True, True])

    @unittest.skipUnless(os.name == "nt", "Windows' ACLs")
    def test_a_data_folder_that_this_account_may_not_read(self):
        """Every app in it looks as if it had never been set up: that is what doctor says first."""
        data = self.put("llm-wiki-data/raw/gmail/config.json").parents[2]
        self.addCleanup(icacls, data, "/reset")
        for locked in (False, True):
            with self.subTest(locked=locked), mock.patch.object(B, "_run", return_value=(0, "", "")):
                m, problems = B.machine()
                self.assertIs(m["data_parent"]["locked"], locked)
                self.assertEqual(["may not read" in text for _step, text in problems if "data parent" in text][:1],
                                 [locked])
            icacls(data, "/deny", f"*{fsio.token_user_sid()}:(OI)(CI)(RD)")

    def test_a_checkout_of_another_account(self):
        """git answers nothing about it but where it is told to trust the folder, as capture tells it."""
        repo = self.home / "checkout"
        self.enterContext(mock.patch.dict(os.environ, {     # a PC may trust every folder
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(self.home / "no.gitconfig")}))
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        self.enterContext(mock.patch.object(B, "PROJECT", repo))
        for env, checkout, problem in (
                ({}, {"work_tree": True, "foreign": False}, None),
                ({"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}, {"work_tree": False, "foreign": True}, "another account")):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                m, problems = B.machine()
                self.assertEqual({k: m["checkout"][k] for k in checkout}, checkout)
                said = [text for step, text in problems if step == "4"]
                self.assertEqual(len(said), bool(problem))
                self.assertIn(problem or "", "".join(said))
        self.assertTrue(precheck.in_work_tree(repo))
        shutil.rmtree(repo / ".git", onexc=lambda _do, path, _e: (os.chmod(path, 0o700), os.unlink(path)))
        self.assertEqual({k: B.machine()[0]["checkout"][k] for k in ("work_tree", "foreign")},
                         {"work_tree": False, "foreign": False})


class Kakaotalk(Home):
    """kakaotalk is an app like the others: its steps, one after the other as a PC is set up (llm.md 6.5)."""

    def step(self, idx=None, library=True):
        with mock.patch.object(B, "importable", return_value=library):
            p = self.probe("kakaotalk")
        self.assertIs(p["library"], library)
        return B.next_step("kakaotalk", p, idx)[0]

    def test_its_steps(self):
        missing, app = {"state": "missing"}, "kakaotalk"
        self.assertEqual(self.step(), "6.5.1")                          # no config
        self.write(app, self.made(app))
        self.assertEqual(self.step(missing), "6.5.1")                   # KakaoTalk is not installed
        self.put("AppData/Local/Kakao/KakaoTalk/users/0a1b/appstate.dat")
        self.assertEqual(self.command("config", "defaults", app)[0], 3)        # the keystore is still to come
        self.assertEqual(self.config(app)["sources"]["kakao_user_dir"],
                         str(self.home / "AppData/Local/Kakao/KakaoTalk/users/0a1b"))
        self.assertEqual((self.step(missing, library=False), self.step(missing)), ("6.5.2", "6.5.2"))
        keystore = self.put("llm-wiki-data/raw/kakaotalk/keys/keystore.json", b"{}")
        self.assertEqual(self.step(missing), "6.5.4")
        self.assertEqual(self.step({"state": "ok", "total": 0}), "6.5.2")           # captured without a key
        keystore.write_bytes(b'{"a": {}}')
        self.assertEqual(self.step({"state": "ok", "total": 0}), "6.5.4")
        self.assertEqual(self.step(missing, library=False), "6.5.2")
        self.assertEqual(self.step(OK_INDEX), "5.7")                    # it has no sync to turn on
        with mock.patch.object(B, "pc", return_value="here"):
            self.assertEqual(self.command("checkpoint", "mark", app, "5.10", "--field", "total=10")[0], 0)
            self.assertEqual(self.step(OK_INDEX), "8")
        with mock.patch.object(B, "pc", return_value="another"):
            self.assertEqual(self.step(OK_INDEX), "5.7")

    def test_its_keystore_is_a_file_and_its_user_folder_a_folder(self):
        self.write("kakaotalk", self.made("kakaotalk"))
        file, folder = self.put("k.json"), self.home / "users"
        folder.mkdir()
        for key, good, bad in (("keystore", file, folder), ("kakao_user_dir", folder, file)):
            with self.subTest(key):
                self.assertEqual(self.command("config", "set", "kakaotalk", f"sources.{key}", bad)[0], 2)
                self.assertIn(self.command("config", "set", "kakaotalk", f"sources.{key}", good)[0], (0, 3))
                self.assertEqual(self.config("kakaotalk")["sources"][key], str(good))


class NoEcho(unittest.TestCase):
    setUp = ConfigCommands.setUp
    # a host name, a pattern, a token, and the KEY and VALUE swapped of the original refusal
    MARKERS = ("mm.corp-x7.example", "^secret-.*$", "3f9a0c1e5b7d2f4a6c8e0b1d3f5a7c9e1b3d5f7a",
               "https://chat.host.invalid", "sources.chat_host_invalid")

    def test_a_typed_name_is_never_echoed(self):
        """for all marker strings typed as a KEY (on the command line or on stdin), an app, a gate, a --field name or
        an argument argparse refuses: no line of stdout or stderr holds the marker, the exit code is 2 and the config
        is unchanged (6eeeaf9)."""
        app_config = B._app_config
        self.enterContext(mock.patch.object(B, "in_scope_apps", return_value=["fake"]))
        self.enterContext(mock.patch.object(B, "_app_config", lambda app: (B._check_app(app), app_config(app))[1]))
        self.enterContext(mock.patch.object(B, "_data_root", lambda app: (B._check_app(app), self.tmp)[1]))
        shapes = (["config", "set", "fake", "{m}", "1"], ["config", "set", "fake", "fk_sync", "true", "{m}", "x"],
                  ["config", "set", "fake", "{m}"], ["config", "set", "{m}", "fk_sync", "true"],
                  ["config", "set", "fake", "-"], ["config", "get", "{m}"], ["config", "defaults", "{m}"],
                  ["config", "moved", "{m}"], ["config", "get", "fake", "{m}"], ["config", "{m}", "fake"],
                  ["checkpoint", "show", "{m}"], ["checkpoint", "mark", "fake", "{m}"], ["checkpoint", "clear", "fake", "{m}"],
                  ["checkpoint", "mark", "fake", "5.1", "--field", "{m}=1"], ["checkpoint", "mark", "fake", "5.1", "{m}"],
                  ["checkpoint", "{m}", "fake"], ["doctor", "--app", "{m}"], ["_probe", "{m}"], ["agents", "{m}"],
                  ["agents", "status", "{m}"], ["doctor", "--json={m}"], ["config", "set", "fake", "--force={m}"],
                  ["config", "--{m}"], ["doctor", "--a", "{m}"])
        before = self.path.read_bytes()
        for marker, shape in itertools.product(self.MARKERS, shapes):
            argv = [a.replace("{m}", marker) for a in shape]
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                stdin = io.TextIOWrapper(io.BytesIO(json.dumps({marker: 1}).encode("utf-8")), encoding="utf-8")
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch("sys.stdin", stdin):
                    try:
                        rc = B.main(argv)
                    except SystemExit as e:
                        rc = e.code
                self.assertEqual(rc, 2, err.getvalue())
                self.assertNotIn(marker, out.getvalue() + err.getvalue())
                self.assertEqual(self.path.read_bytes(), before)


class Guards(unittest.TestCase):          # masking, an app that cannot be probed
    def test_paths_user_and_failing_closed(self):
        B._MASKS = None
        self.addCleanup(setattr, B, "_MASKS", None)
        self.assertEqual(B.mask(str(B.PROJECT / "manage.py")), "<PROJECT>" + os.sep + "manage.py")
        self.assertNotIn(str(B.PROJECT).replace("\\", "\\\\"), B.mask(json.dumps(str(B.PROJECT / "a"))))
        self.assertEqual(B.mask_obj({"k": [str(B.PROJECT)], "n": 3}), {"k": ["<PROJECT>"], "n": 3})
        B._MASKS = None
        with mock.patch.object(B, "_roots", side_effect=RuntimeError("boom")):
            self.assertEqual(B.mask("C:\\anything"), "(output withheld: it could not be masked)")

    def test_an_app_that_cannot_be_probed_needs_attention(self):
        machine = ({"python": {}, "git": {}, "pwsh": {}, "checkout": {}, "check": {}, "data_parent": {},
                    "elevated": False}, [])
        with mock.patch.object(B, "in_scope_apps", return_value=["discord"]), \
                mock.patch.object(B, "machine", return_value=machine), \
                mock.patch.object(B, "wiki", return_value=(None, [])), \
                mock.patch.object(B, "_probe_child", return_value={"app": "discord", "error": "x", "timeout": True}), \
                mock.patch.object(B, "index_state", return_value=OK_INDEX):
            rc, out, _err = run("doctor", "--json")
        self.assertEqual(rc, 3)                              # doctor must not say ok
        self.assertTrue(any(x.startswith("discord 9:") for x in json.loads(out)["attention"]))
