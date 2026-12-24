# -*- coding: utf-8 -*-
"""`manage.py app`, the viewer without a terminal: its server, its icon beside the clock and its window, an Edge that
runs on a profile folder of its own, or the default browser on a PC without Edge."""
import contextlib
import hashlib
import json
import os
import secrets
import subprocess
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from rawlayer import schedule
from rawlayer.capture import fsio
from rawlayer.capture.publicout import fault

from . import desktop, server

PORT = 8766             # `view` has 8765; the page's settings (theme, widths) belong to the address, port included
TOLD = 3                # the exit code after a message box: llm-wiki.exe has nothing to add
PATIENCE = 30           # seconds for Edge to show its window, and for a window to close
# Edge's settings. Without them it offers to save what a password field held, and keeps in its profile what the other
# fields held, whatever their autocomplete says (seen in Edge 159). What it kept before stays there
FORGET = {"credentials_enable_service": False, "profile": {"password_manager_enabled": False},
          "autofill": {"profile_enabled": False}}
ELEVATED = """관리자 권한으로는 열지 않습니다.

관리자 권한 없이 llm-wiki를 다시 실행합니다."""
FAILED = """위키가 오류로 끝났습니다.

{fault}

llm-wiki를 다시 실행합니다. 같은 오류가 또 나면 이 기록을 확인합니다.
{log}"""


def main(data):
    """Run until 종료. The exit code: 0, also when the app already ran for this folder and was told; or TOLD."""
    if schedule.elevated():
        desktop.say(ELEVATED)
        return TOLD
    folder = state(data)
    log, failed = folder / "app.log", None
    # the server ends last, when a new start may already be the first: ending takes it half a second
    with contextlib.ExitStack() as last, desktop.only(f"llm-wiki-{folder.name}") as event:
        if not event:
            return 0
        try:
            folder.mkdir(parents=True, exist_ok=True)
            httpd = last.enter_context(listen(data))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            last.callback(httpd.shutdown)
            note(log, f"start port={httpd.server_port}")
            window = Window(httpd, folder / "edge")
            window.ask("open")
            with desktop.Icon() as icon:
                while window.state != "ended":
                    for asked in icon.wait(event, 50 if window.state else desktop.FOREVER):
                        window.ask(asked)
                    window.look()
        except Exception as e:  # noqa: BLE001 -- nobody sees a traceback: there is no terminal
            failed = fault(e)
        note(log, f"error {failed}" if failed else "end")
    if failed:              # said once a new start is the first again: the box may stay open for long
        desktop.say(FAILED.format(fault=failed, log=log))
        return TOLD
    return 0


def state(data):
    """The app's own folder for the data folder `data`: Edge's profile and the log, never in the data."""
    name = hashlib.sha256(os.path.normcase(Path(data).resolve()).encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return Path(os.environ["LOCALAPPDATA"], "llm-wiki", name)


def note(log, text):
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%dT%H:%M:%S} {text}\n")


def listen(data):
    try:
        return server.Server(data, PORT)
    except OSError:                     # taken
        return server.Server(data, 0)


class Window:
    """The one window of a server. `state` is what it waits for: "" nothing, "opening" Edge's new window, "closing" the
    end of the window after 종료; or "ended". No call waits: look() moves it on."""

    def __init__(self, httpd, profile):
        self.httpd, self.profile, self.edge = httpd, profile, desktop.edge()
        # written on the windows of this server: an app that was killed left its window, with the key of a dead server
        self.number = secrets.randbelow(2 ** 31 - 1) + 1
        self.state, self.until, self.before, self.next, self.maximized = "", 0, [], None, False

    def ask(self, what):
        """One word of desktop.MENU. The newest one asked for meanwhile is done when `state` is over."""
        if self.state:
            self.next = what
        elif what == "quit":
            for hwnd in self.ours():
                desktop.close(hwnd)
            self._wait("closing")
        else:
            self.httpd.site.asked = "" if what == "open" else what
            ours = self.ours()
            if ours:
                desktop.front(ours[0])
            else:
                self._open()

    def look(self):
        """Has come what `state` waits for?"""
        late = time.monotonic() > self.until
        if self.state == "opening":
            new = [hwnd for hwnd in desktop.windows(self.profile) if hwnd not in self.before]
            if not (new or late):
                return
            if not new:
                self._without_edge()
            for hwnd in new[:1]:
                desktop.mark(hwnd, self.number)
                desktop.front(hwnd, self.maximized)
            for hwnd in self.before:
                if desktop.marked(hwnd):
                    desktop.close(hwnd)
            self._over("")
        elif self.state == "closing":
            closed = not self.ours()
            if closed or late:          # late: its reader keeps a text that is not saved
                self._over("ended" if closed and not self.next else "")

    def ours(self):
        return [hwnd for hwnd in desktop.windows(self.profile) if desktop.marked(hwnd) == self.number]

    def _open(self):
        url = f"http://{self.httpd.hosts[0]}/#k={self.httpd.ticket()}"
        if not self.edge:
            webbrowser.open(url)
            return
        self.before = desktop.windows(self.profile)
        if not self.before:             # one that runs writes its own settings over the file
            self._forget()
        try:
            subprocess.Popen([self.edge, f"--app={url}", f"--user-data-dir={self.profile}", "--no-first-run",
                              "--no-default-browser-check", "--disable-sync", *self._place()])
        except OSError:
            self._without_edge()
        else:
            self._wait("opening")

    def _without_edge(self):
        """There is an Edge, but it does not start or shows nothing."""
        self.edge = None
        self._open()

    def _forget(self):
        """Give Edge's profile the settings of FORGET, before Edge starts on it."""
        file = self.profile / "Default" / "Preferences"
        with contextlib.suppress(OSError):
            try:
                kept = json.loads(file.read_text(encoding="utf-8"))
                new = kept | {k: {**kept.get(k, {}), **v} if isinstance(v, dict) else v for k, v in FORGET.items()}
            except (FileNotFoundError, ValueError, AttributeError, TypeError):      # none, or a broken one
                kept, new = None, FORGET
            if new != kept:
                file.parent.mkdir(parents=True, exist_ok=True)
                fsio.atomic_write(file, json.dumps(new, ensure_ascii=False).encode("utf-8"))

    def _place(self):
        """Edge's options for the place the window had. Edge writes it down by address, but does not find it again when
        there are dots in the host."""
        try:
            kept = json.loads((self.profile / "Default" / "Preferences").read_text(encoding="utf-8"))
            at = kept["browser"]["app_window_placement"]["127"]["0"]["0"]["1_/"]
            left, top, right, bottom = (int(at[side]) for side in ("left", "top", "right", "bottom"))
            self.maximized = at["maximized"] is True
        except (OSError, ValueError, LookupError, TypeError):
            return ["--window-size=1360,860"]
        there = desktop.on_a_screen(left, top, right, bottom)
        return [f"--window-size={right - left},{bottom - top}", *[f"--window-position={left},{top}"][:there]]

    def _wait(self, state):
        self.state, self.until = state, time.monotonic() + PATIENCE

    def _over(self, state):
        self.state, what, self.next = state, self.next, None
        if what:
            self.ask(what)
