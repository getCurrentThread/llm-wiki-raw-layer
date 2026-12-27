"""Gmail's IMAP fetch step against a fake read-only server (genesis, labels, tombstones, account binding, recovery)."""
import base64
from collections import Counter
import contextlib
import copy
import io
import json
import random
import re
import unittest
from unittest.mock import patch
from rawlayer.capture import canon
from gmail import fetch
from gmail.fetch import sync
from gmail.imap import _hex, label_id, parse, utf7
from appkit.archive import FetchError, load, locked
from .fixtures import Fixture, Server, raw_message, LABEL, MID, OTHER, USER
from tests.core import appfix as h


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.fx, self.imap = Fixture(), Server()
        self.addCleanup(h.force_rmtree, self.fx.base)

    def sync(self, user=USER, **kwargs):
        return sync(self.fx.root, self.imap.client(user), **kwargs)

    def manifest(self):
        return load(self.fx.root / "manifest.json")

    def state(self, ident=MID):
        return load(self.fx.root / f"state/{ident[:2]}.json")[ident]

    def test_genesis_only_reads(self):
        result = self.sync()
        self.assertEqual((result["errors"], result["messages_written"]), (0, 1))
        self.assertNotIn(USER, json.dumps(self.manifest()))
        self.assertLessEqual({c[1] if c[0] == "uid" else c[0] for c in self.imap.calls}, {"list", "select", "FETCH", "SEARCH"})
        self.assertTrue(all(c[2] is True for c in self.imap.calls if c[0] == "select"))     # EXAMINE, never SELECT
        fetches = [c[3] for c in self.imap.calls if c[:2] == ("uid", "FETCH")]
        self.assertTrue(fetches and all("BODY[" not in f for f in fetches) and "BODY.PEEK[]" in fetches[-1])

    def test_labels_are_new_revisions_and_the_message_is_immutable(self):
        self.sync()
        self.assertEqual(h.capture(self.fx), 0)
        part = self.fx.root / self.manifest()["files"][0]
        before = part.read_bytes()
        for labels in (["INBOX", LABEL], ["INBOX"], ["INBOX", "UNREAD"]):    # unread alone is no revision
            self.imap.messages[MID]["labelIds"] = labels
            self.assertEqual(self.sync()["errors"], 0)
            self.assertEqual(h.capture(self.fx), 0)
        by = h.by_key(h.records(self.fx))
        self.assertEqual((len(by["gm:msg:" + MID]), len(by["gm:lbls:" + MID])), (1, 3))
        self.assertEqual(before, part.read_bytes())

    def test_delete_tombstone_once_and_return(self):
        self.sync()
        saved = self.imap.messages.pop(MID)
        self.sync()
        before = self.state()
        self.assertIn("_removedAt", before)
        self.sync()
        self.assertEqual(before, self.state())
        self.assertNotIn("_removedAt", load(self.fx.root / self.manifest()["files"][0])["messages"][0])
        self.imap.messages[MID] = saved
        self.sync()
        self.assertNotIn("_removedAt", self.state())

    def test_labels_directory_never_shrinks(self):
        self.sync()
        self.imap.labels = []
        self.sync()
        self.assertIn("_removedAt", load(self.fx.root / "labels.json")[label_id(LABEL)])

    def test_excluded_never_fetched_unspam_later_fetched(self):
        self.imap.messages[MID]["labelIds"] = ["SPAM"]
        self.imap.messages[OTHER] = raw_message(OTHER, labels=["INBOX", "CATEGORY_PROMOTIONS"])
        result = self.sync()
        self.assertEqual((result["messages_written"], result["excluded"]), (0, 2))
        self.assertEqual(self.state()["label_ids"], ["SPAM"])
        self.assertFalse(any("BODY" in c[3] for c in self.imap.calls if c[:2] == ("uid", "FETCH") and len(c) > 3))
        self.imap.messages[MID]["labelIds"] = ["INBOX"]
        self.assertEqual(self.sync()["messages_written"], 1)

    def test_account_changed_is_refused(self):
        self.sync()
        self.assertEqual(self.sync(user="OWNER@example.com")["errors"], 0)     # the address compares case-insensitively
        with self.assertRaisesRegex(FetchError, "account_changed"):
            self.sync(user="another@example.org")
        with self.assertRaisesRegex(FetchError, "auth_required"):
            sync(self.fx.root, self.imap.client(password="wrong"))

    def test_the_auth_check_says_whose_archive_it_is(self):
        """llm.md 6.1.7: null before the first sync. It writes nothing and names no address."""
        def check(user):
            out = io.StringIO()
            with patch.object(fetch, "ImapClient", lambda *_a: self.imap.client(user)), \
                    patch.object(fetch, "read_token", return_value="x"), patch("rawlayer.capture.precheck.check"), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(fetch.main(["--auth-check", "--config", str(self.fx.config_path)]), 0)
            said = json.loads(out.getvalue())
            self.assertEqual(said, {"app": "gmail", "status": "authenticated", "errors": 0,
                                    "same_account": said["same_account"]})
            return said["same_account"]
        self.assertIsNone(check(USER))
        self.assertIsNone(load(self.fx.root / "_collector_identity.json"))
        self.sync()
        self.assertEqual([check(user) for user in (USER, "OWNER@example.com", "another@example.org")],
                         [True, True, False])

    def test_failed_listing_or_fetch_never_infers_delete(self):
        self.sync()
        self.imap.fail.add("scan")
        self.assertEqual(self.sync()["errors"], 1)
        self.assertNotIn("_removedAt", self.state())
        self.imap.fail.clear()
        del self.imap.messages[MID]
        self.imap.messages[OTHER] = raw_message(OTHER)
        self.imap.fail.add(OTHER)
        self.assertEqual(self.sync()["errors"], 1)
        self.assertNotIn("_removedAt", self.state())
        self.imap.fail.clear()
        self.assertEqual(self.sync()["errors"], 0)
        self.assertIn("_removedAt", self.state())

    def test_a_message_that_cannot_be_extracted_stops_no_other(self):
        """for every position of a message extract() refuses (an INTERNALDATE before 1970) among three: each run counts
        it as one error and fetches it again, the other two are archived once, and nothing is retired (invariant)."""
        ids = (MID, OTHER, "abc125")
        for bad in ids:
            with self.subTest(bad=bad):
                self.fx, self.imap = Fixture(), Server()
                self.addCleanup(h.force_rmtree, self.fx.base)
                self.imap.messages = {i: raw_message(i) | ({"date": "31-Dec-1969 23:59:59 +0000"} if i == bad else {})
                                      for i in ids}
                for written in (2, 0):
                    result = self.sync()
                    self.assertEqual((result["errors"], result["messages_written"]), (1, written))
                self.assertEqual([i for i in ids if i != bad and "_removedAt" not in self.state(i)],
                                 [i for i in ids if i != bad])

    def test_a_message_with_a_header_no_parser_takes_reaches_the_ledger(self):
        """It neither ends the run nor counts as an error, which would hold back every message after it."""
        bad = raw_message(OTHER)
        self.imap.messages = {MID: raw_message(MID), OTHER: bad | {"raw": b"Cc: (=@): \r\n" + bad["raw"]},
                              "abc125": raw_message("abc125")}
        self.assertEqual(self.sync()["errors"], 0)
        self.assertEqual(h.capture(self.fx), 0)
        self.assertLessEqual({"gm:msg:" + i for i in (MID, OTHER, "abc125")}, {r["key"] for r in h.records(self.fx)})

    def test_a_message_above_a_partitions_size_stops_no_other(self):
        """A body as long as gm_body_max_bytes may be is over MAX_BYTES once it is escaped."""
        self.imap.messages = {MID: raw_message(MID), OTHER: raw_message(OTHER, body="가나다 " * 100),
                              "abc125": raw_message("abc125")}
        with patch.object(fetch, "MAX_BYTES", 1500):
            result = self.sync()
        self.assertEqual((result["errors"], result["messages_written"]), (1, 2))
        self.assertTrue(self.state("abc125"))

    def test_crash_recovery_no_duplicates_and_orphan_shards_never_shrink(self):
        self.sync()
        man = self.manifest()
        original = man["files"].pop()               # a partition written, the manifest not yet
        self.fx.save("manifest.json", man)
        self.fx.save("state/ff.json", {"ff": {"label_ids": ["INBOX"]}})     # a shard the manifest does not list
        self.assertEqual(self.sync()["messages_written"], 0)
        self.assertIn(original, self.manifest()["files"])
        self.assertIn("state/ff.json", self.manifest()["state_files"])
        self.assertIn("ff", load(self.fx.root / "state/ff.json"))

    def test_lock(self):
        with locked(self.fx.root), self.assertRaisesRegex(FetchError, "collector_busy"):
            self.sync()


class StateShardTests(unittest.TestCase):
    CASES = 25

    def test_shards_on_disk_equal_a_full_rewrite(self):
        """For all sequences of state updates (new IDs, replaced values, a tombstone set in place on a value loaded from
        disk) and flushes: every shard file holds exactly its IDs' states, and only a shard whose text changed is
        written (627a2e9)."""
        seen = Counter()

        def check(rnd):
            fx = Fixture()
            self.addCleanup(h.force_rmtree, fx.base)
            ids, labels = ("ab1", "ab2", "cd3", "cd4", "e"), ("INBOX", "SENT", "Label_0123456789abcdef")
            man = {"version": 1, "files": [], "state_files": []}
            for ident in rnd.sample(ids, 3):
                fx.save(f"state/{ident[:2]}.json", {**load(fx.root / f"state/{ident[:2]}.json", {}),
                                                    ident: {"label_ids": [rnd.choice(labels)]}})
            _known, states, disk = fetch._archive(fx.root, man)
            model, loaded = copy.deepcopy(states), set(states)
            texts = {f"state/{i[:2]}.json": json.dumps({k: v for k, v in model.items() if k[:2] == i[:2]}, sort_keys=True)
                     for i in model}
            for _ in range(rnd.randint(1, 10)):
                ident, op = rnd.choice(ids), rnd.random()
                if op < 0.4:
                    states[ident] = {"label_ids": sorted(rnd.sample(labels, rnd.randint(0, 2)))}
                    model[ident] = copy.deepcopy(states[ident])
                    loaded.discard(ident)
                elif op < 0.7 and ident in states:
                    states[ident].setdefault("_removedAt", "2026-01-01T00:00:00Z")      # in place, as sync retires
                    model[ident].setdefault("_removedAt", "2026-01-01T00:00:00Z")
                    seen["in place on loaded"] += ident in loaded
                else:
                    written = []
                    with patch("gmail.fetch.atomic", side_effect=lambda root, path, value: written.append(
                            rel := path.relative_to(root).as_posix()) or fx.save(rel, value)):
                        fetch._write_states(fx.root, man, states, disk)
                    full = {}
                    for k, v in model.items():
                        full.setdefault(f"state/{k[:2]}.json", {})[k] = v
                    want = {rel: json.dumps(v, sort_keys=True) for rel, v in full.items()}
                    self.assertEqual(sorted(written), sorted(rel for rel in want if texts.get(rel) != want[rel]))
                    self.assertEqual({rel: load(fx.root / rel) for rel in want}, full)
                    self.assertEqual(man["state_files"], sorted(want))
                    seen["written"] += len(written)
                    seen["kept"] += len(want) - len(written)
                    texts = want
        h.forall(check, self.CASES)
        self.assertTrue(min(seen.values()) >= 5, seen)


def ref_utf7(value):
    """RFC 3501 5.1.3, written out: printable ASCII stands for itself ("&" as "&-"), any other run is "&", the
    base64 of its UTF-16BE with "," for "/" and no padding, then "-"."""
    out, run = [], []
    for ch in value + " ":
        if run and " " <= ch <= "~":
            out.append("&" + base64.b64encode("".join(run).encode("utf-16-be", "surrogatepass")).decode()
                       .rstrip("=").replace("/", ",") + "-")
            run = []
        if " " <= ch <= "~":
            out.append("&-" if ch == "&" else ch)
        else:
            run.append(ch)
    return "".join(out)[:-1]


def text(rnd, alphabet="az&- ~:/\x01\x7fé台가😀", n=8):
    return "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, n)))


class ImapHelperTests(unittest.TestCase):
    CASES = 300

    def test_label_id(self):
        """For all label names: the ID is "Label_" and 16 hex characters, a key part (no colon or control character),
        and distinct names give distinct IDs (71b4b3c)."""
        names = {text(random.Random(seed), n=12) for seed in range(self.CASES)}
        ids = {label_id(n) for n in names}
        self.assertEqual(len(ids), len(names))
        self.assertTrue(all(re.fullmatch(r"Label_[0-9a-f]{16}", i) and canon.pk_text(i) == i for i in ids))

    def test_utf7_round_trips_against_the_rfc(self):
        """For all strings: utf7 decodes the reference RFC 3501 modified UTF-7 of the string back to it, and an
        encoded lone surrogate or broken base64 is refused (71b4b3c)."""
        self.assertEqual(ref_utf7("~peter/mail/台北/日本語"), "~peter/mail/&U,BTFw-/&ZeVnLIqe-")
        h.forall(lambda rnd: self.assertEqual(utf7(ref_utf7(s := text(rnd))), s), self.CASES)
        for bad in ("&2D0-", ref_utf7("a" + chr(0xDC00)), "&A-"):
            with self.subTest(bad=bad), self.assertRaises(FetchError):
                utf7(bad)

    def test_hex(self):
        """For all x in [0, 2**64): _hex of its decimal digits (leading zeros too, up to 20) is format(x, "x"); more
        than 20 digits, x >= 2**64 and anything but ASCII digits are refused (71b4b3c)."""
        def check(rnd):
            x = rnd.choice((rnd.randrange(2 ** 64), rnd.randrange(1000), 2 ** 64 - 1 - rnd.randrange(3)))
            self.assertEqual(_hex(str(x).zfill(rnd.randint(1, 20))), format(x, "x"))
            for bad in (str(2 ** 64 + rnd.randrange(2 ** 64)), str(x).zfill(21), "-" + str(x), "+" + str(x),
                        " " + str(x), str(x) + "a", "0x" + str(x), "", chr(0x661), x, None):
                with self.assertRaises(FetchError):
                    _hex(bad)
        h.forall(check, self.CASES)

    def test_parse(self):
        """For all FETCH responses of nested lists, atoms, quoted strings and literals (split as imaplib splits them):
        parse gives the lists back with nothing left over, and one parenthesis too few or too many is refused
        (71b4b3c)."""
        seen = Counter()

        def value(rnd, depth):
            kind = rnd.choice(("atom", "quoted", "literal", "list") if depth < 3 else ("atom", "quoted", "literal"))
            seen[kind] += 1
            if kind == "atom":
                return text(rnd, "AZaz09\\.[]-*+%", 6) or "NIL"
            if kind == "quoted":
                return text(rnd, 'az "\\()é가', 6)
            if kind == "literal":
                return bytes(rnd.randrange(256) for _ in range(rnd.randint(0, 6))) + rnd.choice((b"", b")", b"\r\n{1}"))
            return [value(rnd, depth + 1) for _ in range(rnd.randint(0, 3))]

        def emit(rnd, v, out):      # out[-1] is the bytes being written; a literal closes it as imaplib does
            if isinstance(v, list):
                out[-1] += b"("
                for i, item in enumerate(v):
                    out[-1] += b" " if i else b""
                    emit(rnd, item, out)
                out[-1] += b")"
            elif isinstance(v, bytes):
                out[-1:] = [(out[-1] + b"{%d}" % len(v), v), b""]
            elif rnd.random() < 0.5 and re.fullmatch(r'[^\s()"{}]+', v):
                out[-1] += v.encode()
            else:
                out[-1] += ('"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"').encode()

        def check(rnd):
            messages = [[value(rnd, 1) for _ in range(rnd.randint(0, 4))] for _ in range(rnd.randint(1, 3))]
            data = []
            for i, m in enumerate(messages):
                out = [b"%d " % (i + 1)]
                emit(rnd, m, out)
                data += [p for p in out if p]
            self.assertEqual(parse(data), messages)
            for broken in (data[:-1] + [data[-1][:-1]], data + [b")"]):
                with self.assertRaises(FetchError):
                    parse(broken)
        h.forall(check, self.CASES)
        original = [(b'1 (UID 7 X-GM-LABELS (\\Inbox "a \\"b\\"") BODY[] {5}', b"hello"), b" FLAGS (\\Seen))"]
        self.assertEqual(parse(original), [["UID", "7", "X-GM-LABELS", ["\\Inbox", 'a "b"'], "BODY[]", b"hello", "FLAGS",
                                           ["\\Seen"]]])
        self.assertTrue(min(seen.values()) >= 50, seen)
