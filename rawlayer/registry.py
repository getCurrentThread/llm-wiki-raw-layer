# -*- coding: utf-8 -*-
"""The project's apps (config/apps.py: one App row each) and the app a process works on.

One app owns one ledger, so a process works on ONE app: every command that opens a data root calls select(app)
before anything reads the app's code, and select() refuses a second app. select() imports the app's origins.py
(ORIGINS, in processing and commit order: {name: Policy} of the capture core, rawlayer/core/capture.py; optionally
resolve(cfg) -> {InputSet attribute: Path}, WORDS and PATTERNS, the strings its readers put in manifests and console
lines) and its search.py if it has one. get() and the functions after it answer for the selected app. load() also
builds several apps together: check's collision test and the core tests' toy apps (use()). Looked up at call time,
never bound at import, so tests can swap the apps."""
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
CORE_TABLES = ("meta", "heads", "facts")
CORE_CONFIG_KEYS = ("v", "impl", "data_root", "sources")
_ORIGIN = re.compile(r"^[a-z_]{1,40}$")      # a ledger path segment (ledger.SEG_PATH) and a public word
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


def boolean(value):
    """An Option check: true or false."""
    if not isinstance(value, bool):
        raise ValueError("boolean")
    return value


def nonnegative(value):
    """An Option check: an integer from 0 to 100000."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100000:
        raise ValueError("nonnegative integer")
    return value


def _nothing(*args, **kwargs):
    return []


class App(NamedTuple):
    """An app: its row (label .. task_checks) and, once load_app() has imported its code, origins .. search.

    archive: a prefix p, the app reads an archive folder its own fetch step keeps: the source key `<p>_archive` goes
    before source_keys, and unless origins.py has resolve(), it is the one input (attribute `<p>_archive`).
    wiki: (config key prefix, layout "chat" | "mail" | "page"), the index can be exported to the wiki vault
    (`manage.py collect`, rawlayer/collect.py); the prefix adds its <prefix>_wiki_* keys to options.
    schedule: {"task", "start", "every_hours", "limit_hours", "description"} (rawlayer/schedule.py).
    setup_defaults(cfg, note): fills the machine's own defaults into the config setup is about to write; only key
    names reach note. setup_provision(cfg, note, restart_client, scan, root) -> attention strings: what only the app
    can derive after setup wrote the config. task_checks(cfg) -> problems that make cfg unfit for the scheduled task.
    windows_only: why the app can collect on Windows alone, "" when it can elsewhere too (unsupported()).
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
    windows_only: str = ""
    name: str = None
    origins: dict = None
    inputs: object = None
    words: tuple = ()
    patterns: tuple = ()
    search: object = None


class Installed(NamedTuple):
    """The apps a process works on (one; several only for check's collision test and the core tests), and what the
    core reads of them."""
    names: tuple
    apps: tuple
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


def unsupported(name):
    """Why the app `name` cannot collect on this machine, "" when it can. What it has collected can be searched
    anywhere."""
    app = table().get(name) if os.name != "nt" else None
    why = app.windows_only if app else ""
    return f"{name} is not supported on {'macOS' if sys.platform == 'darwin' else sys.platform}: {why}" if why else ""


def load_app(app):
    """The App with its code imported: ORIGINS, its inputs, vocabulary and search module."""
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
        origins=dict(decl) if isinstance(decl, dict) else decl,       # load() refuses another shape
        inputs=origins if hasattr(origins, "resolve") else _archive_inputs(app.archive),
        words=tuple(getattr(origins, "WORDS", ())), patterns=tuple(getattr(origins, "PATTERNS", ())),
        search=_optional(name + ".search"))


def load(names):
    """Installed of the named apps (rows of config/apps.py, or toy packages), loaded and checked, not installed."""
    from .core import capture  # noqa: PLC0415 -- the core imports the registry
    apps = tuple(load_app(row(n)) for n in names)
    if not all(isinstance(a.origins, dict) for a in apps):
        raise RegistryError("ORIGINS is not a dict")
    pairs = tuple(p for a in apps for p in a.origins.items())
    for n, o in pairs:                      # before anything is derived from them
        if not isinstance(o, capture.Policy) or not isinstance(n, str) or not _ORIGIN.fullmatch(n):
            raise RegistryError("origin name")
        if why := capture.contract(o):
            raise RegistryError(f"{n}: {why}")
    tables = {}
    for _n, o in pairs:
        for t, ddl in capture.tables(o):
            if t in CORE_TABLES or (t in tables and tables[t] != ddl):
                raise RegistryError(f"state table {t} declared twice")
            tables.setdefault(t, ddl)
    words = {conf.settings().IMPL_NAME}
    for n, o in pairs:
        words.update((n, *o.kinds, *capture.statuses(o)))
    for a in apps:
        words.update(a.words)
    extra = sorted({s for _n, o in pairs for s in capture.statuses(o)} - set(CORE_STATUSES))
    reg = Installed(names=tuple(names), apps=apps, by_name=dict(pairs),
                    origin_order=tuple(n for n, _o in pairs), statuses=CORE_STATUSES + tuple(extra),
                    state_tables=tuple(tables.items()), source_keys=tuple(k for a in apps for k in a.source_keys),
                    options=tuple(op for a in apps for op in a.options),
                    search={a.label: a.search for a in apps if a.search is not None}, words=frozenset(words),
                    patterns=tuple(p for a in apps for p in a.patterns))
    _check(reg)
    return reg


def _check(reg):
    """The app contract: what the ledger, Config and the search core rely on."""
    labels = [a.label for a in reg.apps]
    if len(set(labels)) != len(labels):
        raise RegistryError("app labels must be unique")
    if len(set(reg.origin_order)) != len(reg.origin_order):
        raise RegistryError("origin installed twice")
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
