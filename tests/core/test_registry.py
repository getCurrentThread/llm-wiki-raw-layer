# -*- coding: utf-8 -*-
"""The app registry (rawlayer.registry): what it refuses at load (the app contract), on fake apps built in sys.modules."""
import sys
import types
import unittest

from rawlayer import registry
from rawlayer.capture.config import InputSet
from rawlayer.capture.origins import Origin
from rawlayer.registry import App, Option, RegistryError
from tests.core.toyapp import search as toy


def _origin(name, **attrs):
    attrs.setdefault("kinds", frozenset({"item"}))
    return type("O_" + name, (Origin,), dict(name=name, **attrs))


class TestRefusals(unittest.TestCase):
    """The app contract, checked when the registry loads."""

    def setUp(self):
        self.names = []
        self.addCleanup(lambda: [sys.modules.pop(k, None) for k in self.names])

    def fake(self, name, label=None, origins=(), source_keys=(), options=(), words=(), search=None, config=True,
             resolve=None, wiki=None, archive=None, inputs=True):
        """Apps as modules in sys.modules (no files) -> the package name to install."""
        pkg = "fakeapps_" + name
        apps = types.ModuleType(pkg + ".apps")
        if config:
            apps.APP = App(label or name, source_keys=tuple(source_keys), options=tuple(options), wiki=wiki,
                           archive=archive)
        mod = types.SimpleNamespace(ORIGINS=tuple(origins), WORDS=tuple(words), PATTERNS=())
        if inputs:
            mod.resolve = resolve or (lambda cfg: {})
        mods = {pkg: types.ModuleType(pkg), pkg + ".apps": apps, pkg + ".origins": mod}
        if search is not None:
            mods[pkg + ".search"] = search
        sys.modules.update(mods)
        self.names.extend(mods)
        return pkg

    def test_refused(self):
        f, o = self.fake, _origin("toy_x")
        state = (("t", "CREATE TABLE IF NOT EXISTS t(a);"),), (("t", "CREATE TABLE IF NOT EXISTS t(b);"),)
        cases = {
            "no APP": lambda: [f("none", config=False)],
            "a label twice": lambda: [f("dup1", label="same"), f("dup2", label="same")],
            "an origin twice": lambda: [f("o1", origins=[o]), f("o2", origins=[o])],
            "an origin name's shape": lambda: [f("badname", origins=[_origin("Toy-x")])],
            "not an Origin": lambda: [f("notorigin", origins=[type("NotOrigin", (), {"name": "toy_y"})])],
            "day_kinds outside kinds": lambda: [f("days", origins=[_origin("toy_d", day_kinds=frozenset({"other"}))])],
            "a core complete_status": lambda: [f("complete", origins=[_origin("toy_c", complete_status="clean")])],
            "an own run()": lambda: [f("run", origins=[_origin("toy_r", run=lambda self, ctx: None)])],
            "a source key twice": lambda: [f("sk1", source_keys=["k"]), f("sk2", source_keys=["k"])],
            "a core key as option": lambda: [f("opcore", options=[Option("data_root", None, str)])],
            "a wiki key taken": lambda: [f("wka", options=[Option("w_wiki_since", "", str)], wiki=("w", "chat"))],
            "a wiki prefix twice": lambda: [f("wkb", wiki=("w", "chat")), f("wkc", wiki=("w", "mail"))],
            "a wiki layout": lambda: [f("wkd", wiki=("w", "web"))],
            "an archive key taken": lambda: [f("arc1", archive="ar", inputs=False), f("arc2", archive="ar", inputs=False)],
            "a search without APP": lambda: [f("srch", search=types.SimpleNamespace())],
            "a search APP named otherwise": lambda: [f("srapp", search=types.SimpleNamespace(APP=dict(toy.APP, name="other")))],
            "a search APP without a key": lambda: [f("srkey", search=types.SimpleNamespace(
                APP={k: v for k, v in dict(toy.APP, name="srkey").items() if k != "hit"}))],
            "a search APP without an origin": lambda: [f("srorig", search=types.SimpleNamespace(
                APP={k: v for k, v in dict(toy.APP, name="srorig").items() if k != "origins"}))],
            "a search hook not callable": lambda: [f("srhook", search=types.SimpleNamespace(
                APP=dict(toy.APP, name="srhook", fold="fold")))],
            "a vocabulary word's shape": lambda: [f("words", words=["two words"])],
            "one state table, two DDLs": lambda: [f("tab", origins=[_origin("toy_t", state_tables=state[0]),
                                                                    _origin("toy_u", state_tables=state[1])])],
            "a core state table": lambda: [f("core", origins=[_origin("toy_v", state_tables=(("heads", "x"),))])],
        }
        for why, names in cases.items():
            with self.subTest(why), self.assertRaises(RegistryError):
                registry.load(names())
        a, b = f("in1", resolve=lambda cfg: {"toy_root": "x"}), f("in2", resolve=lambda cfg: {"toy_root": "y"})
        with registry.use([a, b]), self.assertRaises(RegistryError):      # an input attribute claimed twice
            InputSet(None)
