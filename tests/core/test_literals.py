# -*- coding: utf-8 -*-
"""Public outputs (SPEC 6, 11): publicout's leak refusal, the lit() contract over the capture sources, registered
note/status literals."""
import ast
import contextlib
import io
import json
import unittest
from pathlib import Path

from rawlayer import registry
from rawlayer.capture import publicout
from tests.core import appfix as h
from tests.core import toyfix as T

PUBLICOUT = Path("rawlayer", "capture", "publicout.py")     # the one module allowed to build Lit


def capture_sources(apps=None):
    """The core's capture side (rawlayer/capture, rawlayer/core/capture.py and ledger.py) and that of every discovered
    app (or of apps), without tests/, management/, search.py."""
    out = T.py_files(T.REPO / "rawlayer" / "capture", "*.py") + [T.REPO / "rawlayer" / "core" / f
                                                                 for f in ("capture.py", "ledger.py")]
    for app in registry.discover() if apps is None else apps:
        out += [f for f in T.py_files(T.REPO / app)
                if not f.relative_to(T.REPO / app).as_posix().startswith(("tests/", "management/", "search.py"))]
    return out


class TestPublicout(T.ToyCase):
    STANDARD = False

    def test_rejects_unregistered_and_non_ascii(self):
        with self.assertRaises(publicout.LeakError):            # nested (a top-level string: the property below)
            publicout.render_json({"pending": {"add": ["toy:toy_b:Odd"]}})
        with self.assertRaises(publicout.LeakError):
            publicout.lit("가")
        publicout.render_json({"status": "unreadable", "n": 3, "path": "toy:toy_b:12", "origin": "toy_m",
                               "notes": {"bad_line": 1}, "pending": {"add": ["rec"]}})

    STRINGS = 400

    def test_only_registered_words_and_patterns_come_out(self):
        """for all strings (registered words, with a newline or another case, Korean, host names, paths, digits and hex
        of any length, dates, versions, random text): the manifest (as a value and as a key) and the console (a value
        and a keyword value) write the string exactly when it is a registered word or fully matches a registered
        pattern, and otherwise raise LeakError with a message that names only where (invariant)."""
        words = sorted(publicout._VOCAB | publicout._APP_WORDS)
        seen = {True: 0, False: 0}

        def registered(s):
            return s in words or any(p.fullmatch(s) for p in publicout._PATTERNS + list(publicout._APP_PATTERNS))

        def gen(rng):
            digits = lambda n: "".join(rng.choice("0123456789") for _ in range(n))          # noqa: E731
            return rng.choice((
                lambda: rng.choice(words), lambda: rng.choice((rng.choice(words), digits(5))) + rng.choice(("\n", " ", "x")),
                lambda: rng.choice(words).upper(), lambda: "회의록 " + digits(3), lambda: "mm.corp-x7.example",
                lambda: "C:\\Users\\someone\\token.txt", lambda: digits(rng.randrange(1, 40)),
                lambda: "".join(rng.choice("0123456789abcdefABCDEF") for _ in range(rng.randrange(4, 80))),
                lambda: f"20{digits(2)}-{digits(2)}-{digits(rng.choice((1, 2, 3)))}",
                lambda: ".".join(digits(2) for _ in range(rng.randrange(1, 7))),
                lambda: f"toy:toy_b:{digits(rng.randrange(1, 4))}",
                lambda: "".join(rng.choice("aZ09_-.:/ 가\n") for _ in range(rng.randrange(13)))))()

        def check(rng):
            s = gen(rng)
            ok = registered(s)
            seen[ok] += 1
            for name, write, where in (("value", lambda: publicout.render_json({"status": s}), "string at $.status"),
                                       ("key", lambda: publicout.render_json({s: 1}), "key at $"),
                                       ("say", lambda: publicout.say(s), "string at $"),
                                       ("keyword", lambda: publicout.say(n=s), "string at $")):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    try:
                        written = write()
                    except publicout.LeakError as e:
                        self.assertEqual((name, ok, str(e)), (name, False, "unregistered " + where))
                        continue
                self.assertTrue(ok, (name, s))
                self.assertIn(json.dumps(s) if isinstance(written, bytes) else s, (written or b"").decode() or out.getvalue())
        h.forall(check, self.STRINGS)
        self.assertTrue(min(seen.values()) > 100, seen)


GUARDED = {"lit", "Lit", "say"}


def literal_contract_violations(sources):
    """(file, line, rule) for every break of the publicout literal contract in {file name: source}: lit() wraps exactly
    one str constant; Lit(...) is built only in publicout.py; no call passes **mapping to say() (its keyword names are
    code); none of the three is aliased on import or used as a value."""
    bad = []
    for f, src in sources.items():
        tree = ast.parse(src)
        called = {id(c.func) for c in ast.walk(tree) if isinstance(c, ast.Call)}
        for n in ast.walk(tree):
            used = getattr(n, "id", None) or getattr(n, "attr", None)
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                bad += [(f, n.lineno, "alias") for a in n.names
                        if a.name.rsplit(".", 1)[-1] in GUARDED and a.asname not in (None, a.name)]
            elif isinstance(n, (ast.Name, ast.Attribute)) and isinstance(n.ctx, ast.Load) and used in GUARDED \
                    and id(n) not in called and not (f == PUBLICOUT and used == "Lit"):
                bad.append((f, n.lineno, "as_value"))
            elif isinstance(n, ast.Call):
                fn = n.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                one_str = len(n.args) == 1 and not n.keywords and isinstance(n.args[0], ast.Constant) \
                    and isinstance(n.args[0].value, str)
                if (name == "lit" and not one_str) or (name == "Lit" and f != PUBLICOUT) \
                        or (name == "say" and any(k.arg is None for k in n.keywords)):
                    bad.append((f, n.lineno, name))
    return sorted(bad)


class TestLiteralContract(unittest.TestCase):
    def test_package_keeps_the_contract(self):
        sources = {f.relative_to(T.REPO): f.read_text(encoding="utf-8") for f in capture_sources()}
        self.assertIn(PUBLICOUT, sources)
        self.assertEqual(literal_contract_violations(sources), [])

    def test_note_and_status_literals_are_registered(self):
        """Every Failed(status, note) literal and notes['...'] key of the capture pipeline is a public
        word, so a note can never stop a commit with LeakError: the core's and each app's, judged with that app
        installed (with the toy app in a project that has none)."""
        for app in registry.discover() or [None]:
            with self.subTest(app=app), registry.use([app or T.TOY]):
                lits = set()
                for f in capture_sources([app] if app else []):
                    for node in ast.walk(ast.parse(Path(f).read_text(encoding="utf-8"))):
                        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Failed":
                            lits.update(a.value for a in node.args if isinstance(a, ast.Constant))
                        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                                and getattr(node.value, "attr", getattr(node.value, "id", None)) == "notes":
                            lits.add(node.slice.value)
                self.assertTrue(lits)
                self.assertEqual([x for x in sorted(map(str, lits)) if not publicout.ok_str(x)], [])
