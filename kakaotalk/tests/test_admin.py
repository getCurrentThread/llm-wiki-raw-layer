# -*- coding: utf-8 -*-
"""admin.py (outward sends) offline, the client and frida never touched: refusals come before anything is attached or
sent, the outcome after the [CALLED] marker is classified, --dry-run persists nothing, chat ids stay exact 64-bit.
listen's replies take their msgId from the same persisted counter. Not covered, on purpose: the version table's completeness,
rendered-JS wording, listen's stop reasons."""
import contextlib
import io
import json
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if os.name != "nt":
    raise unittest.SkipTest("admin.py loads kernel32 at import")
from kakaotalk import admin
from appkit.archive import FetchError
from tests.core import appfix as h

VT = 0x2000000
SEND_CASES, CHAT_CASES, ID_CASES, PATTERN_CASES = 200, 300, 12, 300
SPEC = admin.VERSION_SPECS["26.9.1.5339"]
TPL = {"chatId": 0x10, "msgId": 0x1000, "roomVtable": VT, "sender_id": 7, "template_hex": "00" * 0x1D0, "texthdr_hex": "00" * 32}
CAP = {"chatId": str(2 ** 53 + 1), "msgId": 5, "senderLo": 7, "senderHi": 0, "roomVtable": VT, "room180": 10,
       "template_hex": "00" * 0x1D0, "texthdr_hex": "00" * 32}


def refused(test, category, fn, *args, **kw):
    with test.assertRaises(FetchError) as cm:
        fn(*args, **kw)
    test.assertEqual(cm.exception.category, category)


class TestSend(unittest.TestCase):
    def run_send(self, lines, rooms=None, dry_run=False, attach_error=None, state_dir=None, real_state=False):
        """One send with guards, rooms and attach mocked; the state lock runs for real in a temporary (or the given) folder."""
        self.attached, self.writes, self.persisted = [], [], []

        def attach(pid, source):
            self.attached.append(source)
            self.persisted = list(self.writes)          # what was persisted by the time the client could be called
            if attach_error:
                raise attach_error
            return None, None, list(lines), []

        fakes = {"guards": lambda: (1, None, SPEC), "read_template": lambda p, spec: TPL, "read_message": lambda p: "hi",
                 "find_rooms": lambda proc, cid, spec: {0x100: VT} if rooms is None else rooms, "_attach": attach,
                 "_teardown": lambda s, sc: None,
                 "_collect": lambda got, prefixes, timeout, stop=None: (next((l for l in got if l.startswith(prefixes)), None), list(got))}
        if not real_state:
            fakes.update(read_state=lambda p: {"msg_id_next": 0x1200}, write_state=lambda p, v: self.writes.append(dict(v)))
        with tempfile.TemporaryDirectory() as own, contextlib.ExitStack() as stack:
            for name, fake in fakes.items():
                stack.enter_context(mock.patch.object(admin, name, fake))
            return admin.cmd_send(SimpleNamespace(template=os.path.join(state_dir or own, "t.json"), chat_id=0x10,
                                                  message_file="m.txt", dry_run=dry_run))

    def test_send_outcome(self):
        """For all script line sequences over [READY] [CALLED] [OK] [FAIL] [WINDOW-END] [DRY], dry run or not, with or
        without an attach error: [CALLED] without [OK]/[DRY] is failed_after_write (1), never refused; a failure
        before it is refused (2); an attach error is failed_after_write unless --dry-run or frida's own refusal; exit 0
        only after [OK] or [DRY]; the counter is persisted before the client call, never on a dry run (07ba4c4)."""
        self.assertLess(admin.SEND_JS.index("send('[CALLED]')"), admin.SEND_JS.index("f(ROOM, outer, 0)"))
        windows = {'{"err": 0, "msg": "", "room": "16"}': ("sent", 0, None),       # only room 0x10's response decides
                   '{"err": -100, "msg": "x", "room": "16"}': ("server_rejected", -100, None),
                   '{"err": "x", "room": "16"}': ("unconfirmed", "x", "unreadable_response"),
                   '{"err": 0, "msg": "", "room": "17"}': ("unconfirmed", None, "other_room_response"),
                   "{}": ("unconfirmed", None, "unreadable_response"),
                   "unreadable response": ("unconfirmed", None, "unreadable_response"),
                   "other room responses 2": ("unconfirmed", None, "other_room_response")}
        alphabet = ["[READY]", "[CALLED]", "[OK] msgId=0x1200", "[FAIL] builder ret=0", "[DRY] no builder call",
                    *("[WINDOW-END] " + w for w in windows)]
        errors = (None, RuntimeError("transport lost"), FetchError("frida_missing"))

        def expected(lines, dry_run, error):
            if error is not None:
                return (type(error), None, None) if dry_run or isinstance(error, FetchError) \
                    else ("failed_after_write", 1, None)
            if any(l.startswith("[FAIL]") for l in lines) or not any(l.startswith(("[OK]", "[DRY]")) for l in lines):
                return ("failed_after_write", 1, None) if "[CALLED]" in lines else ("refused", 2, None)
            if dry_run:
                return "dry_run", 0, None
            first = next((l for l in lines if l.startswith(("[WINDOW-END]", "[DRY]"))), "")     # the line the wait ends on
            status, err, basis = windows[first[13:]] if first.startswith("[WINDOW-END]") \
                else ("unconfirmed", None, "no_response")
            return status, 0 if status == "sent" else 1, (err, basis)

        def check(lines, dry_run, error):
            want = expected(lines, dry_run, error)
            try:
                body, code = self.run_send(lines, dry_run=dry_run, attach_error=error)
            except Exception as e:      # noqa: BLE001
                self.assertEqual(type(e), want[0])
            else:
                self.assertEqual((body["status"], code), want[:2])
                if want[2] is not None:
                    self.assertEqual((body["err_code"], body.get("outcome_basis")), want[2])
                if code == 0:
                    self.assertTrue(any(l.startswith(("[OK]", "[DRY]")) for l in lines))
            self.assertEqual((self.writes, self.persisted), ([], []) if dry_run else ([{"msg_id_next": 0x1201}],) * 2)
        check(["[READY]", "[CALLED]", "[FAIL] builder ret=0"], False, None)      # 07ba4c4: was "refused"
        h.forall(lambda rng: check([rng.choice(alphabet) for _ in range(rng.randint(0, 5))], rng.random() < 0.3,
                                   rng.choice(errors) if rng.random() < 0.3 else None), SEND_CASES)

    def test_refusals_attach_nothing(self):
        """Room, state, lock and client-version refusals all stop before _attach."""
        for rooms, category in (({}, "no_room"), ({0x100: VT, 0x200: VT}, "ambiguous_room"), ({0x100: VT + 4}, "no_room")):
            with self.subTest(rooms=rooms):
                refused(self, category, self.run_send, [], rooms=rooms)
                self.assertEqual((self.attached, self.writes), ([], []))
        for content in (None, '{"msg_id_next": "5"}', "{not json"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as folder:
                if content is not None:
                    Path(folder, "state.json").write_text(content, encoding="utf-8")
                refused(self, "bad_state", self.run_send, ["[READY]"], state_dir=folder, real_state=True)
                self.assertEqual((self.attached, self.writes), ([], []))
        with tempfile.TemporaryDirectory() as folder, admin.locked(Path(folder)):      # a concurrent send is mid-flight
            refused(self, "state_busy", self.run_send, [], state_dir=folder)
        self.assertEqual((self.attached, self.writes), ([], []))
        refused(self, "version_mismatch", admin.spec_for, "27.0.0.0")

    def test_templates_carry_no_addresses_and_chat_ids_stay_exact(self):
        cal = admin._render(admin.CALIBRATE_JS, SPEC)
        send = admin._render(admin.SEND_JS, SPEC, room_vtable=VT, room=0x100, dry=0, msg_id=5, text='"hi"', chat_id="0x10",
                             template_hex="00", texthdr_hex="00", window_ms=1)
        for name in ("CALIBRATE_JS", "SEND_JS", "LISTEN_JS"):
            self.assertEqual(re.findall(r"0x[0-9a-fA-F]+", getattr(admin, name)), [], name)    # spliced in from the table
        self.assertIn("chatId: inner.add(%#x).readU64().toString()" % SPEC["off_chat_id"], cal)     # exact 64-bit, no double
        self.assertNotIn("* 0x100000000", cal + send)
        for broken, category in (({"chatId": "9007199254740992.5"}, "capture_failed"), ({"chatId": "0x10"}, "capture_failed"),
                                 ({"chatId": None}, "capture_failed"), ({"msgId": 0}, "capture_failed"),
                                 ({"senderHi": 1}, "capture_failed"), ({"senderLo": 0}, "capture_failed"),
                                 ({"senderLo": None}, "capture_failed"), ({"roomVtable": 0x400000}, "capture_failed"),
                                 ({"template_hex": "00"}, "capture_failed"), ({"texthdr_hex": "zz" * 32}, "capture_failed"),
                                 ({"room180": 30}, "not_plain_room"), ({"room180": None}, "not_plain_room")):
            with self.subTest(broken=broken):
                refused(self, category, admin._validated, {**CAP, **broken}, SPEC)


class TestIds(unittest.TestCase):
    def test_chat_ids_stay_exact(self):
        """For all integers n in [0, 2**64): n's decimal and hex strings give back exactly n, from --chat-id and from a
        calibration capture, when 0 < n < 2**63 (a signed 64-bit id); any other n is refused, never rounded (160bca1)."""
        def check(n):
            for text in (str(n), hex(n)):
                if 0 < n < 2 ** 63:
                    self.assertEqual(admin._chat_id(text), n)
                else:
                    refused(self, "bad_chat_id", admin._chat_id, text)
            if 0 < n < 2 ** 63:
                self.assertEqual(admin._validated({**CAP, "chatId": str(n)}, SPEC), n)
            else:
                refused(self, "capture_failed", admin._validated, {**CAP, "chatId": str(n)}, SPEC)
        for n in (0, 1, 2 ** 53 + 1, 2 ** 63 - 1, 2 ** 63, 2 ** 64 - 1):       # 2**53 + 1: a JS double rounds it
            check(n)
        h.forall(lambda rng: check(rng.randrange(2 ** rng.randint(1, 64))), CHAT_CASES)

    def test_taken_ids_rise_past_every_live_id(self):
        """For all interleavings of listen's id takes and observed live msgIds on the persisted state: the ids taken are
        strictly increasing, and each is above the counter's start and every live id seen before it (160bca1)."""
        def check(start, ops):
            with tempfile.TemporaryDirectory() as folder:
                spath = Path(folder, "state.json")
                admin.write_state(spath, {"msg_id_next": start})
                script, taken, floor = mock.Mock(), [], start
                for op in ops:
                    if op is None:
                        admin._take_id(script, [], spath, len(taken), [True])
                        taken.append(script.post.call_args.args[0]["msgId"])
                        self.assertGreaterEqual(taken[-1], floor)
                        floor = taken[-1] + 1
                    else:
                        admin._persist_live_id(spath, op)
                        floor = max(floor, op + 1)
                self.assertEqual(taken, sorted(set(taken)))
        check(5, [5, None])                                 # the client's counter caught up with ours
        h.forall(lambda rng: check(rng.randint(1, 9), [rng.choice((None, None, -1, 0, rng.randint(1, 20), 2 ** 40))
                                                       for _ in range(rng.randint(1, 8))]), ID_CASES)

    def test_prologue_patterns(self):
        """For all byte strings b and patterns made from b with random bytes as '??': the pattern's length is b's,
        b matches it, and b with one non-wildcard byte changed, or cut short, does not (160bca1)."""
        def check(rng):
            blob = rng.randbytes(rng.randint(1, 12))
            tokens = ["??" if rng.random() < 0.3 else rng.choice(("%02x", "%02X")) % b for b in blob]
            pattern = " ".join(tokens)
            self.assertEqual((admin._pattern_len(pattern), admin._pattern_match(blob, pattern)), (len(blob), True))
            fixed = [i for i, t in enumerate(tokens) if t != "??"]
            if fixed:
                i = rng.choice(fixed)
                self.assertFalse(admin._pattern_match(blob[:i] + bytes([blob[i] ^ rng.randint(1, 255)]) + blob[i + 1:],
                                                      pattern))
            self.assertFalse(admin._pattern_match(blob[:rng.randrange(len(blob))], pattern))
        self.assertTrue(admin._pattern_match(bytes.fromhex("558bec6aff68"), SPEC["builder_prologue"]))
        h.forall(check, PATTERN_CASES)


class TestListen(unittest.TestCase):
    class Clock:                              # listen's loop and id handshake, without real waiting
        t = 1000.0

        def time(self):
            return self.t

        def sleep(self, seconds):
            self.t += seconds

    def run_listen(self, lines, post=None, state=None):
        self.writes, script = [], mock.Mock()
        if post is not None:
            script.post.side_effect = post
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(admin, "guards", lambda: (1, None, SPEC)), \
                mock.patch.object(admin, "read_template", lambda p, spec: TPL), \
                mock.patch.object(admin, "read_state", lambda p: {"msg_id_next": 5} if state is None else state), \
                mock.patch.object(admin, "write_state", lambda p, v: self.writes.append(dict(v))), \
                mock.patch.object(admin, "_attach", lambda pid, src: (None, script, lines, [])), \
                mock.patch.object(admin, "_teardown", lambda s, sc: None), \
                mock.patch.object(admin, "time", self.Clock()), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            body, code = admin.cmd_listen(SimpleNamespace(template=os.path.join(folder, "t.json"), prefix="!!", lifetime=1))
        return body, code, out.getvalue(), script

    def test_listen_needs_the_state_send_uses(self):
        refused(self, "bad_state", self.run_listen, [], state={})

    def test_each_reply_takes_its_msgid_from_the_shared_counter(self):
        lines = ["[CMD] hello", "[TAKE-ID] 1"]

        def posted(message):                  # the JS side: the id arrives, the builder runs, the lock ends
            lines.extend(("[OK] msgId=0x5", "[ID-DONE] %d" % message["seq"]))

        body, code, out, script = self.run_listen(lines, post=posted)
        self.assertEqual((body["stopped_by"], body["commands"], code), ("lifetime", 1, 0))
        self.assertEqual(self.writes, [{"msg_id_next": 6}])          # persisted before the builder call
        script.post.assert_called_once_with({"type": "id", "seq": 1, "msgId": 5})
        self.assertEqual([json.loads(line)["event"] for line in out.splitlines()], ["[CMD] hello", "[OK] msgId=0x5"])


class TestRoomsAndPaths(unittest.TestCase):
    @contextlib.contextmanager
    def index(self, rooms=True):
        """search's index helpers pointed at a synthetic index in a temporary data root (rooms=False: none)."""
        with tempfile.TemporaryDirectory() as folder:
            if rooms:
                path = Path(folder, "index", "kakaotalk.sqlite")
                path.parent.mkdir(parents=True)
                con = sqlite3.connect(path)
                con.executescript("CREATE TABLE rooms(chat_id TEXT PRIMARY KEY, title TEXT NOT NULL);"
                                  "INSERT INTO rooms VALUES ('16', '가족 채팅방'), ('17', 'Work Room'), ('18', ''), ('19', '100% Room')")
                con.close()
            with mock.patch("rawlayer.core.search.load_data_root", lambda cfg: Path(folder)), \
                    mock.patch("rawlayer.registry.default_config", lambda app: "unused-cfg"):
                yield

    def test_a_fragment_resolves_to_one_room_or_refuses(self):
        with self.index():
            for fragment, chat in (("가족", 16), ("WORK", 17), ("100%", 19), ("채팅", 16)):   # any position, case, "%" escaped
                self.assertEqual(admin.resolve_room(fragment), chat)
            for fragment, category in (("없는 방", "room_not_found"), ("oo", "ambiguous_room_title"), ("", "bad_room_fragment")):
                with self.subTest(fragment=fragment):
                    refused(self, category, admin.resolve_room, fragment)
        with self.index(rooms=False):
            refused(self, "index_missing", admin.resolve_room, "anything")

    def test_main_takes_exactly_one_of_chat_id_and_room(self):
        for argv, category in ((["rooms", "--template", "t.json", "--chat-id", "0x10", "--room", "x"], "chat_id_exclusive"),
                               (["send", "--template", "t.json", "--message-file", "m.txt"], "chat_id_required")):
            with self.subTest(argv=argv):
                with mock.patch.object(admin, "data_path", Path), mock.patch.object(admin, "guards") as guards, \
                        mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                    code = admin.main(argv)
                self.assertEqual((code, json.loads(out.getvalue())["status"]), (2, category))
                guards.assert_not_called()          # refused before anything touched the client

    def test_check_tells_a_bad_template_from_a_missing_one(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(admin, "guards", lambda: (1, None, SPEC)):
            path = Path(folder, "t.json")
            for held, said in ((None, "missing"), (b"[]", "bad"), (b"{not json", "bad"), (b"\xff", "bad")):
                with self.subTest(held):
                    if held is not None:
                        path.write_bytes(held)
                    body, code = admin.cmd_check(SimpleNamespace(template=path))
                    self.assertEqual((body["template"], code), (said, 0))
                    refused(self, "bad_template", admin.read_template, path, SPEC)

    def test_a_client_that_powershell_does_not_name(self):
        """The process and its version are asked of the system's own powershell.exe; each failure has its status."""
        asked = []

        def fail(argv, **_kw):
            asked.append(Path(argv[0]))
            raise OSError
        with mock.patch.object(admin.subprocess, "check_output", fail):
            refused(self, "client_not_running", admin.client_pid)
            refused(self, "version_unreadable", admin.client_version)
        self.assertEqual([p.is_absolute() and p.is_file() for p in asked], [True, True])

    def test_a_template_under_an_archive_or_raw_folder_is_unsafe(self):
        from rawlayer.capture import paths, precheck
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(paths, "DATA_PARENT", Path(folder)), \
                mock.patch.object(precheck, "check"):
            good = Path(folder) / "raw" / "kakaotalk" / "t.json"
            self.assertEqual(admin.data_path(str(good)), good)
            for rel in ("raw/kakaotalk/archive/t.json", "raw/kakaotalk/raw/t.json"):
                with self.subTest(rel=rel):
                    refused(self, "unsafe_path", admin.data_path, str(Path(folder) / rel))
            refused(self, "unsafe_path", admin.data_path, "t.json")

