# -*- coding: utf-8 -*-
"""The project's apps (config/apps.py: one App row each) and the app a process works on.

One app owns one ledger, so a process works on ONE app: every command that opens a data root calls select(app)
before anything reads the app's code, and select() refuses a second app. select() imports the app's origins.py
(ORIGINS, in processing and commit order: {name: Policy} of the capture core, rawlayer/core/capture.py, or a tuple of
the old engine's Origin classes; optionally resolve(cfg) -> {InputSet attribute: Path}, WORDS and PATTERNS,
the strings its readers put in manifests and console lines) and its search.py if it has one. get() and the
functions after it answer for the selected app. load() also builds several apps together: check's collision test
and the core tests' toy apps (use()). Looked up at call time, never bound at import, so tests can swap the apps."""
import importlib
import os
import re
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, NamedTuple

from . import conf

CORE_STATUSES = ("ok", "skipped", "suspect", "unstable", "error", "missing")
CORE_TABLES = ("meta", "heads")
CORE_CONFIG_KEYS = ("v", "impl", "data_root", "sources")
_ORIGIN = re.compile(r"^[a-z_]{1,40}$")      # a ledger path segment (ledger._SEG_PATH) and a public word
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


class RegistryError(Exception):
    """An app breaks the app contract, or a process asks for a second app."""


class Option(NamedTuple):
    """A top-level config.json key an app reads. `check(value)` returns the value to keep, or raises ValueError
    (the config is refused, exit 2). The value lands on Config as attribute `attr` (default: the key)."""
    key: str
    default: object
    check: Callable
    attr: str = None


def text(value):
    """An Option check: a string."""
    if not isinstance(value, str):
        raise ValueError("text")
    return value


def identifiers(value):
    """An Option check: a list of non-empty strings."""
    if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
        raise ValueError("identifier list")
    return value


def _nothing(*args, **kwargs):
    return []


class App(NamedTuple):
    """An app: its row (label .. task_checks) and, once load_app() has imported its code, origins .. search.

    archive: a prefix p, the app reads an archive folder its own fetch step keeps: the source key `<p>_archive` goes
    before source_keys, and unless origins.py has resolve(), it is the one input (attribute `<p>_archive`).
    wiki: (config key prefix or None, layout "chat" | "mail" | "page"), the index can be exported to the wiki vault
    (`manage.py collect`, rawlayer/collect.py); a prefix adds its <prefix>_wiki_* keys to options.
    schedule: {"task", "start", "every_hours", "limit_hours", "description"} (rawlayer/schedule.py).
    setup_defaults(cfg, note): fills the machine's own defaults into the config setup is about to write; only key
    names reach note. setup_provision(cfg, note, restart_client, scan, root) -> attention strings: what only the app
    can derive after setup wrote the config. task_checks(cfg) -> problems that make cfg unfit for the scheduled task.
    name: the package when it is not the label (the core tests' toy apps)."""
    label: str
    archive: str = None
    source_keys: tuple = ()
    options: tuple = ()
    wiki: tuple = None
    schedule: dict = None
    setup_defaults: Callable = _nothing
    setup_provision: Callable = _nothing
    task_checks: Callable = _nothing
    name: str = None
    origins: tuple = ()
    inputs: object = None
    words: tuple = ()
    patterns: tuple = ()
    search: object = None


class Installed(NamedTuple):
    """The apps a process works on (one; several only for check's collision test and the core tests), and what the
    core reads of them."""
    names: tuple
    apps: tuple
    origins: tuple
    by_name: dict
    origin_order: tuple
    statuses: tuple
    state_tables: tuple
    source_keys: tuple
    options: tuple
    search: dict
    words: frozenset
    patterns: tuple


def table():
    """{label: App} of config/apps.py, in its order."""
    on_path()
    from config import apps  # noqa: PLC0415 -- the rows import appkit, which imports the core
    return apps.APPS


def discover():
    """The apps' labels in config/apps.py's order (the name is the old one; nothing is discovered)."""
    return list(table())


def default_config(app):
    """<DATA_PARENT>/raw/<app>/config.json (a Path): where an app's machine config sits by convention (next to its
    ledger, in the data root paths.data_root names)."""
    from .capture import paths  # noqa: PLC0415
    return paths.data_root(app) / "config.json"


def on_path():
    """Put the project folder on sys.path (first) when it is not there: the apps are its top-level packages. manage.py
    has it there already (the script's folder); a test or a `python -c` child may not."""
    project = str(conf.PROJECT_DIR)             # sys.path holds strings
    if project not in sys.path and os.path.realpath(project) not in map(os.path.realpath, sys.path):
        sys.path.insert(0, project)


def _optional(module):
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as e:
        if e.name == module:
            return None
        raise


def _archive_inputs(prefix):
    """The inputs of an app whose origins.py has no resolve(): none, or the archive `<prefix>_archive`, the config's
    "sources" path."""
    key = f"{prefix}_archive"
    return types.SimpleNamespace(resolve=lambda cfg: {} if prefix is None else {key: Path(cfg.sources[key])})


def row(name):
    """The App of `name`: its row in config/apps.py, or the APP of the package's apps.py (the core tests' toy apps)."""
    rows = table()
    if name in rows:
        return rows[name]
    app = getattr(importlib.import_module(name + ".apps"), "APP", None)
    if not isinstance(app, App):
        raise RegistryError(f"{name}.apps defines no APP")
    return app._replace(name=name)


def load_app(app):
    """The App with its code imported: ORIGINS as instances, its inputs, vocabulary and search module."""
    name = app.name or app.label
    options = tuple(app.options)
    if app.wiki is not None:
        from . import collect  # noqa: PLC0415 -- collect reads the registry
        options += collect.options(app.wiki)
    origins = importlib.import_module(name + ".origins")
    decl = origins.ORIGINS
    return app._replace(
        name=name, options=options,
        source_keys=((f"{app.archive}_archive",) if app.archive is not None else ()) + tuple(app.source_keys),
        # coexistence: a tuple of Origin classes is the old engine's shape; it goes when the last app moves
        origins=dict(decl) if isinstance(decl, dict) else tuple(cls() for cls in decl),
        inputs=origins if hasattr(origins, "resolve") else _archive_inputs(app.archive),
        words=tuple(getattr(origins, "WORDS", ())), patterns=tuple(getattr(origins, "PATTERNS", ())),
        search=_optional(name + ".search"))


def named(app):
    """(origin name, origin) of a loaded app, in ORIGINS order: a capture core Policy, or an Origin of the old engine
    (coexistence: goes with the old engine)."""
    return tuple(app.origins.items()) if isinstance(app.origins, dict) else tuple((o.name, o) for o in app.origins)


def on_core():
    """True when the selected app's ORIGINS is data: the capture core (rawlayer/core/capture.py) captures and
    replays it, else the old engine (coexistence: goes when the last app moves)."""
    return all(isinstance(a.origins, dict) for a in get().apps)


def _spec(o):
    """(kinds, statuses, state tables) of an origin of either shape (coexistence: the Origin branch goes with the old
    engine)."""
    from .core import capture  # noqa: PLC0415 -- the core imports the registry
    if isinstance(o, capture.Policy):
        return o.kinds, capture.statuses(o), capture.tables(o)
    return o.kinds, o.statuses, o.state_tables


def load(names):
    """Installed of the named apps (rows of config/apps.py, or toy packages), loaded and checked, not installed."""
    from .capture.origins import Origin    # noqa: PLC0415 -- the origins module imports the engine
    from .core import capture as core      # noqa: PLC0415 -- the core imports the registry
    apps = tuple(load_app(row(n)) for n in names)
    pairs = tuple(p for a in apps for p in named(a))
    for n, o in pairs:                      # before anything is derived from them
        if not isinstance(o, (Origin, core.Policy)) or not isinstance(n, str) or not _ORIGIN.fullmatch(n):
            raise RegistryError("origin name")
        if isinstance(o, core.Policy) and (why := core.contract(o)):
            raise RegistryError(f"{n}: {why}")
    specs = {n: _spec(o) for n, o in pairs}
    tables = {}
    for n, _o in pairs:
        for t, ddl in specs[n][2]:
            if t in CORE_TABLES or (t in tables and tables[t] != ddl):
                raise RegistryError(f"state table {t} declared twice")
            tables.setdefault(t, ddl)
    words = {conf.settings().IMPL_NAME}
    for a in apps:
        for n, _o in named(a):
            words.update((n, *specs[n][0], *specs[n][1]))
        words.update(a.words)
    extra = sorted({s for n, _o in pairs for s in specs[n][1]} - set(CORE_STATUSES))
    origins = tuple(o for _n, o in pairs)
    reg = Installed(names=tuple(names), apps=apps, origins=origins, by_name=dict(pairs),
                    origin_order=tuple(n for n, _o in pairs), statuses=CORE_STATUSES + tuple(extra),
                    state_tables=tuple(tables.items()), source_keys=tuple(k for a in apps for k in a.source_keys),
                    options=tuple(op for a in apps for op in a.options),
                    search={a.label: a.search for a in apps if a.search is not None}, words=frozenset(words),
                    patterns=tuple(p for a in apps for p in a.patterns))
    _check(reg, Origin)
    return reg


def _check(reg, Origin):
    """The app contract: what the ledger, Config and the search core rely on."""
    labels = [a.label for a in reg.apps]
    if len(set(labels)) != len(labels):
        raise RegistryError("app labels must be unique")
    if len(set(reg.origin_order)) != len(reg.origin_order):
        raise RegistryError("origin installed twice")
    for o in reg.origins:                   # coexistence: these checks of an Origin go with the old engine
        if not isinstance(o, Origin):
            continue                        # a Policy: checked by load()
        if not set(o.day_kinds) <= set(o.kinds):
            raise RegistryError(f"{o.name}: day_kinds outside kinds")
        if o.complete_status not in o.ok_statuses:
            raise RegistryError(f"{o.name}: complete_status is not an ok status")
        # the read -> diff -> facts pipeline is the core's: an app implements read() or read_once(), never run()
        if getattr(type(o).run, "__module__", None) != Origin.__module__:
            raise RegistryError(f"{o.name}: run() overridden outside the core")
    if not all(isinstance(k, str) and _NAME.fullmatch(k) for k in reg.source_keys) \
            or len(set(reg.source_keys)) != len(reg.source_keys):
        raise RegistryError("source key")
    keys = [op.key for op in reg.options]
    if len(set(keys)) != len(keys) or set(keys) & set(CORE_CONFIG_KEYS):
        raise RegistryError("option key")
    for a in reg.apps:
        if a.search is not None:
            from .core import search  # noqa: PLC0415 -- the core imports the registry
            if why := search.contract(getattr(a.search, "APP", None), a.label):
                raise RegistryError(f"{a.label}: search.APP {why}")
    if not all(isinstance(w, str) and _NAME.fullmatch(w) for w in reg.words):
        raise RegistryError("vocabulary word shape")


_current = None
_selected = None


def _install(reg):
    global _current
    from .capture import publicout      # noqa: PLC0415 -- publicout loads the registry lazily
    publicout.install(reg.words, reg.patterns)
    _current = reg


def app_registry(app):
    """Installed of one app of config/apps.py, loaded but not installed. Refuses an app whose package is not the
    folder next to manage.py (another package of that name earlier on sys.path)."""
    if app not in table():
        raise RegistryError(f"no app {app!r} in this project")
    reg = load([app])
    where = Path(getattr(sys.modules.get(app), "__file__", None) or "").resolve().parent
    if os.path.normcase(where) != os.path.normcase(Path(conf.PROJECT_DIR, app).resolve()):
        raise RegistryError(f"{app}: the package imported is not the folder next to manage.py")
    return reg


def select(app):
    """Install `app` for this process (every command that opens a data root does this first). Selecting the
    selected app again is a no-op; another app is refused: one process works on one ledger."""
    global _selected
    if _selected is not None:
        if _selected != app:
            raise RegistryError(f"{_selected} is already selected in this process")
        if _current is not None and _current.names == (app,):
            return _current
    reg = app_registry(app)
    _install(reg)
    _selected = app
    return reg


def selected():
    """The app select() installed in this process, or None."""
    return _selected


def get():
    """The selected app's Installed. With nothing selected, the project's only app; with several, RegistryError:
    name the app."""
    if _current is None:
        found = discover()
        if len(found) != 1:
            raise RegistryError("no app in this project" if not found else
                                f"several apps ({', '.join(found)}): name one (manage.py <command> <app> ...)")
        select(found[0])
    return _current


@contextmanager
def use(names):
    """Tests: run a block with other apps installed (e.g. tests/core/toyapp)."""
    global _current
    prev = _current
    _install(load(names))
    try:
        yield _current
    finally:
        if prev is None:
            from .capture import publicout  # noqa: PLC0415
            publicout.uninstall()
            _current = None
        else:
            _install(prev)


def app(label):
    """The installed App of that label, or None."""
    return next((a for a in get().apps if a.label == label), None)


def apps():
    return get().apps


def origins():
    return get().origins


def origin(name):
    return get().by_name.get(name)


def origin_order():
    return get().origin_order


def statuses():
    return get().statuses


def state_tables():
    return get().state_tables


def search_modules():
    return get().search
