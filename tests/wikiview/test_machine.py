# -*- coding: utf-8 -*-
"""What the page "이 PC" is told of a PC. The registry, the PATH and the programs are made up: the tests neither
depend on what this PC has nor start any of it."""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.wikiview import fixtures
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
        for patch in (mock.patch.object(machine, "winreg", self.registry),
                      mock.patch.dict(sys.modules, winreg=self.registry), mock.patch.dict(os.environ, PATH=""),
                      mock.patch.object(engine_cli, "CLAUDE", self.disk / "claude.exe"),
                      mock.patch.object(machine, "RUNTIME", self.disk / "runtime"),
                      mock.patch.object(subprocess, "run", self.run_program)):
            self.enterContext(patch)

    def run_program(self, argv, **how):
        self.assertTrue(how["creationflags"] & subprocess.CREATE_NO_WINDOW)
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

    def ask(self, data=None):
        site = server.Site(data or self.disk)
        self.addCleanup(site.close)
        status, answer = machine.machine(site, {}, None)
        self.assertEqual(status, 200)
        return answer

    def states(self):
        return {p["id"]: (p["state"], p["version"]) for p in self.ask()["programs"]}


class Programs(Pc):
    def test_nothing_is_there(self):
        answer = self.ask()
        self.assertEqual([(p["id"], p["name"], p["state"], p["version"]) for p in answer["programs"]], [
            ("python", "Python", "missing", None), ("git", "Git", "missing", None),
            ("pwsh", "PowerShell", "missing", None), ("claude", "Claude Code", "missing", None)])
        for program in answer["programs"]:
            self.assertTrue(program["why"] and program["how"])
            self.assertRegex(program["url"], "^https://")
        self.assertEqual(answer["vaults"], [])

    def test_all_is_there(self):
        self.python("3.14.11")
        self.program("git/git.exe", "git version 2.56.1.windows.2\n")
        self.program("ps/pwsh.exe", "7.7.1\r\n")
        self.program("claude.exe", "2.1.358 (Claude Code)\n")
        self.on_path(MACHINE, "git", "ps")
        self.assertEqual(self.states(), {"python": ("ok", "3.14.11"), "git": ("ok", "2.56.1"),
                                         "pwsh": ("ok", "7.7.1"), "claude": ("ok", "2.1.358")})
        self.assertNotIn(str(self.disk), json.dumps(self.ask()).replace("\\\\", "\\"))

    def test_what_will_not_do(self):
        """An old Python and PowerShell, and a Git that only this user's PATH has: the answer says that of it."""
        missing = {p["id"]: p["how"] for p in self.ask()["programs"]}
        self.python("3.11.9")
        self.program("git/git.exe", "git version 2.56.1.windows.2\n")
        self.program("ps/pwsh.exe", "7.2.24\r\n")
        self.on_path(MACHINE, "ps")
        self.on_path(r"HKCU\Environment", "git")
        states = self.states()
        self.assertEqual([states[id] for id in ("python", "git", "pwsh")],
                         [("old", "3.11.9"), ("old", "2.56.1"), ("old", "7.2.24")])
        old = {p["id"]: p["how"] for p in self.ask()["programs"]}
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


if __name__ == "__main__":
    unittest.main()
