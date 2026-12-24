# -*- coding: utf-8 -*-
"""The graph of a vault: weights worked out by hand, planted communities found again, the insights of a small graph, the
same answer whatever the hash seed. Its layout, run in node: the same picture each time, no page on another. The pages
found by name, and the names in the picture: cut so that they differ, and none on another; also in node."""
import itertools
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.wikiview import fixtures
from wikiview import graph, vault

REPO = Path(__file__).resolve().parents[2]
VIEW = REPO / "wikiview/static/views/graph.js"
LAYOUT = REPO / "wikiview/static/views/graph-layout.js"


def load(folder, pages):
    """The second-brain of `pages` ({path below wiki/: (type, body, sources)})."""
    for rel, (kind, body, *sources) in pages.items():
        text = fixtures.page(kind, Path(rel).stem, body, sources=sources)
        fixtures.write(Path(folder, "second-brain/wiki", rel), text)
    return vault.load("second-brain", folder)


def cliques(sizes, weight=1.0):
    """The edges of complete graphs of these sizes, each joined to the next by one link."""
    edges, start = [], 0
    for size in sizes:
        edges += [(i, j, weight) for i, j in itertools.combinations(range(start, start + size), 2)]
        start += size
        edges += [(start - 1, start, weight)] if start < sum(sizes) else []
    return edges


class Weights(unittest.TestCase):
    def test_worked_out_by_hand(self):
        with tempfile.TemporaryDirectory() as folder:
            g = graph.graph(load(folder, {
                "index.md": ("overview", "[[a]] [[b]] [[c]] [[d]]"),
                "overview.md": ("overview", "[[d]]"),
                "entities/a.md": ("entity", "[[concepts/b]] [[c|C]] [[a]]", "x.md", "y.md"),
                "concepts/b.md": ("concept", "[[a#h]] [[c]] [[index]]", "y.md", "x.md", "z.md"),
                "concepts/c.md": ("concept", "[[gone]] `[[d]]`", "z.md"),
                "notes/d.md": ("worklog", "[[a]]", "w.md")}))
        self.assertEqual([(n["key"], n["degree"]) for n in g["nodes"]],
                         [("concepts/b", 2), ("concepts/c", 2), ("entities/a", 3), ("notes/d", 1)])
        b, c, a, d = range(4)
        one = 1.5 / math.log(2)                         # one common neighbour, which has 2 links
        self.assertEqual(g["edges"], [
            [b, c, round(3 + 4 + 1.5 / math.log(3) + 0.8, 3)],
            [b, a, round(3 * 2 + 4 * 2 + one + 1.2, 3)],
            [c, a, round(3 + one + 1.2, 3)],
            [a, d, 3 + 0.5]])

    def test_affinity(self):
        """Every pair of types, in both orders."""
        for kinds, value in {"entity concept": 1.2, "concept synthesis": 1.2, "entity entity": 0.8,
                             "concept concept": 0.8, "synthesis synthesis": 0.8, "entity query": 0.8,
                             "source query": 0.8, "source source": 0.5, "query query": 0.5, "entity source": 1.0,
                             "query synthesis": 1.0, "schedule schedule": 0.5, "concept worklog": 0.5}.items():
            a, b = kinds.split()
            self.assertEqual((graph.affinity(a, b), graph.affinity(b, a)), (value, value), kinds)


class Communities(unittest.TestCase):
    def test_planted_ones_are_found(self):
        """Cliques in a row, their nodes renumbered at random, are the communities, the largest first."""
        for seed in range(20):
            rnd = random.Random(seed)
            sizes = rnd.sample(range(4, 12), 5)
            names = rnd.sample(range(sum(sizes)), sum(sizes))
            edges = [(*sorted((names[i], names[j])), w) for i, j, w in cliques(sizes, rnd.uniform(0.1, 30))]
            rnd.shuffle(edges)
            found = graph.communities(sum(sizes), edges)
            start = 0
            for size in sizes:
                self.assertEqual({found[names[i]] for i in range(start, start + size)},
                                 {sorted(sizes, reverse=True).index(size)}, seed)
                start += size

    def test_loose_ones_are_found(self):
        """Half of the pairs inside a group are linked and one in a hundred between two: resolution 2 splits these."""
        for seed in range(25):
            rnd = random.Random(seed)
            sizes = [rnd.randint(14, 22) for _ in range(5)]
            group = rnd.sample(range(5), sum(sizes), counts=sizes)
            edges = [(i, j, 1.0) for i, j in itertools.combinations(range(len(group)), 2)
                     if rnd.random() < (0.5 if group[i] == group[j] else 0.01)]
            found = graph.communities(len(group), edges)
            self.assertEqual((len(set(zip(group, found))), len(set(found))), (5, 5), seed)

    def test_weight_decides(self):
        """A square falls into the pairs its heavy sides join, and equal ones keep the order of their first nodes."""
        self.assertEqual(graph.communities(4, [(0, 1, 1), (1, 2, 9), (2, 3, 1), (0, 3, 9)]), [0, 1, 1, 0])
        self.assertEqual(graph.communities(3, []), [0, 1, 2])
        self.assertEqual(graph.communities(0, []), [])

    def test_any_graph(self):
        """The communities are numbered by size, hang together, and have at least the modularity of single nodes."""
        for seed in range(60):
            rnd = random.Random(seed)
            n = rnd.randint(2, 40)
            pairs = rnd.sample(list(itertools.combinations(range(n), 2)), min(rnd.randint(1, 80), math.comb(n, 2)))
            edges = [(i, j, round(rnd.uniform(3.5, 30), 3)) for i, j in sorted(pairs)]
            found = graph.communities(n, edges)
            sizes = [found.count(c) for c in range(max(found) + 1)]
            self.assertEqual(sizes, sorted(sizes, reverse=True), seed)
            for c in range(len(sizes)):
                left = {i for i in range(n) if found[i] == c}
                reached = {min(left)}
                while more := {k for i, j, _ in edges for k in (i, j)
                               if {i, j} <= left and {i, j} & reached} - reached:
                    reached |= more
                self.assertEqual(reached, left, seed)

            def modularity(of):
                total = 2 * sum(w for *_, w in edges)
                strength = [sum(w for i, j, w in edges if k in (i, j)) for k in range(n)]
                return sum(2 * w for i, j, w in edges if of[i] == of[j]) / total - sum(
                    sum(s for k, s in enumerate(strength) if of[k] == c) ** 2 for c in set(of)) / total ** 2
            self.assertGreaterEqual(modularity(found), modularity(range(n)) - 1e-9, seed)


class Insights(unittest.TestCase):
    @staticmethod
    def nodes(*rows):
        return [{"type": kind, "degree": degree, "community": c, "hub": hub} for kind, degree, c, hub in rows]

    def test_surprising(self):
        nodes = self.nodes(("concept", 8, 0, False), ("source", 2, 1, False), ("entity", 4, 0, False),
                           ("concept", 3, 0, False), ("entity", 20, 1, True), ("schedule", 9, 1, False),
                           ("query", 1, 0, False), ("worklog", 4, 1, False))
        edges = [[0, 1, 5], [0, 2, 9], [0, 3, 9], [1, 3, 4], [0, 4, 9], [0, 5, 9], [2, 6, 7], [3, 7, 8], [0, 6, 6]]
        self.assertEqual(graph.insights(nodes, edges)["surprising"], [{"kind": "surprising", **link} for link in (
            {"pages": [0, 1], "score": 7, "reasons": ["community", "types", "degree"]},
            {"pages": [1, 3], "score": 5, "reasons": ["community", "types"]},
            {"pages": [3, 7], "score": 4, "reasons": ["community", "types"]},
            {"pages": [2, 6], "score": 4, "reasons": ["types", "degree"]},         # 4 is half of 8: the hub's 20 is not
            {"pages": [0, 6], "score": 3, "reasons": ["types", "degree"]})])

    def test_gaps(self):
        """Isolated pages in one entry, sparse communities, then 3 bridges at most, 8 in all; no hub, no schedule."""
        rows, edges = [], []
        for c in range(9):                                  # nine chains of three pages: 4/3 links each
            first = len(rows)
            rows += [("concept", 2, c, False)] * 3
            edges += [[first, first + 1, 1], [first + 1, first + 2, 1]]
        dense = len(rows)
        rows += [("entity", 5, 9, False)] * 3               # a triangle
        edges += [[dense, dense + 1, 1], [dense, dense + 2, 1], [dense + 1, dense + 2, 1]]
        for i, others in ((0, 3), (1, 4), (2, 2)):
            edges += [[3 * c, dense + i, 1] for c in range(others)]
        rows += [("entity", 1, 10, False), ("synthesis", 1, 10, True), ("schedule", 0, 11, False),
                 ("query", 0, 12, False)]
        gaps = graph.insights(self.nodes(*rows), edges)["gaps"]
        self.assertEqual(gaps, [
            {"kind": "isolated", "pages": [dense + 3, dense + 6]},
            *({"kind": "sparse", "pages": [3 * c, 3 * c + 1, 3 * c + 2]} for c in range(4)),
            {"kind": "bridge", "pages": [dense + 1], "communities": 5},
            {"kind": "bridge", "pages": [dense], "communities": 4},
            {"kind": "bridge", "pages": [dense + 2], "communities": 3}])

    def test_nothing_to_say(self):
        """A community of 2 pages with one link is not sparse, nor is a triangle; a page that reaches 2 communities is
        no bridge; a link that scores 2 does not surprise."""
        nodes = self.nodes(("concept", 3, 0, False), ("source", 3, 0, False), ("synthesis", 9, 1, True),
                           *[("entity", 3, 2, False)] * 3)
        edges = [[0, 1, 5], [0, 2, 5], [3, 4, 5], [3, 5, 5], [4, 5, 5]]
        self.assertEqual(graph.insights(nodes, edges), {"surprising": [], "gaps": []})
        self.assertEqual(graph.insights([], []), {"surprising": [], "gaps": []})


class Toy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = fixtures.make(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="llmw-graph-")))
        cls.vault = vault.load("second-brain", cls.data)
        cls.graph = graph.graph(cls.vault)

    def test_the_answer(self):
        """Nodes are the pages but index, log and overview; an edge is a pair of pages one of which links the other,
        also by its path; communities and their labels are those of the nodes."""
        g, pages = self.graph, self.vault.pages
        keys = [node["key"] for node in g["nodes"]]
        self.assertEqual(keys, [key for key in pages if key not in ("index", "log", "overview")])
        linked = {tuple(sorted((a, b))) for a in keys for b in pages[a].links if b in keys}
        self.assertEqual({tuple(sorted((keys[i], keys[j]))) for i, j, _ in g["edges"]}, linked)
        self.assertEqual(len(g["edges"]), len(linked))
        self.assertIn(("concepts/발표-준비", "sources/독서-모임-공지"), linked)         # [[sources/독서-모임-공지]]
        for i, node in enumerate(g["nodes"]):
            self.assertEqual(node["degree"], sum(i in edge[:2] for edge in g["edges"]))
        for c, community in enumerate(g["communities"]):
            members = [node for node in g["nodes"] if node["community"] == c]
            top = max(node["degree"] for node in members)
            self.assertEqual(community, {
                "id": c, "size": len(members),
                "label": next(node["title"] for node in members if node["degree"] == top)})

    def test_hubs_are_those_of_hub_sync(self):
        """The schedule page with the tag `hub` is none."""
        try:
            import hub_sync
        except ImportError:
            self.skipTest("hub_sync.py needs PyYAML")
        wiki = hub_sync.Wiki(self.vault.root, hub_sync.DEFAULT_CONFIG)
        hubs = {node["key"] for node in self.graph["nodes"] if node["hub"]}
        self.assertEqual(hubs, wiki.hubs)
        self.assertEqual(hubs, {"synthesis/독서-모임-허브"})

    def test_the_same_in_every_process(self):
        code = ("import json, sys; from wikiview import graph, vault; "
                "print(json.dumps(graph.graph(vault.load('second-brain', sys.argv[1]))))")
        for seed in "1", "2":
            done = subprocess.run([sys.executable, "-s", "-B", "-c", code, str(self.data)], cwd=REPO, check=True,
                                  capture_output=True, env={**os.environ, "PYTHONHASHSEED": seed})
            self.assertEqual(json.loads(done.stdout), self.graph)

    def test_the_route(self):
        """The graph is computed again only for another version of the vault."""
        handler = graph.ROUTES["GET", "/api/graph"]
        site = SimpleNamespace(vault=lambda name: vault.load(name, self.data))
        with mock.patch.object(graph, "_made", {}), mock.patch.object(graph, "graph", wraps=graph.graph) as made:
            for name, calls in (("second-brain", 1), ("second-brain", 1), ("dev-brain", 2), ("second-brain", 2)):
                status, answer = handler(site, {"vault": name}, None)
                self.assertEqual((status, made.call_count), (200, calls))
            self.assertEqual(answer, self.graph)
            site.vault = lambda name: self.vault._replace(version="another")
            handler(site, {"vault": "second-brain"}, None)
            self.assertEqual(made.call_count, 3)
        site.vault = lambda name: vault.load(name, self.data)
        with self.assertRaises(LookupError):
            handler(site, {}, None)


@unittest.skipUnless(shutil.which("node"), "node lays the graph out")
class Layout(unittest.TestCase):
    CODE = ("const { layout } = await import(process.argv[1]); let text = ''; for await (const part of process.stdin) "
            "text += part; console.log(JSON.stringify(JSON.parse(text).map((graph) => [...layout(graph)])))")

    def places(self, *graphs, size=1):
        """[[(x, y) of each page] for each graph], a graph being (number of pages, links, the pages that are off)."""
        data = [{"keys": [f"concepts/쪽-{i}" for i in range(n)], "radii": [size * (4 + i % 7) for i in range(n)],
                 "edges": [[*pair, 5] for pair in links], "on": [i not in off for i in range(n)]}
                for n, links, off in graphs]
        done = subprocess.run([shutil.which("node"), "--input-type=module", "-e", self.CODE, LAYOUT.as_uri()],
                              input=json.dumps(data).encode(), capture_output=True, check=True)
        return [list(itertools.batched(flat, 2)) for flat in json.loads(done.stdout)]

    def test_a_picture(self):
        """The same graph gives the same picture; no page covers another; linked ones are near; the parts stay near."""
        pairs = [(i, j) for i, j, _ in cliques([12] * 8)]
        one, two, other = self.places((100, pairs, ()), (100, pairs, ()), (100, pairs[:-9], ()))
        self.assertEqual(one, two)
        self.assertNotEqual(one, other)
        far = {(i, j): math.dist(one[i], one[j]) for i, j in itertools.combinations(range(100), 2)}
        self.assertEqual([pair for pair, d in far.items() if d < 4 + pair[0] % 7 + 4 + pair[1] % 7], [])
        self.assertLess(sum(far[pair] for pair in pairs) / len(pairs), 0.4 * sum(far.values()) / len(far))
        self.assertLess(max(far.values()), 1500)

    def test_large_pages(self):
        """Circles that their links pull together stay apart."""
        pairs = list(itertools.combinations(range(60), 2))
        [at] = self.places((60, pairs, ()), size=3)
        self.assertEqual([(i, j) for i, j in pairs if math.dist(at[i], at[j]) < 3 * (8 + i % 7 + j % 7)], [])

    def test_a_page_that_is_off(self):
        """It moves no other, and stands beside its neighbours."""
        pairs = [(i, j) for i, j, _ in cliques([10, 10])]
        without, off, alone = self.places((20, pairs, ()), (21, [*pairs, (3, 20), (4, 20)], (20,)), (21, pairs, (20,)))
        self.assertEqual(without, off[:20])
        middle = [(a + b) / 2 for a, b in zip(off[3], off[4])]
        self.assertLess(math.dist(off[20], middle), 41)
        self.assertLess(math.dist(alone[20], (0, 0)), 41)

    def test_small_graphs(self):
        empty, one, two, off = self.places((0, (), ()), (1, (), ()), (2, [(0, 1)], ()), (2, [(0, 1)], (0, 1)))
        self.assertEqual(empty, [])
        self.assertTrue(all(math.isfinite(v) for place in (*one, *two, *off) for v in place))


@unittest.skipUnless(shutil.which("node"), "node finds the pages")
class ByName(unittest.TestCase):
    CODE = ("const { matches } = await import(process.argv[1]); let text = ''; for await (const part of process.stdin) "
            "text += part; const [nodes, typed] = JSON.parse(text); "
            "console.log(JSON.stringify(typed.map((words) => matches(nodes, words).map((i) => nodes[i].title))))")

    def check_found(self, pages, expected):
        """pages: {title: number of links}; expected: {what is typed: the titles found, the best first}."""
        nodes = [{"title": title, "degree": degree} for title, degree in pages.items()]
        done = subprocess.run([shutil.which("node"), "--input-type=module", "-e", self.CODE, VIEW.as_uri()],
                              input=json.dumps([nodes, list(expected)]).encode(), capture_output=True, check=True)
        self.assertEqual(dict(zip(expected, json.loads(done.stdout))), expected)

    def test_the_best_first(self):
        """The title, its beginning, that of a word, any place; the number of links decides among equals only."""
        self.check_found({"재발표": 90, "내 발표": 8, "모임 (발표)": 9, "발표 준비": 1, "발표회": 2, "발표": 0, "회의": 99}, {
            "발표": ["발표", "발표회", "발표 준비", "모임 (발표)", "내 발표", "재발표"], "발표문": []})

    def test_every_word_in_any_order_and_case(self):
        self.check_found({"Kafka 운영 메모": 1, "Apache Kafka": 5, "운영 회의": 9}, {
            "kafka": ["Kafka 운영 메모", "Apache Kafka"], "메모 KAFKA": ["Kafka 운영 메모"], " 운영  회의 ": ["운영 회의"],
            "회의 kafka": []})

    def test_spaces(self):
        """They vary beside Korean letters; between others they part words: "ai" is not in "Kafka intro"."""
        self.check_found({"발표 준비": 1, "내 발표준비": 2, "AI 발표": 3, "Kafka intro": 4}, {
            "발표준비": ["발표 준비", "내 발표준비"], "발표 준비": ["발표 준비", "내 발표준비"], "ai발표": ["AI 발표"],
            "ai": ["AI 발표"]})

    def test_signs_and_forms_of_letters(self):
        """No sign has a meaning of its own; a title from a Mac may hold its syllables in parts."""
        self.check_found({"C++ (메모)": 1, "a.b": 2, "acb": 3, unicodedata.normalize("NFD", "정리"): 4}, {
            "c++": ["C++ (메모)"], "(메": ["C++ (메모)"], "a.b": ["a.b"], "정리": [unicodedata.normalize("NFD", "정리")]})


@unittest.skipUnless(shutil.which("node"), "node names the pages")
class Names(unittest.TestCase):
    CODE = ("const { cut, stand } = await import(process.argv[1]); let text = ''; for await (const part of "
            "process.stdin) text += part; const data = JSON.parse(text); console.log(JSON.stringify(%s))")
    STAND = ("[...stand(data.x.map((_, i) => i), { ...data, width: (i) => data.width[i], gap: () => 4, "
             "may: (i) => data.may[i], last: new Map(data.last), stays: (i) => data.stays, "
             "seen: (box) => box.right < data.wide })].map(([i, { side, left, top }]) => [i, side, left, top])")

    def run_node(self, code, data):
        done = subprocess.run([shutil.which("node"), "--input-type=module", "-e", self.CODE % code, VIEW.as_uri()],
                              input=json.dumps(data).encode(), capture_output=True, check=True)
        return json.loads(done.stdout)

    def stand(self, discs, width, may, last=(), stays=False, wide=1e9):
        """{page: (side, its name's left, top, right, bottom)}, a name being 16 high."""
        x, y, r = zip(*discs)
        found = self.run_node(self.STAND, {"x": x, "y": y, "r": r, "width": width, "may": may, "last": last,
                                           "stays": stays, "wide": wide})
        return {i: (side, x[i] + left, y[i] + top, x[i] + left + width[i], y[i] + top + 16)
                for i, side, left, top in found}

    def test_cut(self):
        """A long title loses its end. Titles that begin alike keep the word in which they differ."""
        titles = {
            "짧은 제목": "짧은 제목",
            "a title of exactly 24 ch": "a title of exactly 24 ch",
            "a long title that no other page shares": "a long title that no ot…",
            "프로젝트 알파 주간 회의록 2026-03-01 정리 및 후속 조치": "프로젝트 알파 주…2026-03-01 정리…",
            "프로젝트 알파 주간 회의록 2026-03-08 정리 및 후속 조치": "프로젝트 알파 주…2026-03-08 정리…",
            "Source: research-do-2026-04-08-topic-alpha": "Source: r…08-topic-alpha",
            "Source: research-do-2026-04-08-topic-beta": "Source: re…08-topic-beta",
            "Source: research-do-2026-04-09-topic-beta": "Source: re…09-topic-beta",
            "abcdefghijklmnopqrstuvwxyz0123456789": "abcdefghijklmnopqrstuvw…",
            "abcdefghijklmnopqrstuvwxyz0123456789 2": "abcdefghijklmnopqrstu… 2"}
        self.assertEqual(self.run_node("cut(data, 24)", list(titles)), list(titles.values()))

    def test_cut_leaves_letters_whole(self):
        """A pictograph has two code units; two of one block part between them."""
        short = self.run_node("cut(data, 24)", ["a" * 30 + "\U0001f4d5", "a" * 30 + "\U0001f4d6", "b" * 22 + "\U0001f4d5" * 9,
                                                "c" * 22 + "\U0001f4d5 one", "c" * 22 + "\U0001f916 two"])
        self.assertEqual([name[name.index("…") - 1:] for name in short],
                         ["a…\U0001f4d5", "a…\U0001f4d6", "b…", "c…\U0001f4d5 one", "c…\U0001f916 two"])

    def test_cut_names_differ(self):
        """Rooms by month and sessions by date, the date at the end or in the middle: no two names are the same."""
        titles = [f"아주 긴 이름을 가진 단체 대화방의 기록 {year}-{month:02d}" for year in (2025, 2026) for month in range(1, 13)]
        titles += [f"Weekly planning meeting, session 2026-{month:02d}-{day:02d}{end}"
                   for month in (10, 11) for day in range(1, 29) for end in ("", " and what was decided there")]
        short = self.run_node("cut(data, 24)", titles)
        self.assertEqual(len(set(short)), len(titles))
        self.assertLessEqual(max(map(len, short)), 24)
        self.assertTrue(all(name.startswith(title[:8]) for name, title in zip(short, titles)))

    def test_names_stand_clear(self):
        """No name lies on another or on a disc of another page; most find a place."""
        rnd = random.Random(3)
        discs = [(rnd.uniform(0, 1200), rnd.uniform(0, 800), rnd.choice((3, 6, 9, 45))) for _ in range(120)]
        names = self.stand(discs, [rnd.uniform(30, 150) for _ in discs], [0] * len(discs))
        self.assertGreater(len(names), 80)
        for (_, *a), (_, *b) in itertools.combinations(names.values(), 2):
            self.assertFalse(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3], (a, b))
        for i, (_, left, top, right, bottom) in names.items():
            for j, (x, y, r) in enumerate(discs):
                near = math.dist((x, y), (min(max(x, left), right), min(max(y, top + 1), bottom - 1)))
                self.assertTrue(i == j or near >= r - 1e-6, (i, j))

    def test_a_page_in_a_crowd(self):
        """It has a name only if that may cover discs."""
        ring = [(600 + 20 * a, 400 + 20 * b, 9) for a in range(-6, 7) for b in range(-2, 3) if a or b]
        discs, width = [(600, 400, 9), *ring], [80] + [900] * len(ring)
        self.assertNotIn(0, self.stand(discs, width, [0] * len(discs)))
        self.assertIn(0, self.stand(discs, width, [100] + [0] * len(ring)))

    def test_a_name_keeps_its_side(self):
        """A new one stands on the right, one that had another side stays there. At the edge of the view it goes where
        all of it is seen, unless it has to stay."""
        def side(*last, **more):
            return self.stand([(600, 400, 9)], [80], [0], [(0, one) for one in last], **more)[0][0]
        self.assertEqual((side(), side(3), side(0, stays=True, wide=650)), (0, 3, 0))
        self.assertEqual((side(wide=650), side(0, wide=650)), (1, 1))


if __name__ == "__main__":
    unittest.main()
