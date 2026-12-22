"""Korean query normalization (rawlayer.search.normalize): the rewrite and relax tables AGENTS.md documents, and the superset
rule -- a rewritten or relaxed query returns every row the original returns."""
import random
import unittest

from rawlayer.search import normalize as N
from rawlayer.search.fts import QueryError, _split_terms, build_fts_query
from tests.core.test_fts import make_db, run_query

REWRITE = [
    ("송금을", "송금"), ("회의에서 결정", "회의 결정"), ("확인했다 -취소", "확인 -취소"), ("공부했어요", "공부"), ("송금을 보냈다", "송금 보냈 OR 송금 보내"), ("말해", "말하 OR 말해 OR 말했"),
    ("보내 OR 송금을", "보내 OR 보냈 OR 송금"), ('"정기 회의" 배포를', '"정기 회의" 배포'),
    ("평가", "평가"), ("있다", "있다"), ("api*", "api*"),                       # kept as typed
    (" ".join(["보내"] * 4), " ".join(["보내"] * 4)),                          # 2**4 groups > MAX_GROUPS: stems only
]
RELAX = [("송금 보냈 -취소", "송금 OR 보냈 -취소"), ("송금", None), ("송금 OR 보냈", None), ('"정기 회의" 배포', '"정기 회의" OR 배포'),
         ("c++ api* 배포", "c++ OR api* OR 배포"), ("회 배포 서버", "배포 OR 서버"), ("회 배포", "배포"), ("회 OR 배포", None),
         ("배포 배포", None), ("배포 - 장애", "배포 OR 장애"), ('서버 == "값이 ==" 🎉', '서버 OR "값이 =="'), ("회 의", None), ("- 회", None),
         (N.rewrite("보냈다 건넸다"), "보냈 OR 건넸 OR 건네 OR 보내")]


TYPED = [("송금을 보냈다", ["송금", "보냈 OR 보내"]), ("송금을 송금이 송금", ["송금"]), ("말해 회의", ["말하 OR 말해 OR 말했", "회의"]),
         ('"정기 회의" 회의 회의 -취소', ['"정기 회의"', "회의"])]


class Tables(unittest.TestCase):
    def test_typed_terms(self):
        """The forms made of one typed term stay together, a repeated term counts once, an exclusion is no term."""
        for q, want in TYPED:
            made = {}
            with self.subTest(q=q):
                self.assertEqual(N.typed_terms(N.rewrite(q, made=made), made), want)

    def test_rewrite_and_relax(self):
        for q, want in REWRITE:
            with self.subTest(rewrite=q):
                self.assertEqual(N.rewrite(q), want)
        for q, want in RELAX:
            with self.subTest(relax=q):
                self.assertEqual(N.relax(q), want)


SYLLABLES = "송금을를회의실했다보냈은는이가 "
WORDS = ["송금", "송금을", "금을", "송금이", "회의", "회의실", "회의를", "의실", "보냈다", "보내", "보냈", "했다", "송금했다", "다"]
CORPUS = 4000


class Superset(unittest.TestCase):
    def test_rewrite_and_relax_only_widen(self):
        """For all one- and two-term queries over WORDS (AND, OR, an exclusion) and a corpus over SYLLABLES: the
        rewrite compiled with the terms it made (terms of the rewrite, all of them) finds every row the typed query
        finds, and relax of it every row the rewrite finds (e472adb, CX-A; invariant)."""
        rng = random.Random(7)
        bodies = ["송 금을"] + ["".join(rng.choice(SYLLABLES) for _ in range(rng.randint(1, 9))) for _ in range(CORPUS)]
        con = make_db(bodies)
        self.addCleanup(con.close)
        rows = lambda query, made=(): set(run_query(con, build_fts_query(query, made)))  # noqa: E731
        queries = WORDS + [f"{a}{op}{b}" for a in WORDS for b in WORDS for op in (" ", " OR ", " -")]
        queries.append(" ".join(["보냈다"] * 4))       # past MAX_GROUPS: the full pass is given up for the stems
        found = 0
        for q in queries:
            try:
                base = rows(q)
            except QueryError:
                continue
            for expand in (True, False):
                made = {}
                nq = N.rewrite(q, expand, made)
                with self.subTest(q=q, nq=nq):
                    self.assertLessEqual(set(made), {t for _op, _p, t in _split_terms(nq)})
                    self.assertLessEqual(set(made.values()), {t for _op, _p, t in _split_terms(q)})
                    try:
                        wide = rows(nq, made)
                    except QueryError:      # compile_query keeps the typed query
                        continue
                    self.assertLessEqual(base, wide)
                    found += bool(base)
                    loose = N.relax(nq)
                    if loose is not None:
                        self.assertLessEqual(wide, rows(loose, made))
        self.assertGreater(found, len(queries))       # not vacuous: most typed queries find rows
