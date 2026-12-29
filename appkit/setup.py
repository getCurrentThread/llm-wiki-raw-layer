# -*- coding: utf-8 -*-
"""What the setup_defaults of the apps' rows in config/apps.py share (`manage.py setup <app>`, and
`tools/bootstrap.py config defaults <app>` on a config.json that is already there): fill a config key only while it
is unset (missing, empty, or still a config.example.json placeholder <...>), and create the archive folder an app's
fetch step writes into. A value the owner set is never replaced. `defaults` states them as a dict; `existing_path`
and `credential_file` are task checks. Only key names reach `note`, never the values: they are machine paths."""
import os
import sys
from pathlib import Path

# where the desktop apps keep their data, under the profile
APP_DATA = ("Library", "Application Support") if sys.platform == "darwin" else ("AppData", "Roaming")


def unset(value):
    """True for a value setup may fill: missing, empty, or a placeholder of config.example.json."""
    return value is None or value == "" or (isinstance(value, str) and "<" in value and ">" in value)


def get(cfg, key):
    """The value at a dotted key (sources.gm_archive), or None."""
    node = cfg
    for part in key.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def put(cfg, key, value):
    *parents, last = key.split(".")
    node = cfg
    for part in parents:
        child = node.get(part)
        if not isinstance(child, dict):
            child = node[part] = {}
        node = child
    node[last] = value


def profile_path(*parts):
    """<HOME>\\<parts...> when it exists, else None. <HOME> is the profile that holds the checkout (settings.HOME_DIR),
    which is also right under SYSTEM, whose own %APPDATA% is the system profile's."""
    from rawlayer import conf  # noqa: PLC0415
    home = conf.settings().HOME_DIR
    p = Path(home, *parts)
    return p if p.exists() else None


def app_data():
    """The same folder of whoever runs the process: what a fetch step reads while the config names no path."""
    return Path.home().joinpath(*APP_DATA) if sys.platform == "darwin" else Path(os.environ.get("APPDATA", Path.home()))


def fill(cfg, note, values, folders=()):
    """Set each dotted key of `values` whose value is unset (a value of None is skipped: nothing to offer), then
    create the folder each key of `folders` names, when it is missing and inside the data root, and the data root is
    an existing folder inside the protected data parent (where a new folder inherits its ACL). Returns the keys
    set."""
    from rawlayer.capture import paths  # noqa: PLC0415
    done = []
    for key, value in values.items():
        if value is not None and unset(get(cfg, key)):
            put(cfg, key, str(value))
            done.append(key)
            note(f"{key}: set to its default")
    root = cfg.get("data_root")
    if not (isinstance(root, str) and os.path.isabs(root) and os.path.isdir(root)
            and paths.inside(root, paths.DATA_PARENT)):
        return done
    for key in folders:
        p = get(cfg, key)
        if isinstance(p, str) and os.path.isabs(p) and paths.inside(p, root) and not os.path.isdir(p):
            Path(p).mkdir(parents=True, exist_ok=True)
            note(f"{key}: folder created")
    return done


def defaults(cfg, note, data=None, home=None):
    """The declarative form of an app's setup_defaults, once the config names a data root: `data` maps a dotted key to a
    name under the data root (`sources.*` keys are folders `fill` creates), `home` a key to path parts under the
    owner's profile (offered only when that path exists). `fill` sets what is still unset, data keys first."""
    root = cfg.get("data_root")
    if not root:
        return []
    values = {key: Path(root, name) for key, name in (data or {}).items()}
    values.update((key, profile_path(*parts)) for key, parts in (home or {}).items())
    return fill(cfg, note, values, folders=[k for k in values if k.startswith("sources.")])


def existing_path(cfg, sync, key, kind, other):
    """A task_checks result: while `cfg.<sync>` is on, `cfg.<key>` must be an absolute path to an existing folder or
    file (`kind`), as SYSTEM has another `other` than the owner's (on a Mac the task runs as the owner)."""
    if not getattr(cfg, sync):
        return []
    value = getattr(cfg, key)
    if value and os.path.isabs(value) and (os.path.isdir if kind == "folder" else os.path.isfile)(value):
        return []
    why = "" if sys.platform == "darwin" else f" (SYSTEM has another {other})"
    return [f"{sync} requires an absolute {key} to an existing {kind}{why}"]


def credential_file(cfg, sync, need, key, missing, kind):
    """A task_checks result: while `cfg.<sync>` is on, `cfg.<need>` must be set and `cfg.<key>` name an existing
    credential file in a protected folder (appkit.archive.credential_path)."""
    if not getattr(cfg, sync):
        return []
    if not getattr(cfg, need):
        return [f"{sync} requires {need}"]
    from appkit.archive import credential_path  # noqa: PLC0415
    from rawlayer.capture.config import ConfigError  # noqa: PLC0415
    try:
        return [] if credential_path(getattr(cfg, key)).is_file() else [f"{sync} requires {missing}"]
    except (ValueError, ConfigError):
        return [f"{sync} requires a protected {kind} path"]
