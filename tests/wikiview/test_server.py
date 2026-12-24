# -*- coding: utf-8 -*-
"""The viewer's server over a real socket on the toy data folder: whom it refuses, what each route answers, that a page
changed on disk is answered as it is now; and `manage.py view`."""
import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlencode

from rawlayer import cli
from tests.wikiview import fixtures
from wikiview import server, vault

import ingest_runner as runner

PAGE = "/api/page?vault=second-brain&key=" + quote("concepts/발표-준비")


class Served(unittest.TestCase):
    """A server on a toy data folder of its own, and nothing on stdout or stderr from it."""
    @classmethod
    def setUpClass(cls):
        cls.data = fixtures.make(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="llmw-view-")))
        cls.said = cls.enterClassContext(contextlib.redirect_stderr(io.StringIO()))
        cls.enterClassContext(contextlib.redirect_stdout(cls.said))
        cls.httpd = cls.enterClassContext(server.Server(cls.data, 0))
        threading.Thread(target=cls.httpd.serve_forever, args=(0.01,), daemon=True).start()
        cls.addClassCleanup(cls.httpd.reader.join)      # it reads the folder, which goes away
        cls.addClassCleanup(cls.httpd.shutdown)
        cls.host = cls.httpd.hosts[0]

    def tearDown(self):
        self.assertEqual(self.said.getvalue(), "")

    def ask(self, path, method="GET", body=None, **headers):
        """(status, headers, body) of a request with the token; headers={name: None} leaves one out."""
        headers = {"Host": self.host, "X-Wiki-Token": self.httpd.token,
                   **{k.replace("_", "-"): v for k, v in headers.items()}}
        con = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=20)
        with contextlib.closing(con):
            con.putrequest(method, path, skip_host=True)
            for name, value in headers.items():
                for v in value if isinstance(value, list) else [value] if value is not None else ():
                    con.putheader(name, v)
            con.endheaders(body)
            answer = con.getresponse()
            return answer.status, answer.headers, answer.read()

    def get(self, path, **query):
        status, _headers, body = self.ask(path + ("?" + urlencode(query) if query else ""))
        return status, json.loads(body)

    def page(self, key, name="second-brain"):
        status, body = self.get("/api/page", vault=name, key=key)
        self.assertEqual(status, 200, body)
        return body


class Access(Served):
    def refused(self, status, error, *args, **headers):
        got, _headers, body = self.ask(*args, **headers)
        self.assertEqual((got, json.loads(body)), (status, {"error": error}))

    def test_the_token(self):
        self.assertEqual(self.ask(PAGE)[0], 200)
        for token in (None, "", "x", self.httpd.token[:-1], "é" * 43):
            for path in (PAGE, "/api/vaults", "/api/none"):
                with self.subTest(token=token, path=path):
                    self.refused(403, "token", path, X_Wiki_Token=token)

    def session(self, ticket, **headers):
        body = json.dumps({"ticket": ticket}).encode()
        return self.ask("/api/session", "POST", body, **{
            "X_Wiki_Token": None, "Content_Type": "application/json", "Content_Length": str(len(body)), **headers})

    def test_a_ticket_gives_the_token_once(self):
        first, second = self.httpd.ticket(), self.httpd.ticket()
        self.refused(403, "token", PAGE, X_Wiki_Token=first)
        for ticket in (None, "", "x", first[:-1], "é" * 43, 1, [first], self.httpd.token):
            with self.subTest(ticket=ticket):
                status, _headers, body = self.session(ticket)
                self.assertEqual((status, json.loads(body)), (403, {"error": "ticket"}))
        for ticket in (second, first):
            status, _headers, body = self.session(ticket)
            self.assertEqual((status, json.loads(body)), (200, {"token": self.httpd.token}))
            self.assertEqual(self.session(ticket)[0], 403)

    def test_a_ticket_does_not_wait_for_ever(self):
        now = server.time.monotonic()
        old, new = self.httpd.ticket(), None
        with mock.patch.object(server.time, "monotonic", return_value=now + server.TICKET + 1):
            new = self.httpd.ticket()
            self.assertEqual(self.session(old)[0], 403)
        self.assertEqual((self.session(old)[0], self.session(new)[0]), (403, 200))

    def test_a_ticket_is_of_no_use_to_another_site(self):
        ticket = self.httpd.ticket()
        for error, headers in (("host", {"Host": "evil.example"}), ("origin", {"Origin": "http://evil.example"}),
                               ("content-type", {"Content_Type": "text/plain"})):
            with self.subTest(error):
                self.assertEqual(json.loads(self.session(ticket, **headers)[2]), {"error": error})
        self.assertEqual(self.session(ticket)[0], 200)

    def test_host_and_origin(self):
        port = self.httpd.server_port
        for name in ("127.0.0.1", "localhost"):
            self.assertEqual(self.ask(PAGE, Host=f"{name}:{port}", Origin=f"http://{name}:{port}")[0], 200)
        for path in (PAGE, "/", "/static/app.js"):
            for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}", None,
                         [self.host, "evil.example"]):
                with self.subTest(path=path, host=host):
                    self.refused(403, "host", path, Host=host)
            for origin in ("http://evil.example", "null", f"https://{self.host}", "http://127.0.0.1"):
                with self.subTest(path=path, origin=origin):
                    self.refused(403, "origin", path, Origin=origin)

    def test_what_is_not_listed(self):
        for key in ("concepts/none", "../schema", "concepts/../concepts/발표-준비", "concepts/발표-준비.md", ""):
            for path in (f"/api/page?vault=second-brain&key={quote(key)}", f"/api/page?vault={quote(key)}&key=index",
                         f"/api/tree?vault={quote(key)}", f"/api/search?q=a&vault={quote(key)}"):
                with self.subTest(path):
                    self.refused(404, "not-found", path)
        for path in ("/static/none.js", "/static/", "/static/../server.py", "/static/..%2Fserver.py",
                     "/static/views/../app.js", "/static/APP.JS", "/server.py", "//evil.example/", "/api/none"):
            with self.subTest(path):
                self.refused(404, "not-found", path)
        self.refused(404, "not-found", "/api/tree?vault=second-brain", "POST", b"{}", Content_Type="application/json")
        self.refused(501, "request", "/", "DELETE")

    def test_a_body(self):
        """What a route is given of a PUT and a POST, and which never reach it."""
        got = []
        route = mock.patch.dict(self.httpd.routes, {
            (method, "/api/toy"): lambda _site, query, body: got.append((query, body)) or (201, {"ok": True})
            for method in ("PUT", "POST")})
        self.enterContext(route)
        kind, text = "application/json", json.dumps({"text": "글"}).encode()
        for method in ("PUT", "POST"):
            status, _headers, body = self.ask("/api/toy?a=1&b=", method, text, Content_Type=kind + "; charset=utf-8",
                                              Content_Length=str(len(text)))
            self.assertEqual((status, json.loads(body), got.pop()),
                             (201, {"ok": True}, ({"a": "1", "b": ""}, {"text": "글"})))
        big = str(server.MAX_BODY + 1)
        for status, error, body, headers in (
                (415, "content-type", text, {"Content_Type": "text/plain", "Content_Length": str(len(text))}),
                (415, "content-type", text, {"Content_Length": str(len(text))}),
                (413, "too-large", b" " * int(big), {"Content_Type": kind, "Content_Length": big}),
                (413, "too-large", None, {"Content_Type": kind, "Content_Length": big}),
                (411, "length", None, {"Content_Type": kind}),
                (411, "length", None, {"Content_Type": kind, "Content_Length": "-1"}),
                (400, "json", b"{", {"Content_Type": kind, "Content_Length": "1"}),
                (400, "json", b"[]", {"Content_Type": kind, "Content_Length": "2"}),
                (403, "token", text, {"Content_Type": kind, "Content_Length": str(len(text)), "X_Wiki_Token": None})):
            with self.subTest(error, headers=headers):
                self.refused(status, error, "/api/toy", "PUT", body, **headers)
        self.assertEqual(got, [])

    def test_headers_on_every_answer(self):
        for path, headers in ((PAGE, {}), ("/", {}), ("/static/app.js", {}), ("/api/none", {}), (PAGE, {"Host": "x"})):
            with self.subTest(path, **headers):
                got = self.ask(path, **headers)[1]
                self.assertTrue(got["Content-Security-Policy"].startswith("default-src 'none'; script-src 'self'; "))
                self.assertNotIn("unsafe", got["Content-Security-Policy"])
                self.assertEqual([got[k] for k in ("X-Content-Type-Options", "Referrer-Policy", "Cache-Control")],
                                 ["nosniff", "no-referrer", "no-store"])
        with socket.create_connection(("127.0.0.1", self.httpd.server_port), timeout=20) as raw:
            raw.sendall(b"\x16\x03\x01 what is this\r\n\r\n")
            answer = raw.makefile("rb").read()
        self.assertTrue(b"nosniff" in answer and b"what is this" not in answer)

    def test_an_error_names_its_place_only(self):
        def fails(site, _query, _body):
            raise ValueError(f"private {site.data}")
        self.enterContext(mock.patch.dict(self.httpd.routes, {("GET", "/api/toy"): fails}))
        status, body = self.get("/api/toy")
        self.assertEqual((status, body["error"]), (500, "internal"))
        self.assertRegex(body["message"], r"^ValueError at \w+\.py:\d+$")

    def test_it_listens_on_this_machine_only(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        self.assertRegex(self.httpd.token, r"^[\w-]{43}$")

    def test_static_files(self):
        """What index.html loads is there, and every file is given as it is."""
        page = self.ask("/")[2].decode()
        self.assertLessEqual({*re.findall('(?:src|href)="([^"]+)"', page), "/static/views/wiki.js"}, set(self.httpd.files))
        for path in self.httpd.files:
            _status, headers, body = self.ask(path)
            self.assertEqual(headers["Content-Type"], server.TYPES[Path(path).suffix])
            self.assertEqual(body, (server.STATIC / path.removeprefix("/static/")).read_bytes())

    def test_no_script_makes_html_or_code_of_a_text(self):
        makes = r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|DOMParser|srcdoc"
        for file in server.STATIC.rglob("*.js"):
            self.assertNotRegex(file.read_text(encoding="utf-8"), makes)


class Pages(Served):
    def test_vaults_and_tree(self):
        self.httpd.site.vault("second-brain")
        status, body = self.get("/api/vaults")
        self.assertEqual((status, [list(v) for v in body["vaults"]]),
                         (200, [["name", "ready", "ingest"]] * 2))
        self.assertEqual([(v["name"], v["ingest"]) for v in body["vaults"]],
                         [("second-brain", "failed"), ("dev-brain", "failed")])     # the toy logs end in an error
        with runner.locked(self.data / "jobs/ingest/ingest.lock"):
            self.assertEqual([v["ingest"] for v in self.get("/api/vaults")[1]["vaults"]], ["running", "failed"])
        self.httpd.site.asked = "progress"          # the menu of the app's icon
        self.assertEqual([self.get("/api/vaults")[1].get("open") for _ in range(2)], ["progress", None])
        _status, body = self.get("/api/tree", vault="second-brain")
        self.assertEqual((list(body), len(body["pages"])),
                         (["version", "pages"], len(vault.load("second-brain", self.data).pages)))
        rows = {p["key"]: p for p in body["pages"]}
        self.assertEqual(rows["schedules/일간-일정"], {
            "key": "schedules/일간-일정", "title": "일간 일정", "type": "schedule", "path": "schedules/일간-일정.md",
            "updated": "2026-11-20", "locked": "schedule"})
        loose = rows["notes/loose note"]
        self.assertEqual((loose["path"], loose["type"]), ("notes/Loose Note.md", "other"))

    def test_a_page(self):
        got = self.page("concepts/발표-준비")
        file = self.data / "second-brain/wiki/concepts/발표-준비.md"
        inbound = {ref["key"]: ref for ref in got.pop("inbound")}
        self.assertEqual(got, {
            "key": "concepts/발표-준비", "title": "발표 준비", "type": "concept", "created": "2026-11-02",
            "updated": "2026-11-20", "tags": ["모임", "발표"], "path": "concepts/발표-준비.md",
            "text": file.read_text(encoding="utf-8"), "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "locked": "",
            "targets": {"달빛-독서회": "entities/달빛-독서회", "노트앱-비교": "comparisons/노트앱-비교",
                        "sources/독서-모임-공지": "sources/독서-모임-공지", "발표-준비": "concepts/발표-준비"},
            "broken": ["발표-평가표", "concepts/질문-모음"],
            "related": [{"key": "concepts/회의록-작성-규칙", "title": "회의록 작성 규칙", "type": "concept"}],
            "sources": [{"name": fixtures.NOTICE, "kind": "raw", "vault": "second-brain"}],
            "outbound": [{"key": "entities/달빛-독서회", "title": "달빛 독서회", "type": "entity"},
                         {"key": "comparisons/노트앱-비교", "title": "노트앱 비교", "type": "comparison"},
                         {"key": "sources/독서-모임-공지", "title": "독서 모임 공지", "type": "source"}],
            "days": {"2026-11-03": [fixtures.NOTICE]}})
        self.assertEqual(list(inbound), list(self.httpd.site.vault("second-brain").inbound["concepts/발표-준비"]))
        self.assertEqual(inbound["concepts/회의록-작성-규칙"], {
            "key": "concepts/회의록-작성-규칙", "title": "회의록 작성 규칙", "type": "concept",
            "snippet": "자세한 순서는 발표 준비의 순서를 본다."})
        self.assertEqual(inbound["entities/달빛-독서회"]["snippet"], "2026-11-05: 발표 준비를 나눠 맡았다.")

    def test_related_and_sources(self):
        self.assertEqual(self.page("entities/달빛-독서회")["related"][-1], {"missing": "없는-쪽"})
        self.assertEqual(self.page("concepts/회의록-작성-규칙")["sources"][1],
                         {"name": "concepts/발표-준비.md", "kind": "page", "key": "concepts/발표-준비"})
        self.assertEqual(self.page("sources/도구-대화")["sources"], [
            {"name": fixtures.SESSION, "kind": "raw", "vault": "dev-brain"},
            {"name": "mattermost/사라진 방 (00000000)/2026-09.md", "kind": "missing"}])

    def test_a_source_name_that_leaves_its_folder_is_not_looked_for(self):
        v = self.httpd.site.vault("second-brain")
        with mock.patch.object(Path, "is_file", side_effect=AssertionError):
            for name in (r"\\evil.example\share\x.md", "//evil.example/share/x.md", r"C:\Windows\win.ini", "/x",
                         "../../schema.md"):
                self.assertEqual(server._source(v, name), {"name": name, "kind": "missing"})

    def test_a_long_line_is_cut_around_the_link(self):
        rel = self.data / "second-brain/wiki/notes/길다.md"
        self.addCleanup(rel.unlink)
        fixtures.write(rel, "앞 " * 200 + "[[홍길동|총무]]" + " 뒤" * 200)
        got = next(ref["snippet"] for ref in self.page("entities/홍길동")["inbound"] if ref["key"] == "notes/길다")
        self.assertTrue(got.startswith("…") and got.endswith("…") and " 총무 뒤" in got, got)
        self.assertLessEqual(len(got), server.SNIPPET + 2)

    def test_search(self):
        status, body = self.get("/api/search", vault="second-brain", q="회의록을", type="concept", limit="1")
        self.assertEqual((status, body["query"], len(body["rows"]), body["rows"][0]["key"]),
                         (200, "회의록을", 1, "concepts/회의록-작성-규칙"))
        self.assertIn("\ue010회의록\ue011", body["rows"][0]["snippet"])
        for query in ({"q": ""}, {"q": '"회의록'}, *({"q": "회의록", "limit": limit} for limit in ("0", "x", "201"))):
            with self.subTest(query):
                status, body = self.get("/api/search", vault="second-brain", **query)
                self.assertEqual((status, list(body), body["error"]), (400, ["error", "message"], "query"))

    def test_a_change_on_disk_is_answered(self):
        """in the page, the tree and the search, and by a search that already has its index."""
        rel = self.data / "dev-brain/wiki/concepts/새-쪽.md"
        before = self.get("/api/tree", vault="dev-brain")[1]["version"]
        index = self.httpd.site.index("dev-brain")
        fixtures.write(rel, fixtures.page("concept", "새 쪽", "비로소 적었다."))
        self.assertEqual(self.page("concepts/새-쪽", "dev-brain")["title"], "새 쪽")
        self.assertNotEqual(self.get("/api/tree", vault="dev-brain")[1]["version"], before)
        self.assertEqual(self.get("/api/search", vault="dev-brain", q="비로소")[1]["total"], 1)
        self.assertEqual(server.find.search(index, "비로소")["total"], 0)
        rel.unlink()
        self.assertEqual(self.get("/api/page", vault="dev-brain", key="concepts/새-쪽")[0], 404)


class Site(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-site-")))
        self.site = server.Site(self.data)
        self.addCleanup(self.site.close)

    def test_it_says_when_a_vault_is_read(self):
        """at once: /api/vaults does not wait for a read that goes on."""
        reading, go = threading.Event(), threading.Event()
        load = vault.load

        def slow(*args):
            reading.set()
            go.wait(20)
            return load(*args)
        with mock.patch.object(vault, "load", slow):
            warm = threading.Thread(target=self.site.warm)
            warm.start()
            reading.wait(20)
            self.assertEqual(self.site.state("second-brain"),
                             {"name": "second-brain", "ready": False, "ingest": "failed"})
            go.set()
            warm.join(20)
        self.assertTrue(all(self.site.state(name)["ready"] for name in self.site.names()))

    def test_a_vault_that_cannot_be_read_does_not_wait_forever(self):
        with mock.patch.object(vault, "load", side_effect=PermissionError):
            self.site.warm()
            self.assertTrue(self.site.state("dev-brain")["ready"])
            self.assertRaises(PermissionError, self.site.vault, "dev-brain")

    def test_changed_rereads_a_file_that_looks_the_same(self):
        path = self.data / "second-brain/wiki/entities/홍길동.md"
        old, st = self.site.vault("second-brain"), path.stat()
        path.write_bytes(path.read_bytes().replace("총무".encode(), "회장".encode()))
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertIs(self.site.vault("second-brain"), old)
        self.site.changed("second-brain")
        self.assertIn("회장", self.site.vault("second-brain").pages["entities/홍길동"].text)


class View(unittest.TestCase):
    def view(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            rc = cli.main(["view", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_the_command(self):
        data = str(fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-cmd-"))))
        with mock.patch.object(server.Server, "serve_forever", side_effect=KeyboardInterrupt), \
                mock.patch("webbrowser.open") as opened:
            rc, out, err = self.view("--port", "0", "--data", data)
            self.assertRegex(out, r"^http://127\.0\.0\.1:\d+/#t=[\w-]{43}\n$")
            self.assertEqual((rc, err, opened.call_args.args), (0, "", (out.strip(),)))
            self.view("--port", "0", "--no-open", "--data", data)
            opened.assert_called_once()
        with socket.create_server(("127.0.0.1", 0)) as other:
            port = other.getsockname()[1]
            rc, out, err = self.view("--port", str(port), "--no-open", "--data", data)
        self.assertEqual((rc, out, err.count("\n")), (75, "", 1))
        self.assertIn(f"port {port} is taken", err)

    def test_a_browser_connects_while_the_server_is_busy(self):
        """A browser opens six connections at once, and one refused script leaves its page empty."""
        data = fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-busy-")))
        with server.Server(data, 0) as httpd:            # listens, and answers nobody yet
            for _ in range(12):
                self.enterContext(socket.create_connection(("127.0.0.1", httpd.server_port), timeout=10))

    def test_a_port_that_is_none(self):
        data = str(fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-port-"))))
        for port in ("65536", "-1"):
            with self.subTest(port), self.assertRaises(SystemExit) as e, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                cli.main(["view", "--no-open", "--port", port, "--data", data])
            self.assertEqual(e.exception.code, 2)
            self.assertIn("--port must be 0 to 65535", err.getvalue())

    def test_no_vault(self):
        with tempfile.TemporaryDirectory() as empty, self.assertRaises(SystemExit) as e, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            cli.main(["view", "--no-open", "--data", empty])
        self.assertEqual(e.exception.code, 2)
        self.assertIn("no wiki vault", err.getvalue())


if __name__ == "__main__":
    unittest.main()
