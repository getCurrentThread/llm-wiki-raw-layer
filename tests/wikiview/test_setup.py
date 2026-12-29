# -*- coding: utf-8 -*-
"""The setup from the screen over a made-up home: every card of every app from nothing to the end, what a second press
does, what is refused, what the owner reads of each bad end, that no secret is left anywhere, and jobs as the processes
they are: two presses at once, a server that ends, a job that is killed. No task, sign-in, UAC prompt or window."""
import contextlib
import datetime
import errno
import hashlib
import io
import itertools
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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from appkit import archive
from appkit.setup import APP_DATA
from kakaotalk import provision
from rawlayer import cli, conf, launchd, registry, schedule
from rawlayer.capture import fsio, paths, precheck
from rawlayer.capture.config import ConfigError
from tests.core.test_launchd import FakeLaunchctl
from tests.tools.test_bootstrap import Home, icacls
from tests.wikiview import fixtures
from tools import bootstrap as B
from tools import elevate
from wikiview import ingest, machine, server, setup, setup_run

import engine_cli
import engine_types
import engines

PROJECT, UNSUPPORTED = Path(__file__).resolve().parents[2], registry.unsupported
PASSWORD, WORD, CODE, KEY = "abcd efgh ijkl mnop", "Planted pass-word 7", "135 791", "sk-planted-0123456789"
SECRETS = (PASSWORD, PASSWORD.replace(" ", ""), WORD, CODE, CODE.replace(" ", ""), KEY)
ADDRESS, LOGIN, SERVER = "planted.person@example.com", "planted-login", "https://chat.planted.example"
ROAMING = "/".join(APP_DATA)
ROOMS = ["팀 › 공지, 둘", "독서 모임"]
GMAIL = {"do": "gmail", "address": ADDRESS, "password": PASSWORD}
MATTERMOST = {"do": "mattermost", "server": SERVER, "login": LOGIN, "password": WORD, "code": CODE}
KAKAO = {"do": "key", "app": "kakaotalk", "confirm": "restart"}
OK = {"id": "python", "state": "ok"}, {"id": "git", "state": "ok"}, {"id": "pwsh", "state": "ok"}, \
    {"id": "claude", "state": "missing"}
JARGON = re.compile(r"[A-Za-z]+")
NAMES = {"Mac", "macOS", "Spotlight", "Claude", "Code", "Discord", "Notion", "Gmail", "Google", "Mattermost", "Windows", "PC", "Python", "Git",
         "git", "GB", "API", "llm", "wiki"}


class Killed(BaseException):
    """What ends a job's process from outside: nothing of the job runs after it."""


class World(Home):
    """Real here: the configs, the marks, the vaults, `config`, `checkpoint`, `vault`, `agents`, `tasks`, `elevated` and
    `manage.py schedule`, over a task store of the test's own. Made up: the answers of the fetch steps, of a capture,
    the scan, pip and `collect`, what an index holds, and which keys open a room (`opening`): so pycryptodome need not
    be there. `now` is what doctor says of the machine."""

    def setUp(self):
        super().setUp()
        self.calls, self.says, self.total, self.files = [], {}, {}, {}
        self.store, self.never, self.last, self.ends = {}, set(), {}, {}
        self.admin, self.prompt, self.precheck, self.library, self.key = False, "done", None, True, b'{"a": {}}'
        self.pc, self.installed, self.talks, self.ahead, self.busy = "this", None, 7, 0, ()
        self.rooms, self.opening = dict.fromkeys(ROOMS, 1), set()
        self.now = {"git": {"found": True}, "checkout": {"under_profile": True, "work_tree": True, "foreign": False},
                    "data_parent": {"exists": True, "acl": "ok", "search": "ok", "in_work_tree": False}}
        for where, name, value in (
                (setup, "child", self.child), (setup, "_begin", self.begin), (setup_run, "POLL", 0),
                (machine, "python", lambda: (sys.executable, (3, 14))),
                (machine, "machine", lambda: list(OK)),
                (setup, "_now", self.time), (B, "_now", lambda: f"{self.time():%Y-%m-%dT%H:%M:%SZ}"),
                (B, "pc", lambda: self.pc), (B, "_of_windows", lambda _key, _name: self.installed),
                (B, "importable", lambda _module: self.library), (B, "_run", self.manage),
                (provision, "keychain", mock.Mock(verify_dek=lambda key, _room: key.hex() in self.opening)),
                (elevate, "ask", self.elevate), (schedule, "schtasks", self.schtasks),
                (schedule, "elevated", lambda: self.admin), (precheck, "check", self.check),
                (conf, "profile_sid", lambda _home: fsio.token_user_sid()),
                *(() if os.name == "nt" else ((fsio, "token_user_sid", lambda: "S-1-5-21-1"),
                                              (schedule, "python_problem", lambda _exe: None)))):
            self.enterContext(mock.patch.object(where, name, value))
        self.enterContext(mock.patch.dict(os.environ, {fixtures.HOME: str(self.home)}))
        B._MASKS = None
        self.addCleanup(setattr, B, "_MASKS", None)
        self.data = Path(paths.DATA_PARENT)
        self.data.mkdir()
        self.site = server.Site(self.data)

    # ---------- what stands for the PC

    def install(self):
        """The desktop apps and Claude Code are there and signed in."""
        for rel in (f"{ROAMING}/discord/x", f"{ROAMING}/Notion/notion.db", ".claude/projects/x",
                    "AppData/Local/Kakao/KakaoTalk/users/0a1b/appstate.dat"):
            self.put(rel)

    def time(self):
        """The clock, which a test sets ahead: the marks, the runs and the jobs count in seconds."""
        return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=self.ahead)

    def check(self, _root):
        if self.precheck:
            raise ConfigError(self.precheck)

    def schtasks(self, what, _tn, task, *how):
        if task.endswith("-capture") and not self.admin:
            return 1, "", "ERROR: Access is denied."
        if what == "/Create":
            self.store[task] = Path(how[1]).read_text(encoding="utf-16")
            self.never.add(task)
        elif task.endswith("\\"):
            return 0, "\n".join(self.info(name) for name in self.store if name.startswith(task)), ""
        elif task in self.last and self.last[task] is None:
            return 1, "", "schtasks could not run (TimeoutExpired)"
        elif task not in self.store:
            return 1, "", "ERROR: The system cannot find the file specified."
        elif what == "/Run":
            self.never.discard(task)
            self.log(task.rpartition("\\")[2].removesuffix("-capture"))
        elif how == ("/XML",):
            return 0, self.store[task], ""
        else:
            return 0, self.info(task), ""
        return 0, "", ""

    def info(self, task):
        last = 0x41303 if task in self.never else self.last.get(task, 0)
        return f'"PC","{task}","tomorrow","Ready","Interactive only","today","{last}","N/A"'

    def log(self, app, said="", rc=0):
        """A run of the app's task: what it leaves in task.log. `ends` says how the next one goes, None: not at all."""
        said, rc = self.ends.pop(app, (said, rc)) or (None, 0)
        if said is None:
            return
        at = f"{self.time():%Y-%m-%dT%H:%M:%SZ}"
        file = paths.data_root(app) / "reports/task.log"
        file.parent.mkdir(exist_ok=True)
        with file.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"run\n{said}\n{at} step=capture rc={rc} seconds=3\n{at} step=index rc=0 seconds=1\n")
        self.last[rf"\llm-wiki\{app}-capture"] = rc

    def elevate(self, argv):
        if self.prompt != "done":
            return self.prompt, None
        self.admin = True
        try:
            with mock.patch.object(elevate, "answer") as answer:
                self.command(*argv[argv.index("_elevated"):], "--answer", "x")
        finally:
            self.admin = False
        return "done", json.loads(json.dumps(answer.call_args.args[1]))

    # ---------- what stands for the programs

    def child(self, _python, argv, given="", timeout=None):
        """setup.child: every command that the server or a job starts comes by here."""
        self.calls.append((argv, given))
        if argv[:2] == [setup_run.BOOT, "doctor"]:
            return 0, json.dumps(self.doctor([x for x in argv if x in registry.table()])), ""
        if argv[0] == setup_run.BOOT:
            with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(given.encode("utf-8")))):
                return self.command(*argv[1:])
        if argv[0] == "manage.py":
            return self.manage(["", "", "", *argv])
        module, words = argv[1], argv[2:]
        if module == "pip":
            if self.says.get("pip"):
                return self.says["pip"].pop(0)
            self.library = True
            return 0, "", ""
        if words[0] == "rooms":
            return 0, json.dumps(self.rooms), ""
        if words[0] == "opens":
            try:
                return 0, json.dumps(setup_run.opens(words[1])) + "\n", ""
            except OSError:                 # a process of its own ends with that
                return 1, "", ""
        if words[0] == "manage":
            return self.manage(["", "", "", "", *json.loads(given)])
        return self.fetch(module.partition(".")[0], words)

    def doctor(self, apps):
        """What doctor builds, of the same probes, from the evidence of this home."""
        out, data = {}, {**self.now["data_parent"], "locked": B.locked(self.data)}
        for app in apps or setup.APPS:
            p = self.probe(app)
            index = {"state": "ok", "total": self.total[app]} if app in self.total else {"state": "missing"}
            index = {"state": "busy"} if app in self.busy else index
            step, why = B.next_step(app, p, index)
            out[app] = {**p, "index": index, "next": {"step": step, "why": why}}
        here = {**self.now, "data_parent": data, "pc": self.pc}
        return json.loads(json.dumps({"machine": here, "apps": out, "attention": [],
                                      **({} if apps or not (wiki := B.wiki()[0]) else {"wiki": wiki})}))

    def manage(self, argv, **_how):
        what, app, *more = [str(x) for x in argv[4:]]
        if what == "schedule":
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    mock.patch.multiple(registry, _current=None, _selected=None):
                return cli.main([what, app, *more]), out.getvalue(), err.getvalue()
        if self.says.get(what):
            return self.says[what].pop(0)
        if what == "setup" and "--scan" in more:
            keystore = Path(self.config(app)["sources"]["keystore"])
            keystore.parent.mkdir(exist_ok=True)
            old, found = provision.read_keystore(keystore), json.loads(self.key)
            keystore.write_bytes(self.key)
            whole = provision.keep(self.config(app)["sources"]["kakao_user_dir"], found, old)
            if whole != found:
                provision.write_keystore(str(keystore), whole)
        elif what == "setup":
            self.write(app, self.made(app))
        elif what == "capture":
            self.total[app] = self.talks
            self.log(app, "capture done", rc=0 if self.talks else 3)
            return 0 if self.talks else 3, "", ""
        elif what == "check":
            return 0, "check: ok head_seq=3 differing_rows=0\n", ""
        elif what == "search":
            return 0, json.dumps({"total": self.total.get(app, 0)}), ""
        elif what == "collect":
            files = self.files.setdefault(app, {"files": 2, "written": 2, "unchanged": 0, "held": 1})
            said = " ".join(f"{k}={v}" for k, v in files.items())
            if "--dry-run" not in more:
                files.update(written=0, unchanged=files["files"])
            return 0, f"collect: {app} {said}\n", ""
        return 0, "", ""

    def fetch(self, app, words):
        """What a fetch step answers: the next of says[app], else that all went well."""
        collects = "--capture" in words
        said = self.says[app].pop(0) if self.says.get(app) else \
            {"status": "ok", "messages_written": 5, "limited": str(setup.APPS[app].first) in words} if collects else \
            {"status": "authenticated"}
        if "--login" in words and said["status"] == "authenticated":
            setup.secret_file(app).write_bytes(b"session-of-the-server")
        if collects and said["status"] == "ok":
            self.total[app] = self.total.get(app, 0) + said["messages_written"]
            self.log(app, "capture done")
        return (0 if said["status"] in ("ok", "authenticated") else 2), json.dumps(said) + "\n", ""

    # ---------- the presses

    def begin(self, site, key, ask):
        """setup._begin with the job in this process."""
        folder = setup.folder(site.data) / "jobs"
        folder.mkdir(parents=True, exist_ok=True)
        setup_run.work(setup_run.Job(folder / f"{key}.json", json.loads(json.dumps(ask))))
        return 202, {"started": True}

    def press(self, **ask):
        return setup.press(self.site, {}, ask)

    def go(self, **ask):
        """What the job of a press left in its file. Whatever its end, no second copy of a secret stays."""
        self.assertEqual(self.press(**ask), (202, {"started": True}))
        self.assertEqual(self.aside(), [])
        key = setup.ASKS[ask["do"]].key
        return setup.running(self.site, {}, None)[1]["jobs"][ask["app"] if key == "app" else key]

    def killed(self, nth, after, **ask):
        """Whether the job of a press was killed at its nth command, before that or after it."""
        count = itertools.count(1)
        return self.killed_at(lambda _argv: next(count) == nth, after, **ask)

    def killed_at(self, which, after=True, **ask):
        """The same at the command that has this word."""
        def child(python, argv, given="", timeout=None):
            now = which(argv) if callable(which) else which in argv
            if now and not after:
                raise Killed
            answer = self.child(python, argv, given, timeout)
            if now:
                raise Killed
            return answer
        with mock.patch.object(setup, "child", child):
            try:
                self.press(**ask)
            except Killed:
                return True
        return False

    def credential(self, app):
        """What a sign-in or a search for the key replaces."""
        file, held = setup.secret_file(app), self.config(app)
        return file.read_bytes() if file.is_file() else None, [
            held.get(name) for name in ("gm_imap_user", "mm_url", "mm_exclude_patterns")]

    def ends_with(self, reason, says, **ask):
        """The job fails for this reason, and what the owner reads has these words."""
        job = self.go(**ask)
        self.assertEqual((job["state"], job["reason"]), ("failed", reason), job)
        self.assertRegex(job["message"], says)
        return job

    def done(self, **ask):
        job = self.go(**ask)
        self.assertEqual((job["state"], job["reason"]), ("done", ""), job)
        return job

    def look(self):
        code, answer = setup.look(self.site, {}, None)
        self.assertEqual(code, 200)
        return json.loads(json.dumps(answer))

    def at(self):
        now = self.look()["now"]
        return now and (now["card"], now["app"])

    def set_up(self, *apps, to):
        """The apps are done up to the card `to`, the way a press does it."""
        self.install()
        self.press(do="choose", apps=list(apps))
        for _ in range(12 * len(apps)):
            card, app = self.at()
            if card == to:
                return
            self.press_card(card, app)
        self.fail(f"it did not come to {to}")

    def press_card(self, card, app):
        if card == "yours":
            return self.done(**{"gmail": GMAIL, "mattermost": MATTERMOST}.get(app, {"do": "look", "app": app}))
        if card == "key":
            return self.done(do="key", app=app, confirm="restart")
        if card == "wiki":
            return self.press(do="wiki", yes=True)
        if card == "skills":
            return self.done(do="skills", changes=len(self.look()["wiki"]["skills"]["changes"]))
        if card == "engine":
            return self.press(do="engine", vaults=self.site.names(), engine="claude-code", company="Anthropic")
        if card == "send":
            return self.send(app=app, since=None, rooms=ROOMS[:1] if app == "kakaotalk" else None)
        return self.done(do=card, **({"app": app} if app else {}), **({"replace": []} if card == "register" else {}))

    def send(self, replace=(), **some):
        """The files are counted, and then that many are sent."""
        files = self.done(do="count", **some)["counts"]["files"]
        return self.done(do="send", files=files, **some, **dict(replace))

    def aside(self):
        return [*self.data.rglob("*.before")]

    def copied(self):
        """What makes this home again what it is now."""
        copy = Path(self.enterContext(tempfile.TemporaryDirectory()), "home")
        shutil.copytree(self.home, copy)

        def again():
            shutil.rmtree(self.home)
            shutil.copytree(copy, self.home)
        return again

    def marks(self, app):
        return set(B.read_checkpoints(paths.data_root(app)))

    def tree(self):
        """Every file of the home by its bytes and time, without what a job writes about itself."""
        return {str(p.relative_to(self.home)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                for p in self.home.rglob("*") if p.is_file() and p.parent.name != "jobs"}


class TheWay(World):
    def test_from_nothing_to_the_end_and_a_second_time_without_a_byte(self):
        """All six apps and the wiki, only by what the screen says is next. Then every press again."""
        self.install()
        self.assertEqual(self.at(), ("apps", None))
        self.press(do="choose", apps=list(setup.APPS))
        went = []
        while (now := self.at()) != ("ingest", None):
            self.assertNotIn(now, went)
            went.append(now)
            self.press_card(*now)
        of = {app: [card for card, a in went if a == app] for app in (*setup.APPS, None)}
        for app in ("claudecode", "discord", "notion", "gmail", "mattermost"):      # `make` finds what is on the PC
            mine = ["yours"] if app in ("gmail", "mattermost") else []
            self.assertEqual(of[app], ["make", *mine, "first", "all", "send"])
        self.assertEqual(of["kakaotalk"], ["make", "key", "first", "send"])
        self.assertEqual(of[None], ["register", "verify", "wiki", "skills", "vault", "engine", "tasks"])
        live = {"5.7", "5.8", "5.9", "5.10"}
        fetched = {"5.1", "5.3", "5.4", "5.5", "genesis_complete", "5.6"}
        self.assertEqual(self.marks("discord"), live | fetched)
        self.assertEqual(self.marks("gmail"), live | fetched - {"5.5", "5.6"} | {"6.1.5", "6.1.6"})
        self.assertEqual(self.marks("kakaotalk"), live | {"6.5.1", "5.3", "6.5.2", "6.5.4"})
        prompts = [argv for argv, _given in self.calls if "elevated" in argv]
        self.assertEqual([argv[2] for argv in prompts], ["install", "status"])          # one for all apps, twice
        self.assertEqual(engines.load(self.data)["vaults"]["dev-brain"]["engine"], "claude-code")

        look, before = self.look(), self.tree()
        self.assertEqual({row["state"] for row in look["cards"]} - {"done"}, {"now"})
        for app, entry in look["apps"].items():
            self.assertEqual((entry["step"], entry["need"], entry["sent"]), ("8", "", True), app)
            self.assertEqual((entry["task"], entry["quiet_days"], bool(entry["checked"])), ("unknown", 0, True))
        for card, app in went:
            if card not in ("yours", "key", "send", "wiki", "engine", "verify"):        # these ask for something new
                self.assertEqual(self.press_card(card, app)["message"], setup_run.ALREADY, (card, app))
        self.done(do="look", app="discord")
        self.assertEqual(self.press(do="key", app="kakaotalk", confirm="restart")[1]["error"], "replace")
        self.press(do="wiki", yes=True)
        self.press(do="choose", apps=list(setup.APPS))
        self.press_card("engine", None)
        self.assertEqual(self.tree(), before)

    def test_nothing_is_written_by_looking(self):
        for case in ("a new PC", "a PC that is set up"):
            with self.subTest(case):
                before = self.tree()
                look = self.look()
                setup.running(self.site, {}, None)
                setup.rooms(self.site, {"app": "discord"}, None)
                self.assertEqual((self.tree(), look["started"]), (before, False))
            self.install()
            self.write("discord", self.made("discord"))
        self.assertIsNone(look["now"])                          # it has an app: the overview is what to show
        self.assertEqual([app for app, entry in look["apps"].items() if entry["chosen"]], ["discord"])

    def test_what_stands_between_an_app_and_its_card(self):
        self.press(do="choose", apps=["discord"])
        self.assertEqual(self.at(), ("make", "discord"))
        self.done(do="make", app="discord")
        self.assertEqual((self.at(), self.look()["apps"]["discord"]["need"]), (("yours", "discord"), "discord-app"))
        self.ends_with("desktop_missing", "Discord 앱.*설치하고 로그인", do="look", app="discord")
        self.ends_with("order", "앞 단계", do="first", app="discord")
        self.install()
        self.done(do="look", app="discord")
        self.assertEqual(self.at(), ("first", "discord"))

    def test_what_was_put_off_and_what_needs_it(self):
        self.install()
        self.press(do="choose", apps=["discord", "notion"])
        self.press(do="skip", card="make", app="discord")
        rows = {(row["card"], row["app"]): row["state"] for row in self.look()["cards"]}
        self.assertEqual({state for (_card, app), state in rows.items() if app == "discord"}, {"skipped"})
        self.assertEqual((rows["register", None], self.at()), ("later", ("make", "notion")))
        self.press(do="unskip", card="first", app="discord")
        self.assertEqual(self.at(), ("make", "discord"))
        for app in ("discord", "notion"):
            self.press(do="skip", card="make", app=app)
        self.press(do="wiki", yes=False)
        self.assertIsNone(self.at())                            # nobody is left to register: the overview

    def test_the_other_app_goes_on_while_a_job_runs(self):
        self.set_up("gmail", "mattermost", to="all")
        self.assertEqual(self.at(), ("all", "gmail"))
        with mock.patch.object(setup, "_held", lambda lock: lock.name == "gmail.lock"):
            file = setup.folder(self.data) / "jobs/gmail.json"
            file.write_text(json.dumps({**json.loads(file.read_text("utf-8")), "state": "running"}), encoding="utf-8")
            self.assertEqual(self.at(), ("make", "mattermost"))
            self.assertEqual(self.look()["jobs"]["gmail"]["state"], "running")

    @unittest.skipUnless(os.name == "nt", "the paths are Windows'")
    def test_a_folder_that_came_from_another_pc(self):
        """Everything is there but the task, the paths are another home's, and KakaoTalk's key is another PC's."""
        self.set_up("discord", "kakaotalk", to="wiki")
        for app in ("discord", "kakaotalk"):
            text = json.dumps(self.config(app)).replace(json.dumps(str(self.home))[1:-1], r"C:\\Users\\someone")
            self.write(app, json.loads(text))
        self.pc, self.store = "another", {}
        look = self.look()
        self.assertEqual((look["now"], look["apps"]["discord"]["step"]), ({"card": "moved", "app": "discord"}, "5.3"))
        job = self.done(do="moved", app="discord")
        self.assertEqual((job["counts"]["unset"], job["counts"]["moved"] > 1), (0, True))
        self.assertEqual(self.config("discord")["data_root"], str(paths.data_root("discord")))
        self.done(do="moved", app="kakaotalk")
        self.assertEqual(self.at(), ("key", "kakaotalk"))
        self.assertEqual(self.press(do="key", app="kakaotalk", confirm="restart")[1]["error"], "replace")
        self.done(do="key", app="kakaotalk", confirm="restart", replace=True)
        self.assertEqual(self.at(), ("register", None))
        self.done(do="register", replace=[])
        self.assertEqual(self.at(), ("verify", None))
        self.done(do="verify")
        self.assertEqual(self.at(), ("wiki", None))

    @unittest.skipUnless(os.name == "nt", "the paths are Windows'")
    def test_a_program_that_is_not_there_is_unset_and_asked_for_again(self):
        self.write("discord", {**self.made("discord"), "data_root": r"C:\Users\someone\llm-wiki-data\raw\discord",
                               "sources": {"dc_archive": r"C:\Users\someone\llm-wiki-data\raw\discord\archive"},
                               "dc_desktop_path": r"C:\Users\someone\AppData\Roaming\discord"})
        self.press(do="choose", apps=["discord"])
        self.assertEqual(self.done(do="moved", app="discord")["counts"], {"moved": 2, "unset": 1})
        self.assertEqual((self.at(), self.look()["apps"]["discord"]["need"]), (("yours", "discord"), "discord-app"))

    @unittest.skipUnless(os.name == "nt", "the paths are Windows'")
    def test_the_settings_from_before_a_move_stay_beside_them(self):
        """As the card says: each under a name of its own, whatever is changed later and however often the data moves."""
        self.set_up("discord", to="first")
        path, here = setup_run.held("discord"), json.dumps(self.config("discord"))
        first, second = (here.replace(json.dumps(str(self.home))[1:-1], rf"C:\\Users\\{user}") for user in ("one", "two"))
        for text in (first, second, second):
            path.write_text(text, encoding="utf-8")
            (self.home / ROAMING / "discord").rename(self.home / "gone")
            self.assertEqual(self.done(do="moved", app="discord")["counts"]["unset"], 1)    # the config is written twice
            (self.home / "gone").rename(self.home / ROAMING / "discord")
            self.done(do="look", app="discord")
        self.assertEqual({p.name: p.read_text("utf-8") for p in path.parent.glob("config.json.moved*")},
                         {"config.json.moved": first, "config.json.moved-2": second})

    def test_marks_from_before_marks_named_their_pc(self):
        """They are of this Windows, unless it was installed after them: then the task and the key are to be made."""
        self.set_up("discord", "kakaotalk", to="wiki")
        for app in ("discord", "kakaotalk"):
            file = paths.data_root(app) / "reports" / B.CHECKPOINT
            file.write_text(re.sub(r',\s*"pc": "this"', "", file.read_text("utf-8")), encoding="utf-8")
            self.assertNotIn('"pc"', file.read_text("utf-8"))
        prompts = sum("elevated" in argv for argv, _given in self.calls)
        for self.installed, at in ((None, ("wiki", None)), (self.time().timestamp() - 3600, ("wiki", None)),
                                   (self.time().timestamp() + 3600, ("key", "kakaotalk"))):
            with self.subTest(installed=self.installed):
                self.assertEqual(self.at(), at)
        self.installed -= 7200
        self.assertEqual(self.done(do="register", replace=[])["message"], setup_run.ALREADY)
        self.assertEqual(sum("elevated" in argv for argv, _given in self.calls), prompts)
        self.done(do="verify")                                  # a gate that passes again names the PC from then on
        self.assertEqual(B.read_checkpoints(paths.data_root("discord"))["5.10"]["pc"], "this")

    @unittest.skipUnless(os.name == "nt", "Windows' ACLs")
    def test_a_windows_that_was_installed_again(self):
        """The data is there, but it is of the account of before, which alone may read it. What the wizard stored and
        the tasks went with that Windows, and the marks are from before marks named their PC."""
        apps = ["discord", "gmail", "kakaotalk"]
        self.set_up(*apps, to="skills")
        for app in apps:
            file = paths.data_root(app) / "reports" / B.CHECKPOINT
            file.write_text(re.sub(r',\s*"pc": "this"', "", file.read_text("utf-8")), encoding="utf-8")
        shutil.rmtree(setup.folder(self.data))
        self.store, self.pc, self.installed = {}, "new", self.time().timestamp() + 60
        self.ahead = 2
        self.addCleanup(icacls, self.data, "/reset")
        icacls(self.data, "/deny", f"*{fsio.token_user_sid()}:(OI)(CI)(RD)")
        with self.assertRaises(PermissionError):
            os.listdir(self.data)

        look = self.look()
        self.assertEqual(look["cards"], [{"card": "programs", "app": None, "state": "done"},
                                         {"card": "folder", "app": None, "state": "now"}])
        self.assertEqual((look["now"]["card"], look["folder"]["problem"], look["apps"]), ("folder", "locked", {}))
        self.assertRegex(look["folder"]["text"], "데이터는 그대로.*지우는 것은 없습니다")
        self.assertEqual((look["wiki"]["wanted"], look["wiki"]["missing"], look["wiki"]["problem"]), (None, [], ""))
        calls = len(self.calls)
        for ask in ({"do": "choose", "apps": ["gmail"]}, {"do": "wiki", "yes": False}, {"do": "make", "app": "gmail"},
                    {"do": "skip", "card": "make", "app": "gmail"}, {"do": "unskip", "card": "make", "app": "gmail"},
                    GMAIL, {"do": "register", "replace": []}, {"do": "vault"}, {"do": "skills", "changes": 1},
                    {"do": "tasks"}, {"do": "engine", "vaults": ["second-brain"], "engine": "codex", "company": "OpenAI"}):
            with self.subTest(ask=ask):
                code, answer = self.press(**ask)
                self.assertEqual((code, answer["error"]), (409, "locked"))
        self.assertEqual((len(self.calls), setup.folder(self.data).exists()), (calls, False))

        self.assertEqual(self.done(do="protect")["message"], setup_run.DONE["protect"])
        look = self.look()
        rows = {(row["card"], row["app"]): row["state"] for row in look["cards"]}
        self.assertEqual([app for app in look["apps"] if look["apps"][app]["chosen"]], apps)
        self.assertEqual([look["apps"][app]["every_hours"] for app in ("discord", "notion")], [3, 6])
        self.assertEqual(look["folder"]["problem"], "")
        self.assertNotIn("done", (rows["register", None], rows["verify", None]))        # though each app has the mark
        self.press(do="choose", apps=apps)
        self.assertEqual(self.at(), ("key", "kakaotalk"))
        self.done(**KAKAO, replace=True)
        self.assertEqual(self.at(), ("register", None))
        self.done(do="register", replace=[])
        self.assertEqual(sorted(self.store), sorted(rf"\llm-wiki\{app}-capture" for app in apps))

    def test_what_was_put_off_puts_off_what_needs_it(self):
        self.set_up("discord", to="register")
        self.press(do="skip", card="register", app=None)
        rows = {row["card"]: row["state"] for row in self.look()["cards"]}
        self.assertEqual((rows["register"], rows["verify"], self.at()), ("skipped", "skipped", ("wiki", None)))

    def test_a_file_that_cannot_be_read_hides_nothing_else(self):
        self.set_up("discord", to="send")
        self.put("llm-wiki-data/jobs/wiki-ingest/state.json", b"")
        for said in (b"", b"[]", b'{"apps": ["discord"]}'):
            with self.subTest(said=said):
                (setup.folder(self.data) / "setup.json").write_bytes(said)
                look = self.look()
                self.assertEqual((look["started"], look["apps"]["discord"]["chosen"]), (False, True))
        self.press(do="choose", apps=["discord"])
        self.assertEqual((self.look()["started"], self.at()), (True, ("send", "discord")))

    def test_a_capture_that_holds_back_with_a_key_that_opens_a_room(self):
        """It ends with 3 also when many old talks are gone from the client (the guard of rawlayer/core/capture.py): what
        is new is committed, and another key would change nothing."""
        self.held_back(True, "suspect", "새 대화는 저장했고", "register")

    def test_a_capture_that_holds_back_with_a_key_that_opens_none(self):
        self.held_back(False, "shut", "열쇠를 다시 찾", "key")

    def held_back(self, opens, reason, says, card):
        self.set_up("kakaotalk", to="register")
        self.key_of_a_room()
        self.ends["kakaotalk"] = ("capture done suspect=1\n  edb status=suspect put=3 absent=0", 3)
        self.opening = {"0a" * 32} if opens else set()
        self.ends_with(reason, says, do="register", replace=[])
        self.assertEqual(self.at()[0], card)

    def test_a_key_of_another_pc_that_opens_a_room_stays(self):
        """The data came with the client's own folder."""
        self.set_up("kakaotalk", to="register")
        self.key_of_a_room()
        self.pc = "another"
        for self.opening, card in (({"0a" * 32}, "register"), (set(), "key")):
            with self.subTest(opening=self.opening):
                self.assertEqual(self.at()[0], card)

    def key_of_a_room(self):
        setup.secret_file("kakaotalk").write_text(json.dumps({"chat_data\\chatLogs_1.edb": {"key_hex": "0a" * 32}}),
                                                  encoding="utf-8")

    def test_a_key_that_opened_nothing_is_looked_for_again(self):
        self.set_up("kakaotalk", to="first")
        self.talks = 0
        self.ends_with("empty", "열쇠를 다시 찾", do="first", app="kakaotalk")
        entry = self.look()["apps"]["kakaotalk"]
        self.assertEqual(self.at(), ("key", "kakaotalk"))
        self.assertEqual((entry["total"], entry["replace"], entry["need"]), (0, "key", "key"))
        self.ahead = 1
        self.done(do="key", app="kakaotalk", confirm="restart", replace=True)
        self.assertEqual(self.at(), ("first", "kakaotalk"))
        self.talks = 7
        self.done(do="first", app="kakaotalk")

    def test_the_tool_for_the_key_has_a_press_of_its_own(self):
        self.set_up("kakaotalk", to="key")
        self.library = False
        self.assertEqual(self.look()["apps"]["kakaotalk"]["need"], "library")
        self.done(do="library", app="kakaotalk")
        self.assertEqual(self.look()["apps"]["kakaotalk"]["need"], "key")
        self.assertIn("--only-binary=:all:", next(argv for argv, _g in self.calls if "pip" in argv))

    def test_a_python_of_all_users_that_pip_may_not_write_to(self):
        self.set_up("kakaotalk", to="key")
        self.library, no = False, PermissionError(errno.EACCES, "Permission denied", "C:\\Python\\x")
        said = ["ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied: 'C:\\Python\\x'\n"
                "Consider using the `--user` option or check the permissions.\n"]
        with contextlib.suppress(ImportError):          # and as the pip of this Python says it
            from pip._internal.commands import install  # noqa: PLC0415
            said.append(install.create_os_error_message(no, False, False))
        for err in said:
            self.says["pip"] = [(1, "", err)]
            self.ends_with("all_users", "관리자 권한.*부탁합니다", do="library", app="kakaotalk")
        self.says["pip"] = [(1, "", "ERROR: No matching distribution found for pycryptodome")]
        self.ends_with("library", "인터넷", do="library", app="kakaotalk")

    def test_the_folder_card(self):
        self.now["data_parent"]["acl"] = "readable by another account"
        self.press(do="choose", apps=["discord"])
        look = self.look()
        self.assertEqual((look["now"]["card"], look["folder"]["problem"]), ("folder", "acl"))
        self.assertRegex(look["folder"]["text"], "니다")
        for how, reason in (("declined", "declined"), ("failed", "acl")):
            said = json.dumps({"elevated": how, "acl": "x"})
            with mock.patch.object(self, "command", return_value=(3, said, "")):
                self.ends_with(reason, "니다", do="protect")
        with mock.patch.object(self, "command", return_value=(0, '{"elevated": null, "acl": "ok"}', "")):
            self.done(do="protect")
        self.now["data_parent"].update(acl="ok", search="indexed")
        self.assertEqual(self.look()["folder"]["problem"], "search")
        self.now["checkout"]["under_profile"] = False
        self.assertRegex(self.look()["folder"]["text"], "사용자 폴더 안으로")

    def test_the_project_folder_and_git(self):
        """Without Git its card says so, not the folder's. Of a folder of another account nothing has to wait."""
        self.press(do="choose", apps=["discord"])
        for git, checkout, problem, ready in (
                (False, {"work_tree": False, "foreign": False}, "", True),
                (True, {"work_tree": False, "foreign": False}, "git", False),
                (True, {"work_tree": False, "foreign": True}, "owner", True)):
            with self.subTest(problem=problem):
                self.now["git"]["found"] = git
                self.now["checkout"].update(checkout)
                look = self.look()
                self.assertEqual((look["folder"]["problem"], look["now"]["card"]),
                                 (problem, "make" if ready else "programs"))
        self.assertRegex(look["folder"]["text"], "수집은 그대로 되지만.*부탁합니다")


class Collecting(World):
    def test_all_goes_on_while_there_is_progress(self):
        """Mattermost's runs end by their own time: each is followed by another, and its numbers add up."""
        self.set_up("mattermost", to="all")
        part = {"status": "ok", "posts_written": 1000, "limited": True}
        before = self.total["mattermost"]
        self.says["mattermost"] = [{**part, "messages_written": 0}, {**part, "messages_written": 0, "errors": 2},
                                   {"status": "ok", "messages_written": 0, "posts_written": 7, "limited": False}]
        job = self.done(do="all", app="mattermost")
        self.assertEqual((job["counts"]["new"], job["counts"]["total"]), (2007, before))
        self.assertIn("genesis_complete", self.marks("mattermost"))
        self.assertIs(self.config("mattermost")["mm_sync"], True)

    def test_a_run_without_progress_ends_it_and_the_next_press_goes_on(self):
        self.set_up("gmail", to="all")
        self.busy = ("gmail",)                  # the scheduled run has the index
        self.ends_with("busy", "몇 분 뒤 다시", do="all", app="gmail")
        self.busy = ()
        some = {"status": "ok", "messages_written": 1000, "limited": True}
        for end, reason in (({"status": "transport_error"}, "daily_cap"),
                            ({**some, "messages_written": 0, "errors": 1}, "daily_cap"),
                            ({**some, "messages_written": 0}, "no_progress"),
                            ({"status": "auth_required"}, "auth_required")):
            with self.subTest(end=end):
                self.says["gmail"] = [some, end]
                job = self.ends_with(reason, "다시", do="all", app="gmail")
                self.assertEqual(job["counts"]["new"], 1000)
                self.assertEqual((self.at(), "genesis_complete" in self.marks("gmail")), (("all", "gmail"), False))
        self.assertRegex(setup_run.text("daily_cap", "gmail"), "내일 다시")
        self.done(do="all", app="gmail")
        self.assertIn("1000", next(argv for argv, _given in reversed(self.calls) if "--max-items" in argv))

    def test_a_run_that_would_not_fit_into_the_time_of_the_task(self):
        self.set_up("discord", to="all")
        steps = [("x step=capture rc=0 seconds=2701", "capture", 0)]
        with mock.patch.object(setup_run, "last_steps", return_value=steps):
            self.ends_with("slow", "45분", do="all", app="discord")
        self.assertIs(self.config("discord")["dc_sync"], False)         # nothing is turned on that cannot run
        self.assertIn(" 90분이 넘게", setup_run.text("slow", "kakaotalk"))    # its task may run for two hours

    def test_the_ends_of_a_collection(self):
        """What a run says (llm.md 9) against what the owner reads."""
        self.set_up("discord", to="first")
        for said, reason, words in (
                ({"status": "collector_busy"}, "busy", "몇 분 뒤 다시"),
                ({"status": "source_missing"}, "desktop_missing", "설치하고 로그인"),
                ({"status": "unsupported_cache_schema"}, "desktop_new", "새 버전"),
                ({"status": "api_error", "http_status": 302}, "redirect", "주소창"),
                ({"status": "api_error", "http_status": 500}, "api_error", "잠시 뒤"),
                ({"status": "account_changed"}, "account_changed", "처음 쓰던 계정")):
            with self.subTest(said=said):
                self.says["discord"] = [said]
                self.ends_with(reason, words, do="first", app="discord")
        for log, reason, words in (("capture busy", "busy", "몇 분 뒤"), ("refused: disk_floor=yes", "disk", "20GB"),
                                   ("capture suspect", "suspect", "한꺼번에")):
            with self.subTest(log=log):
                self.ends["discord"] = (log, 75)
                with mock.patch.object(self, "fetch", self.failing(self.fetch)):
                    self.ends_with(reason, words, do="first", app="discord")
        for refusal, reason in (("the data folder is not excluded from Windows Search", "search"),
                                ("ACL: another account may read it", "acl"), ("inside a git work tree", "inside")):
            with self.subTest(refusal=refusal):
                self.precheck, self.says["discord"] = refusal, [{"status": "refused"}]
                self.ends_with(reason, "니다", do="first", app="discord")

    def failing(self, fetch):
        """A fetch step whose capture ends badly, by its exit code, and commits nothing."""
        def fails(app, words):
            answer = fetch(app, words)
            self.total.clear()
            return (75 if "--capture" in words else 0, *answer[1:])
        return fails

    def test_what_the_check_finds(self):
        self.set_up("discord", to="first")
        for says, reason in ((("check", (75, "", "state is busy")), "busy"),
                             (("check", (3, "head_seq=3 differing_rows=2", "")), "ledger"),
                             (("search", (75, "", "")), "busy"), (("search", (0, '{"total": 0}', "")), "empty")):
            with self.subTest(says=says):
                self.says[says[0]] = [says[1]]
                self.ends_with(reason, "니다", do="first", app="discord")
                self.total.clear()
        self.assertNotIn("5.5", self.marks("discord"))


class SignIn(World):
    def test_no_secret_is_anywhere(self):
        """Across all that the jobs of every sign-in write, start and answer, the good ends and the bad ones."""
        self.press(do="choose", apps=["gmail", "mattermost"])
        answers = []
        for app, ask in (("gmail", GMAIL), ("mattermost", MATTERMOST)):
            self.done(do="make", app=app)
            for said in ({"status": "auth_failed"}, {"status": "mfa_required"}, {"status": "transport_error"}):
                self.says[app] = [said]
                answers.append(self.go(**ask))
            answers.append(self.done(**ask))
            answers.append(self.press(**ask))
        self.press(do="wiki", yes=True)
        self.done(do="vault")
        engine = {"do": "engine", "engine": "claude-api", "company": "Anthropic", "key": KEY}
        answers += [self.press(**engine, vaults=vaults) for vaults in (["second-brain"], [])]
        answers += [self.look(), setup.running(self.site, {}, None)]
        shown = json.dumps(answers, ensure_ascii=False) + json.dumps([argv for argv, _given in self.calls])
        for secret in (*SECRETS, ADDRESS, LOGIN, "planted.example"):
            self.assertNotIn(secret, shown)
        holds = {secret: [p.relative_to(self.data).as_posix() for p in self.home.rglob("*") if p.is_file()
                          and secret.encode() in p.read_bytes()] for secret in SECRETS}
        self.assertEqual({k: v for k, v in holds.items() if v},
                         {SECRETS[1]: [setup.secret_file("gmail").relative_to(self.data).as_posix()],
                          KEY: ["keys/claude-api.txt"]})
        self.assertEqual([given for argv, given in self.calls if "--login" in argv][-1], f"{LOGIN}\n{WORD}\n135791\n")

    def test_a_sign_in_that_fails_leaves_all_as_it_was(self):
        self.set_up("gmail", to="first")
        before = self.tree()
        self.says["gmail"] = [{"status": "auth_required"}]
        self.ends_with("auth_required", "앱 비밀번호를 새로", **{**GMAIL, "password": "x" * 16, "replace": True})
        after = self.tree()
        self.assertEqual({k: v[0] for k, v in after.items() if not k.endswith(".prev")},
                         {k: v[0] for k, v in before.items() if not k.endswith(".prev")})
        self.assertEqual(self.at(), ("first", "gmail"))

    def test_another_account_than_the_archives_changes_nothing(self):
        """Gmail's address says it before any sign-in, Mattermost after one: the archive has the digest of its own."""
        self.set_up("gmail", "mattermost", to="register")
        archive.bind(self.config("gmail")["sources"]["gm_archive"], ADDRESS)
        files = [setup.secret_file("mattermost"), setup_run.held("mattermost")]
        files[0].write_bytes(b"the session of the archive's account")
        before, calls = [file.read_bytes() for file in files], len(self.calls)
        self.ends_with("account_changed", "처음 쓰던 계정으로",
                       **{**GMAIL, "address": "other@example.com", "password": "x" * 16, "replace": True})
        self.assertFalse([argv for argv, _given in self.calls[calls:] if "--auth-check" in argv])
        self.done(**{**GMAIL, "address": ADDRESS.title(), "replace": True})
        self.says["mattermost"] = [{"status": "authenticated"}, {"status": "authenticated", "same_account": False}]
        self.ends_with("account_changed", "섞이지 않게",
                       **{**MATTERMOST, "server": "https://other.planted.example", "replace": True})
        self.assertEqual([file.read_bytes() for file in files], before)
        self.says["mattermost"] = [{"status": "authenticated"}, {"status": "authenticated", "same_account": True}]
        self.done(**{**MATTERMOST, "server": "https://moved.planted.example", "replace": True})
        self.assertEqual(self.config("mattermost")["mm_url"], "https://moved.planted.example")

    def test_a_sign_in_that_is_stopped(self):
        """Killed before and after each command of its job. The next press, another one or the same, asks what is there
        now: what is good stays, of what is refused the one from before comes back, and without an answer nothing
        changes. The same press goes on then without a word about replacing."""
        for app, first in itertools.product(("gmail", "mattermost", "kakaotalk"), (True, False)):
            pc = World()
            pc.setUp()
            self.addCleanup(pc.doCleanups)
            pc.set_up(app, to="register" if not first else "key" if app == "kakaotalk" else "yours")
            if not first:
                setup.secret_file(app).write_bytes(b'{"one": "from before"}')
            pc.key = json.dumps({"new": {"key_hex": "0b" * 32}}).encode()
            again, seen = pc.copied(), []
            for after in (True, False):
                for nth in range(1, 10):
                    again()
                    with self.subTest(app=app, first=first, after=after, nth=nth):
                        if not self.stopped(pc, app, first, after, nth, seen):
                            break
                else:
                    self.fail("a job of more commands than were looked at")

    def stopped(self, pc, app, first, after, nth, seen):
        """Whether the job has an nth command. `first`: there was no credential before. `seen`: what stops left that
        were looked at."""
        ask = {"gmail": {**GMAIL, "password": "x" * 16}, "mattermost": {**MATTERMOST, "server": SERVER + "/new"},
               "kakaotalk": KAKAO}[app] | ({} if first else {"replace": True})
        at, before = pc.at(), pc.credential(app)
        if not pc.killed(nth, after, **ask):
            return False
        look, left = pc.look(), pc.credential(app)
        self.assertEqual(look["jobs"][app]["message"], setup.STOPPED)
        if (now := (left, pc.marks(app), [p.read_bytes() for p in pc.aside()])) in seen:
            return True
        seen.append(now)
        whole = look["apps"][app]["step"] not in ("5.3", "6.1.3", "6.4")        # else there is nothing to ask of it yet
        asked, again = left != before and whole and pc.aside(), pc.copied()
        for answer, same in itertools.product(("good", "refused", "silent") if asked else ("good",), (False, True)):
            if (app, answer, same) == ("kakaotalk", "silent", True):
                continue                                                        # its card has the tool for the key first
            with self.subTest(answer=answer, same=same):
                again()
                pc.opening = {"0b" * 32} if answer == "good" else set()
                pc.library = (app, answer) != ("kakaotalk", "silent")
                pc.says[app] = [] if answer == "good" else [
                    {"status": "auth_required" if answer == "refused" else "transport_error"}]
                if not same:
                    pc.press(do="library" if app == "kakaotalk" else "look", app=app)
                    self.assertEqual(pc.credential(app), before if answer == "refused" else left)
                    self.assertEqual(bool(pc.aside()), left != before and (answer == "silent" or not whole))
                    pc.library = True
                if not first or pc.aside() or pc.at() == at:
                    pc.done(**ask)
                self.assertEqual(pc.aside(), [])
                self.assertEqual((setup.has_secret(app), pc.at()), (True, ("first", app) if first else at))
        return True

    def test_a_key_that_was_put_right_after_a_stopped_search_stays(self):
        """By hand, as llm.md 6.5 says it. A key of before that still opens its room goes on beside the new ones."""
        for first in (True, False):
            with self.subTest(first=first):
                pc = World()
                pc.setUp()
                self.addCleanup(pc.doCleanups)
                pc.set_up("kakaotalk", to="key" if first else "register")
                old, new = ({f"chat_data\\chatLogs_{n}.edb": {"key_hex": key * 32, "header_ok": True}}
                            for n, key in ((1, "0a"), (2, "0b")))
                file, pc.opening = setup.secret_file("kakaotalk"), {"0a" * 32, "0b" * 32}
                if not first:
                    file.write_text(json.dumps(old), encoding="utf-8")
                self.assertTrue(pc.killed_at("--scan", **KAKAO, **({} if first else {"replace": True})))
                file.write_text(json.dumps(new), encoding="utf-8")
                self.assertEqual(pc.at(), ("first", "kakaotalk") if first else ("register", None))
                pc.done(do="library", app="kakaotalk")
                self.assertEqual(json.loads(file.read_text("utf-8")), new if first else {**old, **new})

    def test_only_what_the_stopped_sign_in_had_set_comes_back(self):
        """Not the config as a whole: an agent may have changed another value since."""
        self.set_up("mattermost", to="register")
        self.assertTrue(self.killed_at("--login", **{**MATTERMOST, "server": SERVER + "/new", "replace": True}))
        self.command("config", "set", "mattermost", "mm_exclude_patterns", '["one"]')
        held = self.config("mattermost")
        self.assertEqual(held["mm_url"], SERVER + "/new")
        self.says["mattermost"] = [{"status": "auth_required"}]
        self.done(do="look", app="mattermost")
        self.assertEqual(self.config("mattermost"), {**held, "mm_url": SERVER})

    def test_an_address_that_never_answers_can_be_put_right(self):
        """After a stop every press asks the one that is there. The sign-in with another address does not wait for it."""
        self.set_up("mattermost", to="register")
        self.assertTrue(self.killed_at("--login", **{**MATTERMOST, "server": SERVER + "/wrong", "replace": True}))
        there, no = self.credential("mattermost"), [{"status": "transport_error"}]
        for ask in ({"do": "look", "app": "mattermost"}, {"do": "count", "app": "mattermost", "since": None, "rooms": None},
                    {**MATTERMOST, "server": SERVER + "/also-wrong", "replace": True}):
            self.says["mattermost"] = no * 2
            self.assertEqual(self.press(**ask)[0], 202)
            self.assertEqual(self.look()["jobs"]["mattermost"]["reason"], "transport_error")
            self.assertEqual((self.credential("mattermost"), self.at()), (there, ("yours", "mattermost")))
        self.says["mattermost"] = no[:]
        self.done(**MATTERMOST, replace=True)
        self.assertEqual((self.config("mattermost")["mm_url"], self.at()), (SERVER, ("register", None)))

    @unittest.skipUnless(os.name == "nt", "elsewhere a file that is open can be removed")
    def test_a_file_that_another_program_holds_undoes_no_job(self):
        """What was laid aside is held open just when the job has gone well: for a moment, or for longer than it waits.
        The next job takes it away then."""
        for app, ask in (("gmail", GMAIL), ("kakaotalk", KAKAO)):
            for long in (False, True):
                with self.subTest(app=app, long=long):
                    pc = World()
                    pc.setUp()
                    self.addCleanup(pc.doCleanups)
                    pc.set_up(app, to="key" if app == "kakaotalk" else "yours")
                    pc.key, pc.opening = json.dumps({"new": {"key_hex": "0b" * 32}}).encode(), {"0b" * 32}
                    file, accept, held = setup.secret_file(app), setup_run.accept, []

                    def hold(job, file=file, accept=accept, held=held, long=long):
                        if setup.kept(file).is_file() and not held:
                            held.append(setup.kept(file).open("rb"))
                            if not long:
                                threading.Timer(0.3, held[0].close).start()
                        accept(job)
                    waits = contextlib.nullcontext() if not long else mock.patch.object(fsio.time, "sleep")
                    with mock.patch.object(setup_run, "accept", hold), waits:
                        pc.press(**ask)
                    self.assertEqual(len(held), 1)
                    job, there = pc.look()["jobs"][app], file.read_bytes()
                    self.assertEqual((job["state"], job["reason"], len(pc.aside())), ("done", "", int(long)))
                    held[0].close()
                    pc.go(do="library" if app == "kakaotalk" else "look", app=app)
                    self.assertEqual((file.read_bytes(), pc.at()), (there, ("first", app)))

    def test_the_first_one_that_fails_leaves_no_password(self):
        self.set_up("gmail", to="yours")
        self.says["gmail"] = [{"status": "auth_required"}]
        self.ends_with("auth_required", "앱 비밀번호", **GMAIL)
        self.assertEqual((setup.has_secret("gmail"), self.at()), (False, ("yours", "gmail")))

    def test_an_empty_password_file_is_none(self):
        """llm.md 7.4 makes one for the owner to fill."""
        self.set_up("gmail", to="yours")
        setup.secret_file("gmail").write_bytes(b"")
        self.done(**GMAIL)
        self.assertEqual(setup.secret_file("gmail").read_bytes(), "".join(PASSWORD.split()).encode())

    def test_mattermost(self):
        self.set_up("mattermost", to="yours")
        self.assertEqual(self.press(**{**MATTERMOST, "server": ""}), (400, {"error": "request"}))   # none is stored yet
        self.says["mattermost"] = [{"status": "mfa_required"}]
        self.ends_with("mfa_required", "인증 코드", **{**MATTERMOST, "code": ""})
        self.says["mattermost"] = [{"status": "auth_failed"}]
        self.ends_with("auth_failed", "계정이 잠길", **MATTERMOST)
        self.assertEqual(sum("--login" in argv for argv, _g in self.calls), 2)      # one try for each press
        self.says["mattermost"] = [{"status": "api_error", "http_status": 301}]
        self.ends_with("redirect", "서버 주소", **MATTERMOST)
        self.done(**MATTERMOST)
        self.done(**{**MATTERMOST, "server": "", "replace": True})
        held = self.config("mattermost")
        self.assertEqual((held["mm_url"], held["mm_exclude_patterns"]), (SERVER, []))

    def test_channels_the_owner_skips_stay_skipped(self):
        self.set_up("mattermost", to="yours")
        self.write("mattermost", {**self.config("mattermost"), "mm_exclude_patterns": ["one"]})
        self.assertEqual(self.look()["apps"]["mattermost"]["need"], "mattermost-server")
        self.done(**MATTERMOST)
        self.assertEqual(self.config("mattermost")["mm_exclude_patterns"], ["one"])

    def test_what_is_there_is_replaced_only_when_told(self):
        """Refused with the request, and again in the job right before it would write: it may have come meanwhile."""
        self.set_up("gmail", to="first")
        file, other = setup.secret_file("gmail"), {**GMAIL, "password": "x" * 16}
        held = file.read_bytes()
        code, answer = self.press(**other)
        self.assertEqual((code, answer["error"], file.read_bytes()), (409, "replace", held))
        self.assertRegex(answer["message"], "한 번 더 확인")
        with mock.patch.dict(setup.ASKS, gmail=setup.ASKS["gmail"]._replace(now=None)):
            self.ends_with("replace", "이미 있", **other)
        self.assertEqual(file.read_bytes(), held)
        self.done(**other, replace=True)
        self.assertEqual(file.read_bytes(), b"x" * 16)

    def test_the_key_of_kakaotalk(self):
        self.set_up("kakaotalk", to="key")
        self.key = b"{}"
        self.says["setup"] = [(3, "", "holds no root key")]
        self.ends_with("no_key", "로그인되어 있는지", do="key", app="kakaotalk", confirm="restart")
        self.says["setup"] = [(2, "", "KakaoTalk.exe was not found")]
        self.ends_with("no_client", "설치하고 로그인", do="key", app="kakaotalk", confirm="restart")
        self.key = b'{"a": {}}'
        self.done(do="key", app="kakaotalk", confirm="restart")
        file = setup.secret_file("kakaotalk")
        with mock.patch.dict(setup.ASKS, key=setup.ASKS["key"]._replace(now=None)):
            self.assertEqual(self.go(do="key", app="kakaotalk", confirm="restart")["message"], setup_run.ALREADY)
        self.key = b"{}"
        with mock.patch.object(self, "manage", self.breaks_the_key(self.manage)):
            self.ends_with("no_key", "니다", do="key", app="kakaotalk", confirm="restart", replace=True)
        self.assertEqual(file.read_bytes(), b'{"a": {}}')               # the one that opened something is back

    def test_a_scan_that_wrote_no_keystore_found_no_key(self):
        self.set_up("kakaotalk", to="first")
        held = setup.secret_file("kakaotalk").read_bytes()
        self.says["setup"] = [(3, "", "the scan ended")]
        self.ends_with("no_key", "니다", **KAKAO, replace=True)
        self.assertEqual(setup.secret_file("kakaotalk").read_bytes(), held)

    @staticmethod
    def held(file):
        """Another program holds this file, so it cannot be read."""
        real = fsio.read_json

        def read(path):
            if Path(path) == file:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real(path)
        return mock.patch.object(fsio, "read_json", read)

    def test_a_keystore_that_the_command_cannot_read_is_no_missing_key(self):
        self.set_up("kakaotalk", to="first")
        file = setup.secret_file("kakaotalk")
        before = file.read_bytes()
        self.says["setup"] = [(3, "setup: the keystore cannot be read now (error PermissionError)\n", "")]
        self.ends_with("error", "다시 누릅니다", **KAKAO, replace=True)
        self.assertEqual(file.read_bytes(), before)

    def test_what_a_stopped_search_left_waits_until_it_can_be_read(self):
        """The keystore or the one of before, held by another program when the next job asks which of them is good."""
        self.set_up("kakaotalk", to="register")
        file = setup.secret_file("kakaotalk")
        old, new = ({f"chat_data\\chatLogs_{n}.edb": {"key_hex": key * 32, "header_ok": True}}
                    for n, key in ((1, "0a"), (2, "0b")))
        file.write_text(json.dumps(old), encoding="utf-8")
        self.assertTrue(self.killed_at("--scan", **KAKAO, replace=True))
        file.write_text(json.dumps(new), encoding="utf-8")
        self.opening = {"0a" * 32, "0b" * 32}
        left = [file.read_bytes(), setup.kept(file).read_bytes()]
        for held in (file, setup.kept(file)):
            with self.subTest(held.name), self.held(held):
                self.press(do="library", app="kakaotalk")
                self.assertEqual(self.look()["jobs"]["kakaotalk"]["reason"], "error")
                self.assertEqual([file.read_bytes(), setup.kept(file).read_bytes()], left)
        self.done(do="library", app="kakaotalk")
        self.assertEqual(json.loads(file.read_text("utf-8")), {**old, **new})

    def test_a_key_of_before_that_still_opens_its_room_stays(self):
        """The scan writes the keystore anew, with the keys of the rooms that are open in KakaoTalk now."""
        self.set_up("kakaotalk", to="first")
        chats = Path(self.config("kakaotalk")["sources"]["kakao_user_dir"]) / "chat_data"
        chats.mkdir()
        for name in ("chatLogs_1.edb", "chatLogs_2.edb", "chatLogs_3.edb", "chatLogs_3.edb-wal", "chatList.edb"):
            (chats / name).touch()

        def of(*rooms, key):
            return {f"chat_data\\chatLogs_{n}.edb": {"chatId": n, "key_hex": key * 32, "header_ok": True} for n in rooms}
        file, opening = setup.secret_file("kakaotalk"), {1, 2}
        chain = mock.Mock(verify_dek=lambda _key, path: int(re.search(r"_(\d)\.edb$", path)[1]) in opening)
        self.enterContext(mock.patch.object(provision, "keychain", chain))
        file.write_text(json.dumps({**of(1, 2, key="0a"), "chat_data\\chatLogs_9.edb": "no entry"}), encoding="utf-8")
        self.key = json.dumps(of(2, 3, key="0b")).encode()
        job = self.done(**KAKAO, replace=True)
        self.assertEqual((job["counts"], json.loads(file.read_text("utf-8"))),
                         ({"keys": 3, "rooms": 3}, {**of(2, 3, key="0b"), **of(1, key="0a")}))
        self.assertRegex(job["message"], "3개를 모두")
        self.key = b"{}"                            # a search that finds none leaves those that open their rooms
        self.assertEqual(self.done(**KAKAO, replace=True)["counts"], {"keys": 2, "rooms": 3})
        opening.clear()                             # what was in the keystore opens nothing any more
        self.key = json.dumps({**of(3, key="0c"), **{k: {**v, "header_ok": False} for k, v in of(2, key="0c").items()}}
                              ).encode()
        job = self.done(**KAKAO, replace=True)
        self.assertEqual((job["counts"], [*json.loads(file.read_text("utf-8"))]),
                         ({"keys": 1, "rooms": 3}, [*of(3, 2, key="0c")]))
        self.assertRegex(job["message"], "3개 가운데 1개.*그 대화방을 열어 둡니다")
        held, self.key = file.read_bytes(), json.dumps({"chat_data\\chatLogs_2.edb": {"header_ok": False}}).encode()
        self.ends_with("no_key", "니다", **KAKAO, replace=True)
        self.assertEqual(file.read_bytes(), held)

    @staticmethod
    def breaks_the_key(manage):
        return lambda argv, **how: (1, "", "") if manage(argv, **how) and "--scan" in argv else manage(argv, **how)


class Tasks(World):
    def test_what_became_of_each_task(self):
        """One is not there, one is there and has run, one never ran, one differs, one is turned off."""
        apps = ("claudecode", "discord", "notion", "gmail", "mattermost")
        self.set_up(*apps, to="register")
        self.registered("discord")
        self.registered("notion")
        self.never.add(self.task("notion"))
        self.registered("gmail", limit_hours=2)
        self.registered("mattermost")
        self.store[self.task("mattermost")] = re.sub(r"<Enabled>true(</Enabled>\s+<Exec)", r"<Enabled>false\1",
                                                     self.store[self.task("mattermost")])
        kept = {app: self.store[self.task(app)] for app in ("discord", "gmail", "mattermost")}
        job = self.ends_with("differs", "Gmail: 내용이 다른.*Mattermost: 꺼 둔", do="register", replace=[])
        self.assertEqual(job["apps"], {"claudecode": "started", "discord": "current", "notion": "started",
                                       "gmail": "differs", "mattermost": "disabled"})
        self.assertEqual({app: self.store[self.task(app)] for app in kept}, kept)
        self.assertEqual([{"5.8", "5.9"} <= self.marks(app) for app in apps], [True, True, True, False, False])
        entries = self.look()["apps"]
        self.assertEqual([entries[app]["replace"] for app in ("discord", "gmail", "mattermost")],
                         ["", "password", "token"])            # the secret, whatever became of the task
        self.assertEqual((entries["gmail"]["task"], entries["gmail"]["differs"], entries["mattermost"]["task"]),
                         ("differs", ["time_limit"], "disabled"))
        self.assertEqual(self.at(), ("register", None))
        self.assertEqual(self.done(do="register", replace=["gmail", "mattermost"])["apps"],
                         {"gmail": "started", "mattermost": "started"})
        self.assertEqual((self.at(), self.look()["apps"]["gmail"]["replace"]), (("verify", None), "password"))

    def task(self, app):
        return rf"\llm-wiki\{app}-capture"

    def registered(self, app, **change):
        s = schedule.task_settings(app)._replace(**change)
        self.store[self.task(app)] = schedule.task_xml(s, sys.executable, schedule._project(), app,
                                                       registry.default_config(app).resolve())

    def test_a_prompt_that_is_declined_or_fails(self):
        self.set_up("discord", to="register")
        before = self.tree()
        for self.prompt, reason, words in (("declined", "declined", "‘예’를 누르지 않아.*다시 누르고"),
                                           ("failed", "elevation", "다시 시작한 뒤")):
            self.assertEqual(self.ends_with(reason, words, do="register", replace=[])["apps"], {})
        self.assertEqual((self.tree(), self.store), (before, {}))

    def test_windows_that_does_not_answer_is_not_no_task(self):
        self.set_up("discord", to="register")
        self.last[self.task("discord")] = None
        self.assertEqual(self.ends_with("unread", "다시 누릅니다", do="register", replace=[])["apps"], {"discord": "unread"})
        self.assertEqual((self.store, self.look()["apps"]["discord"]["task"]), ({}, "unknown"))

    def test_a_first_run_that_goes_wrong_and_the_next_press(self):
        """The task is there then: the next press starts it again and registers nothing anew."""
        self.set_up("discord", to="register")
        self.ends["discord"] = ("capture busy", 75)
        job = self.ends_with("busy", "Discord: .*몇 분 뒤", do="register", replace=[])
        self.assertEqual((job["apps"], self.at()), ({"discord": "started"}, ("register", None)))
        self.ahead = 1
        with mock.patch.object(setup_run, "SILENT", 0.2):
            self.ends["discord"] = None
            self.ends_with("no_run", "2분이 지나도", do="register", replace=[])
        self.done(do="register", replace=[])
        self.assertEqual([argv[2] for argv, _g in self.calls if "elevated" in argv], ["install", "run", "run"])

    def test_one_app_that_cannot_go_on_does_not_hold_up_the_others(self):
        """A run has the index of one, and the newest run of another took too long for a task."""
        self.set_up("discord", "notion", "mattermost", to="register")
        steps, self.busy = setup_run.last_steps, ("notion",)
        long = [("x step=capture rc=0 seconds=2701", "capture", 0)]
        with mock.patch.object(setup_run, "last_steps", lambda app: long if app == "mattermost" else steps(app)):
            job = self.ends_with("busy", "Notion: .*몇 분 뒤.*Mattermost: .*45분", do="register", replace=[])
        self.assertEqual((job["apps"], list(self.store)), ({"discord": "started"}, [self.task("discord")]))
        self.busy = ()
        self.done(do="register", replace=[])
        self.busy = ("notion",)
        self.ends_with("busy", "Notion: .*몇 분 뒤", do="verify")
        self.assertEqual(["5.10" in self.marks(app) for app in ("discord", "notion", "mattermost")], [True, False, True])
        self.busy = ()
        self.done(do="verify")
        self.assertEqual(self.at(), ("wiki", None))

    def test_a_run_that_ended_badly_is_not_one_that_did_not_begin(self):
        """A capture that takes nothing up ends with 2 (llm.md 3)."""
        for app, rc, reason, words in (("discord", 2, "refused", "시작하자마자"), ("notion", 1, "ended", "오류로 끝났")):
            with self.subTest(rc=rc):
                self.set_up(app, to="register")
                self.ends[app] = ("", rc)
                self.ends_with(reason, words, do="register", replace=[])

    def test_verify_finds_a_task_that_is_gone_and_a_run_that_failed(self):
        self.set_up("discord", "notion", to="wiki")
        del self.store[self.task("discord")]
        self.log("notion", "capture suspect", rc=3)
        with mock.patch.object(setup_run, "counted", side_effect=AssertionError):
            job = self.ends_with("absent", "Discord: 예약이 없습니다.*Notion: ", do="verify")
        self.assertEqual(job["apps"], {"discord": "failed", "notion": "current"})
        self.assertEqual((self.at(), self.marks("discord") & {"5.8", "5.9", "5.10"}), (("register", None), set()))
        self.done(do="register", replace=[])
        self.log("notion", "capture done")
        self.done(do="verify")
        self.assertEqual(self.at(), ("wiki", None))

    def test_a_run_that_is_not_over(self):
        """is no error as long as its task may take. It has written nothing yet but that it began, or its first step."""
        self.set_up("discord", to="wiki")
        file = paths.data_root("discord") / "reports/task.log"
        whole = file.read_text("utf-8")
        for minutes, seconds, more, unfinished in (
                (0, 0, "run\n", True), (59, 0, "run\n", True), (61, 0, "run\n", False),
                (30, 1500, "run\n{at} step=capture rc=0 seconds=1500\n", True),           # it began 55 minutes ago
                (30, 2100, "run\n{at} step=capture rc=0 seconds=2100\n", False),
                (0, 0, "", False), (0, 0, "run\n{at} step=capture rc=2 seconds=1\n{at} step=index rc=0 seconds=1\n", False)):
            with self.subTest(more=more, minutes=minutes, seconds=seconds):
                self.ahead = 0
                file.write_text(whole + more.format(at=f"{self.time():%Y-%m-%dT%H:%M:%SZ}"), encoding="utf-8", newline="\n")
                self.ahead = minutes
                entry = self.look()["apps"]["discord"]
                self.assertEqual((entry["step"], entry["unfinished"]), ("9" if more else "8", unfinished))

    def test_days_without_a_run(self):
        self.set_up("discord", to="wiki")
        file = paths.data_root("discord") / "reports/task.log"
        file.unlink()
        self.assertEqual([self.look()["apps"]["discord"][k] for k in ("last_run", "quiet_days")], [None, 0])
        self.log("discord", "capture done")
        self.ahead = 3 * 24 * 60 + 1
        self.assertEqual(self.look()["apps"]["discord"]["quiet_days"], 3)


class Wiki(World):
    def test_the_wiki_is_asked_for_once_and_can_be_declined(self):
        self.set_up("discord", to="wiki")
        self.press(do="wiki", yes=False)
        look = self.look()
        self.assertEqual((look["now"], look["wiki"]["wanted"]), (None, False))
        self.assertEqual({row["card"] for row in look["cards"]} & {"vault", "send"}, set())
        self.press(do="wiki", yes=True)
        self.assertEqual(self.at(), ("skills", None))

    def test_a_skill_that_was_changed_by_hand_stays(self):
        self.set_up("discord", to="skills")
        shown = len(self.look()["wiki"]["skills"]["changes"])
        code, answer = self.press(do="skills", changes=shown + 1)
        self.assertEqual((code, answer["error"]), (409, "changed"))
        mine = self.put(".claude/skills/llm-wiki-lint/SKILL.md", b"mine")
        self.assertEqual([row["state"] for row in self.look()["wiki"]["skills"]["blocked"]], ["foreign"])
        self.ends_with("blocked", "다른 곳으로 옮긴 뒤", do="skills", changes=shown - 1)
        self.assertEqual((mine.read_bytes(), (self.home / ".claude/skills/llm-wiki-ingest").exists()), (b"mine", False))
        mine.unlink()
        self.done(do="skills", changes=shown)
        mine.write_bytes(b"mine")           # now all others are there: nothing is left to install, and it goes on
        self.assertEqual(self.at(), ("vault", None))

    def test_a_vault_that_is_there_is_no_error(self):
        self.set_up("discord", to="vault")
        self.done(do="vault")
        self.assertEqual(self.done(do="vault")["message"], setup_run.ALREADY)
        self.assertEqual((self.look()["wiki"]["vaults"], self.look()["wiki"]["missing"]), (["second-brain"], []))

    def test_a_folder_of_that_name_that_is_no_vault(self):
        self.set_up("discord", to="vault")
        mine = self.put("llm-wiki-data/second-brain/notes.md", b"mine")
        self.assertEqual((self.at(), self.look()["wiki"]["vaults"]), (("vault", None), []))
        self.ends_with("no_vault", "이름을 바꾸거나 다른 곳으로 옮긴 뒤", do="vault")
        self.assertEqual([p.name for p in mine.parent.iterdir()], ["notes.md"])
        mine.parent.rename(self.data / "mine")
        self.done(do="vault")
        self.assertEqual(self.at(), ("engine", None))

    def test_the_engines(self):
        self.set_up("discord", to="engine")
        ask = {"do": "engine", "vaults": ["second-brain"], "engine": "claude-api"}
        for more, code, error in (({}, 409, "refused"), ({"key": KEY}, 409, "refused"),
                                  ({"key": KEY, "company": "OpenAI"}, 409, "refused")):
            self.assertEqual((self.press(**ask, **more)[0], self.press(**ask, **more)[1]["error"]), (code, error))
        self.assertFalse((self.data / "keys/claude-api.txt").exists())
        self.assertEqual(self.press(**ask, key=KEY, company="anthropic"), (200, {"ok": True}))
        self.assertEqual(self.press(**ask, key=KEY)[1]["error"], "replace")
        self.assertEqual(self.press(**ask, key=KEY + "1", replace=True)[0], 200)
        look = self.look()["wiki"]
        self.assertEqual((look["uses"], self.at()), ({"second-brain": "claude-api"}, ("send", "discord")))
        used = next(row for row in look["engines"] if row["id"] == "claude-api")
        self.assertEqual((used["confirmed"], used["key"]), (True, True))
        self.assertEqual(self.press(**{**ask, "engine": "claude-code", "key": KEY}), (400, {"error": "request"}))

    def test_whether_the_engine_can_run(self):
        claude, codex = {"do": "signin", "engine": "claude-code"}, {"do": "signin", "engine": "codex"}
        with mock.patch.object(engine_cli, "CLAUDE", self.home / "none.exe"):
            self.ends_with("setup", "Claude Code 프로그램.*설치한 뒤", **claude)
        with mock.patch.object(engine_cli, "CLAUDE", self.put("claude.exe")), \
                mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=1)) as asked:
            self.ends_with("signin", "로그인 창에서", **claude)
            self.assertEqual(asked.call_args.args[0][1:], ["auth", "status"])
            asked.return_value.returncode = 0
            with mock.patch.object(engine_cli, "ready", return_value=None):
                self.done(**claude)
        for end, reason in (("setup", "setup"), ("signin", "signin"), ("time", "engine")):
            with mock.patch.object(engine_cli, "ready", return_value=engine_types.Result(end, "C:\\Users\\x said")):
                self.assertNotIn("Users", self.ends_with(reason, "Codex", **codex)["message"])

    def test_what_is_sent(self):
        """The rooms and the months, by stdin: a name of a room is in no argument and no job's file."""
        self.set_up("discord", to="send")
        some = {"app": "discord", "since": "2026-11", "rooms": ROOMS[:1]}
        counts = self.done(do="count", **some)["counts"]
        self.assertEqual(counts, {"files": 2, "held": 1, "there": 0})
        self.assertFalse(self.look()["apps"]["discord"]["sent"])
        self.files["discord"]["written"] = 3        # a file came to it since it was counted
        self.ends_with("changed", "바뀐 수", do="send", files=2, **some)
        self.assertEqual(self.config("discord")["dc_wiki_project"], "")
        self.files["discord"]["written"] = 2
        self.send(**some)
        self.assertEqual({k: v for k, v in self.config("discord").items() if "_wiki_" in k},
                         {"dc_wiki_project": str(self.data / "second-brain"), "dc_wiki_since": "2026-11",
                          "dc_wiki_include": ["=" + ROOMS[0]], "dc_wiki_exclude": []})
        listed = setup.rooms(self.site, {"app": "discord"}, None)
        self.assertEqual(listed, (200, {"rooms": ROOMS, "same": {}, "chosen": ROOMS[:1], "since": "2026-11"}))
        written = b"".join(p.read_bytes() for p in setup.folder(self.data).rglob("*") if p.is_file()).decode()
        self.assertNotIn(ROOMS[0], json.dumps([argv for argv, _g in self.calls], ensure_ascii=False) + written)
        asked = [json.loads(given) for argv, given in self.calls if "manage" in argv]
        self.assertEqual(asked[0], ["collect", "discord", "--since", "2026-11", "--include", "=" + ROOMS[0],
                                    "--dry-run", "--project", str(self.data / "second-brain")])
        self.done(do="count", app="discord", since=None, rooms=None)        # all of it, whatever was kept
        self.assertEqual(json.loads(self.calls[-1][1]),
                         ["collect", "discord", "--since", "", "--include", "", "--dry-run"])

    def test_what_was_chosen_before_is_replaced_only_when_told(self):
        """The rooms by a part of their name, as an agent set them: those that come later are among them."""
        self.set_up("discord", to="send")
        some = {"app": "discord", "since": "2026-11", "rooms": ROOMS[:1]}
        self.send(**some)
        del self.files["discord"]                   # there is something new to send
        path = setup_run.held("discord")
        path.write_text(json.dumps({**self.config("discord"), "dc_wiki_include": ["공지"]}), encoding="utf-8")
        held = path.read_bytes()
        self.send(**some)
        self.assertEqual(path.read_bytes(), held)
        del self.files["discord"]
        for other in ({"rooms": ROOMS}, {"rooms": None}, {"since": None}, {"since": "2026-10"}):
            files = self.done(do="count", **{**some, **other})["counts"]["files"]
            calls = len([argv for argv, _g in self.calls if "manage" in argv])
            code, answer = self.press(do="send", files=files, **{**some, **other})
            self.assertEqual((code, answer["error"]), (409, "replace"), other)
            self.assertRegex(answer["message"], "한 번 더 확인")
            self.assertEqual(calls, len([argv for argv, _g in self.calls if "manage" in argv]))
            self.assertEqual(path.read_bytes(), held)
        self.send(**{**some, "since": None, "rooms": None}, replace={"replace": True})
        self.assertEqual({k: v for k, v in self.config("discord").items() if "_wiki_" in k},
                         {"dc_wiki_project": str(self.data / "second-brain"), "dc_wiki_since": "",
                          "dc_wiki_include": [], "dc_wiki_exclude": []})

    def test_what_is_sent_was_counted_right_before(self):
        self.set_up("discord", to="send")
        some = {"app": "discord", "since": None, "rooms": ROOMS}
        send = {"do": "send", "files": 2, **some}
        self.assertEqual(self.press(**send)[1]["error"], "changed")                     # nothing was counted
        self.done(do="count", **some)
        for other in ({"files": 3}, {"rooms": None}, {"rooms": ROOMS[:1]}, {"since": "2026-11"}):
            code, answer = self.press(**{**send, **other})
            self.assertEqual((code, answer["error"]), (409, "changed"), other)
            self.assertRegex(answer["message"], "파일 수를 다시 셉니다")
        self.done(**{**send, "rooms": ROOMS[::-1]})                                     # the same ones
        self.assertEqual(self.press(**send)[1]["error"], "changed")                     # it was for one sending

    def test_a_choice_with_nothing_to_send_yet(self):
        """It is kept, and with it the card is done: also a room whose name looks like a value to fill in."""
        self.rooms = {"<새 방>": 1}
        self.set_up("discord", to="send")
        self.files["discord"] = {"written": 0, "held": 3, "unchanged": 0}
        job = self.send(app="discord", since="2026-11", rooms=["<새 방>"])
        self.assertRegex(job["message"], "다음 달에 보낼 수 있습니다.*저장했습니다")
        exports = [json.loads(given) for argv, given in self.calls if "manage" in argv]
        self.assertEqual({"--dry-run" in argv for argv in exports}, {True})
        self.assertEqual((self.config("discord")["dc_wiki_include"], self.config("discord")["dc_wiki_since"]),
                         (["=<새 방>"], "2026-11"))
        look = self.look()
        self.assertEqual((look["apps"]["discord"]["sent"], look["apps"]["discord"]["step"], look["now"]["card"]),
                         (True, "8", "tasks"))

    def test_a_sending_that_is_stopped(self):
        """The choice is stored last, by one command, so nothing is laid aside and nothing has to come back."""
        some = {"app": "gmail", "since": "2026-11", "rooms": None}
        self.set_up("gmail", to="send")
        files, again = self.done(do="count", **some)["counts"]["files"], self.copied()
        for nth in range(1, 9):
            again()
            self.files = {}
            if not self.killed(nth, True, do="send", files=files, **some):
                break
            with self.subTest(nth=nth):
                stored = "set" in self.calls[-1][0]
                self.assertEqual((self.look()["apps"]["gmail"]["sent"], self.aside()), (stored, []))
                self.command("config", "set", "gmail", "gm_exclude_labels", '["SPAM"]')
                self.send(**some)
                held = self.config("gmail")
                self.assertEqual((held["gm_exclude_labels"], held["gm_wiki_since"]), (["SPAM"], "2026-11"))
        self.assertTrue(stored)

    def test_rooms_of_one_name(self):
        self.set_up("discord", to="send")
        self.rooms = {"Team": 2, "team": 2, "독서 모임": 1}
        self.assertEqual(setup.rooms(self.site, {"app": "discord"}, None)[1],
                         {"rooms": ["Team", "team", "독서 모임"], "same": {"Team": 2, "team": 2}, "chosen": [],
                          "since": ""})

    def test_what_a_new_archive_has_to_send(self):
        self.set_up("discord", to="send")
        some = {"do": "count", "app": "discord", "since": None, "rooms": None}
        for files, words in (({"written": 0, "held": 3, "unchanged": 0}, "이번 달 글은 다음 달"),
                             ({"written": 0, "held": 3, "unchanged": 4}, "이미 모두 보냈습니다"),
                             ({"written": 0, "held": 0, "unchanged": 0}, "보낼 글이 없습니다")):
            self.files["discord"] = files
            job = self.done(**some)
            self.assertEqual(job["counts"], {"files": 0, "held": files["held"], "there": files["unchanged"]})
            self.assertRegex(job["message"], words)

    def test_the_tasks_of_the_wiki(self):
        self.set_up("discord", to="tasks")
        self.last["\\llm-wiki\\hub-sync"] = 0
        self.store["\\llm-wiki\\hub-sync"] = "<Task xmlns='http://schemas.microsoft.com/windows/2004/02/mit/task'/>"
        with mock.patch.object(B, "wiki", lambda: ({"hub-sync": {"registered": False}}, [])):   # it cannot be read
            self.ends_with("other_task", "아무것도 바꾸지 않", do="tasks")
        self.done(do="tasks")               # hub-sync is there, whatever it does: only the other one is registered
        self.assertEqual([name for name, there in self.look()["wiki"]["tasks"].items() if there], list(setup.TASKS))
        self.assertEqual(self.at(), ("ingest", None))


class Requests(World):
    def test_a_wrong_request_starts_and_changes_nothing(self):
        self.set_up("discord", "kakaotalk", to="send")
        calls, before = len(self.calls), self.tree()
        send = {"do": "send", "app": "discord", "since": None, "rooms": None, "files": 2}
        engine = {"do": "engine", "vaults": ["second-brain"], "engine": "codex", "company": "OpenAI"}
        wrong = [
            {}, {"do": None}, {"do": ["make"]}, {"do": "capture"}, {"do": "make"}, {"do": "make", "app": "images"},
            {"do": "make", "app": ["discord"]}, {"do": "make", "app": None}, {"do": "make", "app": "discord", "to": "x"},
            {"do": "choose", "apps": []}, {"do": "choose", "apps": ["x"]}, {"do": "choose", "apps": ["gmail", "gmail"]},
            {"do": "choose", "apps": "gmail"}, {"do": "wiki", "yes": 1}, {"do": "wiki", "yes": None},
            {"do": "skip", "card": "x", "app": None}, {"do": "skip", "card": "programs", "app": None},
            {"do": "skip", "card": "register", "app": "discord"}, {"do": "skip", "card": "first", "app": None},
            {"do": "skip", "card": "first", "app": "x"}, {"do": "open", "what": "cmd.exe"},
            {"do": "register"}, {"do": "register", "replace": True}, {"do": "register", "replace": ["x"]},
            {"do": "key", "app": "kakaotalk"}, {"do": "key", "app": "kakaotalk", "confirm": True},
            {"do": "key", "app": "discord", "confirm": "restart"}, {"do": "library", "app": "gmail"},
            {"do": "all", "app": "kakaotalk"}, {"do": "skills", "changes": True}, {"do": "skills", "changes": -1},
            {"do": "signin", "engine": "claude-api"}, {"do": "signin", "engine": "x"},
            {**engine, "vaults": ["dev-brain"]}, {**engine, "vaults": []}, {**engine, "engine": "x"},
            {**engine, "company": "a\nb"}, {**engine, "engine": "claude-api", "key": "short"},
            {**engine, "engine": "claude-api", "key": KEY + "\n"}, {**engine, "replace": "yes"},
            {**GMAIL, "address": "nobody"}, {**GMAIL, "address": ADDRESS + "\n"}, {**GMAIL, "password": "too short"},
            {**GMAIL, "app": "gmail"}, {**MATTERMOST, "server": "http://chat.example"},
            {**MATTERMOST, "server": "https://chat.example/?q=1"}, {**MATTERMOST, "login": ""},
            {**MATTERMOST, "password": "a\nb"}, {**MATTERMOST, "code": "12345"}, {**MATTERMOST, "server": ""},
            {**send, "since": "2026-13"}, {**send, "since": "2026"}, {**send, "since": ""}, {**send, "files": -1},
            {**send, "files": "2"}, {**send, "files": True}, {**send, "rooms": []}, {**send, "rooms": ["no such room"]},
            {**send, "rooms": [ROOMS[0], ROOMS[0]]}, {**send, "rooms": [1]}, {**send, "app": "kakaotalk"},
            {"do": "count", "app": "discord", "since": None, "rooms": ["=" + ROOMS[0]]}]
        with mock.patch.object(setup, "_begin", side_effect=AssertionError), \
                mock.patch.object(ingest, "outside", side_effect=AssertionError):
            for body in wrong:
                with self.subTest(body=body):
                    self.assertEqual(setup.press(self.site, {}, body), (400, {"error": "request"}))
        self.assertEqual(self.tree(), before)
        self.assertEqual({argv[2] for argv, _given in self.calls[calls:]}, {"rooms"})
        self.assertEqual(setup.rooms(self.site, {"app": "x"}, None)[0], 400)

    def test_the_viewer_of_another_folder_sets_nothing_up(self):
        site = server.Site(self.home / "elsewhere")
        self.assertEqual(setup.look(site, {}, None), (200, {"elsewhere": True, "programs": list(OK)}))
        self.assertEqual(setup.press(site, {}, {"do": "choose", "apps": ["gmail"]})[0], 409)
        self.admin = True
        self.assertRegex(self.press(do="choose", apps=["gmail"])[1]["message"], "관리자 권한")
        self.assertEqual((self.tree(), self.calls), ({}, []))

    @unittest.skipUnless(os.name == "nt", "the programs of Windows")
    def test_the_windows_it_opens(self):
        with mock.patch.object(ingest, "outside") as opened, \
                mock.patch.object(engine_cli, "codex_exe", return_value="C:\\codex.exe"):
            for what in ("search-options", "claude-install", "claude-signin", "codex-signin"):
                self.assertEqual(self.press(do="open", what=what), (200, {"ok": True}))
        self.assertEqual([Path(call.args[0][0]).name for call in opened.call_args_list],
                         ["control.exe", "powershell.exe", Path(engine_cli.CLAUDE).name, "codex.exe"])
        with mock.patch.object(ingest, "outside", side_effect=FileNotFoundError):
            self.assertEqual(self.press(do="open", what="claude-signin")[0], 409)


@unittest.skipUnless(sys.platform == "darwin", "a Mac's own")
class Mac(World):
    """The same over launchd: no prompt, no administrator, and KakaoTalk cannot be chosen."""

    def setUp(self):
        super().setUp()
        self.launchctl = FakeLaunchctl()
        for where, name, value in ((B, "MAC", True), (schedule, "_windows", lambda: False),
                                   (registry, "unsupported", UNSUPPORTED), (launchd, "_launchctl", self.launchctl),
                                   (elevate, "ask", mock.Mock(side_effect=AssertionError("a prompt")))):
            self.enterContext(mock.patch.object(where, name, value))
        self.launchctl.started = lambda label: self.log(label.removeprefix("llm-wiki.").removesuffix("-capture"))

    def test_from_the_choice_to_the_tasks(self):
        self.set_up("discord", "gmail", to="register")
        self.done(do="register", replace=[])
        self.assertEqual(set(self.launchctl.jobs), {"llm-wiki.discord-capture", "llm-wiki.gmail-capture"})
        self.assertEqual([p.name for p in sorted((self.home / "Library/LaunchAgents").iterdir())],
                         ["llm-wiki.discord-capture.plist", "llm-wiki.gmail-capture.plist"])
        self.assertEqual(self.at(), ("verify", None))
        self.done(do="verify")
        self.assertLessEqual({"5.7", "5.8", "5.9", "5.10"}, self.marks("discord"))
        self.assertEqual({app: self.look()["apps"][app]["task"] for app in ("discord", "gmail")},
                         {"discord": "registered", "gmail": "registered"})

    def test_an_app_of_windows_is_told_of_and_refused(self):
        self.install()
        self.assertEqual([app for app, entry in self.look()["apps"].items() if entry["unsupported"]], ["kakaotalk"])
        for ask in ({"do": "choose", "apps": ["discord", "kakaotalk"]}, {"do": "make", "app": "kakaotalk"}, KAKAO):
            self.assertEqual(self.press(**ask), (409, {"error": "refused", "message": setup.UNSUPPORTED}), ask)
        self.assertEqual(self.tree().keys() & {"llm-wiki-data/raw/kakaotalk/config.json"}, set())

    def test_the_terminal_it_opens(self):
        with mock.patch.object(subprocess, "run") as ran:
            for what, words in (("claude-install", "https://claude.ai/install.sh"), ("claude-signin", "auth login"),
                                ("codex-signin", " login")):
                self.assertEqual(self.press(do="open", what=what), (200, {"ok": True}))
                file = Path(ran.call_args.args[0][1])
                self.assertEqual((ran.call_args.args[0][0], file.suffix, file.stat().st_mode & 0o777),
                                 ("/usr/bin/open", ".command", 0o700))
                self.assertIn(words, file.read_text(encoding="utf-8"))
            self.assertTrue(file.is_relative_to(self.home / "Library/Application Support/llm-wiki"))
            self.assertEqual(self.press(do="open", what="search-options")[0], 400)
            ran.side_effect = subprocess.CalledProcessError(1, "open")
            self.assertEqual(self.press(do="open", what="claude-signin")[0], 409)


class Texts(unittest.TestCase):
    def test_every_reason_has_a_text_that_says_what_to_do(self):
        source = "".join(Path(m.__file__).read_text(encoding="utf-8") for m in (setup, setup_run))
        reasons = {*re.findall(r'Failed\("(\w+)"', source), *(reason for _p, reason in setup_run.WHY),
                   *setup_run.FETCH.values(), *setup.FOLDER,
                   "differs", "disabled", "absent", "unread", "install", "unrun", "refused", "ended", "no_vault"}
        self.assertGreater(len(reasons), 40)
        for reason, app in itertools.product(sorted(reasons), (*setup.APPS, None)):
            with self.subTest(reason=reason, app=app):
                if reason == "desktop_missing" and app in ("gmail", "mattermost", None):
                    continue                                    # these read no program of this PC
                if (reason, app) == ("slow", None):
                    continue                                    # the time is that of an app's task
                said = setup_run.text(reason, app, "claude-code")
                self.assertRegex(said, r"니다\.$")
                self.assertRegex(said, r"(누릅니다|합니다|고칩니다|옮깁니다|연다|엽니다|넣습니다|적습니다|찾습니다|지웁니다|보냅니다|확인합니다"
                                       r"|등록합니다|실행합니다|부탁합니다|로그인합니다|가져옵니다)")
                self.assertEqual(set(JARGON.findall(said)) - NAMES, set())
        for said in (*setup_run.DONE.values(), *setup.HELD.values(), setup.ELSEWHERE, setup.ELEVATED, setup.NO_PYTHON,
                     setup.BUSY, setup.STOPPED, setup.STOPPED_SEND, setup.UNREAD,
                     *(step.says for job in setup_run.JOBS.values() for step in job)):
            self.assertRegex(said, r"니다\.$")
            self.assertEqual(set(JARGON.findall(said.replace("{name}", ""))) - NAMES, set())

    def test_every_job_has_its_steps(self):
        jobs = {do for do, ask in setup.ASKS.items() if ask.key}
        self.assertEqual({name for name in setup_run.JOBS if isinstance(name, str)}, jobs)
        self.assertEqual(set(setup_run.DONE), jobs)
        self.assertEqual({setup.CARDS[card].each for card in setup_run.CARD.values()}, {True})

    def test_what_is_looked_for_is_still_said(self):
        """The words of WHY are those of the commands: when one says it in others, this says which."""
        said = "\n".join(p.read_text(encoding="utf-8") for folder in ("rawlayer", "tools", "appkit", "kakaotalk")
                         for p in (PROJECT / folder).rglob("*.py"))
        said = re.sub(r'"\s*\n\s*f?"', "", said)               # a text over two lines
        for pattern, _reason in setup_run.WHY:
            for part in re.split(r"\|(?![^(]*\))", pattern.pattern):       # not at the | of a group
                with self.subTest(part):
                    self.assertTrue(re.search(part.partition("=")[0], said))


SITE = r'''
import os, sys, time
try:
    from pathlib import Path
    sys.path.insert(0, os.environ["LLMW_PROJECT"])
    from rawlayer import conf
    HOME = Path(os.environ["USERPROFILE"]).resolve()
    assert (HOME / "toy-home").is_file()
    conf.user_home = lambda path=None: HOME
    from rawlayer import schedule
    from rawlayer.capture import fsio, paths, precheck
    assert Path(paths.DATA_PARENT) == HOME / "llm-wiki-data"
    conf.profile_sid = lambda home: fsio.token_user_sid()
    precheck.indexed = lambda path: False
    schedule.schtasks = lambda *args: (1, "", "ERROR: no such task")
    schedule.elevated = lambda: False
except BaseException:
    os._exit(97)
argv = " ".join(sys.orig_argv[3:])
if "setup_run" in argv or "manage.py setup" in argv:
    with open(HOME / "ran", "a") as fh:
        fh.write(argv + "\n")
until = time.monotonic() + 60
while "doctor" in argv and (HOME / "wait").exists() and time.monotonic() < until:
    time.sleep(0.02)
'''


LOCKED = """
import json, sys
from unittest import mock
from wikiview import machine, messages, server, setup
report = setup.doctor(sys.executable)
with mock.patch.object(setup, "doctor", lambda _python: report), mock.patch.object(machine, "machine", list), \\
        mock.patch.object(machine, "python", lambda: (sys.executable, sys.version_info[:2])):
    site = server.Site(sys.argv[1])
    print(json.dumps([report, *(route(site, {}, None) for route in (server.vaults, messages.apps, setup.look))]))
"""


class Process(unittest.TestCase):
    """The jobs as they are: processes that run the project's commands. A sitecustomize gives each Python that starts a
    home of its own, and none runs without it (97). While the file `wait` is in that home, doctor does not answer."""

    def setUp(self):
        made = tempfile.TemporaryDirectory(prefix="llmw-job-", ignore_cleanup_errors=True)
        self.home = Path(self.enterContext(made)).resolve()
        (self.home / "toy-home").touch()
        (self.home / "site").mkdir()
        (self.home / "site/sitecustomize.py").write_text(SITE, encoding="utf-8")
        self.data = self.home / "llm-wiki-data"
        self.enterContext(mock.patch.dict(os.environ, {
            "USERPROFILE": str(self.home), fixtures.HOME: str(self.home), "LOCALAPPDATA": str(self.home / "AppData/Local"),
            "APPDATA": str(self.home / "AppData/Roaming"), "PYTHONPATH": str(self.home / "site"),
            "LLMW_PROJECT": str(PROJECT)}))
        self.started, start = [], ingest.outside

        def outside(*args, **how):
            self.started.append(start(*args, **how))
            return self.started[-1]
        for where, name, value in ((paths, "DATA_PARENT", self.data), (ingest, "outside", outside),
                                   (schedule, "elevated", lambda: False),
                                   (machine, "python", lambda: (sys.executable, (3, 14))),
                                   (machine, "machine", lambda: list(OK))):
            self.enterContext(mock.patch.object(where, name, value))
        self.site = server.Site(self.data)
        self.addCleanup(self.finish)

    def finish(self):
        (self.home / "wait").unlink(missing_ok=True)
        for p in self.started:
            p.wait(60)
        self.until(lambda: "running" not in {job["state"] for job in self.jobs().values()})

    def until(self, there):
        end = time.monotonic() + 60
        while not (got := there()):
            self.assertLess(time.monotonic(), end, "it did not come to that")
            time.sleep(0.02)
        return got

    def jobs(self):
        return setup.running(self.site, {}, None)[1]["jobs"]

    def press(self, **ask):
        return setup.press(self.site, {}, ask)

    def ended(self, **ask):
        self.assertEqual(self.press(**ask)[0], 202)
        return self.until(lambda: (job := self.jobs()[ask["app"]])["state"] != "running" and job)

    def ran(self, word):
        return sum(word in line for line in (self.home / "ran").read_text().splitlines())

    def test_two_presses_at_once_start_one_job(self):
        (self.home / "wait").touch()
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda _n: self.press(do="make", app="claudecode"), range(2)))
        self.assertEqual(sorted(code for code, _answer in answers), [202, 409])
        self.assertEqual(next(answer["error"] for code, answer in answers if code == 409), "busy")
        self.assertEqual(self.jobs()["claudecode"]["state"], "running")         # with the 202, not some time after it
        (self.home / "wait").unlink()
        self.until(lambda: self.jobs()["claudecode"]["state"] == "done")
        self.assertEqual(self.ran("manage.py setup"), 1)

    def test_a_job_outlives_its_server(self):
        (self.home / "wait").touch()
        code = ("import sys; from unittest import mock; from wikiview import machine, server, setup\n"
                "with mock.patch.object(machine, 'python', lambda: (sys.executable, (3, 14))):\n"
                "    print(setup.press(server.Site(sys.argv[1]), {}, {'do': 'make', 'app': 'claudecode'})[0])")
        p = subprocess.run([sys.executable, "-s", "-B", "-c", code, str(self.data)], cwd=PROJECT, capture_output=True,
                           text=True)
        self.assertEqual(p.stdout.strip(), "202", p.stderr)
        self.assertEqual(self.jobs()["claudecode"]["state"], "running")         # a new server sees it
        self.assertEqual(self.press(do="look", app="claudecode")[1]["error"], "busy")
        (self.home / "wait").unlink()
        self.until(lambda: self.jobs()["claudecode"]["state"] == "done")

    def test_a_job_that_is_killed(self):
        (self.home / "wait").touch()
        self.assertEqual(self.press(do="make", app="claudecode")[0], 202)
        self.started[0].kill()
        self.started[0].wait()
        job = self.until(lambda: (job := self.jobs()["claudecode"])["state"] == "stopped" and job)
        self.assertEqual(job["message"], setup.STOPPED)
        (self.home / "wait").unlink()
        self.assertEqual(self.ended(do="make", app="claudecode")["state"], "done")      # its lock went with it

    def test_a_python_that_does_not_start(self):
        with mock.patch.object(machine, "python", lambda: (None, None)):
            self.assertRegex(self.press(do="make", app="claudecode")[1]["message"], "Python 3.12")
            self.assertEqual(setup.look(self.site, {}, None)[1]["apps"]["gmail"]["step"], "5.1")    # still a picture
        (self.home / "toy-home").unlink()
        self.assertEqual(self.press(do="make", app="claudecode")[1]["error"], "refused")
        (self.home / "toy-home").touch()

    @unittest.skipUnless(os.name == "nt", "Windows' ACLs")
    def test_a_data_folder_that_does_not_name_this_account(self):
        """as that of a Windows before, on each Python the project runs on: but for the newest one, a Path raises there
        at the question whether a file is there. `protect` opens the folder, and what is in it stays."""
        config = "raw/gmail/config.json"
        for file in ("second-brain/schema.md", "second-brain/wiki/index.md", config, "raw/gmail/index/gmail.sqlite",
                     "jobs/engines.json", "jobs/ingest/state.json"):
            (self.data / file).parent.mkdir(parents=True, exist_ok=True)
            (self.data / file).write_text("{}")
        self.addCleanup(icacls, self.data, "/reset")
        installed = {(B.version_of([exe, "--version"], 30) or ())[:2]: exe for exe in machine._pythons()}
        for version in ((3, 12), (3, 13), (3, 14)):
            with self.subTest(python=version):
                if version not in installed:
                    self.skipTest("it is not installed")
                icacls(self.data, "/reset")
                icacls(self.data, "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F")
                doctor, *answers = self.on(installed[version], "-c", LOCKED, str(self.data))
                self.assertTrue(doctor["machine"]["data_parent"]["locked"])
                self.assertEqual({entry["config"]["exists"] for entry in doctor["apps"].values()}, {False})
                (_, vaults), (code, _), (_, look) = answers
                self.assertEqual((vaults, code), ({"vaults": []}, 409))
                self.assertEqual((look["apps"], [row["card"] for row in look["cards"]]), ({}, ["programs", "folder"]))
                self.assertEqual(self.on(installed[version], "tools/bootstrap.py", "protect"),
                                 {"elevated": None, "acl": "ok"})
                self.assertEqual((self.data / config).read_text(), "{}")

    def on(self, python, *argv):
        """What a program of the project prints on that Python."""
        p = subprocess.run([python, "-s", "-B", *argv], cwd=PROJECT, capture_output=True, text=True, encoding="utf-8",
                           creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_the_real_commands(self):
        """Claude Code from nothing to what is sent, with every command of the project as it is."""
        for day, said in enumerate((("Shelf plan",), ("shelf PLAN",), ("책장 정리를 부탁합니다", "선반부터 정리합니다", "고맙습니다")), 1):
            session = self.home / f".claude/projects/C--toy/{day * 11111111}-2222-3333-4444-555555555555.jsonl"
            session.parent.mkdir(parents=True, exist_ok=True)
            session.write_text("".join(json.dumps({
                "type": who, "uuid": f"u{day}{n}", "parentUuid": None, "sessionId": session.stem, "cwd": "C:\\toy",
                "version": "2", "timestamp": f"2026-10-0{day}T01:0{n}:00.000Z",
                "message": {"role": who, "content": text}}, ensure_ascii=False) + "\n"
                for n, (who, text) in enumerate(zip(itertools.cycle(("user", "assistant")), said))), encoding="utf-8")
        app = "claudecode"
        self.press(do="choose", apps=[app])
        for do, message in (("make", ""), ("look", ""), ("first", ""), ("all", ""), ("all", setup_run.ALREADY)):
            job = self.ended(do=do, app=app)
            self.assertEqual((job["state"], message in job["message"]), ("done", True), job)
        self.assertEqual(self.jobs()[app]["counts"], {})
        look = setup.look(self.site, {}, None)[1]
        rows = {row["card"]: row["state"] for row in look["cards"]}
        self.assertEqual((rows["all"], rows["register"], look["apps"][app]["total"]), ("done", "later", 5))
        self.assertEqual(look["folder"]["problem"], "place")        # this checkout is not in the made-up home
        self.assertEqual(self.press(do="vault")[0], 202)
        self.until(lambda: self.jobs()["pc"]["state"] == "done")
        answer = setup.rooms(self.site, {"app": app}, None)[1]
        rooms = answer["rooms"]
        self.assertRegex(rooms[0], "책장 정리")
        self.assertEqual(answer["same"], dict.fromkeys(rooms[1:], 2))
        self.assertEqual(len(rooms), 3)
        some = {"app": app, "since": None, "rooms": rooms[:1]}
        self.assertEqual(self.ended(do="count", **some)["counts"], {"files": 1, "held": 0, "there": 0})
        self.assertEqual(self.ended(do="send", files=1, **some)["state"], "done")
        self.assertEqual(len(list((self.data / "dev-brain/raw/sources").rglob("*.md"))), 1)


if __name__ == "__main__":
    unittest.main()
