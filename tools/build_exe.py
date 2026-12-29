# -*- coding: utf-8 -*-
"""python -s -B tools/build_exe.py [--pack DIR]

Make, beside manage.py and ignored by git, what a double click opens the viewer with (manage.py app):

  runtime\\       the Python it runs on, python.org's embeddable package, its programs signed. It is downloaded once, and
                 refused when it is not the file this script knows
  llm-wiki.exe   a small unsigned program, compiled with the C# compiler of Windows
  llm-wiki.lnk   a shortcut to runtime\\pythonw.exe that starts the same app. It is for a PC whose Smart App Control
                 blocks unsigned programs

They run the code beside them, so a change of it needs no new build: only a change of tools/exe or of this file does, or
another place of the folder (the shortcut holds the whole path).

--pack DIR also makes a folder to carry to another PC, one without Python too: a git clone of the branch that is
checked out, and exe and runtime. What is not committed is not in it. There,
`runtime\\python.exe -s -B tools\\build_exe.py` makes the shortcut.

Exit codes: 0 ok | 2 refused | 1 error"""
import argparse
import hashlib
import io
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME))
from rawlayer import conf  # noqa: E402
from wikiview import icon  # noqa: E402

PYTHON = "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip"
SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
SOURCE = Path(__file__).with_name("exe")
LINK = """$ErrorActionPreference = 'Stop'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LLMW_LINK)
$s.TargetPath, $s.Arguments, $s.WorkingDirectory = $env:LLMW_TARGET, $env:LLMW_ARGUMENTS, $env:LLMW_HOME
$s.IconLocation = $env:LLMW_ICON
$s.Save()"""


class Refused(Exception):
    pass


def main(argv=None):
    p = argparse.ArgumentParser(prog="tools/build_exe.py", description=__doc__.partition("\n\n")[2],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pack", metavar="DIR", help="also make this folder, new or empty, to carry to another PC")
    a = p.parse_args(argv)
    if sys.platform != "win32":
        print("build: llm-wiki.exe is a program for Windows; here `manage.py view` opens the viewer", file=sys.stderr)
        return 2
    try:
        origin = pack_origin(HOME, Path(a.pack)) if a.pack else None
        print(f"runtime: {'made' if runtime(HOME) else 'as it was'}")
        program(HOME)
        shortcut(HOME)
        print("llm-wiki.exe, llm-wiki.lnk: made")
        if a.pack:
            pack(HOME, Path(a.pack), origin)
            print("pack: made")
    except Refused as e:
        print(f"build: {e}", file=sys.stderr)
        return 2
    except PermissionError:
        print("build: runtime or llm-wiki.exe is in use (or cannot be written): end the viewer (the menu of its icon) "
              "and what it started, and build again", file=sys.stderr)
        return 2
    except OSError as e:                # no network
        print(f"build: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print(f"build: {Path(e.cmd[0]).name} failed", (e.stdout + e.stderr).decode("utf-8", "replace"), file=sys.stderr)
        return 1
    return 0


def runtime(home):
    """Make home/runtime. False when it is this package already; PermissionError, and it stays, when it is in use."""
    there, new, old = home / "runtime", home / "runtime.new", home / "runtime.old"
    known = there / "package.sha256"        # written last, so a runtime that has it is whole
    if known.is_file() and known.read_text() == SHA256:
        return False
    idle(there / "python314.dll")       # Windows would rename the folder of a running Python, and not delete it
    with urllib.request.urlopen(PYTHON, timeout=60) as answer:
        data = answer.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise Refused("the download is not the Python this script knows (its SHA-256 differs); nothing was changed")
    for left in (new, old):
        if left.exists():
            shutil.rmtree(left)
    zipfile.ZipFile(io.BytesIO(data)).extractall(new)
    # with its library in the zip, Python also takes that of an installed Python, from the registry; and with the ._pth
    # file it does not look for modules beside manage.py
    with zipfile.ZipFile(new / "python314.zip") as library:
        library.extractall(new / "Lib")
    (new / "python314.zip").unlink()
    (new / "python314._pth").unlink()
    (new / known.name).write_text(SHA256)
    if there.exists():
        there.rename(old)
    new.rename(there)
    shutil.rmtree(old, ignore_errors=True)
    return True


def idle(file):
    """PermissionError when a program runs from it."""
    if file.exists():
        file.open("r+b").close()


def program(home):
    """Compile home/llm-wiki.exe. PermissionError when it is in use."""
    idle(home / "llm-wiki.exe")
    mark, made = home / "runtime" / "llm-wiki.ico", home / "runtime" / "llm-wiki.exe"
    mark.write_bytes(icon.file())
    csc = conf.system_dir().parent / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    run([csc, "/nologo", "/utf8output", "/codepage:65001", "/target:winexe", "/platform:x64", "/optimize+",
         "/r:System.Windows.Forms.dll", f"/win32icon:{mark}",
         f"/win32manifest:{SOURCE / 'llm-wiki.manifest'}", f"/out:{made}", SOURCE / "llm-wiki.cs"])
    made.replace(home / "llm-wiki.exe")


def shortcut(home):
    """Write home/llm-wiki.lnk: the arguments llm-wiki.exe gives Python."""
    names = {"LINK": home / "llm-wiki.lnk", "TARGET": home / "runtime" / "pythonw.exe", "HOME": home,
             "ARGUMENTS": subprocess.list2cmdline(["-s", "-B", str(home / "manage.py"), "app"]),
             "ICON": f"{home / 'runtime' / 'llm-wiki.ico'},0"}
    run([conf.system_dir() / "WindowsPowerShell" / "v1.0" / "powershell.exe", "-NoProfile", "-NonInteractive",
         "-Command", LINK], env=os.environ | {f"LLMW_{name}": str(value) for name, value in names.items()})


def pack_origin(home, folder):
    """The address of origin, "" without one. Refused: a folder with something in it, or an address with a password."""
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise Refused("--pack needs a new or an empty folder")
    # not `git remote get-url`: it rewrites the address by this PC's config, which can put a token in
    p = run(["git", "-C", home, "config", "--get", "remote.origin.url"], check=False)
    url = p.stdout.decode("utf-8").strip()
    parts = urlsplit(url)
    if parts.password or parts.username and parts.scheme != "ssh" or parts.query:
        raise Refused("the address of the remote origin holds a user name or a key, which the pack would carry")
    return url


def pack(home, folder, origin):
    if run(["git", "-C", home, "status", "--porcelain"]).stdout:
        print("pack: note: what is not committed is not in it")
    run(["git", "clone", "--quiet", "--no-hardlinks", "--single-branch", home, folder])
    run(["git", "-C", folder, "remote", *(["set-url", "origin", origin] if origin else ["remove", "origin"])])
    shutil.rmtree(folder / ".git" / "logs")     # it names this PC's folder and its git user
    shutil.copytree(home / "runtime", folder / "runtime")
    shutil.copy2(home / "llm-wiki.exe", folder)


def run(argv, check=True, **more):
    return subprocess.run([str(a) for a in argv], check=check, capture_output=True, stdin=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW, **more)


if __name__ == "__main__":
    sys.exit(main())
