# -*- coding: utf-8 -*-
"""tools/build_exe.py: which download it takes, that a build which fails leaves the runtime that was there, what the
real exe and the shortcut give Python, and what a pack may carry. Nothing is downloaded and no window is shown."""
import ast
import contextlib
import ctypes
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from rawlayer import conf

if os.name != "nt":
    raise unittest.SkipTest("the program needs Windows")

from tools import build_exe as B  # noqa: E402
from wikiview import app  # noqa: E402

BASE = Path(sys.base_prefix)
STARTED = ("rawlayer", "wikiview", "appkit", "config", "tools")     # the folders of what the app runs and starts
CSC = conf.system_dir().parent / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


def package():
    """A zip like python.org's: a DLL, the ._pth file and the library in a zip of its own."""
    library, out = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(library, "w") as z:
        z.writestr("os.pyc", "library")
    with zipfile.ZipFile(out, "w") as z:
        for name, data in (("python314.dll", b"dll"), ("python314._pth", b"."), ("python314.zip", library.getvalue())):
            z.writestr(name, data)
    return out.getvalue()


class Imports(unittest.TestCase):
    def test_the_standard_library_is_enough(self):
        """The runtime has no other package: an ingest started from the screen ended without its hub_sync over one.
        Crypto is for a kakaotalk capture, which the app does not start; compression is in the library since 3.14."""
        files = [p for folder in STARTED for p in (B.HOME / folder).rglob("*.py")]
        known = {*sys.stdlib_module_names, "compression", *STARTED, *(p.stem for p in files), "kakaotalk", "Crypto"}
        asked = {}
        for path in files:
            for node in ast.walk(ast.parse(path.read_bytes())):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) and not node.level else []
                asked.update((name.partition(".")[0], path.name) for name in names)
        self.assertEqual({name: file for name, file in asked.items() if name not in known}, {})


class Build(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-build-"))).resolve()

    def files(self, folder="."):
        root = self.home / folder
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Runtime(Build):
    def runtime(self, data, known=None):
        """runtime() when python.org answers `data` and the script knows the package `known`."""
        digest = hashlib.sha256(known or data).hexdigest()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(data)) as self.asked, \
                mock.patch.object(B, "SHA256", digest):
            return B.runtime(self.home)

    def test_the_library_lies_unpacked(self):
        data = package()            # a zip holds the time it was made: a second one can be another package
        self.assertTrue(self.runtime(data))
        files = self.files("runtime")
        self.assertEqual((files.pop("Lib/os.pyc"), files.pop("python314.dll")), (b"library", b"dll"))
        self.assertEqual((list(files), [p.name for p in self.home.iterdir()]), (["package.sha256"], ["runtime"]))
        self.assertFalse(self.runtime(data))
        self.asked.assert_not_called()

    def test_another_download_is_refused(self):
        with self.assertRaisesRegex(B.Refused, "SHA-256"):
            self.runtime(package() + b"x", known=package())
        self.assertEqual(self.files(), {})
        self.runtime(package())
        before = self.files()
        with self.assertRaises(B.Refused):
            self.runtime(b"x", known=b"y")
        self.assertEqual(self.files(), before)

    def test_what_a_broken_build_left_is_replaced(self):
        for left in ("runtime/half", "runtime.new/half", "runtime.old/half"):
            (self.home / left).parent.mkdir()
            (self.home / left).write_text("x")
        self.assertTrue(self.runtime(package()))
        self.assertEqual({name.split("/")[0] for name in self.files()}, {"runtime"})
        self.assertNotIn("half", self.files("runtime"))

    def test_a_runtime_in_use_stays(self):
        dll = self.home / "runtime/python314.dll"
        dll.parent.mkdir()
        shutil.copy(BASE / "vcruntime140.dll", dll)     # any DLL, loaded as by a Python that runs
        before, loaded = self.files(), ctypes.WinDLL(str(dll))._handle
        try:
            self.assertRaises(PermissionError, self.runtime, package())
        finally:
            ctypes.windll.kernel32.FreeLibrary(ctypes.c_void_p(loaded))
        self.assertEqual(self.files(), before)
        self.assertTrue(self.runtime(package()))


@unittest.skipUnless(CSC.is_file() and (BASE / "python314.dll").is_file(), "needs Windows' C# compiler and Python 3.14")
class Start(Build):
    def test_the_exe_and_the_shortcut_start_the_same(self):
        """the exe as it is built, on this Python's DLL, in a folder whose manage.py writes down what it was given."""
        # Windows makes a shortcut in a folder whose name the code page of the PC has
        home = self.home / ("위키 folder" if "위키".encode("mbcs", "replace") != b"??" else "wiki folder")
        (home / "runtime").mkdir(parents=True)
        for name in ("python314.dll", "vcruntime140.dll"):
            shutil.copy(BASE / name, home / "runtime")
        (home / "runtime/python314._pth").write_text(f"{BASE / 'Lib'}\n", encoding="utf-8")
        (home / "manage.py").write_text("import json, sys\nwith open(sys.argv[-1], 'w') as f:\n"
                                        "    json.dump([sys.orig_argv, sys.executable, sys.stdout is None], f)\n")
        B.program(home)
        B.shortcut(home)
        out, given = home / "out.json", ["--data", 'C:\\a "folder"\\', "", "글"]
        subprocess.run([home / "llm-wiki.exe", *given, out], check=True, timeout=60)
        python = str(home / "runtime/pythonw.exe")
        start = ["-s", "-B", str(home / "manage.py"), "app"]
        self.assertEqual(json.loads(out.read_text()), [[python, *start, *given, str(out)], python, True])
        read = "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($args[0]); " \
               "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $s.TargetPath; $s.Arguments"
        link = subprocess.run(["powershell", "-NoProfile", "-Command", f"& {{ {read} }} '{home / 'llm-wiki.lnk'}'"],
                              capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(link.stdout.decode("utf-8").splitlines(), [python, subprocess.list2cmdline(start)])


    def test_a_message_box_is_followed_by_no_other(self):
        """the exit code that says so stands in two languages."""
        self.assertIn(f"const int Told = {app.TOLD};", (B.SOURCE / "llm-wiki.cs").read_text(encoding="utf-8"))


class Pack(Build):
    def setUp(self):
        super().setUp()
        self.repo, self.folder = self.home / "repo", self.home / "pack"
        (self.repo / "runtime").mkdir(parents=True)
        for name in ("manage.py", "llm-wiki.exe", "runtime/python314.dll"):
            (self.repo / name).write_text(name)
        (self.repo / ".gitignore").write_text("/llm-wiki.exe\n/runtime*/\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "x")

    def git(self, *argv, at=None):
        return subprocess.run(["git", "-C", at or self.repo, *argv], check=True, capture_output=True).stdout.decode()

    def pack(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            B.pack(self.repo, self.folder, B.pack_origin(self.repo, self.folder))
        return out.getvalue()

    def test_a_pack(self):
        self.git("remote", "add", "origin", "https://example.org/wiki")
        self.assertEqual(self.pack(), "")
        self.assertEqual({p.name for p in self.folder.iterdir()},
                         {".git", ".gitignore", "manage.py", "llm-wiki.exe", "runtime"})
        self.assertEqual(self.git("remote", "-v", at=self.folder).split()[1::3], ["https://example.org/wiki"] * 2)
        self.assertEqual(self.git("status", "--porcelain", at=self.folder), "")

    def test_without_an_origin_it_does_not_name_this_pcs_folder(self):
        (self.repo / "manage.py").write_text("changed")
        self.assertIn("not committed", self.pack())
        self.assertEqual(self.git("remote", at=self.folder), "")
        self.assertEqual([p for p in self.folder.rglob("*") if p.is_file() and self.home.name.encode() in p.read_bytes()],
                         [])
        self.assertEqual((self.folder / "manage.py").read_text(), "manage.py")

    def test_an_address_with_a_key_is_refused(self):
        self.git("remote", "add", "origin", "x")
        for url in ("https://me:s3cret@example.org/wiki", "https://s3cret@example.org/wiki",
                    "https://example.org/wiki?private_token=s3cret", "ssh://git:s3cret@example.org/wiki"):
            self.git("remote", "set-url", "origin", url)
            with self.subTest(url), self.assertRaises(B.Refused) as e:
                B.pack_origin(self.repo, self.folder)
            self.assertNotIn("s3cret", str(e.exception))
        for url in ("git@example.org:me/wiki.git", "ssh://git@example.org/wiki", "https://example.org/wiki.git"):
            self.git("remote", "set-url", "origin", url)
            self.assertEqual(B.pack_origin(self.repo, self.folder), url)

    def test_a_folder_with_something_in_it_is_refused(self):
        self.folder.mkdir()
        self.assertEqual(B.pack_origin(self.repo, self.folder), "")
        (self.folder / "x").write_text("x")
        self.assertRaises(B.Refused, B.pack_origin, self.repo, self.folder)


if __name__ == "__main__":
    unittest.main()
