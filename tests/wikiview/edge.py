# -*- coding: utf-8 -*-
"""A headless Edge, on a Mac without one Chrome: what it makes of a page, and one that is pressed as its owner does it:
the mouse and the keys go in where real ones do, by the DevTools protocol over two pipes."""
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from tests.wikiview import fixtures

if sys.platform == "darwin":
    import fcntl
    EDGE, _CHROME = (Path("/Applications", f"{name}.app/Contents/MacOS", name) for name in (
        "Microsoft Edge", "Google Chrome"))
    EDGE = EDGE if EDGE.is_file() else _CHROME
    HEADLESS = [EDGE, "--headless=new", "--no-first-run", "--use-mock-keychain"]     # not the owner's keychain
else:
    import msvcrt
    EDGE = Path(os.environ.get("ProgramFiles(x86)", ""), "Microsoft/Edge/Application/msedge.exe")
    HEADLESS = [EDGE, "--headless=new", "--no-first-run"]
run = subprocess.run            # test_machine.Pc replaces it
PLATFORM = "Win32"              # what a page takes the PC for, on a Mac too: a test may say "MacIntel"
KEYS = {"Enter": (13, "\r"), "Tab": (9, ""), "Delete": (46, ""), "ArrowRight": (39, "")}


def dump(httpd, folder, script, seconds):
    """The page after `seconds` of its own time, which is much shorter here, in a tab that has the token. `script` is a
    module, and `folder` is for it and for the profile."""
    files = {"start.html": '<body><script type="module" src="/static/start.js"></script>',
             "start.js": "Object.defineProperty(navigator, 'platform', {value: '%s', configurable: true});\n" % PLATFORM +
                         f"sessionStorage.setItem('token', {json.dumps(httpd.token)});\n{script}"}
    for name, text in files.items():
        fixtures.write(Path(folder, name), text)
    with mock.patch.dict(httpd.files, {f"/static/{name}": Path(folder, name) for name in files}):
        return run([*HEADLESS, f"--user-data-dir={Path(folder, 'profile')}",
                    f"--virtual-time-budget={seconds * 1000}", "--dump-dom", f"http://{httpd.hosts[0]}/static/start.html"],
                   capture_output=True, timeout=120).stdout.decode()


def remove(profile):
    """The processes under Edge hold files of its profile for a moment longer than it runs."""
    for _ in range(100):
        shutil.rmtree(profile, ignore_errors=True)
        if not os.path.exists(profile):
            break
        time.sleep(.1)


class Edge:
    def __init__(self, profile):
        self.n, self.left, self.held, self.errors, self.page = 0, b"", {}, [], None
        theirs, self.to = os.pipe()
        self.of, there = os.pipe()
        cmd = [*HEADLESS, f"--user-data-dir={profile}", "--remote-debugging-pipe"]
        quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if sys.platform == "darwin":            # there the pipes are the files 3 and 4
            ends = [fcntl.fcntl(fd, fcntl.F_DUPFD, 10) for fd in (theirs, there)]
            self.p = subprocess.Popen(["/bin/sh", "-c", 'exec "$@" 3<&{} 4>&{}'.format(*ends), "sh", *cmd,
                                       "about:blank"], pass_fds=ends, **quiet)
            for end in ends:
                os.close(end)
        else:
            ends = [msvcrt.get_osfhandle(fd) for fd in (theirs, there)]
            for end in ends:
                os.set_handle_inheritable(end, True)
            self.p = subprocess.Popen([*cmd, "--remote-debugging-io-pipes={},{}".format(*ends), "about:blank"],
                                      startupinfo=subprocess.STARTUPINFO(lpAttributeList={"handle_list": ends}),
                                      **quiet)
        os.close(theirs)
        os.close(there)

    def open(self, url, width, height):
        """A tab of its own, in place of the last one."""
        self.held, last = {}, self.page
        self.page = self.ask("Target.createTarget", url="about:blank")["targetId"]
        if last:
            self.ask("Target.closeTarget", targetId=last)
        self.held = self.ask("Target.attachToTarget", targetId=self.page, flatten=True)
        self.ask("Runtime.enable")
        self.ask("Emulation.setUserAgentOverride", userAgent=self.run("navigator.userAgent"), platform=PLATFORM)
        self.ask("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
        self.ask("Page.navigate", url=url)

    def close(self):
        if self.p.returncode is not None:
            return
        self.held = {}
        with contextlib.suppress(OSError):
            self.ask("Browser.close")
        os.close(self.to)
        os.close(self.of)                               # nobody reads any more: Edge would wait for that at its end
        self.p.wait(120)                                # Windows holds the end of a process up at times

    def ask(self, method, **params):
        self.n += 1
        os.write(self.to, json.dumps({"id": self.n, "method": method, "params": params, **self.held}).encode() + b"\0")
        while True:
            while b"\0" not in self.left:
                if not (more := os.read(self.of, 1 << 16)):
                    raise OSError("Edge has ended")
                self.left += more
            line, _, self.left = self.left.partition(b"\0")
            said = json.loads(line)
            if said.get("method") == "Runtime.exceptionThrown":
                self.errors.append(said["params"]["exceptionDetails"].get("exception", {}).get("description"))
            if said.get("id") == self.n:
                if "error" in said:
                    raise ValueError(said["error"])
                return said["result"]

    def run(self, script):
        """The value of an expression in the page."""
        got = self.ask("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in got:
            raise ValueError(got["exceptionDetails"])
        return got["result"].get("value")

    def click(self, x, y, times=1, gap=0):
        """`times` clicks at one place, `gap` seconds apart, that the system takes for a double click."""
        for n in range(1, times + 1):
            time.sleep(gap if n > 1 else 0)
            for kind in ("mousePressed", "mouseReleased"):
                self.ask("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=n)

    def key(self, name, times=1):
        """A key that is held until it has come `times` times."""
        code, text = KEYS[name]
        what = {"key": name, "code": name, "windowsVirtualKeyCode": code}
        for n in range(times):
            self.ask("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", text=text, autoRepeat=n > 0,
                     **what)
            time.sleep(.03 if times > 1 else 0)
        self.ask("Input.dispatchKeyEvent", type="keyUp", **what)

    def type(self, text):
        for char in text:
            self.ask("Input.dispatchKeyEvent", type="char", text=char)

    def focused(self):
        """(role, name, description) of what a screen reader is on."""
        for node in self.ask("Accessibility.getFullAXTree")["nodes"]:
            if any(p["name"] == "focused" and p["value"].get("value") for p in node.get("properties", ())) \
                    and node["role"]["value"] != "RootWebArea":
                return tuple(node.get(part, {}).get("value", "") for part in ("role", "name", "description"))
        return None
