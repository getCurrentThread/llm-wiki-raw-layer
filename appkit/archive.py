"""Private, atomic archive publication shared by the app-owned fetch steps, and the origin base of their archives."""
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from rawlayer.capture.fsio import lock_fd, unlock_fd
from rawlayer.capture import canon, fsio
from rawlayer.capture.origins import Origin, OriginRead, Unstable
from rawlayer.registry import identifiers, text  # noqa: F401 -- the apps import them from here


class FetchError(ValueError):
    def __init__(self, category, status=None):
        self.category, self.status = category, status
        super().__init__(category)  # Never include remote bodies, paths, IDs, or credentials.


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def partition_stamp(files):
    """A new partition's file-name stamp: now, but not earlier than the last of `files` + 1 microsecond."""
    stamp = dt.datetime.now(dt.timezone.utc)
    if files:
        last = dt.datetime.strptime(Path(files[-1]).stem, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=dt.timezone.utc)
        stamp = max(stamp, last + dt.timedelta(microseconds=1))
    return stamp.strftime("%Y%m%dT%H%M%S%fZ")


def load(path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    def reject(value):
        raise FetchError("bad_archive")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=reject)


def strict_json(data):
    """json.loads that refuses NaN and Infinity (ValueError): how the readers parse every archive file."""
    def reject(value):
        raise ValueError("nonfinite JSON")
    return json.loads(data, parse_constant=reject)


def inside(root, path):
    path = Path(path)
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise FetchError("unsafe_path")
    return path


def atomic(root, path, value, immutable=False, skip_same=False):
    """Write value (JSON, sorted and ASCII; or bytes as they are) to a private temporary file, fsync, then replace,
    retried as capture retries its own replaces (a reader or a scanner may hold the old file). skip_same: leave a
    file that already holds exactly these bytes alone (only for a file whose mtime no record carries)."""
    from rawlayer.capture.fsio import fsync_write, replace_retry
    path = inside(root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if immutable and path.exists():
        raise FetchError("partition_exists")
    if not isinstance(value, bytes):
        value = (json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True) + "\n").encode("ascii")
    if skip_same:
        try:
            if path.read_bytes() == value:
                return
        except OSError:
            pass                    # absent or unreadable: written as always
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        fsync_write(tmp, value)
        try:
            replace_retry(tmp, path)
        except PermissionError:
            raise FetchError("archive_busy") from None
    finally:
        tmp.unlink(missing_ok=True)


def credential_path(value):
    """A token or credential file as a Path: absolute, strictly below the data parent but not the data roots' folder
    <DATA_PARENT>/raw itself, with no folder or file named archive or raw (in any case) below that folder or, outside
    it, below the data parent (judged on the resolved path), in a folder that passes capture's precheck. Raises
    FetchError("unsafe_token_path") or precheck's ConfigError."""
    from rawlayer.capture import paths
    from rawlayer.capture.run import prechecked
    path = Path(value)
    if not value or not path.is_absolute() or not path.resolve().is_relative_to(Path(paths.DATA_PARENT).resolve()):
        raise FetchError("unsafe_token_path")
    # only the fetch step writes an archive and only capture writes a ledger (data root layout: archive/, raw/)
    # shortcut: the folders are matched by their conventional names, not read from a config; upgrade if they become configurable
    roots = paths.data_root("_").parent.resolve()       # <DATA_PARENT>/raw, the folder of the data roots: not a ledger
    real = path.resolve()
    below = real.relative_to(roots if real.is_relative_to(roots) else Path(paths.DATA_PARENT).resolve()).parts
    if not below or {"archive", "raw"} & {n.lower() for n in below}:     # not below: the data parent or roots itself
        raise FetchError("unsafe_token_path")
    prechecked(path.parent)
    return path


def read_token(env, configured, bad):
    """A credential: the first of the environment variables `env` that is set, else the token file `configured`
    (credential_path, stripped). FetchError("auth_required") when there is none, the file cannot be read, or the
    value has a character the regular expression `bad` matches."""
    value = next(filter(None, map(os.environ.get, env)), None)
    if not value and configured:
        try:
            value = credential_path(configured).read_text(encoding="utf-8").strip()
        except OSError:
            raise FetchError("auth_required") from None
    if not value or re.search(bad, value):
        raise FetchError("auth_required")
    return value


class ArchiveOrigin(Origin):
    """An origin that reads the archive its app's fetch step keeps (AppConfig.archive `p`): it is named `<p>_archive`
    as its input attribute is, an app calls `self.fetch(ctx)` first in read / read_once, and `peak` lists the
    (folder below the archive, glob) pairs whose files a capture may copy: estimate_peak is their size (none: 0)."""
    peak = ()

    def fetch(self, ctx):
        """With the app's *_sync on, run its fetch step into the archive first (unless the fetch step itself started
        this capture: RAWLAYER_ARCHIVE_READY). Any fetch error stops the read, so nothing half-fetched is diffed."""
        if getattr(ctx.cfg, self.name.removesuffix("_archive") + "_sync") \
                and os.environ.get("RAWLAYER_ARCHIVE_READY") != "1":
            import importlib
            from rawlayer.capture.run import prechecked
            prechecked(getattr(ctx.inputs, self.name))
            app = type(self).__module__.partition(".")[0]       # the app's folder: <app>/origins.py holds the origin
            if importlib.import_module(app + ".fetch").sync_config(ctx.cfg).get("errors"):
                raise FetchError("collection_incomplete")

    def estimate_peak(self, inputs):
        root = getattr(inputs, self.name)
        return sum(p.stat().st_size for folder, pattern in self.peak for p in (root / folder).glob(pattern)
                   if p.is_file())


class ArchivePass:
    """One stable pass over an archive whose manifest.json lists immutable exports/ partitions (claudecode,
    discord): the OriginRead, its containers, the partition checks, the orphan count and the stability check."""

    def __init__(self, root, denylist, origin):
        self.root = Path(root)
        self.manifest = self.root / "manifest.json"
        self.before = fsio.read_shared(self.manifest)
        self.man = strict_json(self.before)
        self.rd = OriginRead(origin, denylist)
        self.referenced = set()

    def container(self, rel, status="ok", path=None):
        sid = canon.source_id(rel)
        self.rd.containers[sid] = {"status": status}
        if status == "ok":
            self.rd.asof[sid] = fsio.mtime_s(path or self.manifest)
        return sid

    def failed(self, note, head, files, safe):
        """A container that cannot be trusted: its manifest entry and every safe partition of it are errors."""
        self.rd.notes[note] += 1
        self.container(head, "error")
        for rel in files:
            if safe(rel):
                self.container(rel, "error")

    def partitions(self, files, safe, within, items, count, owner, mismatch, project=list):
        return partitions(self.root, files, safe, within, items, count, owner, mismatch, project)

    def finish(self):
        self.rd.notes["orphan_file"] += orphans(self.root, self.referenced)
        if fsio.read_shared(self.manifest) != self.before:
            raise Unstable()
        return self.rd


def partitions(root, files, safe, within, items, count, owner, mismatch, project=list):
    """(failure note or None, [(rel, path, project(items))]) of one container's partition list under an archive whose
    manifest.json lists immutable exports/ partitions (claudecode, discord)."""
    if not all(safe(r) for r in files):
        return "bad_file", []
    if files != sorted(files) or len(set(files)) != len(files):
        return "order_bad", []
    bounds, parsed = [Path(p).resolve() for p in within], []
    for rel in files:
        try:
            path = Path(root) / rel
            if not all(path.resolve().is_relative_to(b) for b in bounds):
                raise ValueError("path")
            obj = strict_json(fsio.read_shared(path))
            values = obj.get(items)
            if not isinstance(values, list) or len(values) > 10000 or not all(isinstance(v, dict) for v in values):
                raise ValueError(items)
            if type(obj.get(count)) is not int or obj[count] != len(values):
                return "count_mismatch", []
            if not owner(obj):
                return mismatch, []
            parsed.append((rel, path, project(values)))
        except (OSError, ValueError, AttributeError):
            return "bad_file", []
    return None, parsed


def orphans(root, referenced):
    """How many files of the archive's exports/ its manifest does not list."""
    return sum(1 for path in (Path(root) / "exports").rglob("*.json")
               if path.relative_to(root).as_posix() not in referenced)


@contextlib.contextmanager
def locked(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = inside(root, root / ".collector.lock")
    with path.open("a+b") as fh:
        fh.seek(0, 2)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        fh.seek(0)
        try:
            lock_fd(fh.fileno())
        except OSError:
            raise FetchError("collector_busy") from None
        try:
            yield
        finally:
            unlock_fd(fh.fileno())


def bind(root, ident):
    import hashlib
    digest = hashlib.sha256(ident.encode("utf-8")).hexdigest()
    path = Path(root) / "_collector_identity.json"
    old = load(path)
    if old is not None and old.get("sha256") != digest:
        raise FetchError("account_changed")
    atomic(root, path, {"sha256": digest})


def boolean(value):
    if not isinstance(value, bool):
        raise ValueError("boolean")
    return value


def nonnegative(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100000:
        raise ValueError("nonnegative integer")
    return value


def main(app, sync_config, argv=None, extra=None):
    """The fetch step's command line. `extra` = (flag, help, action): `flag` (with --config only) runs action(cfg) ->
    report instead of a fetch -- a one-time sign-in; exit 0, or 2 for every failure."""
    import argparse
    from rawlayer import registry
    from rawlayer.capture.config import Config
    from rawlayer.capture.run import prechecked
    from rawlayer.registry import default_config
    p = argparse.ArgumentParser(description=f"Fetch {app} into its private archive; print aggregate status only")
    p.add_argument("--config")
    p.add_argument("--auth-check", action="store_true")
    p.add_argument("--full", action="store_true")
    p.add_argument("--max-items", type=int, default=0, help="bound this run; 0 means unlimited")
    p.add_argument("--capture", action="store_true", help="run ledger capture/index after successful collection")
    if extra:
        p.add_argument(extra[0], dest="extra", action="store_true", help=extra[1])
    a = p.parse_args(argv)
    if a.max_items < 0:
        p.error("--max-items must be nonnegative")
    once = bool(extra and a.extra)
    if once and (a.auth_check or a.full or a.max_items or a.capture):
        p.error(f"{extra[0]} takes only --config")
    try:
        registry.select(app)
        cfg = Config(a.config or default_config(app))
        if once:
            print(json.dumps({"app": app, **extra[2](cfg)}, sort_keys=True))
            return 0
        prechecked(cfg.data_root)
        prechecked(cfg.sources[registry.get().apps[0].source_keys[0]])
        report = sync_config(cfg, auth_only=a.auth_check, full=a.full, max_items=a.max_items)
        print(json.dumps({"app": app, **report}, sort_keys=True))
        if a.capture and not a.auth_check:
            # Disable automatic API sync for this child: the archive was just completed.
            env = dict(os.environ, RAWLAYER_ARCHIVE_READY="1")
            root = Path(__file__).resolve().parent.parent
            result = subprocess.run([sys.executable, "-s", "-B", str(root / "manage.py"), "capture", app,
                                     "--config", str(cfg.path)], env=env)
            return result.returncode or (75 if report.get("errors", 0) else 0)
        return 0 if report.get("errors", 0) == 0 else 75
    except FetchError as e:
        print(json.dumps({"app": app, "status": e.category, "http_status": e.status}))
        return 2 if once or e.category in ("auth_required", "auth_failed", "account_changed") else 75
    except Exception as e:
        print(json.dumps({"app": app, "status": "error", "error_type": type(e).__name__}))
        return 2 if once else 1
