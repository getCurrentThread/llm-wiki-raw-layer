# -*- coding: utf-8 -*-
"""The framework (rawlayer/) stays source-agnostic: no origin, source or app name in its code; the project's
apps keep the app contract."""
import importlib
import ast
import re
import subprocess
import sys
import unittest
from pathlib import Path

from tests.core.toyfix import REPO, py_files

SOURCE_WORDS = re.compile(r"kakao|edb|mm_archive|merged_out|live_out|backup_decrypted|decrypted_live|mattermost|"
                          r"mattertok|kakatok|chatlog|keystore|mm:|gmail|\b(?:cc|dc|gm|nt)_(?:archive|sync|wiki)", re.I)


def source_words_in(path):
    """(file, line) of every name or non-docstring string literal that holds a source word (docstrings and comments
    may cite history). A file outside the project is named with '..' parts (walk_up)."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
            ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    hits = []
    for node in ast.walk(tree):
        vals = [getattr(node, a, None) for a in ("id", "attr", "name", "arg", "asname", "module")]
        if isinstance(node, ast.Constant) and id(node) not in docs:
            vals.append(node.value)
        hits += [(str(Path(path).relative_to(REPO, walk_up=True)), getattr(node, "lineno", 0))
                 for v in vals if isinstance(v, str) and SOURCE_WORDS.search(v)]
    return hits


class TestSourceAgnosticCore(unittest.TestCase):
    def test_no_source_names_in_the_framework_nor_in_the_core_tests(self):
        """tests/core travels with the framework into every project: it tests the core on the toy app alone."""
        for top in ("rawlayer", "tests/core"):
            with self.subTest(top):
                files = [f for f in py_files(REPO / top) if f != Path(__file__).resolve()]
                self.assertTrue(files)
                self.assertEqual([h for f in files for h in source_words_in(f)], [])


class TestProjectApps(unittest.TestCase):
    """This project's apps (whatever discover() finds next to manage.py; none is a project too)."""

    def test_check_passes(self):
        """manage.py check: every app keeps the app contract, none collides with another, the core is the listed
        one. Run as the operator runs it, in a process of its own."""
        from rawlayer import registry  # noqa: PLC0415
        p = subprocess.run([sys.executable, "-s", "-B", REPO / "manage.py", "check"], cwd=REPO,
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        for app in registry.discover():
            self.assertIn(f"{app}: origins=", p.stdout)

    def test_every_app_has_the_same_modules(self):
        from rawlayer import registry  # noqa: PLC0415
        for name in registry.discover():
            with self.subTest(app=name):
                self.assertTrue(all((REPO / name / m).is_file() for m in ("__init__.py", "origins.py", "tests/__init__.py")))
                self.assertFalse([m for m in ("inputs", "vocab", "keys") if (REPO / name / (m + ".py")).exists()])   # in origins.py
                app = registry.app_registry(name).apps[0]       # loaded on its own, never installed here
                self.assertEqual((app.name, app.label, bool(app.origins), callable(app.inputs.resolve)), (name, name, True, True))
                if not hasattr(importlib.import_module(name + ".origins"), "resolve"):
                    self.assertTrue(app.archive, "without resolve() in origins.py the app declares its archive")
