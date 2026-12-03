# -*- coding: utf-8 -*-
"""mattermost/admin.py against an in-process fake server behind the client's opener: refusals before any request,
at-most-once writes, and credentials kept out of the output and the webhook post."""
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from urllib import parse
from urllib.error import HTTPError
from urllib.response import addinfourl

from mattermost import admin
from mattermost.tests.fixtures import TEST_PARENT, Fixture
from tests.core.appfix import _force

URL, TOKEN, MESSAGE = "https://mm.example", "synthetic-token", "공지 테스트 메시지"
ident = lambda prefix, n: f"{prefix}{n:0{26 - len(prefix)}d}"  # noqa: E731
ME, ALICE, BOB, CAROL, TEAM = (ident("u", 0), ident("u", 1), ident("u", 2), ident("u", 3), ident("t", 1))


def refuse(status):
    return HTTPError(URL, status, "synthetic", {}, io.BytesIO(b"{}"))


class Fake:
    """Just enough of API v4 for the admin tool: lookups, channels, members, hooks and posts."""

    def __init__(self):
        self.users = {"me": ME, "alice": ALICE, "bob": BOB, "carol": CAROL}
        self.team_members = {ME: 0, ALICE: 0, BOB: -1}              # an active member has delete_at <= 0
        self.channels, self.members, self.hooks, self.posts = {}, {}, {}, {}
        self.writes, self.seen, self.drop, self.n = [], [], None, 100

    def new(self, prefix, **fields):
        self.n += 1
        return {"id": ident(prefix, self.n), "delete_at": 0, **fields}

    def add_channel(self, **fields):
        ch = self.new("c", header="", purpose="", **fields)
        self.channels[ch["id"]], self.members[ch["id"]], self.posts[ch["id"]] = ch, {ME}, []
        return ch

    def channel(self, name):
        return next((c for c in self.channels.values() if c["name"] == name), None)

    def add_post(self, cid, message):
        self.posts[cid].append(self.new("p", channel_id=cid, message=message, user_id=ME))
        return self.posts[cid][-1]

    def opener(self, req, timeout=None):
        self.seen.append(req)
        method, parts = req.get_method(), parse.urlsplit(req.full_url)
        body = json.loads(req.data) if req.data else None
        if method != "GET" and not parts.path.endswith("/users/usernames"):     # that POST is a lookup
            self.writes.append((method, parts.path))
        if parts.path.startswith("/hooks/"):
            self.add_post(self.hooks[parts.path.split("/")[2]]["channel_id"], body["text"])
            return addinfourl(io.BytesIO(b"ok"), {}, URL)
        if req.get_header("Authorization") != "Bearer " + TOKEN:
            raise refuse(401)
        path = parts.path[len("/api/v4"):]
        result = self.route(method, path, dict(parse.parse_qsl(parts.query)), body)
        if self.drop == (method, path):
            self.drop = None
            raise http.client.RemoteDisconnected("synthetic")      # the server acted, the reply was lost
        return addinfourl(io.BytesIO(json.dumps(result).encode("utf-8")), {}, URL)

    def route(self, method, path, query, body):
        p = path.strip("/").split("/")
        if path == "/users/me":
            return {"id": ME, "username": "me"}
        if path == "/users/usernames":
            return [{"id": self.users[u], "username": u} for u in body if u in self.users]
        if p[:3] == ["teams", "name", "team-a"]:
            return {"id": TEAM, "name": "team-a"}
        if p[0] == "teams" and p[2] == "members":
            if p[3] not in self.team_members:
                raise refuse(404)
            return {"user_id": p[3], "delete_at": self.team_members[p[3]]}
        if p[0] == "teams" and p[2:4] == ["channels", "name"]:
            if self.channel(p[4]) is None:
                raise refuse(404)
            return self.channel(p[4])
        if path == "/channels":
            return self.add_channel(**body)
        if p[0] == "channels" and p[2] == "members":
            if method == "POST":
                self.members[p[1]].add(body["user_id"])
            return [{"user_id": u} for u in sorted(self.members[p[1]])]
        if p[0] == "channels" and p[2] == "posts":
            rows = list(reversed(self.posts[p[1]]))[:int(query.get("per_page", 60))]
            return {"order": [r["id"] for r in rows], "posts": {r["id"]: r for r in rows}}
        if path == "/hooks/incoming":
            if method == "POST":
                hook = self.new("h", team_id=TEAM, **body)
                self.hooks[hook["id"]] = hook
                return hook
            return [h for h in self.hooks.values() if h["team_id"] == query["team_id"]]
        if path == "/posts":
            return self.add_post(body["channel_id"], body["message"])
        raise AssertionError(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.fx, self.fake = Fixture(), Fake()
        self.addCleanup(shutil.rmtree, self.fx.base, onerror=_force)
        self.fx.write_config(mm_url=URL)
        self.result = self.fx.base / "result.json"

    def write(self, name, text):
        (self.fx.base / name).write_text(text, encoding="utf-8")
        return str(self.fx.base / name)

    def spec(self, count=2, members=("alice", "bob"), webhook=True):
        channels = {f"team-{i:02d}": {"name": f"team-{i:02d}", "display_name": f"Team {i:02d}", "type": "P",
                                      "members": list(members), **({"webhook": {"description": "x"}} if webhook else {})}
                    for i in range(1, count + 1)}
        return self.write("spec.json", json.dumps({"team": "team-a", "channels": channels}))

    def run_admin(self, *argv, token=TOKEN):
        real, out = admin.AdminClient, io.StringIO()
        factory = lambda url, tok: real(url, tok, opener=self.fake.opener, sleep=lambda s: None, rate=0)  # noqa: E731
        with patch.dict(os.environ, {"MM_TOKEN": token}), patch("rawlayer.capture.precheck.check"), \
                patch.object(admin, "AdminClient", factory), contextlib.redirect_stdout(out):
            code = admin.main([argv[0], "--config", str(self.fx.config_path), *argv[1:]])
        for secret in (TOKEN, "/hooks/", "alice", "Team 01"):      # the output never carries them
            self.assertNotIn(secret, out.getvalue())
        return code, json.loads(out.getvalue())

    def apply(self, spec=None):
        return self.run_admin("apply", "--spec", spec or self.spec(), "--out", str(self.result))

    def stored(self):
        return json.loads(self.result.read_text(encoding="utf-8"))


class TestApply(Base):
    def test_refusals_happen_before_any_request_and_write_nothing(self):
        good = {"name": "team-01", "display_name": "Team 01", "members": ["alice"]}
        spec = lambda **kw: {"team": "team-a", "channels": {"a": dict(good, **kw)}}   # noqa: E731
        cases = {"bad_spec": "not json", "spec_channels": {"team": "team-a", "channels": {}},
                 "spec_name": spec(name="A"), "spec_type": spec(type="D"), "spec_members": spec(members=["alice", "Alice"]),
                 "spec_name_duplicate": {"team": "team-a", "channels": {"a": good, "b": good}}}
        for category, raw in cases.items():
            with self.subTest(category):
                code, report = self.run_admin("plan", "--spec", self.write("bad.json", raw if isinstance(raw, str) else json.dumps(raw)))
                self.assertEqual((code, report["status"]), (2, category))
        for out in (str(Path(TEST_PARENT).parent / "result.json"), "result.json"):   # outside the data parent; relative
            code, report = self.run_admin("apply", "--spec", self.spec(), "--out", out)
            self.assertEqual((code, report["status"]), (2, "unsafe_result_path"))
        self.assertEqual(self.fake.seen, [])
        for members, category in (("alice", "zed"), "unknown_users"), (("alice", "carol"), "not_in_team"):
            code, report = self.run_admin("apply", "--spec", self.spec(members=members), "--out", str(self.result))
            self.assertEqual((code, report["status"]), (2, category))
        code, report = self.run_admin("plan", "--spec", self.spec(), token="wrong-token")
        self.assertEqual((code, report["status"], report["http_status"]), (2, "auth_required", 401))
        self.assertEqual((self.fake.writes, self.result.exists()), ([], False))
        other = json.dumps({"team_id": ident("t", 9), "channels": {"x": {"hook_id": "kept"}}})     # another team's result
        self.result.write_text(other, encoding="utf-8")
        code, report = self.apply()
        self.assertEqual((code, report["status"], report["writes"]), (2, "result_other_team", 0))
        self.assertEqual((self.fake.writes, self.result.read_text(encoding="utf-8")), ([], other))

    def test_plan_is_read_only_and_apply_builds_everything(self):
        code, report = self.run_admin("plan", "--spec", self.spec())
        self.assertEqual((code, report["new"], report["exists"], self.fake.writes, self.fake.channels), (0, 2, 0, [], {}))
        code, report = self.apply()
        self.assertEqual((code, report["created"], report["members_added"], report["hooks_created"], report["errors"]),
                         (0, 2, 4, 2, 0))
        for key, row in self.stored()["channels"].items():
            ch, hook = self.fake.channel(key), self.fake.hooks[row["hook_id"]]
            self.assertEqual(self.fake.members[ch["id"]], {ME, ALICE, BOB})
            self.assertEqual((row["channel_id"], hook["channel_id"], hook["channel_locked"]), (ch["id"], ch["id"], True))
            self.assertEqual(row["webhook_url"], f"{URL}/hooks/{row['hook_id']}")
        self.assertEqual(self.run_admin("plan", "--spec", self.spec())[1]["exists"], 2)    # a rerun finds it all

    def test_same_name_with_another_display_name_is_never_adopted(self):
        cid = self.fake.add_channel(team_id=TEAM, name="team-01", display_name="Other", type="P")["id"]
        code, report = self.apply()
        self.assertEqual((code, report["items"]["team-01"], report["items"]["team-02"]), (1, "failed:conflict", "created"))
        self.assertEqual(self.fake.members[cid], {ME})
        self.assertNotIn("team-01", self.stored()["channels"])

    def test_a_write_is_sent_once_and_a_rerun_adopts_the_result(self):
        self.fake.drop = ("POST", "/channels")
        spec = self.spec(count=1, members=(), webhook=False)
        code, report = self.apply(spec)
        self.assertEqual((code, report["items"]["team-01"], self.fake.writes), (1, "failed:transport_error",
                                                                                [("POST", "/api/v4/channels")]))
        code, report = self.apply(spec)
        self.assertEqual((code, report["items"]["team-01"]), (0, "unchanged"))     # the server did create it, once
        self.assertEqual((len(self.fake.channels), len(self.fake.writes)), (1, 1))
        self.assertEqual(self.stored()["channels"]["team-01"]["channel_id"], next(iter(self.fake.channels)))


class TestPost(Base):
    def setUp(self):
        super().setUp()
        self.spec1 = self.spec(count=1, members=("alice",))
        self.apply(self.spec1)
        self.cid = self.fake.channel("team-01")["id"]
        self.fake.writes.clear()

    def post(self, via_webhook=False, text=MESSAGE):
        return self.run_admin("post", "--spec", self.spec1, "--key", "team-01", "--message-file", self.write("m.txt", text),
                              *(["--out", str(self.result), "--via-webhook"] if via_webhook else []))

    def messages(self):
        return [p["message"] for p in self.fake.posts[self.cid]]

    def test_post_is_at_most_once_and_an_error_after_the_write_is_partial(self):
        code, report = self.run_admin("post", "--channel-id", self.cid, "--message-file", self.write("m.txt", MESSAGE),
                                      "--dry-run")
        self.assertEqual((code, report["status"], self.fake.writes), (0, "dry_run", []))
        self.fake.drop = ("POST", "/posts")                 # the server posts, the reply is lost
        code, report = self.post()
        self.assertEqual((code, report["status"], report["writes"]), (1, "transport_error", 1))
        self.assertEqual(self.post()[1]["status"], "already_posted")
        self.assertEqual(self.post(text=MESSAGE + "\n")[1]["status"], "already_posted")   # a trailing newline changes nothing
        self.assertEqual((self.fake.writes, self.messages()), ([("POST", "/api/v4/posts")], [MESSAGE]))

    def test_webhook_post_carries_no_credentials_and_stays_on_the_server(self):
        code, report = self.post(via_webhook=True)
        self.assertEqual((code, report["status"], report["via"]), (0, "posted", "webhook"))
        req = self.fake.seen[-1]
        self.assertTrue(req.full_url.startswith(URL + "/hooks/") and not req.has_header("Authorization"))
        self.assertNotIn(TOKEN.encode(), req.data + req.full_url.encode())
        self.assertEqual((json.loads(req.data), self.post(via_webhook=True)[1]["status"], self.messages()),
                         ({"text": MESSAGE}, "already_posted", [MESSAGE]))
        res = self.stored()
        res["channels"]["team-01"]["webhook_url"] = "https://other.example/hooks/x"
        self.result.write_text(json.dumps(res), encoding="utf-8")
        self.fake.seen.clear()
        code, report = self.post(via_webhook=True, text="another message")
        self.assertEqual((code, report["status"], self.fake.seen), (2, "bad_webhook_url", []))
