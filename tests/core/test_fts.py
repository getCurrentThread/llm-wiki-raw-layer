"""Tokenizer + query compiler (rawlayer.search.fts) against a real in-memory FTS5 table built like the search index:
the randomized property test (index + Query == truth) and the properties of the parser, the
column-filter rule, rs_contains_syl, norm and highlight."""
import functools
import itertools
import os
import random
import sqlite3
import string
import time
import unicodedata
import unittest
from unittest import mock

from rawlayer.core import search as core
from rawlayer.search import fts, normalize
from rawlayer.search.fts import QueryError, build_fts_query
from tests.core import appfix as h


def make_db(bodies, titles=None):
    """titles: one per body -> a title index (tng column, title_rank) like gmail's and notion's."""
    con = sqlite3.connect(":memory:")
    fts.register_functions(con)
    con.execute("CREATE TABLE docs(id INTEGER PRIMARY KEY, message TEXT NOT NULL, ng TEXT NOT NULL, tng TEXT NOT NULL)")
    con.execute(fts.fts_ddl("docs", title=titles is not None))
    if titles is not None:
        con.execute(fts.title_rank("docs_fts"))
    ngs = [fts.ng_text(b) for b in bodies]
    con.executemany("INSERT INTO docs(id, message, ng, tng) VALUES(?,?,?,?)",
                    [(i + 1, b, ng, fts.title_ng(titles[i], ng) if titles else "") for i, (b, ng) in enumerate(zip(bodies, ngs))])
    con.execute("INSERT INTO docs_fts(docs_fts) VALUES('rebuild')")
    return con


def run_query(con, q, order=""):
    frm, where, params = fts.sql_parts(q, "docs")
    return [r[0] for r in con.execute(f"SELECT t.id FROM {frm} WHERE {' AND '.join(where) or '1'} {order}", params)]


class QueryRegressions(unittest.TestCase):
    def test_a_title_with_a_space_keeps_its_weight(self):
        """A title whose words a space separates is found in its text and ranks before a text that only mentions it."""
        con = make_db(["회의실 예약 안내입니다", "회의실 예약\n본문입니다"], ["", "회의실 예약"])
        self.addCleanup(con.close)
        self.assertEqual(run_query(con, build_fts_query("회의실 예약"), "ORDER BY docs_fts.rank"), [2, 1])
        self.assertEqual([r[0] != "" for r in con.execute("SELECT tng FROM docs ORDER BY id")], [False, True])

    def test_a_two_character_term_reads_no_text(self):
        """The index alone tells "회의" from "회 의": beside AND, OR and an exclusion, quoted or not, no row's text is
        read, which on long texts cost most of a search."""
        with mock.patch.multiple(fts, contains=lambda *_: 1 / 0, contains_syllables=lambda *_: 1 / 0):
            con = make_db(["정기 회의", "사회 의견", "사회 의견 뒤 회의", "서버", "회,의 서버"], ["회의", "회 의", "", "", ""])
        self.addCleanup(con.close)
        for query, want in (("회의", [1, 3]), ('"회의"', [1, 3]), ("회의 사회", [3]), ("회의 OR 서버", [1, 3, 4, 5]), ("서버 OR 사회 -회의", [2, 4, 5]),
                            ("의견 -회의", [2]), ("사회의견", [2, 3])):
            with self.subTest(query=query):
                self.assertEqual(run_query(con, build_fts_query(query), "ORDER BY t.id"), want)

    def test_title_triggers_keep_the_index_consistent(self):
        con = make_db(["회의 안건", "잡담"], ["회의 안건", "잡담"])
        self.addCleanup(con.close)
        for stmt in core.fts_triggers("docs", title=True):
            con.execute(stmt)
        ng = fts.ng_text("예산 회의")
        con.execute("INSERT INTO docs(message, ng, tng) VALUES(?,?,?)", ("예산 회의", ng, fts.title_ng("예산", ng)))
        con.execute("UPDATE docs SET message='', ng='', tng='' WHERE id=1")
        con.execute("DELETE FROM docs WHERE id=2")
        con.execute("INSERT INTO docs_fts(docs_fts, rank) VALUES('integrity-check', 1)")
        self.assertEqual((run_query(con, build_fts_query("회의")), run_query(con, build_fts_query("예산"))), ([3], [3]))


# Independent reference implementation of the TRUTH in the fts docstring.

LAT = set("0123456789abcdefghijklmnopqrstuvwxyz")
N_RANGES = ((0xAC00, 0xD7A3), (0x1100, 0x11FF), (0x3130, 0x318F), (0xA960, 0xA97F), (0xD7B0, 0xD7FF), (0x4E00, 0x9FFF),
            (0x3400, 0x4DBF), (0xF900, 0xFAFF), (0x3040, 0x30FF))
SEP = chr(0xE000)
QUOTES = [('"', '"'), ("\u201c", "\u201d"), ("\uff02", "\uff02"), ("\u201d", '"')]
QUOTE_CHARS = {c for pair in QUOTES for c in pair}


@functools.cache
def t_norm(s):
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", s).casefold())


N_CHARS = frozenset(chr(c) for lo, hi in N_RANGES for c in range(lo, hi + 1))


def t_is_n(c):
    return c in N_CHARS


def t_is_literal(t, quoted):
    return quoted or any(not (t_is_n(c) or c in LAT) for c in t) or (len(t) == 1 and t_is_n(t[0]))


def t_is_pair(t, quoted):
    return not quoted and len(t) == 2 and all(t_is_n(c) for c in t)


@functools.cache
def t_squeeze(m):
    return "".join(c for i, c in enumerate(m)
                   if not (c == " " and 0 < i < len(m) - 1 and t_is_n(m[i - 1]) and t_is_n(m[i + 1])))


def t_edge_find(m, t, prefix):
    i = m.find(t)
    while i >= 0:
        j = i + len(t)
        if not (t[0] in LAT and i > 0 and m[i - 1] in LAT) and not (not prefix and t[-1] in LAT and j < len(m) and m[j] in LAT):
            return True
        i = m.find(t, i + 1)
    return False


def t_term_matches(body, text, quoted, prefix):
    m, t = t_norm(body), t_norm(text)
    if t_is_literal(t, quoted):
        return t_edge_find(m, t, prefix)
    if t_is_pair(t, quoted):
        return t in m
    return t_edge_find(t_squeeze(m), t, prefix)


def t_query_matches(body, items):
    groups = [[]]
    for kind, op, text, quoted, prefix in items:
        if kind == "neg":
            continue
        if op == "OR" and groups[-1]:
            groups.append([])
        groups[-1].append((text, quoted, prefix))
    pos = any(all(t_term_matches(body, *term) for term in g) for g in groups if g)
    neg = any(t_term_matches(body, text, quoted, prefix) for kind, _, text, quoted, prefix in items if kind == "neg")
    return pos and not neg


def t_expect_refusal(items, query):
    """The docstring's "Refused" rules this generator can reach (column filters: ColumnFilterTest)."""
    if SEP in query or sum(map(query.count, QUOTE_CHARS)) % 2 or not items or items[0][0] == "neg":
        return True
    return any(k == "neg" and (op == "OR" or nxt[1] == "OR") for (k, op, *_), nxt in zip(items, items[1:] + [("", "")]))


def render_query(items, quote=('"', '"')):
    out = []
    for kind, op, text, quoted, prefix in items:
        s = quote[0] + text + quote[1] if quoted else text + ("*" if prefix else "")
        s = "-" + s if kind == "neg" else s
        out.append("OR " + s if op == "OR" else s)
    return " ".join(out)


# a lone space between N runs is the bridge; two spaces, tab, newline and comma are not; U+11AB after a syllable
# composes with it; fullwidth letters and the emoji are D characters
BODY_ALPHABET = (["가", "나", "다"] * 4 + ["ㅋ", "1", "0", "1", "a", "b", "C", "a", "ß", "é", " ", " ", " ", " ", "-", "+",
                 ".", "!", "*", "\U0001F600", "  ", "\t", "\n", ",", "\x00", "\u11ab", "\uff21"])
TERM_ALPHABET = [c for c in BODY_ALPHABET if not c.isspace()]


def gen_body(rng):
    s = "".join(rng.choice(BODY_ALPHABET) for _ in range(rng.randint(0, 14)))
    if rng.random() < 0.15:
        s = unicodedata.normalize("NFD", s)
    return s


CLEAN_CHARS = set("가나다ㅋ10abCß") | {chr(c) for c in range(0x1100, 0x1200)}


def gen_term(rng, bodies, clean=False):
    """A random term: mostly a substring of some body (its spaces sometimes left out: the bridge), else random.
    clean: no D characters."""
    pool = [b for b in bodies if b.strip()]
    for _ in range(20):
        if pool and rng.random() < 0.75:
            b = rng.choice(pool)
            i = rng.randrange(len(b))
            s = b[i:i + rng.randint(1, 6)]
            if rng.random() < 0.25:
                s = s.replace(" ", "")
        else:
            s = "".join(rng.choice(TERM_ALPHABET) for _ in range(rng.randint(1, 4)))
        if clean:
            s = "".join(c for c in s if c in CLEAN_CHARS)
            if len(t_norm(s)) < 2:
                continue
            return s, False, rng.random() < 0.15
        quoted = False
        if any(c.isspace() for c in s):
            if rng.random() < 0.5:
                quoted = True
            else:
                parts = s.split()
                s = rng.choice(parts) if parts else ""
        elif rng.random() < 0.1:
            quoted = True
        if not s.strip():
            continue
        if not quoted and s.startswith("-"):
            quoted = True
        prefix = not quoted and rng.random() < 0.15
        if not quoted and len(s) > 1 and s.endswith("*"):      # as the parser reads it
            s, prefix = s[:-1], True
        return s, quoted, prefix
    return "가나", False, False


def gen_items(rng, bodies):
    """1-4 terms; some queries use OR; a few break a rule."""
    use_or = rng.random() < 0.35
    items = []
    for k in range(rng.randint(1, 4)):
        text, quoted, prefix = gen_term(rng, bodies, clean=use_or and rng.random() < 0.6)
        if rng.random() < (0.25 if k else 0.02):
            items.append(("neg", "OR" if k and rng.random() < 0.03 else "AND", text, quoted, prefix))
            continue
        op = "AND"
        if use_or and k > 0 and (items[-1][0] == "pos" or rng.random() < 0.05) and rng.random() < 0.6:
            op = "OR"
        items.append(("pos", op, text, quoted, prefix))
    if rng.random() < 0.01:
        items.append(("pos", "AND", SEP, True, False))      # the A3 counterexample: a quoted U+E000 matched every row
    if rng.random() < 0.01:
        items.append(("pos", "AND", '"' + text, False, False))      # an unbalanced quote
    return items


class PropertyTest(unittest.TestCase):
    def test_index_agrees_with_truth(self):
        """For all corpora and queries the generator makes: the index + Query return exactly the rows the docstring's
        truth names, and refuse exactly what it refuses (4ef63d9, 490d0a4, e472adb, 21fc945; invariant)."""
        seed = int(os.environ.get("RAWSEARCH_PROP_SEED", "20261005"))
        rng = random.Random(seed)
        checked = refused = corpora = 0
        seen = dict.fromkeys(("or", "or_literal", "or_scan", "exclude", "literal", "prefix", "nonempty", "scan", "pair", "pair_or", "bridge",
                              "pair_split", "neg_pair", "star", "symbol_only", "curly", "sep", "first_neg", "or_neg", "unbalanced"), 0)
        while checked < 6000:
            corpora += 1
            self.assertLess(corpora, 2000, f"generator stalled (seed={seed})")
            bodies = [gen_body(rng) for _ in range(rng.randint(10, 40))]
            # every other corpus is a title index: tng (a prefix of the body, or another body) must not change a match
            con = make_db(bodies, [b[:rng.randint(0, len(b))] if rng.random() < 0.7 else rng.choice(bodies)
                                   for b in bodies] if corpora % 2 else None)
            try:
                for _ in range(25):
                    items = gen_items(rng, bodies)
                    quote = rng.choice(QUOTES) if rng.random() < 0.3 else QUOTES[0]
                    query = render_query(items, quote)
                    expect_refused = t_expect_refusal(items, query)
                    seen["sep"] += SEP in query
                    seen["first_neg"] += items[0][0] == "neg"
                    seen["or_neg"] += "OR -" in query or any(k == "neg" and n[1] == "OR" for (k, *_), n in zip(items, items[1:]))
                    seen["unbalanced"] += sum(map(query.count, QUOTE_CHARS)) % 2
                    try:
                        q = build_fts_query(query)
                    except QueryError as e:
                        self.assertTrue(expect_refused, f"seed={seed} query={query!r} refused unexpectedly: {e}")
                        refused += 1
                        continue
                    self.assertFalse(expect_refused, f"seed={seed} query={query!r} should have been refused")
                    if quote != QUOTES[0] and any(it[3] for it in items):
                        self.assertEqual(q, build_fts_query(render_query(items)), query)
                        seen["curly"] += 1
                    got = set(run_query(con, q))
                    want = {i + 1 for i, b in enumerate(bodies) if t_query_matches(b, items)}
                    self.assertEqual(got, want, f"seed={seed} query={query!r} bodies={bodies!r}")
                    checked += 1
                    norms = [t_norm(b) for b in bodies]
                    terms = [(k, t_norm(text), quoted) for k, _, text, quoted, _ in items]
                    split = lambda t: any(t in t_squeeze(m) and t not in m for m in norms)  # noqa: E731
                    seen["or"] += any(op == "OR" for k, op, *_ in items if k == "pos")
                    seen["or_literal"] += bool(want) and any(op == "OR" for _, op, *_ in items) and any(
                        k == "pos" and t_is_literal(t, qd) for k, t, qd in terms)
                    seen["or_scan"] += any(op == "OR" for _, op, *_ in items) and not q.fts
                    seen["exclude"] += any(k == "neg" for k, *_ in items)
                    seen["literal"] += bool(q.verify or q.weak or q.exclude)
                    seen["prefix"] += any(p for *_, p in items)
                    seen["nonempty"] += bool(want)
                    seen["scan"] += not q.fts
                    seen["pair"] += any(t_is_pair(t, quoted) for _, t, quoted in terms)
                    seen["pair_or"] += any(op == "OR" for _, op, *_ in items) and any(t_is_pair(t, qd) for _, t, qd in terms)
                    seen["bridge"] += any(not t_is_literal(t, qd) and not t_is_pair(t, qd) and split(t) for _, t, qd in terms)
                    seen["pair_split"] += any(t_is_pair(t, qd) and split(t) for _, t, qd in terms)
                    seen["neg_pair"] += any(k == "neg" and t_is_pair(t, qd) for k, t, qd in terms)
                    seen["star"] += any(t == "*" for _, t, _ in terms)
                    seen["symbol_only"] += any(not any(t_is_n(c) or c in LAT for c in t) for _, t, _ in terms)
            finally:
                con.close()
        self.assertGreaterEqual(checked, 5000)
        self.assertGreater(refused, 50, f"seed={seed}")
        for what, n in seen.items():  # keep the generator honest: every feature is exercised
            self.assertGreater(n, 400 if what in ("or", "or_literal", "exclude", "literal", "prefix", "nonempty", "scan", "pair") else 20,
                               f"seed={seed} only {n} cases with {what}")


HOSTILE = ['"', "\u201c", "\u201d", "\uff02", "*", "-", "OR", ":", "\\", "\x00", "(", ")", " ", "가", "a", SEP]
PARSER_CASES = 2000        # random strings of 4-8 units, after every string of up to 3 units


class ParserTest(unittest.TestCase):
    def test_parser_is_total(self):
        """For all strings over a hostile alphabet: build_fts_query, rewrite, relax and canonical raise nothing but
        QueryError, a query that compiles runs, its rewrite is not empty, and relax's compiles or is refused (e472adb;
        invariant)."""
        con = make_db(["가 a", "a*b", '"가"', "x:y (가) - OR"])
        self.addCleanup(con.close)

        def compiles(query, made=()):
            try:
                q = build_fts_query(query, made)
            except QueryError:
                return False
            run_query(con, q)
            return True

        def check(query):
            try:
                ok = compiles(query)
                self.assertTrue(not ok or (query.strip() and normalize.rewrite(query).strip()), query)
                made = {}
                compiles(normalize.rewrite(query, made=made), made)
                loose = normalize.relax(query)
                if loose is not None:
                    compiles(loose)
                normalize.canonical(query)
            except QueryError:
                pass
            except Exception as e:
                e.add_note(f"query={query[:60]!r}")
                raise

        for n in range(4):
            for units in itertools.product(HOSTILE, repeat=n):
                check("".join(units))
        h.forall(lambda rng: check("".join(rng.choice(HOSTILE) for _ in range(rng.randint(4, 8)))), PARSER_CASES)
        for long in ("가" * 40000, "a" * 40000 + " 가", "가 " * 20000, '"' + "a" * 39999, "a OR " * 8000, "-" * 40000):
            check(long)
        with self.assertRaises(QueryError):           # a Latin run past MAX_TERM_RUN cannot be exact
            build_fts_query("a" * 40000)


FILTER_CASES = 150


class ColumnFilterTest(unittest.TestCase):
    def test_column_filter_rule(self):
        """For all words W of letters and "_": an unquoted W:value with len(W) >= 2 and no "://" is refused, while
        "W:", "W: x", a drive "C:\\x", a quoted "W:value" and URLs are text that finds exactly the bodies holding
        it (9611026)."""
        def check(rng):
            w = "".join(rng.choice(string.ascii_letters + "_") for _ in range(rng.randint(1, 4)))
            v = rng.choice(["x", "스터디", "1", "a_b", "Users"])
            forms = [[(w + ":", False)], [(w + ":", False), (v, False)], [(f"{w}:{v}", True)], [(f"{w}://h/{v}", False)]]
            if len(w) == 1:
                forms += [[(f"{w}:\\{v}", False)], [(f"{w}:{v}", False)]]
            else:
                with self.assertRaises(QueryError):
                    build_fts_query(f"{w}:{v}")
            bodies = [f"see {w}:{v}", f"{w}: {v}", f"{w}:\\{v}\\a", f"{w}://h/{v}", f"z{w}:{v}", f"{w}{v}", v, w.upper() + ":"]
            con = make_db(bodies)
            try:
                for form in forms:
                    items = [("pos", "AND", text, quoted, False) for text, quoted in form]
                    query = render_query(items)
                    want = {i + 1 for i, b in enumerate(bodies) if t_query_matches(b, items)}
                    self.assertEqual(set(run_query(con, build_fts_query(query))), want, query)
            finally:
                con.close()
        h.forall(check, FILTER_CASES)


SYL_POOL = ["가", "각", "나", "간", "\x00", "a", " ", "~", chr(0x2FF), chr(0x300), chr(0x301), chr(0x1100), chr(0x1161),
            chr(0x11A8), chr(0x11AB), chr(0xA960), chr(0xD7B0), chr(0xD7FF), chr(0xAC00), chr(0xD7A3)]
SYL_TEXTS = 1500


class ContainsTest(unittest.TestCase):
    def test_contains_syllables_is_contains(self):
        """For all texts and syllable-only needles: contains_syllables == contains, and the SQL _contains_sql builds
        returns the same rows (e472adb)."""
        rng = random.Random(5)
        needles = ["".join(p) for n in (1, 2, 3) for p in itertools.product("가각나간", repeat=n)]
        texts = []
        for _ in range(SYL_TEXTS):
            s = "".join(rng.choice(SYL_POOL) for _ in range(rng.randint(0, 8)))
            if rng.random() < 0.5:
                k = rng.randint(0, len(s))
                s = s[:k] + rng.choice(needles) + s[k:]
            texts.append(unicodedata.normalize("NFD", s) if rng.random() < 0.2 else s)
        texts += ["가" + chr(0x11A8), "회의" + chr(0x11AB), "\x00가", unicodedata.normalize("NFD", "각나")]
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        fts.register_functions(con)
        con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, message TEXT)")
        con.executemany("INSERT INTO t(id, message) VALUES(?,?)", enumerate(texts))
        for needle in needles:
            want = {i for i, s in enumerate(texts) if fts.contains(s, needle)}
            self.assertEqual({i for i, s in enumerate(texts) if fts.contains_syllables(s, needle)}, want, needle)
            sql, params = fts._contains_sql("message", needle)
            self.assertEqual({r[0] for r in con.execute(f"SELECT id FROM t WHERE {sql}", params)}, want, needle)


NORM_SAMPLE = 30000
NORM_SPECIALS = [0, 0xDF, 0x130, 0x149, 0x390, 0x1E9E, 0x2126, 0x212B, 0xFB01, 0xFB06, 0xFF21, 0x1100, 0x1161, 0x11AB,
                 0x3131, 0xAC00, 0xD7A3, 0xF900, 0xFA0E, 0xE000, 0x300, 0x345, 0x10400, 0x1F600]


class NormTest(unittest.TestCase):
    def test_norm_is_idempotent_and_tokens_see_through_it(self):
        """For all code points x alone and next to a combining mark or a jamo: norm(norm(s)) == norm(s) and
        ng_text(s) == ng_text(norm(s)) (invariant; every code point ran once outside the suite)."""
        rng = random.Random(11)
        for cp in NORM_SPECIALS + [rng.randrange(0x110000) for _ in range(NORM_SAMPLE)]:
            x = chr(cp)
            for s in (x, x + chr(0x301), x + chr(0x11AB), chr(0x1100) + x):
                n = fts.norm(s)
                self.assertEqual((fts.norm(n), fts.ng_text(n)), (n, fts.ng_text(s)), hex(cp))


MARK = ("\x01", "\x02")
SNIPPET_CASES = 1500


def t_mentions(flat):
    """Length of the leading "@name " words of a flattened text (0 when they are all of it)."""
    lo = 0
    for word in flat.split(" "):
        if len(word) < 2 or word[0] != "@":
            break
        lo += len(word) + 1
    return 0 if lo >= len(flat) else lo


def t_found(flat, text, quoted=False, prefix=False):
    """[(start, end)] of a term in a flattened text, by the truth: every stretch that is the term, its Latin edges
    closed; a lone space between two N characters may stand inside a term that is neither literal nor a pair."""
    t, out = t_norm(text), []
    spaced = not (t_is_literal(t, quoted) or t_is_pair(t, quoted))
    for i in range(len(flat)):
        for j in range(i + 1, min(len(flat), i + 2 * len(t) + 1) + 1):
            s = t_norm(flat[i:j])
            if (s == t or spaced and s[:1] != " " and s[-1:] != " " and t_squeeze(s) == t) and not (
                    t[0] in LAT and i and t_norm(flat[i - 1]) in LAT) and not (
                    not prefix and t[-1] in LAT and j < len(flat) and t_norm(flat[j]) in LAT):
                out.append((i, j))
    return out


def snippet(query, text, width):
    return fts.highlight(text, build_fts_query(query).marks, width, MARK)


class HighlightTest(unittest.TestCase):
    def test_what_is_marked(self):
        """A snippet marks what the search matched: whole Latin runs, a term across the lone space it may span, the
        longer of two overlapping terms, letters that casefold changes; two far terms get a fragment each."""
        far = "가나 다라 " * 12
        for query, text, width, want in (
                ("api", "rapid 배포 뒤 api 확인", 40, "rapid 배포 뒤 [api] 확인"), ("api*", "apis 목록", 40, "[api]s 목록"),
                ("회의실예약", "오늘 회의실 예약 확인", 40, "오늘 [회의실 예약] 확인"), ("회의", "사회 의견 뒤 회의", 40, "사회 의견 뒤 [회의]"),
                ('"정기 회의" 회의', "정기\n회의 그리고 회의", 40, "[정기 회의] 그리고 [회의]"), ("strasse", "die Straße", 40, "die [Straße]"),
                ("s", "Straße s", 40, "Straße [s]"), ("stras*", "die Straße", 40, "die [Straß]e"),
                ("Μαΐου", "στις 5 Μαΐου", 40, "στις 5 [Μαΐου]"), ('" 회의"', "정기회의 뒤 회의", 40, "정기회의 뒤[ 회의]"), ("배포", "@kim @lee_1 안녕", 40, "…안녕"),
                ("배포 서버", "배포 " + far + "서버", 24, "[배포] 가나 다라 가나 … 다라 가나 다라 [서버]")):
            with self.subTest(query=query, text=text):
                self.assertEqual(snippet(query, text, width).replace(MARK[0], "[").replace(MARK[1], "]"), want)

    def test_snippets_of_random_texts(self):
        """For all texts (leading @mentions, casefold-changing letters), queries and widths: a snippet never raises and
        shows at most width characters, all of them the text's, in its order; what it marks are occurrences of the
        terms; it shows no fewer of the terms than any stretch of that width; and without an occurrence it is the
        text after the leading mentions, cut (66350b6)."""
        words = ["@kim", "@lee_1", "@", "Straße", "STRASSE", "ss", "abc", "abcd", "회의", "회의실", "회", "의실", "a", "ǅ"]
        terms = ["ss", "SS", "strasse", "회의", "회의실", "abc", "abc*", "@kim", "x", "ß", '"회의 의실"', "의실회의", "a-b"]
        seen = dict.fromkeys(("none", "marked", "several", "fragments"), 0)

        def check(rng):
            text = " ".join(rng.choice(words[:2]) for _ in range(rng.randint(0, 4)))
            gap = rng.choice([" ", "  ", "\n"])
            text += rng.choice(["", " "]) + gap.join(rng.choice(words) for _ in range(rng.randint(0, 24)))
            typed, width = rng.sample(terms, rng.randint(1, 3)), rng.choice([0, 1, 2, 5, 8, 13, 20, 40, 140])
            out, flat = snippet(" ".join(typed), text, width), " ".join(text.split())
            plain = out.replace(MARK[0], "").replace(MARK[1], "")
            found = [t_found(flat, t.strip('"*'), '"' in t, "*" in t) for t in typed]
            if not any(found):
                lo = t_mentions(flat)
                self.assertEqual(out, ("…" if lo else "") + flat[lo:lo + width] + ("…" if lo + width < len(flat) else ""))
                seen["none"] += 1
                return
            parts, at, shown = [f for f in plain.split("…") if f], 0, set()
            self.assertLessEqual(sum(map(len, parts)), width)
            for part in parts:
                at = flat.index(part, at) + len(part)       # each fragment follows the one before it
                shown |= {k for k, spans in enumerate(found) for i, j in spans for p in range(i + 1)
                          if j <= p + len(part) and flat.startswith(part, p)}
            for seg in out.split(MARK[0])[1:]:
                seg = seg.split(MARK[1])[0]
                self.assertTrue(any(flat[i:j] == seg for spans in found for i, j in spans), (typed, text, width, out))
            best = max(sum(any(lo <= i and j <= lo + width for i, j in spans) for spans in found) for lo in range(len(flat)))
            self.assertGreaterEqual(len(shown), best, (typed, text, width, out))
            seen["marked"] += bool(shown)
            seen["several"] += len(shown) > 1
            seen["fragments"] += len(parts) > 1
        h.forall(check, SNIPPET_CASES)
        self.assertGreater(min(seen.values()), 30, seen)

    def test_shortfall(self):
        """A row that matched lacks nothing; one of a relaxed search lacks the share of terms it does not hold, of the OR
        group it lacks least of. Without OR the second value grows with the distance between the terms."""
        gap = lambda n: "서버" + "." * n + "장애"  # noqa: E731
        for query, text, relaxed, want in (
                ("서버 장애", gap(1), False, (0, 0)), ("서버 장애", gap(16), False, (0, 0)), ("서버 장애", gap(17), False, (0, 1)),
                ("서버 장애", gap(616), False, (0, 4)), ("서버 장애", gap(617), False, (0, 5)), ("서버 장애", "자료", False, (0, 5)),
                ("서버", "자료", False, (0, 0)), ("서버 OR 장애", gap(300), False, (0, 0)),
                ("서버 장애 회의 api", gap(17), True, (0.5, 1)), ("서버 장애 회의 api", "서버 서버", True, (0.75, 0)),
                ("서버 회의 OR 장애", gap(300), True, (0, 0)), ("서버 장애", "", True, (1, 0))):
            with self.subTest(query=query, text=text[:20], relaxed=relaxed):
                self.assertEqual(fts.shortfall(text, build_fts_query(query).marks, relaxed), want)
        made = {}
        marks = build_fts_query(normalize.rewrite("송금을 보냈다", made=made), made).marks      # two groups of the same terms
        self.assertEqual([fts.shortfall(t, marks, True) for t in ("송금 보내기", "보냈다 보내")], [(0, 0), (0.5, 0)])

    def test_a_long_text_with_a_frequent_term(self):
        """A term on every second character of 200,000: the snippet takes well under a second (it was quadratic)."""
        start = time.perf_counter()
        self.assertIn(MARK[0] + "가" + MARK[1], snippet("가 없는말", "가 " * 100_000, 140))
        self.assertLess(time.perf_counter() - start, 5)
