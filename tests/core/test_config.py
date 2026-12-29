# -*- coding: utf-8 -*-
"""Preconditions: config refusals, data parent allowlist and junctions (SPEC 10.1), the ACL / Windows Search precheck
and its per-process cache, git failure never clean; conf.user_home (a service account never falls back to
Path.home()); read_json; the apps' archive helpers (appkit/archive.py): credential paths, atomic writes, strict JSON."""
import contextlib
import io
import itertools
import json
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from appkit import archive
from rawlayer import conf
from rawlayer.capture import fsio, paths, precheck
from rawlayer.capture.config import Config, ConfigError
from rawlayer.core import capture
from tests.core import appfix as h
from tests.core import toyfix as T
from tests.core.toyfix import cli_main

MARKER = "PRIVATE-mark-7f3a"
CHARS = 'aZ0 "\\/\n\t\x00가한\U0001f600:{}[],'


def json_value(rng, depth=3):
    """A random JSON value: null, booleans, big integers, finite floats, strings with escapes and non-ASCII, nesting."""
    k = rng.randrange(8 if depth else 6)
    if k < 4:
        return (None, rng.random() < 0.5, rng.randint(-2 ** 70, 2 ** 70), rng.uniform(-1e9, 1e9))[k]
    if k < 6:
        return "".join(rng.choice(CHARS) for _ in range(rng.randrange(6)))
    if k == 6:
        return [json_value(rng, depth - 1) for _ in range(rng.randrange(4))]
    return {rng.choice(("", "k", "가", "\x00", "a b")) + str(i): json_value(rng, depth - 1) for i in range(rng.randrange(4))}


def nonfinite_value(rng, depth=3):
    """A JSON value with NaN, Infinity or -Infinity somewhere in it (at any depth)."""
    if depth == 0 or rng.random() < 0.25:
        return rng.choice((math.nan, math.inf, -math.inf))
    if rng.random() < 0.5:
        xs = [json_value(rng, depth - 1) for _ in range(rng.randrange(3))]
        xs.insert(rng.randrange(len(xs) + 1), nonfinite_value(rng, depth - 1))
        return xs
    d = {f"k{i}": json_value(rng, depth - 1) for i in range(rng.randrange(3))}
    d["bad"] = nonfinite_value(rng, depth - 1)
    return d


class TestConfig(T.ToyCase):
    def test_refusals(self):
        missing = self.fx.base / "nope"
        (self.fx.base / "a_file").write_bytes(b"")
        for change in ({"impl": None}, {"impl": "another"}, {"v": 2}, {"sources": []}, {"sources": {}},
                       {"sources": {"toy_dir": missing}}, {"sources": {"toy_dir": "relative"}},
                       {"data_root": missing}, {"data_root": "relative"}, {"data_root": self.fx.base / "a_file"}):
            with self.subTest(change=change):
                self.fx.write_config()
                self.fx.set_cfg(**change)
                with self.assertRaises(ConfigError):
                    Config(self.fx.config_path)

    def test_read_json_says_where_never_what(self):
        """for all JSON values, as UTF-8 with or without a BOM: read_json returns the value; for texts that stop
        being JSON where a private marker starts (and the original '"secret" 1'): a ValueError that names the line
        and column only, never the text, and Config refuses with it (051cf8a)."""
        path = self.fx.base / "x.json"
        bad = ('{"v": 1,\n "secret" 1}', "[{}, <m>]", '{"k": <m>}', "<m>", '{"v": <v>}\n<m>', "[\n <v>,\n <m>\n]")

        def check(rng):
            v = json_value(rng)
            text = json.dumps(v, ensure_ascii=rng.random() < 0.5, indent=rng.choice((None, 1)))
            bom = rng.choice((b"", b"\xef\xbb\xbf"))
            path.write_bytes(bom + text.encode("utf-8"))
            self.assertEqual(fsio.read_json(path), v)
            shape = rng.choice(bad)
            marker = "secret" if shape.startswith('{"v": 1') else MARKER
            path.write_bytes(bom + shape.replace("<m>", marker).replace("<v>", text).encode("utf-8"))
            with self.assertRaises(ValueError) as e:
                fsio.read_json(path)
            self.assertRegex(str(e.exception), r"^not JSON at line [0-9]+ column [0-9]+$")
            self.assertNotIn(marker, str(e.exception) + repr(e.exception))
            with self.assertRaises(ConfigError) as refused:
                Config(path)
            self.assertEqual(str(refused.exception), f"config unreadable: {e.exception}")
        h.forall(check, 50)

    def test_data_root_allowlist(self):
        """Every command refuses a data root outside the data parent, before it writes anything."""
        elsewhere = self.fx.base / "parent"
        elsewhere.mkdir()
        before = T.names(self.fx.data_root)
        with mock.patch.object(paths, "DATA_PARENT", elsewhere):
            with self.assertRaises(ConfigError):
                Config(self.fx.config_path)
            for command in ("capture", "replay"):
                self.assertEqual(cli_main(self.fx, command), 2, command)
        self.assertEqual(T.names(self.fx.data_root), before)

    @unittest.skipUnless(os.name == "nt", "junctions (mklink /J) are Windows'")
    def test_junction_below_the_data_root_is_refused(self):
        """data_root is inside the parent but raw/ is a junction that leads out of it."""
        link, elsewhere = self.fx.data_root / "raw", Path(tempfile.mkdtemp(prefix="llmw-out-"))
        self.addCleanup(T.force_rmtree, elsewhere)
        if subprocess.run(["cmd", "/c", "mklink", "/J", link, elsewhere], capture_output=True).returncode != 0:
            self.skipTest("cannot create a junction here")
        self.addCleanup(lambda: link.exists(follow_symlinks=False) and link.rmdir())
        with mock.patch.object(paths, "DATA_PARENT", self.fx.base):
            with self.assertRaises(ConfigError):
                Config(self.fx.config_path)
            link.rmdir()                        # removes the junction, not its target
            Config(self.fx.config_path)


class TestPrechecked(T.ToyCase):
    def test_only_passes_are_cached(self):
        """for all sequences of paths (one folder spelled in another case, with a trailing separator or a ".." part,
        other folders, folders precheck refuses): precheck runs for a path exactly when no path equal to it (in any
        case on Windows) passed before in this process; a refusal is raised every time and never cached; capture's
        result is the same with a warm and a cold cache (627a2e9)."""
        base = self.fx.base
        pool = [base / "a", base / "A", str(base / "a") + os.sep, str(base / "a").replace(os.sep, "/"),
                base / "x" / ".." / "a", base / "b", base / "bad", base / "BAD"]

        def refuse_bad(p):
            if Path(p).name.lower() == "bad":
                raise ConfigError("data root ACL entry")

        def key(p):
            k = os.path.abspath(p)
            return k.lower() if os.name == "nt" else k

        def check(rng):
            passed, checker = set(), mock.Mock(side_effect=refuse_bad)
            with mock.patch.object(precheck, "_PASSED", set()), mock.patch.object(precheck, "check", checker):
                for p in (rng.choice(pool) for _ in range(6)):
                    calls, refused = checker.call_count, Path(p).name.lower() == "bad"
                    with contextlib.nullcontext() if not refused else self.assertRaises(ConfigError):
                        precheck.prechecked(p)
                    self.assertEqual(checker.call_count - calls, key(p) not in passed, p)
                    if not refused:
                        passed.add(key(p))
        h.forall(check, 200)
        results = []
        for warm in (False, True):
            fx = self.fx if not warm else T.ToyFixture().standard()
            self.addCleanup(T.force_rmtree, fx.base)
            with mock.patch.object(precheck, "_PASSED", {key(fx.data_root)} if warm else set()), \
                    mock.patch.object(precheck, "check") as checker, T.preserved_env(), T.no_git(), \
                    contextlib.redirect_stdout(io.StringIO()):
                rc = capture.capture(fx.cfg(), list(T.ORIGINS))
            results.append((rc, len(T.names(fx.data_root / "raw" / "manifests")), checker.call_count))
        self.assertEqual(results, [(0, 1, 1), (0, 1, 0)])


class TestArchive(unittest.TestCase):
    """appkit/archive.py, the fetch steps' shared helpers."""
    POOL = ("raw", "Raw", "ARCHIVE", "archive", "archive.txt", "ledger", "x", "..", "app")
    DEEP = 200                  # seeded lists of 3-5 components, after every list of 1-2 (90)

    def test_credential_path_shape(self):
        """for all component lists below the data parent from {raw, Raw, ARCHIVE, archive, archive.txt, ledger, x,
        .., app} and paths outside it: credential_path accepts exactly a path strictly below the data parent, other
        than the data roots' folder <DATA_PARENT>/raw itself, with no folder or file named archive or raw (in any
        case) below that folder or, outside it, below the data parent, judged after ".." is resolved; anything else
        raises FetchError("unsafe_token_path") (d06bf5f, 9729ac3)."""
        parent = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-cred-"))).resolve() / "parent"
        seen = {True: 0, False: 0}

        # where a name in other case is another one, `Raw` is not the data roots' folder
        case = str.lower if os.name == "nt" else str

        def documented(parts):
            below = []
            for p in parts:
                if p == "..":
                    if not below:
                        return False            # above the data parent: no part of the pool leads back in
                    below.pop()
                else:
                    below.append(p)
            below = below[1:] if below[:1] and case(below[0]) == "raw" else below
            return bool(below) and not {p.lower() for p in below} & {"raw", "archive"}

        def accepted(value):
            try:
                return archive.credential_path(value) == Path(value)
            except archive.FetchError as e:
                self.assertEqual(e.category, "unsafe_token_path")
                return False

        def one(parts):
            want = documented(parts)
            seen[want] += 1
            self.assertEqual(accepted(os.path.join(parent, *parts)), want, parts)

        with mock.patch.object(paths, "DATA_PARENT", parent), mock.patch.object(precheck, "prechecked"):
            for n in (1, 2):
                for parts in itertools.product(self.POOL, repeat=n):
                    one(parts)
            h.forall(lambda rng: one([rng.choice(self.POOL) for _ in range(rng.choice((3, 4, 5)))]), self.DEEP)
            for outside in ("", "raw/app/token.txt", parent.parent / "elsewhere" / "token.txt",
                            parent.parent / (parent.name + "2") / "token.txt", parent):
                self.assertFalse(accepted(str(outside)), outside)
        self.assertTrue(min(seen.values()) > 40, seen)

    def test_atomic_writes_all_or_nothing(self):
        """for all values (JSON and bytes) and every count n of PermissionErrors before the replace goes through:
        below the attempt count the file holds the value and no temporary file is left; at it or above, atomic
        raises archive_busy, removes its temporary file and leaves the old file; immutable=True over an existing file
        raises partition_exists and leaves it untouched (1bd3af9)."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-atomic-")))
        path, real, attempts = root / "d" / "f.json", Path.replace, fsio.replace_retry.__defaults__[0]
        self.enterContext(mock.patch.object(fsio.time, "sleep"))

        def check(rng):
            n, old = rng.randrange(attempts + 2), rng.choice((None, b"old\n"))
            value = json_value(rng) if rng.random() < 0.6 else bytes(rng.randrange(256) for _ in range(rng.randrange(9)))
            if old is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(old)
            failures = iter(range(n))

            def replace(src, dst):
                if next(failures, None) is not None:
                    raise PermissionError(13, "in use")
                return real(src, dst)
            with mock.patch.object(Path, "replace", replace):
                if n < attempts:
                    archive.atomic(root, path, value)
                    got = path.read_bytes()
                    self.assertEqual(got if isinstance(value, bytes) else json.loads(got.decode("ascii")), value)
                else:
                    with self.assertRaisesRegex(archive.FetchError, "^archive_busy$"):
                        archive.atomic(root, path, value)
                    self.assertEqual(path.read_bytes() if path.exists() else None, old)
            self.assertEqual(os.listdir(path.parent), [] if old is None and n >= attempts else ["f.json"])
            path.write_bytes(b"kept")
            with mock.patch.object(Path, "replace", side_effect=AssertionError("replaced")), \
                    self.assertRaisesRegex(archive.FetchError, "^partition_exists$"):
                archive.atomic(root, path, value, immutable=True)
            self.assertEqual((path.read_bytes(), os.listdir(path.parent)), (b"kept", ["f.json"]))
        h.forall(check, 4 * (attempts + 2))

    def test_strict_json_refuses_nonfinite_numbers(self):
        """for all JSON documents with NaN, Infinity or -Infinity at any depth (as text or bytes): strict_json raises
        ValueError and load raises FetchError("bad_archive"); for all finite documents both equal json.loads (8d0096c)."""
        path = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-json-"))) / "a.json"
        LOADED = 0.1            # the share of documents also read from a file by load (file I/O is most of the time)

        def check(rng):
            for v, finite in ((json_value(rng), True), (nonfinite_value(rng), False)):
                text = json.dumps(v, ensure_ascii=rng.random() < 0.5, indent=rng.choice((None, 1)))
                data = rng.choice((text, text.encode("utf-8")))
                if finite:
                    self.assertEqual(archive.strict_json(data), json.loads(text))
                else:
                    with self.assertRaises(ValueError):
                        archive.strict_json(data)
                if rng.random() < LOADED:
                    path.write_text(text, encoding="utf-8")
                    with contextlib.nullcontext() if finite else self.assertRaisesRegex(archive.FetchError, "^bad_archive$"):
                        self.assertEqual(archive.load(path), json.loads(text))
        h.forall(check, 200)


@unittest.skipUnless(os.name == "nt", "the ACL and Windows Search checks are Windows'")
class TestPrecheck(unittest.TestCase):
    def test_acl_and_search_refusals(self):
        root, out = "C:\\data\\raw\\toy", [("x", "c:\\data", 0)]
        good = {"rules": [{"inh": "ContainerInherit, ObjectInherit"}], "protected": True}

        def refusal(acl=good, rules=()):
            with mock.patch.object(precheck, "in_work_tree", return_value=False), \
                    mock.patch.object(precheck, "acl_info", return_value={root: acl}), \
                    mock.patch.object(precheck, "search_rules", return_value=list(rules)), \
                    mock.patch.object(precheck.subprocess, "run",
                                      return_value=subprocess.CompletedProcess([], 0, "STATE : 4  RUNNING", "")):
                try:
                    return precheck.check(root)
                except ConfigError as e:
                    return str(e)
        no_oici, not_excluded = {"rules": [{"inh": "None"}], "protected": True}, "data root not excluded from Windows Search"
        self.assertEqual([refusal(rules=out), refusal(acl={}, rules=out), refusal(no_oici, out), refusal(),
                          refusal(rules=out + [("x", "c:\\data\\raw", 1)])],
                         [None, "data root ACL unreadable", "data root ACL entry without (OI)(CI)", not_excluded, not_excluded])

    def test_the_acl_is_read_without_the_path(self):
        """PowerShell is System32's: one that PATH names first would run with the rights of capture (SYSTEM)."""
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-acl-"))
        with mock.patch.dict(os.environ, PATH=""):
            self.assertTrue(precheck.acl_info([folder])[folder]["rules"])


class TestGit(unittest.TestCase):
    def test_a_git_failure_is_never_clean(self):
        """The work-tree check fails closed, and the run's provenance says dirty when git fails or refuses."""
        head = capture._head_from_files(paths.REPO)
        for effect in ({"side_effect": OSError(2, "no git")},
                       {"return_value": subprocess.CompletedProcess([], 128, "", "fatal: detected dubious ownership\n")}):
            with mock.patch.object(subprocess, "run", **effect):
                self.assertTrue(precheck.in_work_tree(tempfile.gettempdir()))
                self.assertEqual(capture.repo_info(), (head, True))


class TestUserHome(unittest.TestCase):
    def test_innermost_profile_and_the_service_account_refusal(self):
        """A project's user home is the innermost profile folder that holds it; DATA_PARENT would land in the systemprofile."""
        base = Path(tempfile.mkdtemp(prefix="llmw-home-")).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        outer, inner = base / "profiles", base / "profiles" / "u1"
        inner.mkdir(parents=True)
        for service in (False, True):
            with self.subTest(service_account=service), mock.patch.object(conf, "_service_account", return_value=service), \
                    mock.patch.object(conf, "_profiles", lambda with_sid=False: iter((outer, inner))):
                self.assertEqual((conf.user_home(inner / "proj"), conf.user_home(outer / "proj")), (inner, outer))
                if service:
                    with self.assertRaises(conf.HomeError):
                        conf.user_home(base / "srv" / "proj")
                else:
                    self.assertEqual(conf.user_home(base / "srv" / "proj"), Path.home())
