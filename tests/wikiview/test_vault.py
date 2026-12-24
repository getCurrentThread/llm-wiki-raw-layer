# -*- coding: utf-8 -*-
"""The model of a vault: on generated vaults its links are those lint_structural.lint sees and a reload equals a fresh
load; on the toy vaults, what a page's fields hold. The toy folder itself: refused over a real one, and the ingest
runner agrees with its state.json."""
import hashlib
import io
import os
import random
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.wikiview import fixtures
from wikiview import vault

import engines
import ingest_runner
import lint_structural as lint

FOLDERS = ("", "concepts/", "entities/", "Notes/sub/", ".trash/")
STEMS = ("alpha", "Beta", "회의록", "회의록 규칙", "index", "log", "overview", "v1.2")
FORMS = ("[[{0}]]", "[[{0}|별칭]]", "[[{0}#절]]", "[[{0}.md#절|별칭]]", "[[wiki/{0}]]", "[[ {0} ]]", "`[[{0}]]`",
         "```\n[[{0}]]\n```", "`a\n[[{0}]] b`", "[[{0}\\|칸]]", "[[]] [[#절]] [{0}]")


def forall(check, n):
    """check(random.Random(seed), an empty data folder) for seed 0..n-1; a failure names its seed."""
    for seed in range(n):
        with tempfile.TemporaryDirectory(prefix="llmw-vault-") as folder:
            try:
                check(random.Random(seed), Path(folder))
            except Exception as e:
                e.add_note(f"property case: seed={seed}")
                raise


def text(rnd):
    """A page: frontmatter or none, then links of every form to pages that may exist, some spelled in another case."""
    links = []
    for _ in range(rnd.randrange(6)):
        target = rnd.choice(FOLDERS) + rnd.choice((*STEMS, "nowhere"))
        links.append(rnd.choice(FORMS).format(rnd.choice((target, target.upper(), target.replace("/", "\\")))))
    front = rnd.choice(("", "---\ntype: concept\ntitle: \"제목: `하나`\"\nrelated: [alpha]\n---\n",
                        "---\ntags: [stub]\n---\n"))
    return (front + rnd.choice((" 그리고 ", "\n\n")).join(links)).replace("\n", rnd.choice(("\n", "\r\n", "\r")))


def generate(rnd, wiki):
    """Some of the possible pages, each written; {path: text}."""
    paths = rnd.sample([wiki / f"{folder}{stem}.md" for folder in FOLDERS for stem in STEMS], rnd.randint(1, 9))
    pages = {path: text(rnd) for path in paths}
    for path, content in pages.items():
        fixtures.write(path, content)
    return pages


def ordered(v):
    return [list(v.pages.items()), list(v.names.items()), list(v.inbound.items()), v.version]


class Generated(unittest.TestCase):
    def test_links_are_those_lint_sees(self):
        """For all vaults: lint's broken links, pages without outlinks and index paths are the model's; and for each
        page p, while only p keeps its text, the pages lint does not call orphans are p's links. inbound turns the links
        of all but the aggregate pages around."""
        def check(rnd, data):
            root = data / "second-brain"
            pages = generate(rnd, root / "wiki")
            listed = [rnd.choice(FOLDERS) + rnd.choice(STEMS) for _ in range(3)]
            pages[root / "wiki/index.md"] = "\n".join(f"- [[{target}]]" for target in listed)
            fixtures.write(root / "wiki/index.md", pages[root / "wiki/index.md"])
            v = vault.load("second-brain", data)

            def found(kind):
                return [f for f in lint.lint(root)["findings"] if f["type"] == kind]
            content = {key for key in v.pages if lint.base(key) not in lint.AGGREGATE}
            self.assertEqual({(f["page"], f["brokenTarget"]) for f in found("broken-link")},
                             {(key, lint.norm(target)) for key, p in v.pages.items() for target in p.broken})
            self.assertEqual({f["page"] for f in found("no-outlinks")},
                             {key for key in content if not (v.pages[key].targets or v.pages[key].broken)})
            self.assertEqual({(f["page"], f["detail"]) for f in found("index-path")},
                             {(vault.resolve(v, t), f"index.md names it as [[{t}]]") for t in listed
                              if "/" in t and vault.resolve(v, t) not in (None, lint.norm(t))})
            for path in pages:
                fixtures.write(path, "")
            for key in content:
                p = v.pages[key]
                fixtures.write(p.path, pages[p.path])
                self.assertEqual(content - {f["page"] for f in found("orphan")}, content & set(p.links))
                self.assertEqual(set(p.links), set(p.targets.values()) - {key})
                fixtures.write(p.path, "")
            self.assertEqual(v.inbound, {key: tuple(k for k in v.pages if k in content and key in v.pages[k].links)
                                         for key in v.pages})
        forall(check, 40)

    def test_a_reload_equals_a_fresh_load(self):
        """For all series of edits, adds, deletes and touches: the model made from the one before is the one made from
        nothing, order included; it read the written files only, and it is the same object when none was written."""
        def check(rnd, data):
            wiki, clock = data / "second-brain/wiki", 10 ** 18
            pages, v = generate(rnd, wiki), vault.load("second-brain", data)
            for _ in range(5):
                written = set()
                for path in rnd.sample([*pages, wiki / "concepts/new.md", wiki / "alpha.md"], rnd.randrange(3)):
                    if path in pages and rnd.random() < 0.3:
                        path.unlink()
                        del pages[path]
                        continue
                    pages[path] = pages[path] if path in pages and rnd.random() < 0.3 else text(rnd)
                    fixtures.write(path, pages[path])
                    clock += 10 ** 9            # two writes within one tick of the file system's clock look alike
                    os.utime(path, ns=(clock, clock))
                    written.add(path)
                with mock.patch.object(vault, "_read", wraps=vault._read) as read:
                    new = vault.load("second-brain", data, v)
                self.assertEqual({call.args[0] for call in read.call_args_list},
                                 {path for path in written if ".trash" not in path.parts})
                self.assertEqual(ordered(new), ordered(vault.load("second-brain", data)))
                self.assertIs(vault.load("second-brain", data, new), new)
                self.assertEqual(new.version == v.version, [(p.path, p.sha256) for p in new.pages.values()] ==
                                 [(p.path, p.sha256) for p in v.pages.values()])
                v = new
        forall(check, 40)


class Toy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = fixtures.make(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="llmw-toy-")))
        cls.second, cls.dev = (vault.load(name, cls.data) for name in vault.STATES)

    def test_a_page(self):
        p = self.second.pages["concepts/발표-준비"]
        self.assertEqual((p.type, p.title, p.created, p.updated, p.tags, p.related, p.sources, p.locked),
                         ("concept", "발표 준비", "2026-11-02", "2026-11-20", ("모임", "발표"), ("회의록-작성-규칙",),
                          (fixtures.NOTICE,), ""))
        self.assertEqual(p.links, ("entities/달빛-독서회", "comparisons/노트앱-비교", "sources/독서-모임-공지"))
        self.assertEqual(p.broken, ("발표-평가표", "concepts/질문-모음"))
        self.assertEqual(p.targets["발표-준비"], p.key)          # a link to itself opens, and is no link of the graph
        self.assertEqual(self.second.inbound["sources/독서-모임-공지"], (p.key,))       # not index, not log

    def test_odd_pages(self):
        """CRLF, broken and missing frontmatter, a title with escapes, a name in capitals, a skipped folder."""
        pages = self.second.pages
        crlf = pages["concepts/창문-줄바꿈"]
        data = crlf.path.read_bytes()
        self.assertTrue(b"\r\n" in data and "\r" not in crlf.text)
        self.assertEqual(crlf.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual((crlf.title, crlf.links), ("창문 줄바꿈", ("concepts/간격-반복", "entities/모임방")))
        self.assertEqual(pages["concepts/깨진-머리말"].updated, "2026-11-19")
        self.assertEqual(pages["concepts/간격-반복"].title, 'Spaced repetition: 간격 "반복"')
        self.assertEqual(pages["concepts/간격-반복"].tags, ("study", "a, b"))
        note = pages["notes/loose note"]
        self.assertEqual((note.type, note.title, note.links), ("other", "Loose Note", ("concepts/발표-준비",)))
        self.assertFalse([key for key in pages if "trash" in key])

    def test_what_is_locked_and_the_types(self):
        locked = {key: p.locked for v in (self.second, self.dev) for key, p in v.pages.items() if p.locked}
        self.assertEqual({key for key, why in locked.items() if why == "stub"}, {"entities/달빛-독서회", "entities/전등-도구"})
        self.assertEqual({key for key, why in locked.items() if why == "log"}, {"index", "log"})
        self.assertEqual({key for key, why in locked.items() if why == "schedule"},
                         {key for key in self.second.pages if key.startswith("schedules/")})
        self.assertEqual({p.type for v in (self.second, self.dev) for p in v.pages.values()},
                         {*vault.TYPES.values(), "overview", "other"})

    def test_a_link_in_the_frontmatter_is_none(self):
        with tempfile.TemporaryDirectory() as folder:
            fixtures.write(Path(folder, "dev-brain/wiki/queries/a.md"),
                           "---\ntitle: x\nrelated: [\"[[b]]\"]\n---\n[[gone]]")
            fixtures.write(Path(folder, "dev-brain/wiki/queries/b.md"), "")
            v = vault.load("dev-brain", folder)
            self.assertEqual((v.pages["queries/a"].links, v.pages["queries/a"].broken, v.inbound["queries/b"]),
                             ((), ("gone",), ()))
            self.assertEqual(v.pages["queries/a"].type, "query")        # the folder's

    def test_a_page_that_is_held_open(self):
        """Windows refuses to read a file while it is replaced or held: load() tries again, then keeps the page it has,
        which the next load reads. Without one it raises: a page is not left out in silence."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "dev-brain/wiki/a.md")
            fixtures.write(path, "")
            old = vault.load("dev-brain", folder)
            fixtures.write(path, "[[new]]")
            with mock.patch.object(Path, "open", side_effect=PermissionError):
                self.assertIs(vault.load("dev-brain", folder, old), old)
                with self.assertRaises(PermissionError):
                    vault.load("dev-brain", folder)
            self.assertEqual(vault.load("dev-brain", folder, old).pages["a"].broken, ("new",))
            with mock.patch.object(Path, "open", side_effect=[PermissionError, io.BytesIO(b"[[newer]]")]):
                self.assertEqual(vault.load("dev-brain", folder).pages["a"].broken, ("newer",))

    def test_folders(self):
        roots = [self.data / name / "raw/sources" for name in vault.STATES]
        self.assertEqual((vault.source_roots(self.second), vault.source_roots(self.dev)), (roots, roots[1:]))
        self.assertEqual([v.state for v in (self.second, self.dev)],
                         [self.data / "jobs/ingest", self.data / "jobs/ingest-dev"])
        for name, folder in (("second-brain", self.data / "jobs"), ("jobs", self.data),
                             ("../second-brain", self.data / "jobs")):
            with self.assertRaises(LookupError):
                vault.load(name, folder)

    def test_the_toy_folder(self):
        """It is refused where a vault is, the runner agrees with its state, and the cases other tests need are in."""
        with self.assertRaises(FileExistsError):
            fixtures.make(self.data)
        report, rc = ingest_runner.run(self.second.root, self.second.state, set(), 1, ingest_runner.OVERSIZE, True,
                                       engines.choose(self.second.root))
        self.assertEqual((rc, *(report[k] for k in ("pending_files", "done", "done_without_page"))), (0, 1, 2, 0))
        self.assertEqual(len(report["failed"]), 1)
        self.assertEqual(report["oversize"], {"files": 1, "parts": 2, "parts_done": 1, "files_done": 0})
        own, dev = vault.source_roots(self.second)
        self.assertTrue((dev / fixtures.SESSION).is_file() and not (own / fixtures.SESSION).exists())
        self.assertIn(fixtures.SESSION, self.second.pages["sources/도구-대화"].sources)
        longest = max(re.split(r"^## ", (own / fixtures.CHAT).read_text(encoding="utf-8"), flags=re.M), key=len)
        self.assertGreater(longest.count("\n"), 2000)
        self.assertGreater(self.second.pages["concepts/긴-문서"].text.count("\n\n"), 300)
        kinds = {f["type"] for f in lint.lint(self.second.root)["findings"]}
        self.assertEqual(kinds, {"orphan", "no-outlinks", "broken-link", "bad-frontmatter", "missing-source",
                                 "index-path", "index-duplicate"})


if __name__ == "__main__":
    unittest.main()
