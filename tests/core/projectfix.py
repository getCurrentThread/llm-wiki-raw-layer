# -*- coding: utf-8 -*-
"""A throwaway project for the tests of selection and the commands: a folder under the temp folder with app folders
written from code, which conf.PROJECT_DIR points at and registry.table() lists (one App row per folder, in name order)
while the project is entered. The registry starts and ends clean (nothing selected), and the app packages it imported
are forgotten on the way out."""
import importlib
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

from rawlayer import conf, registry
from rawlayer.capture import paths, publicout
from tests.core import toyfix as T


def app_files(origins="{}", extra=None):
    """The files of a minimal app (no input, no vocabulary, no reader): ORIGINS as Python source, over the toy app's
    (TOY)."""
    files = {
        "__init__.py": "",
        "origins.py": ("from tests.core.toyapp.origins import ORIGINS as TOY  # noqa: F401\n\n"
                       f"ORIGINS = {origins}\n"),
    }
    files.update(extra or {})
    return files


class Project:
    """with Project({"name": app_files(...), ...}) as proj: proj.dir is the project folder."""

    def __init__(self, apps):
        self.apps = apps

    def write(self, rel, text):
        p = self.dir.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")

    def __enter__(self):
        # resolved, as conf.PROJECT_DIR is
        self.dir = Path(tempfile.mkdtemp(prefix="llmw-proj-", dir=T.TEST_PARENT)).resolve()
        for app, files in self.apps.items():
            for rel, text in files.items():
                self.write(f"{app}/{rel}", text)
        self.settings = types.SimpleNamespace(BASE_DIR=self.dir, HOME_DIR=conf.user_home(self.dir),
                                              IMPL_NAME=paths.IMPL_NAME, DATA_PARENT=T.TEST_PARENT)
        rows = {name: registry.App(name) for name in sorted(self.apps)}
        self._patches = [mock.patch.object(conf, "PROJECT_DIR", self.dir),
                         mock.patch.object(conf, "settings", lambda: self.settings),
                         mock.patch.object(registry, "table", lambda: rows)]
        for p in self._patches:
            p.start()
        self._state = (registry._current, registry._selected, list(sys.path), set(sys.modules))
        registry._current, registry._selected = None, None
        sys.path.insert(0, str(self.dir))
        importlib.invalidate_caches()
        return self

    def __exit__(self, *exc):
        prev, selected, path, modules = self._state
        for p in reversed(self._patches):
            p.stop()
        sys.path[:] = path
        for name in set(sys.modules) - modules:
            if name.split(".")[0] in self.apps:
                del sys.modules[name]
        registry._selected = selected
        if prev is not None:
            registry._install(prev)
        else:
            registry._current = None
            publicout.uninstall()
        T.force_rmtree(self.dir)
        return False
