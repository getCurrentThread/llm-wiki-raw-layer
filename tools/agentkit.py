# -*- coding: utf-8 -*-
"""python -s -B <PROJECT>/tools/bootstrap.py agents <command> ... -- this checkout's agent integration (llm.md 11):
tools/agent_templates/ rendered into Claude Code's global configuration: the skills under tools/agent_templates/skills/
(llm-wiki-raw-layer, -setup, -query, -ingest, -lint, -morning-brief, -schedule-refresh), each SKILL.md rendered and
the files beside it copied. Standard library only.

  status                              each item absent, current, stale (an older version this tool wrote), modified
                                      (changed by hand since), foreign (not written or recorded by this tool),
                                      and project_mismatch; exit 0 only when every item is current
  install [--dry-run]                 writes what is absent or stale, refusing a modified or foreign item, and records
                                      a file that already equals its template as its own, whoever put it there
  uninstall [--dry-run]               removes what install wrote or recorded and nobody changed since, and any file
                                      equal to its template: install makes each again; a file changed by hand is
                                      kept and named, a foreign one is left alone

--dry-run prints the diff (paths masked). The manifest lives in %LOCALAPPDATA%\\llm-wiki-raw-layer\\agentkit, on a Mac
in ~/Library/Application Support/llm-wiki-raw-layer/agentkit.

The templates are written for Windows. For a Mac render() puts its own words in their place (_for_mac): / in the paths,
launchd, run.sh, and the Python that runs `agents install` by its full path, as a Mac has no `python`.

Exit codes: 0 ok / current | 3 needs attention | 2 refused or usage | 1 error or interrupted."""
import argparse
import difflib
import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

TEMPLATES = PROJECT / "tools" / "agent_templates"


def _skills(rendered):
    """(template, path) of the files under skills/: the SKILL.md files (rendered) or the files beside them (copied)."""
    found = sorted(p for p in (TEMPLATES / "skills").rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    rels = [p.relative_to(TEMPLATES).as_posix() for p in found if (p.name == "SKILL.md") == rendered]
    return tuple((rel, f".claude/{rel}") for rel in rels)


# (template, path): each file is its template rendered, frontmatter included as written
GLOBAL_FILES = _skills(True)
COPIED_FILES = _skills(False)     # a skill's scripts: written as they are, no variables
_VAR = re.compile(r"\{\{([A-Za-z0-9_.-]+)\}\}")


from tools.bootstrap import Parser, Refused, _out, guarded  # noqa: E402 -- one masking and exit code for both tools


def _sha(text):
    # newlines are not content: CRLF or LF, or a final newline an editor dropped
    return hashlib.sha256(text.replace("\r\n", "\n").rstrip("\n").encode("utf-8")).hexdigest()



# ---------------------------------------------------------------------------------------------------- rendering

def apps():
    from rawlayer import registry  # noqa: PLC0415
    return list(registry.discover())


def values(found, home=None):
    """The template variables: absolute paths, so the files work from any folder."""
    from config import settings  # noqa: PLC0415
    posix = PROJECT.as_posix()
    skills = Path(home or Path.home()) / ".claude" / "skills"
    run = f'python -s -B "{posix}/manage.py"'
    # on a Mac the real folder behind the link (rawlayer/commands/setup.py make): Claude Code's rules see both paths
    data = settings.DATA_PARENT.resolve() if sys.platform == "darwin" else settings.DATA_PARENT
    return {"PROJECT": str(PROJECT), "APPS": ", ".join(found), "RUN": run,
            "BOOT": f'python -s -B "{posix}/tools/bootstrap.py"', "DOC": f"{posix}/",
            "DATA": str(data),
            # for a command: Bash eats a backslash, PowerShell takes both
            "DATA_POSIX": data.as_posix(), "SKILLS_POSIX": skills.as_posix()}


def _for_mac(text):
    """A template in the words of a Mac. Every backslash in one is in a path or a task's name."""
    text = re.sub(r"\\llm-wiki\\([\w-]+)", r"llm-wiki.\1", text).replace("\\", "/")
    for windows, mac in (("this Windows machine", "this Mac"), ("Task Scheduler", "launchd"), ("run.cmd", "run.sh"),
                         ("pythonw, hidden", "a LaunchAgent"), ("Windows Search", "Spotlight"),
                         (" [elevated] steps go through one batched UAC prompt (7.2).", "")):
        text = text.replace(windows, mac)
    python = shlex.quote(sys.executable)
    return text.replace("python -s -B", f"{python} -s -B").replace('"command": "python"',
                                                                   f'"command": {json.dumps(sys.executable)}')


def render(name, vals):
    """Template `name` with {{VAR}} substituted; a variable without a value is an error."""
    text = (TEMPLATES / name).read_text(encoding="utf-8").replace("\r\n", "\n")
    if sys.platform == "darwin":
        text = _for_mac(text)
        vals = {key: value and _for_mac(value) for key, value in vals.items()}

    def sub(m):
        if vals.get(m.group(1)) is None:
            raise ValueError(f"template {name}: {{{{{m.group(1)}}}}} has no value")
        return vals[m.group(1)]
    return _VAR.sub(sub, text)


# ---------------------------------------------------------------------------------------------------- files

def _shown(path):
    """A file's text for a diff only (never written back), or None when there is none."""
    return path.read_bytes().decode("utf-8", "replace") if path.is_file() else None


def write_raw(path, data):
    tmp = path.with_name(path.name + ".agentkit-part")
    tmp.write_bytes(data)
    tmp.replace(path)


# ---------------------------------------------------------------------------------------------------- the target

def state_dir():
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "llm-wiki-raw-layer" / "agentkit"
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "llm-wiki-raw-layer" / "agentkit"


class Kit:
    """Claude Code's configuration in `home` (its .claude/ folder), with the manifest in `state`.
    `found` are the apps the templates name."""

    def __init__(self, home=None, state=None, found=None):
        self.home = Path(home) if home else Path.home()
        self.state = Path(state) if state else state_dir()
        self.found = list(found if found is not None else apps())
        self.vals = values(self.found, self.home)
        self.manifest = self._load()

    # ---- the manifest
    def _load(self):
        empty = self._empty()
        try:
            m = json.loads((self.state / "manifest.json").read_text(encoding="utf-8"))
            if isinstance(m, dict) and m.get("v") == 1:
                # an older version's keys (block, backups, mcp_pending, mcp) are dropped: nothing reads them any more
                return {k: m.get(k, v) for k, v in empty.items()}
        except (OSError, ValueError):
            pass
        return empty

    @staticmethod
    def _empty():
        # files: path -> sha256 written, or found equal to the template; dirs: folders install created; python: on a Mac
        # the one the skills' commands name, for the rules of the unattended calls (morning_brief.py)
        return {"v": 1, "project": None, "python": None, "files": {}, "dirs": []}

    def _save(self):
        self.state.mkdir(parents=True, exist_ok=True)
        tmp = self.state / "manifest.json.part"
        tmp.write_text(json.dumps(self.manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.replace(self.state / "manifest.json")

    # ---- the wanted state
    def files(self):
        copied = {rel: (TEMPLATES / t).read_text(encoding="utf-8").replace("\r\n", "\n") for t, rel in COPIED_FILES}
        return {**{rel: render(t, self.vals) for t, rel in GLOBAL_FILES}, **copied}

    # ---- states
    def file_state(self, rel, want):
        p = self.home / rel
        if not p.is_file():
            return "absent"
        cur = _sha(p.read_bytes().decode("utf-8", "replace"))
        if cur == _sha(want):
            return "current"
        known = self.manifest["files"].get(rel)
        if known is None:
            return "foreign"
        return "stale" if cur == known else "modified"

    def status(self):
        rows = {rel: self.file_state(rel, want) for rel, want in self.files().items()}
        project = self.manifest["project"]
        mismatch = project is not None and os.path.normcase(project) != os.path.normcase(str(PROJECT))
        return rows, mismatch

    # ---- install
    def plan_install(self):
        """[(label, old, new, apply)] -- old/new texts for the diff (None: no such file), apply() does it. Only what
        is absent or this tool's own unchanged copy (stale) is written: anything else is refused, never replaced."""
        plan, refusals = [], []
        for rel, body in self.files().items():
            st = self.file_state(rel, body)
            if st in ("absent", "stale"):
                plan.append((rel, _shown(self.home / rel), body, lambda rel=rel, body=body: self._write_file(rel, body)))
            elif st in ("modified", "foreign"):
                refusals.append(f"{rel}: {st}; move it away by hand, then install")
        if refusals:
            raise Refused("; ".join(refusals))
        return plan

    def install(self, dry_run=False):
        plan = self.plan_install()
        if dry_run:
            return plan
        equal = {rel: _sha(body) for rel, body in self.files().items() if self.file_state(rel, body) == "current"}
        if plan or not equal.items() <= self.manifest["files"].items():
            self.manifest["files"].update(equal)
            self.manifest["project"] = str(PROJECT)
            self.manifest["python"] = sys.executable if sys.platform == "darwin" else None
            self._save()
        for _label, _old, _new, apply in plan:
            apply()
        return plan

    def _mkdirs(self, rel):
        """Create the missing folders of `rel` under home, recording them for uninstall."""
        missing, d = [], (self.home / rel).parent
        while not d.exists() and d != self.home:
            missing.append(d)
            d = d.parent
        for d in reversed(missing):
            d.mkdir()
            r = d.relative_to(self.home).as_posix()
            if r not in self.manifest["dirs"]:
                self.manifest["dirs"].append(r)
        self._save()

    def _write_file(self, rel, body):
        self._mkdirs(rel)
        write_raw(self.home / rel, body.encode("utf-8"))
        self.manifest["files"][rel] = _sha(body)
        self._save()

    # ---- uninstall
    def plan_uninstall(self):
        """([(label, old, new, apply)], kept): what this tool wrote or recorded and nobody changed since is removed, as
        is what equals its template; an item changed by hand is kept and named."""
        plan, kept = [], []
        for rel, body in self.files().items():
            st = self.file_state(rel, body)
            if st in ("current", "stale"):
                def apply_file(rel=rel):
                    (self.home / rel).unlink()
                    self.manifest["files"].pop(rel, None)
                    self._save()
                plan.append((rel, _shown(self.home / rel), None, apply_file))
            elif st == "modified":
                kept.append(f"{rel} (modified)")
        return plan, kept

    def uninstall(self, dry_run=False):
        plan, kept = self.plan_uninstall()
        if dry_run:
            return plan, kept
        try:
            for _label, _old, _new, apply in plan:
                apply()
            # what was already gone by hand leaves the manifest too
            for rel in [r for r in self.manifest["files"] if not (self.home / r).is_file()]:
                self.manifest["files"].pop(rel)
            for rel in sorted(self.manifest["dirs"], key=len, reverse=True):
                d = self.home / rel
                try:
                    if d.is_dir() and not any(d.iterdir()):
                        d.rmdir()
                    if not d.exists():
                        self.manifest["dirs"].remove(rel)
                except OSError:
                    pass
            if not self.manifest["files"]:
                self.manifest["project"] = None
        finally:
            self._save()
        return plan, kept


# ---------------------------------------------------------------------------------------------------- main

def _show(plan, verb):
    for label, old, new, _apply in plan:
        what = "remove" if new is None else "create" if old is None else "update"
        _out(f"agents: {verb} {what} {label}")


def _diff(plan):
    for label, old, new, _apply in plan:
        a = (old or "").replace("\r\n", "\n").splitlines(keepends=True)
        b = (new or "").replace("\r\n", "\n").splitlines(keepends=True)
        name = f"<HOME>/{label}"
        for ln in difflib.unified_diff(a, b, fromfile=name if old is not None else "/dev/null",
                                       tofile=name if new is not None else "/dev/null", n=2):
            _out(ln.rstrip("\n"))


def parser():
    ap = Parser(prog="tools/bootstrap.py agents", description=__doc__,
                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    i = sub.add_parser("install")
    i.add_argument("--dry-run", action="store_true")
    u = sub.add_parser("uninstall")
    u.add_argument("--dry-run", action="store_true")
    return ap


def _status_lines(k, rows, mismatch):
    for label, st in rows.items():
        _out(f"agents: {label}: {st}")
    if mismatch:
        _out("agents: project_mismatch: installed from another checkout; install from this one to point the "
             "integration here")


def main(argv=None, kit=None):
    a = parser().parse_args(argv)
    return guarded(lambda: _run(a, kit), "agents", "interrupted; `agents status` shows what was applied")


def _run(a, kit):
    k = kit or Kit()
    if a.command == "status":
        rows, mismatch = k.status()
        rc = 0 if set(rows.values()) == {"current"} and not mismatch else 3
        _status_lines(k, rows, mismatch)
        return rc
    if a.command == "install":
        plan = k.install(dry_run=a.dry_run)
        if not plan:
            rows, mismatch = k.status()
            if set(rows.values()) == {"current"} and not mismatch:
                _out("agents: everything is current")
                return 0
            _status_lines(k, rows, mismatch)
            _out("agents: nothing to install, but not everything is current")
            return 3
        if a.dry_run:
            _diff(plan)
        _show(plan, "would" if a.dry_run else "did")
        return 0
    plan, kept = k.uninstall(dry_run=a.dry_run)
    if a.dry_run:
        _diff(plan)
    _show(plan, "would" if a.dry_run else "did")
    for x in kept:
        _out(f"agents: kept {x}: changed by hand; remove it by hand if it should go")
    if not plan and not kept:
        _out("agents: nothing installed")
    return 3 if kept else 0
