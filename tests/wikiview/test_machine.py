# -*- coding: utf-8 -*-
"""What the setup is told of the programs of a PC, and the viewer on one where nothing is set up. The registry, the
PATH and the programs are made up: the tests neither depend on what this PC has nor start any of it."""
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.request import Request, urlopen

from rawlayer import launchd
from tests.wikiview import edge, fixtures
from wikiview import machine, server

import engine_cli

MACHINE = r"HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


class Registry:
    """winreg over {path of a key: {name: value}}."""
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE = "HKCU", "HKLM"

    def __init__(self):
        self.keys = {}

    def _below(self, key):
        return sorted({k[len(key) + 1:].partition("\\")[0] for k in self.keys if k.startswith(key + "\\")})

    @contextlib.contextmanager
    def OpenKey(self, root, path):
        key = rf"{root}\{path}"
        if key not in self.keys and not self._below(key):
            raise FileNotFoundError
        yield key

    def QueryInfoKey(self, key):
        return len(self._below(key)), len(self.keys.get(key, ())), 0

    def EnumKey(self, key, i):
        return self._below(key)[i]

    def QueryValueEx(self, key, name):
        if name not in self.keys.get(key, ()):
            raise FileNotFoundError
        return self.keys[key][name], 1


class Pc(unittest.TestCase):
    """A PC without any of the programs, until a test installs one."""

    def setUp(self):
        self.disk = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-pc-", ignore_cleanup_errors=True)))
        self.registry, self.says, self.started = Registry(), {}, []
        for patch in (mock.patch.object(machine, "winreg", self.registry, create=True),
                      mock.patch.dict(sys.modules, winreg=self.registry), mock.patch.dict(os.environ, PATH=""),
                      mock.patch.object(launchd, "PATH", str(self.disk / "homebrew")),
                      mock.patch.object(engine_cli, "CLAUDE", self.disk / "claude.exe"),
                      mock.patch.object(machine, "RUNTIME", self.disk / "runtime"),
                      mock.patch.object(subprocess, "run", self.run_program)):
            self.enterContext(patch)

    def run_program(self, argv, **how):
        self.assertEqual(how["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertLessEqual(how["timeout"], 60)
        self.started.append(Path(argv[0]))
        said = self.says.get(self.started[-1], FileNotFoundError())
        if isinstance(said, Exception):
            raise said
        return subprocess.CompletedProcess(argv, 0, said.encode(), b"")

    def program(self, rel, says):
        path = self.disk / rel
        fixtures.write(path, "")
        self.says[path] = says
        return path

    def python(self, version, root="HKLM", folder=None, says=None, arch="64bit"):
        exe = self.program(f"{folder or root + version}/python.exe", says or f"Python {version}\r\n")
        tag = rf"{root}\Software\Python\PythonCore\{version.rpartition('.')[0]}"
        self.registry.keys |= {tag: {"SysVersion": version.rpartition(".")[0], "SysArchitecture": arch},
                               rf"{tag}\InstallPath": {"": str(exe.parent), "ExecutablePath": str(exe)}}
        return exe

    def on_path(self, key, *folders):
        self.registry.keys[key] = {"Path": ";".join(str(self.disk / folder) for folder in folders)}

    def states(self):
        return {p["id"]: (p["state"], p["version"]) for p in machine.machine()}


@unittest.skipUnless(os.name == "nt", "the programs of Windows")
class Programs(Pc):
    def test_nothing_is_there(self):
        programs = machine.machine()
        self.assertEqual([(p["id"], p["name"], p["state"], p["version"]) for p in programs], [
            ("python", "Python", "missing", None), ("git", "Git", "missing", None),
            ("pwsh", "PowerShell", "missing", None), ("claude", "Claude Code", "missing", None)])
        for program in programs:
            self.assertTrue(program["why"] and program["how"])
            self.assertRegex(program["url"], "^https://")

    def test_all_is_there(self):
        self.python("3.14.11")
        self.program("git/git.exe", "git version 2.56.1.windows.2\n")
        self.program("ps/pwsh.exe", "7.7.1\r\n")
        self.program("claude.exe", "2.1.358 (Claude Code)\n")
        self.on_path(MACHINE, "git", "ps")
        self.assertEqual(self.states(), {"python": ("ok", "3.14.11"), "git": ("ok", "2.56.1"),
                                         "pwsh": ("ok", "7.7.1"), "claude": ("ok", "2.1.358")})
        self.assertNotIn(str(self.disk), json.dumps(machine.machine()).replace("\\\\", "\\"))

    def test_what_will_not_do(self):
        """An old Python and PowerShell, and a Git that only this user's PATH has: the answer says that of it."""
        missing = {p["id"]: p["how"] for p in machine.machine()}
        self.python("3.11.9")
        self.program("git/git.exe", "git version 2.56.1.windows.2\n")
        self.program("ps/pwsh.exe", "7.2.24\r\n")
        self.on_path(MACHINE, "ps")
        self.on_path(r"HKCU\Environment", "git")
        states = self.states()
        self.assertEqual([states[id] for id in ("python", "git", "pwsh")],
                         [("old", "3.11.9"), ("old", "2.56.1"), ("old", "7.2.24")])
        old = {p["id"]: p["how"] for p in machine.machine()}
        self.assertIn("PATH", old["git"])
        self.assertNotEqual(old["git"], missing["git"])

    def test_a_program_installed_while_the_viewer_runs(self):
        """Its process keeps the PATH of its start; the installer wrote the new one into the registry."""
        self.assertEqual(self.states()["git"], ("missing", None))
        self.program("git/git.exe", "git version 2.56.1.windows.2\n")
        self.on_path(MACHINE, "git")
        self.assertEqual(self.states()["git"], ("ok", "2.56.1"))

    def test_a_program_that_hangs(self):
        self.program("claude.exe", subprocess.TimeoutExpired("claude", 30))
        self.assertEqual(self.states()["claude"], ("missing", None))


@unittest.skipUnless(os.name == "nt", "the registry")
class Pythons(Pc):
    def test_the_newest_of_several(self):
        self.python("3.9.13", "HKCU")
        self.python("3.13.17", "HKCU")
        self.assertEqual(self.states()["python"], ("ok", "3.13.17"))
        self.python("3.14.11")
        self.assertEqual(self.states()["python"], ("ok", "3.14.11"))
        self.python("3.14.2", "HKCU")                       # of one version the user's own
        self.assertEqual(self.states()["python"], ("ok", "3.14.2"))

    def test_one_that_does_not_start(self):
        """is passed over, whatever the registry says of it."""
        self.python("3.14.11", says=OSError("not a program"))
        self.assertEqual(self.states()["python"], ("missing", None))
        self.python("3.13.17", "HKCU")
        self.assertEqual(self.states()["python"], ("ok", "3.13.17"))

    def test_what_is_never_started(self):
        """The Store's alias, the Python of llm-wiki.exe, a 32-bit one and one that is gone."""
        self.python("3.14.1", folder="Microsoft/WindowsApps")
        self.python("3.14.2", "HKCU", folder="runtime")
        self.python("3.13.3", arch="32bit")
        self.python("3.12.4").unlink()
        self.assertEqual(self.states()["python"], ("missing", None))
        self.assertNotIn("python.exe", [exe.name for exe in self.started])


@unittest.skipUnless(sys.platform == "darwin", "the programs of a Mac")
class Mac(Pc):
    def test_what_is_there(self):
        """The Python of the viewer, Git by the PATH of launchd's jobs too, Claude Code; no PowerShell."""
        self.assertEqual(self.states(), {"python": ("missing", None), "git": ("missing", None),
                                         "claude": ("missing", None)})
        self.says[Path(sys.executable)] = "Python {}.{}.{}\n".format(*sys.version_info)
        self.program("homebrew/git", "git version 2.50.1 (Apple Git-155)\n").chmod(0o755)
        self.program("claude.exe", "2.1.358 (Claude Code)\n")
        self.assertEqual(self.states(), {"python": ("ok", "{}.{}.{}".format(*sys.version_info)),
                                         "git": ("ok", "2.50.1"), "claude": ("ok", "2.1.358")})
        for program in machine.machine():
            self.assertRegex(program["url"], "^https://")
            self.assertNotRegex(program["why"] + program["how"], "Windows|PowerShell|SYSTEM")


class NoVault(Pc):
    """The viewer over a real socket with an empty data folder, on the PC without programs."""

    def setUp(self):
        super().setUp()
        self.data = self.disk / "data"

    def serve(self):
        httpd = self.enterContext(server.Server(self.data, 0))
        threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(httpd.reader.join)
        self.addCleanup(httpd.shutdown)
        return httpd

    def get(self, httpd, path):
        with urlopen(Request(f"http://{httpd.hosts[0]}{path}", headers={"X-Wiki-Token": httpd.token})) as answer:
            return json.load(answer)

    def test_a_vault_that_is_set_up_later(self):
        """opens without a new start of the server, which reads only the vaults of its start ahead."""
        httpd = self.serve()
        self.assertEqual(self.get(httpd, "/api/vaults"), {"vaults": []})
        fixtures.make(self.data)
        self.assertEqual([(v["name"], v["ready"]) for v in self.get(httpd, "/api/vaults")["vaults"]],
                         [("second-brain", True), ("dev-brain", True)])
        self.assertTrue(self.get(httpd, "/api/tree?vault=second-brain")["pages"])

    def screen(self, address=""):
        """{title, view: the one that is open, rail: {view: whether it can be chosen}, list: whether the list of pages
        shows} at the address, in a tab that has the token."""
        dom = edge.dump(self.serve(), self.disk, f"location.replace({json.dumps('/' + address)})", 10)
        return {"title": re.search("<title>(.*?)</title>", dom)[1],
                "view": re.search('<div class="view"[^>]* data-view="(.*?)"', dom)[1],
                "rail": {name: "disabled" not in rest for name, rest in
                         re.findall(r'<button class="rail-btn" data-view="(\w+)"([^>]*)>', dom)},
                "list": "hidden" not in re.search('<aside class="left[^>]*>', dom)[0]}

    @unittest.skipUnless(edge.EDGE.is_file(), "Edge draws the page")
    def test_the_shell(self):
        """It opens on the setup, also at the address of a view that needs a vault; those cannot be chosen."""
        for address in ("", "#/second-brain/progress/x", "#//setup/"):
            with self.subTest(address):
                got = self.screen(address)
                self.assertEqual((got["title"], got["view"], got["list"]), ("설정", "setup", False))
                self.assertEqual((got["rail"]["setup"], got["rail"]["wiki"], got["rail"]["search"]),
                                 (True, False, False))

    @unittest.skipUnless(edge.EDGE.is_file(), "Edge draws the page")
    def test_the_shell_with_a_vault(self):
        fixtures.make(self.data)
        got = self.screen()
        self.assertEqual((got["view"], got["list"], all(got["rail"].values()), list(got["rail"])[-1]),
                         ("wiki", True, True, "setup"))
        got = self.screen("#/dev-brain/setup/")
        self.assertEqual((got["title"], got["view"]), ("설정 · dev-brain", "setup"))


if __name__ == "__main__":
    unittest.main()
