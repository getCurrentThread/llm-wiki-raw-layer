# -*- coding: utf-8 -*-
"""The Markdown that agents read stays true and small: a repository path it names exists, and the texts loaded into
every session keep a byte budget (a rule that does not fit belongs in code, a test or a --help text, not in prose)."""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCS = [p for p in sorted(REPO.rglob("*.md")) if not any(x.startswith(".") for x in p.relative_to(REPO).parts)]
TOP = {p.name for p in REPO.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))}
NAMED = re.compile(r"`((?:[\w.-]+/)+[\w.-]*)`")       # `folder/...`: no placeholder, option or wildcard in it
BUDGET = {"AGENTS.md": 1700, "CLAUDE.md": 100, "tools/agent_templates/rules.md": 3800,
          "tools/agent_templates/_search.md": 6300}       # the sizes the 2026-12 ablation left


class Docs(unittest.TestCase):
    def test_a_repository_path_a_doc_names_exists(self):
        """a backticked path whose first folder is one of the repository's (a data root's paths are not)."""
        gone = [(doc.relative_to(REPO).as_posix(), m.group(1)) for doc in DOCS
                for m in NAMED.finditer(doc.read_text(encoding="utf-8"))
                if m.group(1).split("/")[0] in TOP and not (REPO / m.group(1)).exists()]
        self.assertEqual(gone, [])

    def test_the_always_loaded_texts_keep_their_budget(self):
        for rel, cap in BUDGET.items():
            with self.subTest(rel):
                self.assertLessEqual(len((REPO / rel).read_bytes()), cap, "say it in code, a test or --help instead")
