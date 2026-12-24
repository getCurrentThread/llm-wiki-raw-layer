# -*- coding: utf-8 -*-
"""`manage.py app` without its icon and without a window on the screen: one app per data folder, what its window does
when it is asked for, closed or left by an app that was killed (Edge is a stand-in), and how it starts and ends."""
import contextlib
import ctypes
import http.client
import io
import json
import os
import subprocess
import tempfile
import unittest
from ctypes import wintypes as w
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from rawlayer import cli, schedule

if os.name != "nt":
    raise unittest.SkipTest("the app needs Windows")

from wikiview import app, desktop, server  # noqa: E402


def is_set(event):
    return ctypes.windll.kernel32.WaitForSingleObject(w.HANDLE(event), 0) == 0


class Only(unittest.TestCase):
    def test_a_later_start_tells_the_first(self):
        name = f"llm-wiki-test-{os.getpid()}"
        with desktop.only(name) as first:
            with desktop.only(name + "-other") as other:
                self.assertTrue(other)
            self.assertFalse(is_set(first))
            for _ in range(2):          # the first need not wait for it yet
                with desktop.only(name) as later:
                    self.assertIsNone(later)
            self.assertEqual([is_set(first), is_set(first)], [True, False])
        with desktop.only(name) as again:
            self.assertTrue(again)


class FakeEdge:
    """The windows of desktop.py's Edge: {hwnd: its mark}. start() is the command that opens one, shown() its window."""
    def __init__(self):
        self.there, self.started, self.fronted, self.asked_to_close, self.stubborn = {}, [], [], [], False

    def start(self, argv, **_more):
        self.started.append(argv)

    def shown(self):
        self.there[100 + len(self.started)] = None

    def windows(self, _profile):
        return list(self.there)

    def close(self, hwnd):
        self.asked_to_close.append(hwnd)
        if not self.stubborn:
            del self.there[hwnd]


class Window(unittest.TestCase):
    def setUp(self):
        self.edge = FakeEdge()
        fakes = {"windows": self.edge.windows, "mark": self.edge.there.__setitem__, "marked": self.edge.there.get,
                 "front": lambda hwnd, _maximize=False: self.edge.fronted.append(hwnd), "close": self.edge.close,
                 "edge": lambda: "msedge.exe"}
        self.enterContext(mock.patch.multiple(desktop, **fakes))
        self.enterContext(mock.patch.object(subprocess, "Popen", self.edge.start))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-window-")))
        self.httpd = self.enterContext(server.Server(self.tmp / "none", 0))
        self.window = app.Window(self.httpd, self.tmp / "edge")

    def open(self):
        self.window.ask("open")
        self.edge.shown()
        self.window.look()

    def later(self):
        """Patience is over."""
        self.window.until = 0
        self.window.look()

    def test_it_opens_one_window_and_brings_it_back(self):
        self.window.ask("open")
        self.window.ask("open")         # a second start, before Edge shows anything
        self.window.look()
        self.assertEqual((len(self.edge.started), self.edge.fronted), (1, []))
        self.edge.shown()
        self.window.look()
        self.assertEqual((set(self.edge.fronted), self.window.state), ({101}, ""))
        self.edge.fronted.clear()
        self.window.ask("open")
        self.assertEqual((len(self.edge.started), self.edge.fronted), (1, [101]))
        self.edge.there.clear()         # its X
        self.window.look()
        self.assertEqual(self.window.state, "")
        self.open()
        self.assertEqual(len(self.edge.started), 2)

    def test_its_address_opens_the_server_once_and_holds_no_token(self):
        self.open()
        [argv] = self.edge.started
        self.assertIn(f"--user-data-dir={self.tmp / 'edge'}", argv)
        self.assertNotIn(self.httpd.token, " ".join(argv))
        ticket = argv[1].removeprefix(f"--app=http://127.0.0.1:{self.httpd.server_port}/#k=")
        self.assertEqual([self.httpd.redeem(ticket), self.httpd.redeem(ticket)], [True, False])

    def test_it_comes_back_where_it_was(self):
        kept = self.tmp / "edge/Default/Preferences"
        kept.parent.mkdir(parents=True)

        def options(**place):
            kept.write_text(json.dumps({"browser": {"app_window_placement": {"127": {"0": {"0": {"1_/": place}}}}}}))
            self.open()
            self.edge.there.clear()
            return [option for option in self.edge.started[-1] if option.startswith("--window")]
        there = {"left": 20, "top": 30, "right": 920, "bottom": 730, "maximized": True}
        self.assertEqual(options(**there), ["--window-size=900,700", "--window-position=20,30"])
        self.assertTrue(self.window.maximized)
        away = {"left": 90020, "right": 90920, "maximized": False}      # on a screen that is gone
        self.assertEqual(options(**there | away), ["--window-size=900,700"])
        self.assertFalse(self.window.maximized)
        self.assertEqual(options(left="x"), ["--window-size=1360,860"])

    def test_the_settings_of_its_edge(self):
        """are in the profile before Edge starts on it, beside those that are there."""
        file = self.tmp / "edge/Default/Preferences"

        def start():
            self.open()
            self.edge.there.clear()
            held = json.loads(file.read_text(encoding="utf-8"))
            self.assertEqual((held["credentials_enable_service"], held["profile"]["password_manager_enabled"],
                              held["autofill"]["profile_enabled"]), (False, False, False))
            return held
        start()
        # a profile from before, with settings of its own
        file.write_text(json.dumps({"credentials_enable_service": True, "profile": {"name": "x"}, "browser": {"y": 1}}))
        held = start()
        self.assertEqual((held["profile"]["name"], held["browser"]), ("x", {"y": 1}))
        for broken in ("", "{", "[]", '{"profile": 1}'):
            file.write_text(broken)
            start()

    def test_the_menu_asks_for_a_view(self):
        self.open()
        self.window.ask("progress")
        self.assertEqual((self.httpd.site.asked, self.edge.fronted), ("progress", [101, 101]))
        self.window.ask("open")
        self.assertEqual(self.httpd.site.asked, "")

    def test_the_end(self):
        self.open()
        self.window.ask("quit")
        self.window.look()
        self.assertEqual((self.window.state, self.edge.there), ("ended", {}))

    def test_the_end_before_the_window_is_there(self):
        self.window.ask("open")
        self.window.ask("quit")
        self.window.look()
        self.assertEqual(self.window.state, "opening")
        self.edge.shown()
        self.window.look()
        self.window.look()
        self.assertEqual((self.window.state, self.edge.there), ("ended", {}))

    def test_a_start_while_it_ends_opens_it_again(self):
        self.open()
        self.window.ask("quit")
        self.window.ask("open")
        self.window.look()
        self.edge.shown()
        self.window.look()
        self.assertEqual((self.window.state, len(self.edge.started), list(self.edge.there)), ("", 2, [102]))

    def test_a_window_whose_reader_keeps_it_keeps_the_app(self):
        self.open()
        self.edge.stubborn = True
        self.window.ask("quit")
        self.window.look()
        self.assertEqual(self.window.state, "closing")
        self.later()
        self.assertEqual(self.window.state, "")

    def test_an_edge_that_does_not_open_gives_way_to_the_default_browser(self):
        def refuse(*_args, **_more):
            raise PermissionError
        for fails in ("shows nothing", "does not start"):
            with self.subTest(fails), mock.patch("webbrowser.open") as opened:
                self.window.edge = "msedge.exe"
                with mock.patch.object(subprocess, "Popen", refuse if fails == "does not start" else self.edge.start):
                    self.window.ask("open")
                if self.window.state:
                    opened.assert_not_called()
                    self.later()
                opened.assert_called_once()
                self.window.ask("open")         # and it is not asked again
                self.assertEqual((self.window.state, opened.call_count, len(self.edge.started)), ("", 2, 1))

    def test_the_window_of_a_killed_app_goes_once_the_new_one_is_there(self):
        self.edge.there.update({7: self.window.number + 1, 8: None})        # 8: a link opened from a page
        self.window.ask("open")
        self.window.look()
        self.assertEqual(self.edge.asked_to_close, [])
        self.edge.shown()
        self.window.look()
        self.assertEqual((self.edge.asked_to_close, list(self.edge.there)), ([7], [8, 101]))

    def test_without_edge_it_is_the_default_browser(self):
        self.window.edge = None
        with mock.patch("webbrowser.open") as opened:
            self.window.ask("open")
            self.window.ask("open")
        first, second = (call.args[0] for call in opened.call_args_list)
        self.assertRegex(first, r"^http://127\.0\.0\.1:\d+/#k=[\w-]{43}$")
        self.assertNotEqual(first, second)
        self.window.ask("quit")
        self.window.look()
        self.assertEqual((self.window.state, self.edge.started), ("ended", []))


class Lookup(unittest.TestCase):
    def test_the_windows_of_a_profile(self):
        """on windows of this process that have no size: nothing is seen of them."""
        names, profile, made = ("Chrome_WidgetWin_1", "Chrome_MessageWindow", "Other"), r"C:\toy\profile", []
        module = desktop.k32.GetModuleHandleW(None)
        # an attribute: it must outlive the windows
        proc = self.proc = desktop.WNDPROC(lambda *args: desktop.u32.DefWindowProcW(*args))
        for name in names:
            desktop.u32.RegisterClassW(desktop.WNDCLASS(proc=proc, instance=module, name=name))
            self.addCleanup(desktop.u32.UnregisterClassW, name, module)

        def window(name, title="", style=0x80000000 | 0x10000000, parent=None):        # WS_POPUP, WS_VISIBLE
            hwnd = desktop.u32.CreateWindowExW(0x80, name, title, style, 0, 0, 0, 0, parent, None, module, None)
            made.append(hwnd)
            return hwnd
        self.addCleanup(lambda: [desktop.u32.DestroyWindow(hwnd) for hwnd in reversed(made)])
        shown = window(names[0], "a page")
        window(names[0], "hidden", 0x80000000)
        window(names[0], "a menu", parent=shown)
        window(names[2], "no browser")
        self.assertEqual(desktop.windows(profile), [])
        window(names[1], profile, 0, -3)        # HWND_MESSAGE
        self.assertEqual((desktop.windows(profile), desktop.windows(r"C:\toy\other")), ([shown], []))
        self.assertIsNone(desktop.marked(shown))
        desktop.mark(shown, 2 ** 31 - 1)
        self.assertEqual(desktop.marked(shown), 2 ** 31 - 1)


class Run(unittest.TestCase):
    """main() with a menu that is a list of words, in place of the icon, and a browser that opens nothing."""
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-app-")))
        self.enterContext(mock.patch.dict(os.environ, LOCALAPPDATA=str(self.tmp / "local")))
        self.elevated = self.enterContext(mock.patch.object(schedule, "elevated", return_value=False))
        self.said = self.enterContext(mock.patch.object(desktop, "say"))
        self.opened = self.enterContext(mock.patch("webbrowser.open"))
        self.enterContext(mock.patch.object(desktop, "edge", return_value=None))
        self.enterContext(mock.patch.object(app, "PORT", 0))
        self.data = self.tmp / "nothing here"

    def run_app(self, wait):
        icon = contextlib.nullcontext(SimpleNamespace(wait=wait))
        with mock.patch.object(desktop, "Icon", return_value=icon):
            return app.main(self.data)

    def test_from_start_to_end(self):
        """on a folder that is not there: its server answers, a second start opens the first's window and ends."""
        answers = []

        def wait(event, _milliseconds):
            if not answers:
                url = self.opened.call_args.args[0]
                con = http.client.HTTPConnection(url.split("/")[2], timeout=20)
                with contextlib.closing(con):
                    con.request("POST", "/api/session", json.dumps({"ticket": url.partition("#k=")[2]}),
                                {"Content-Type": "application/json"})
                    token = json.loads(con.getresponse().read())["token"]
                    con.request("GET", "/api/vaults", headers={"X-Wiki-Token": token})
                    answers.append(json.loads(con.getresponse().read()))
                answers.append(app.main(self.data))
                return ["open"] if is_set(event) else []
            return ["quit"]
        self.assertEqual(self.run_app(wait), 0)
        self.assertEqual((answers, self.opened.call_count), ([{"vaults": []}, 0], 2))
        self.assertFalse(self.data.exists())
        [log] = self.tmp.rglob("app.log")
        self.assertRegex(log.read_text(encoding="utf-8"), r"^\S+ start port=\d+\n\S+ end\n$")
        self.said.assert_not_called()

    def test_an_error_is_told_and_logged_without_its_text(self):
        def wait(*_args):
            raise ValueError("a private word")
        again = []      # while the message is on the screen
        self.said.side_effect = lambda _text: again.append((self.run_app(lambda *_args: ["quit"]), self.opened.call_count))
        self.assertEqual(self.run_app(wait), app.TOLD)
        self.assertEqual(again, [(0, 2)])
        [log] = self.tmp.rglob("app.log")
        text = log.read_text(encoding="utf-8") + self.said.call_args.args[0]
        self.assertIn(" error ValueError at test_app.py:", text)
        self.assertNotIn("private", text)

    def test_an_elevated_start_is_refused(self):
        self.elevated.return_value = True
        self.assertEqual(self.run_app(lambda *_args: self.fail("it runs")), app.TOLD)
        self.said.assert_called_once()
        self.assertFalse((self.tmp / "local").exists())

    def test_a_port_that_is_taken(self):
        with server.Server(self.data, 0) as other, mock.patch.object(app, "PORT", other.server_port), \
                app.listen(self.data) as second:
            self.assertNotEqual(second.server_port, other.server_port)
        with mock.patch.object(app, "PORT", other.server_port), app.listen(self.data) as third:
            self.assertEqual(third.server_port, other.server_port)

    def test_a_folder_has_one_name(self):
        here = app.state(self.tmp)
        self.assertEqual(here.parent, self.tmp / "local" / "llm-wiki")
        for same in (str(self.tmp).upper(), self.tmp / "x" / "..", f"{self.tmp}\\"):
            self.assertEqual(app.state(same), here)
        self.assertNotEqual(app.state(self.data), here)

    def test_the_command(self):
        with mock.patch.object(app, "main", return_value=0) as ran, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["app", "--data", "toy"]), 0)
            self.assertRaises(SystemExit, cli.main, ["app", "--port", "1"])
        ran.assert_called_once_with("toy")


if __name__ == "__main__":
    unittest.main()
