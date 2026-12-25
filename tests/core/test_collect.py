# -*- coding: utf-8 -*-
"""rawlayer/collect.py and `manage.py collect` on stand-in hooks: closed months packed, the open month held back,
include/exclude, every unit accounted for, secrets of a known shape masked and nothing else, orphans kept until
--prune (which refuses a stale or empty index) and refusals."""
import contextlib
import datetime
import importlib
import io
import itertools
import json
import shutil
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from rawlayer import collect as W
from rawlayer import registry
from rawlayer.commands import collect as command
from rawlayer.core import search as s
from tests.core import appfix as h
from tests.core import toyfix as T

KST = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime(2026, 10, 15, 12, 0, tzinfo=KST).timestamp()


def ts(*a):
    return int(datetime.datetime(*a, tzinfo=KST).timestamp())


def hooks(data):
    """What collect reads of an APP, over {container: (label, units)}; its index: index(data)."""
    return {"container": "c", "query_table": "t", "chunk_units": lambda con, c: data[c]}


def index(data):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t(c TEXT)")
    con.executemany("INSERT INTO t VALUES(?)", [(c,) for c in data for _ in range(2)])
    return con


CHAT = {
    "ch1": ("team › dev", [("p1", ts(2026, 9, 3, 14, 22), "alice: hi", False),
                           ("p2", ts(2026, 9, 3, 14, 23), "bob: two\nlines", False),
                           ("p3", ts(2026, 9, 4, 9, 0), "alice: next day", False),
                           ("p4", ts(2026, 10, 1, 9, 0), "alice: open month", False),
                           ("p5", 0, "alice: no date", False)]),
}


# Fakes of what redact() masks, each built from parts: the repository holds no secret-shaped literal.
A1 = "aB3dE5gH7jK9mN1pQ2rS"                      # 20 letters and digits
B64 = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj"   # 40 characters of base64
JWT = ".".join(("eyJ" + A1, "eyJ" + A1, A1 + "-_" + A1))
BEGIN, END = ("-----" + word + " RSA PRIVATE KEY-----" for word in ("BEGIN", "END"))
SECRETS = {
    "api_key": ["sk-" + A1 * 2 + "aB3dE5gH", "sk-" + "0123456789abcdef" * 2, "sk-" + "proj-" + (A1 + "_-") * 5,
                "sk-" + "svcacct-" + A1 * 5, "sk-" + "admin-" + A1 * 5, "sk-" + "ant-api03-" + (A1 + "-") * 4 + "AA",
                "sk" + "_live_" + A1, "rk" + "_test_" + A1, "sk" + "_org_live_" + A1, "npm" + "_" + A1 + A1[:16]],
    "github_token": [p + "_" + A1 + A1[:16] for p in ("ghp", "gho", "ghu", "ghs", "ghr")] +
                    ["ghs" + "_123456_" + JWT, "github" + "_pat_" + A1 + "aB_" + A1 * 2 + A1[:19]],
    "slack_token": ["xox" + "b-123456789012-123456789012-" + A1, "xox" + "p-123456789012-123456789012-" + "0a" * 16,
                    "xoxe" + ".xox" + "p-1-" + A1 * 3, "xapp" + "-1-A0123456789-123456789012-" + "0a" * 32],
    "aws_key_id": [p + "IA" + "Q3EGR7WDEXAMPLE2" for p in ("AK", "AS")],
    "google_key": ["AIza" + "Sy" + A1 + "_-" + A1[:11], "ya29" + "." + A1 + "-" + A1, "AQ" + "." + A1 * 2 + "_-",
                   "GOCSPX" + "-" + A1 + "_-aB3d"],
    "gitlab_token": ["glpat" + "-" + A1, "glpat" + "-" + A1 + "_-aB3dE5.01.0z1abc2de"],
    "huggingface_token": ["hf" + "_" + "aBcDeFgHiJkLmNoPq" * 2],
    "notion_token": ["ntn" + "_" + "12345678901" + A1 + A1[:15], "secret" + "_" + A1 * 2 + "aB3"],
    "discord_token": ["MTk4" + A1 + "." + "Cl2FMQ" + "." + A1 + "_-aB3dE"],
    "webhook": ["hooks" + ".slack.com/services/T00000000/B00000000/" + A1 + "aB3d",
                *("discord" + d + "webhooks/123456789012345678/" + A1 * 3 for d in (".com/api/", "app.com/api/v10/"))],
    "jwt": [JWT],
    "phone": [sep.join(("01" + "0", "1234", "5678")) for sep in ("-", "", " ", ".", " - ", "–")] +
             ["010" + ")1234-5678", "82" + "-10-1234-5678"] +
             ["-".join(("01" + d, mid, "4567")) for d in "16789" for mid in ("234", "2345")] +
             ["+82" + rest for rest in ("-10-1234-5678", " 10 1234 5678", "1012345678", " (0)10-1234-5678")],
    "resident_number": ["900101" + "-1234568", "991231" + " - 2345671"],
}


class Redact(unittest.TestCase):
    def test_each_class_is_masked_inside_its_line(self):
        for kind, secrets in SECRETS.items():
            for secret in secrets:
                for before, after in (("", ""), ("- 14:22 키: ", "입니다. 끝\n"), ('KEY="', '",'), ("값은", "를 쓴다")):
                    with self.subTest(kind=kind, secret=secret, before=before):
                        self.assertEqual(W.redact(before + secret + after), (f"{before}[redacted:{kind}]{after}", 1))

    def test_a_private_key_body_is_masked_line_by_line(self):
        tag = "[redacted:private_key]"
        body = f"\n  {B64}\n  {B64}\n\n  Q3w=\n  "
        for before, after in ((body, f"\n  {tag}\n  {tag}\n\n  {tag}\n  "), (f"\\n{B64}\\n", tag)):   # a JSON string's \n
            with self.subTest(before=before):
                self.assertEqual(W.redact(f"a {BEGIN}{before}{END} b"), (f"a {BEGIN}{after}{END} b", 1))

    def test_a_near_miss_stays(self):
        for text in (
                "sk-learn-pipeline-with-custom-transformers-and-a-grid-search", "task-" + "0123456789abcdef" * 2,
                "sk-" + A1, "sk-" + "ant-api03-...", "ghp_" + A1, "github_pat_rotation_reminder", "xoxb-token",
                "AKIA" + "Q3EGR7WD", "X" + "AKIA" + "Q3EGR7WDEXAMPLE2", "AIza" + A1, "AIza" + A1 * 3, "glpat-" + A1[:12],
                "hf_hub_download_with_a_very_long_function_name", "eyJ" + A1, "eyJ" + A1 + ".eyJ" + A1, "eyJhbGci.a.b",
                "secret_manager_client_configuration_reference_page_x", "ntn_" + A1, "Module.config.name", "ya29.short",
                "discord.com/api/webhooks/123456789012345678", "npm_config_registry", "sk_live_key", "[82-101-12345678]",
                "02-1234-5678", "010-123-4567", "010-1234-567", "1.010-1234-5678", "0.01012345678", "2010-1234-5678",
                "010123456789", "900101-1234567", "901301-1234565", "900132-1234565", "900101-5234569", "9001011234568",
                f"a block is {BEGIN} ... {END}", f"{BEGIN}\n{B64}\n"):
            with self.subTest(text=text):
                self.assertEqual(W.redact(f"그 {text} 는"), (f"그 {text} 는", 0))

    def test_the_user_and_password_of_a_url_are_masked(self):
        for user in ("app", ""):
            url = "postgres://%s:" + "hunter2!x" + "@db.local:5432/x"
            self.assertEqual(W.redact(url % user), ("postgres://[redacted:url_password]@db.local:5432/x", 1))
        for text in ("https://host.kr:8080/a@b", "https://t.me/@name", "http://host:80", "a: b@c.kr", "ssh://git@host/x"):
            with self.subTest(text=text):
                self.assertEqual(W.redact(text), (text, 0))

    def test_an_id_a_hash_or_a_digit_run_is_never_masked(self):
        """for all UUIDs, hex hashes, digit runs of 12 or more, 26-character ids and timestamps (invariant)."""
        def check(rng):
            ids = [str(uuid.UUID(int=rng.getrandbits(128))), "%0*x" % (rng.choice((32, 40, 64)), rng.getrandbits(128)),
                   "0" * rng.randint(0, 1) + str(rng.randrange(10 ** 11, 10 ** rng.randint(12, 24))),
                   "".join(rng.choices("ybndrfg8ejkmcpqxot1uwisza345h769", k=26)),
                   s.fmt_ts(rng.randrange(1, 2 ** 31), s.parse_tz(W.TZ), "%Y-%m-%d %H:%M:%S")]
            text = " ".join(ids)
            self.assertEqual(W.redact(text), (text, 0))

        h.forall(check, 2000)

    def test_a_long_run_takes_linear_time(self):
        """a run scanned again from each of its starts would take many times the limit."""
        for run in ("eyJ", "-eyJ", "ghs_1_eyJ", "sk-ant-", "xoxb-", "010-", "+82 ", "82-", "://", "://a:", "MNO", "secret_", "ntn_", "ya29.", BEGIN, BEGIN + B64, "- "):
            with self.subTest(run=run):
                start = time.perf_counter()
                W.redact(BEGIN + run * (300_000 // len(run)))
                self.assertLess(time.perf_counter() - start, 3)


class Project(unittest.TestCase):
    """A throwaway wiki vault (schema.md and wiki/) under the test data parent."""

    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="collect-", dir=T.TEST_PARENT))
        self.addCleanup(shutil.rmtree, self.project, True)
        (self.project / "schema.md").write_text("schema", encoding="utf-8")
        (self.project / "wiki").mkdir()

    def files(self, app="toy"):
        root = self.project / "raw" / "sources" / app
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.md"))


class Export(Project):
    def export(self, data=CHAT, layout="chat", **kw):
        with contextlib.closing(index(data)) as con:
            return W.export("toy", layout, hooks(data), con, self.project, now=NOW, **kw)

    def test_chat_files_pack_closed_months_and_hold_the_open_one_and_a_rerun_writes_nothing(self):
        self.assertEqual((self.export(dry_run=True)["written"], (self.project / "raw").exists()), (1, False))
        rep = self.export()
        dev = W.name("team › dev", "ch1")
        self.assertEqual(self.files(), [f"{dev}/2026-09.md"])
        self.assertEqual((rep["files"], rep["written"], rep["held"], rep["undated"]), (1, 1, 1, 1))
        path = self.project / "raw/sources/toy" / dev / "2026-09.md"
        text = path.read_text(encoding="utf-8")
        self.assertIn('container: "ch1"\n', text)
        self.assertIn("\n## 2026-09-03\n\n- 14:22 alice: hi\n- 14:23 bob: two\n  lines\n", text)
        self.assertNotIn("open month", text)
        self.assertNotIn("no date", text)
        mtime = path.stat().st_mtime_ns
        rep = self.export()
        self.assertEqual((rep["written"], rep["unchanged"], rep["orphans"], path.stat().st_mtime_ns), (0, 1, 0, mtime))

    def test_what_leaves_is_redacted_in_every_layout_and_counted(self):
        """the lines stay as many, and of the frontmatter only the title changes: not an id that looks like a secret."""
        phone, key = SECRETS["phone"][1], SECRETS["api_key"][0]
        data = {phone: (f"dev {key}", [("k1", ts(2026, 9, 1), f"call {phone}\n{BEGIN}\n{B64}\n{B64}\n{END}", False),
                                       ("k2", ts(2026, 9, 2), "nothing here", False)])}
        for layout, n in (("chat", 4), ("mail", 3), ("page", 4)):
            with self.subTest(layout=layout):
                files, *_ = W.plan(layout, [(c, *v) for c, v in data.items()], s.parse_tz(W.TZ), (), "", "2026-10")
                (rel, entries), = files.items()
                plain = W.render("toy", layout, rel, entries, s.parse_tz(W.TZ))
                self.assertEqual(self.export(data, layout, dry_run=True)["redacted"], n)
                self.assertEqual(self.export(data, layout)["redacted"], n)
                text = (self.project / "raw/sources/toy" / rel).read_text(encoding="utf-8")
                self.assertEqual(text.count("\n"), plain.count("\n"))
                (_, meta, body), (_, plain_meta, _) = (t.split("---\n", 2) for t in (text, plain))
                self.assertEqual(meta, plain_meta.replace(key, "[redacted:api_key]"))
                for secret in (phone, key, B64):
                    self.assertNotIn(secret, body)
                self.assertIn("nothing here", body)

    def test_a_name_after_an_equals_sign_is_the_whole_label(self):
        for parts, labels in ((["dev"], ["Dev", "dev ops", "old dev"]), (["=DEV"], ["Dev"]), (["=dev", "ops"], ["Dev", "dev ops"]),
                              (["=de"], []), ([], [])):
            with self.subTest(parts=parts):
                self.assertEqual([x for x in ("Dev", "dev ops", "old dev", "=x") if W.named(x, parts)], labels)

    def test_an_exclude_wins_over_an_include(self):
        """collect sends data out: only what include names and exclude does not leaves."""
        mail = {"a": ("Hi / Bot", [("k1", ts(2026, 9, 1), "x", False)]), "b": ("Hi / ann", [("k2", ts(2026, 9, 2), "y", False)])}
        rep = self.export(mail, "mail", include=["hi"], exclude=["BOT"])
        self.assertEqual((rep["files"], rep["filtered"]), (1, 1))

    def test_prune_deletes_orphans_only_on_a_fresh_index_that_produced_a_file(self):
        """for all (stale index or not) x (files produced: none from an empty index, none with every month open, one,
        several) x (orphans: 0-2) x --dry-run x --prune: the orphans are deleted iff --prune without --dry-run on a
        fresh index that produced a file; a refusal leaves the tree byte for byte as it was, and another app's folder
        is never touched (6eeeaf9)."""
        ops = ("team › ops", [("q1", ts(2026, 8, 1), "carol: august", False)])
        produced = {"empty": {}, "open": {"ch1": ("dev", CHAT["ch1"][1][-2:])}, "one": CHAT,
                    "several": {**CHAT, "ch2": ops}}
        raw = self.project / "raw"
        orphans = [raw / "sources/toy" / rel for rel in ("renamed (00000000)/2026-01.md", "old.md")]

        def tree():
            return {p.relative_to(raw).as_posix(): p.read_bytes() for p in raw.rglob("*") if p.is_file()}

        for stale, files, n, dry_run, prune in itertools.product((False, True), produced, range(3), (False, True),
                                                                 (False, True)):
            with self.subTest(stale=stale, files=files, orphans=n, dry_run=dry_run, prune=prune):
                shutil.rmtree(raw, ignore_errors=True)
                for path in orphans[:n] + [raw / "sources/toy2/keep.md"]:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("x", encoding="utf-8")
                before = tree()
                act = prune and not dry_run
                if act and (stale or (n and files in ("empty", "open"))):
                    with self.assertRaisesRegex(W.Refused, "--prune"):
                        self.export(produced[files], prune=prune, dry_run=dry_run, stale=stale)
                    self.assertEqual(tree(), before)
                    continue
                rep = self.export(produced[files], prune=prune, dry_run=dry_run, stale=stale)
                gone = act and files in ("one", "several")
                self.assertEqual((rep["orphans"], [p.exists() for p in orphans[:n]]), (n, [not gone] * n))
                self.assertEqual(rep.get("pruned"), n if act else None)
                self.assertTrue((raw / "sources/toy2/keep.md").exists())
                if dry_run:
                    self.assertEqual(tree(), before)

    def test_every_unit_is_in_one_file_or_counted_once(self):
        """for all indexes of dated and undated units, layouts, include/exclude and since settings: every unit is in
        exactly one file or counted once as held (chat, mail: dated, in the open month), undated (chat, mail: no date,
        never written) or filtered, and held and undated count exactly those (invariant)."""
        CASES = 300
        tz, labels = s.parse_tz(W.TZ), ("team › dev", "team › ops", "Hi / Bot")
        seen = dict.fromkeys(("held", "undated", "filtered", "files", "page undated"), 0)

        def check(rng):
            kind = rng.choice(W.LAYOUTS)
            items = [(f"c{c}", rng.choice(labels), [(f"c{c}u{u}", rng.choice((0, -1, ts(2026, rng.randint(7, 11), 2))),
                                                    "x" * rng.randint(1, 9000), False)
                                                   for u in range(rng.randint(0, 6))])
                     for c in range(rng.randint(1, 4))]
            include, exclude = rng.choice(((), ("team",))), rng.choice(((), ("bot",), ("OPS",)))
            files, held, filtered, undated = W.plan(kind, items, tz, include, rng.choice(("", "2026-09")), "2026-10",
                                                    exclude)
            placed = [u[0] for entries in files.values() for _, _, us in entries for u in us]
            kept = [u for _, label, us in items for u in us if (not include or "team" in label.casefold())
                    and not any(s.casefold() in label.casefold() for s in exclude)]
            self.assertEqual(len(placed), len(set(placed)))
            self.assertEqual(len(placed) + held + filtered + undated, sum(len(us) for _, _, us in items))
            if kind != "page":
                self.assertEqual((held, undated), (sum(u[1] >= ts(2026, 10, 1) for u in kept),
                                                   sum(u[1] <= 0 for u in kept)))
            else:
                self.assertEqual((held, undated), (0, 0))
                seen["page undated"] += any(u[1] <= 0 for u in kept)     # in a page file, never lost
            for what, n in (("held", held), ("undated", undated), ("filtered", filtered), ("files", len(files))):
                seen[what] += bool(n)

        h.forall(check, CASES)
        for what, n in seen.items():        # keep the generator honest
            self.assertGreater(n, 0, what)

    def test_a_path_leaving_the_source_folder_and_a_target_outside_the_data_parent_are_refused(self):
        root = self.project / "raw" / "sources" / "toy"
        with self.assertRaises(W.Refused):
            W.write(root, root / ".." / "escape.md", b"x")
        self.assertFalse((root.parent / "escape.md").exists())
        for project, parent in (("", self.project.parent), (str(self.project), self.project / "wiki"),
                                (str(self.project / "wiki"), self.project)):      # unset, outside the parent, not a project
            with self.subTest(project=project), self.assertRaises(W.Refused):
                W.target(project, parent)


class Command(Project):
    """manage.py collect on the toy app's declaration, the index replaced by stand-in hooks."""

    def setUp(self):
        super().setUp()
        (self.project / "data").mkdir()
        self.config = self.project / "config.json"
        self.config.write_text(json.dumps({"data_root": str(self.project / "data")}), encoding="utf-8")

    def collect(self, *argv, stale=False):
        search = importlib.import_module(T.TOY + ".search")
        export = W.export
        with registry.use([T.TOY]), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err, contextlib.closing(index(CHAT)) as con, \
                mock.patch.dict(search.APP, hooks(CHAT)), \
                mock.patch.object(s, "open_search", return_value=(con, {}, {"stale": stale})), \
                mock.patch.object(s, "stale_note", return_value=None), \
                mock.patch.object(W, "export", lambda *a, **kw: export(*a, now=NOW, **kw)), \
                mock.patch.object(command, "is_system", return_value=False):
            rc = command.main(["toy", "--config", str(self.config), *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_refusals_exit_2_and_write_nothing(self):
        project, parent = str(self.project), str(self.project.parent)
        for argv, why in (((), "toy_wiki_project is not set"), (("--project", parent), "no schema.md"),
                          (("--project", project, "--since", "2026"), "wiki settings"),
                          (("--project", project, "--prune"), None)):
            with self.subTest(argv=argv):
                rc, out, err = self.collect(*argv, stale=why is None)
                self.assertEqual((rc, out), (2, ""))
                self.assertTrue(err.startswith("collect: ") and (why is None or why in err), err)
        self.assertFalse((self.project / "raw").exists())

    def test_an_empty_include_keeps_every_label_whatever_the_config_says(self):
        self.config.write_text(json.dumps({"data_root": str(self.project / "data"), "toy_wiki_include": ["=none"],
                                           "toy_wiki_project": str(self.project)}), encoding="utf-8")
        for argv, some in (((), False), (("--include", ""), True)):
            rc, out, err = self.collect("--dry-run", *argv)
            self.assertEqual((rc, "written=0" not in out), (0, some), out + err)
