# -*- coding: utf-8 -*-
"""python -s -B <PROJECT>/tools/bootstrap.py elevated | protect | tasks | vault ... -- the steps of llm.md that need an
administrator, the wiki layer's tasks and a new vault, as commands. Paths are printed masked.

  elevated install <app>... [--replace <app>]...   llm.md 5.8 for these apps behind one UAC prompt: every install, then
          every status, then every run. A task that is there and current is only started, when it never ran; one that
          differs (or whose interpreter is gone) or is disabled is left alone unless --replace names its app. The task
          runs on the Python that runs this command, with the app's default config
  elevated status | run | remove <app>...          that `manage.py schedule` command for each app, behind one prompt.
          run starts a task that is there and current, and leaves any other alone
          Both print {"elevated": "done" | "declined" | "failed", "apps": {app: {"was": "absent" | "current" |
          "differs" | "disabled" | null (Windows did not say), "differs": [the fields in which the task is not this
          app's, by schedule.py's names], "install": rc | null, "status", "run", "lines": [...]}}}; remove adds
          "remove": rc
  protect   the ACL `manage.py setup` gives a new data folder, on one whose ACL capture refuses or that this account may
          not read; it asks for the administrator's rights only when this account may not change it. Prints {"elevated":
          null | as above, "acl": "ok" | what is still wrong}; refused when the ACL is fine. On a Mac: mode 0700, and a
          folder that Spotlight reads is renamed to <DATA_PARENT>.noindex, with a link under its old name
          On a Mac both do the same without a prompt, as the owner: its tasks need no administrator
  tasks [install <name>... [--dry-run] [--replace]]   the wiki layer's tasks: tools/wikitasks.py
  vault <second-brain | dev-brain>   a new, empty vault in the data folder (llm.md 13.2); refused when its folder is
          there, whatever it holds. The text is tools/vault_templates/

Exit codes: 0 ok | 3 needs attention: declined, failed, a code in the answer that is not 0, a task left alone | 2
refused or usage, nothing done | 1 error."""
import argparse
import contextlib
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

from tools import bootstrap as B
from tools import elevate

TEMPLATES = Path(__file__).resolve().parent / "vault_templates"
# each vault: the folders of its wiki/, one per page type (wikiview/vault.py TYPES)
VAULTS = {"second-brain": ("sources", "entities", "concepts", "synthesis", "comparisons", "queries", "schedules"),
          "dev-brain": ("sources", "worklogs", "entities", "concepts", "digests", "comparisons", "queries")}
STEPS = ("install", "status", "run", "remove")


# ---------------------------------------------------------------------------------------------------- elevated

def _asked(*args):
    """What the administrator's process `bootstrap.py _elevated <args>` answers: (how it went, its answer or None). On a
    Mac this process does it itself."""
    if B.MAC:
        a = parser().parse_args(["_elevated", *args, "--answer", ""])
        return "done", _sent(a)
    how, sent = elevate.ask([*B._python(str(B.PROJECT / "tools" / "bootstrap.py")), "_elevated", *args])
    if sent and "error" in sent:
        B._err(f"the administrator's process ended with {sent['error']}", "elevated")
        return "failed", None
    return how, sent


def elevated(a):
    from rawlayer import registry  # noqa: PLC0415
    known = registry.discover()
    if not set(a.apps) <= set(known):
        raise B.Refused(f"no app of that name in this project (apps: {', '.join(known)})")
    if not set(a.replace) <= set(a.apps) or (a.replace and a.step != "install"):
        raise B.Refused("--replace names an app of this install")
    how, sent = _asked(a.step, *dict.fromkeys(a.apps), *(x for app in a.replace for x in ("--replace", app)))
    found = sent or {}
    print(json.dumps(B.mask_obj({"elevated": how, "apps": found}), ensure_ascii=False, indent=1))
    well = [not any(e.get(k) for k in STEPS) and
            (a.step not in ("install", "run") or e["install"] == 0 or e["was"] == "current") for e in found.values()]
    return 0 if well and all(well) else 3


def _elevated(a):
    """The administrator's process. It has no console to be read, so an error goes into the answer."""
    try:
        sent = _sent(a)
    except Exception as e:  # noqa: BLE001
        sent = {"error": type(e).__name__}
    elevate.answer(a.answer, sent)
    return 0


def _sent(a):
    return {"acl": _protect(_data_folder())} if a.step == "protect" else _schedule_all(a.step, a.apps, a.replace)


def registered(task):
    """The XML of a registered task, None when there is none. Refused when schtasks did not answer, or not with a
    definition: the task may be there, and must not be registered as if it were not."""
    from rawlayer import schedule  # noqa: PLC0415
    back, said = schedule._definition(task)
    # schedule.py's own words, or launchd.py's of a file it cannot read; Windows' begin with "ERROR:"
    if back is None and said.startswith(("schtasks ", "launchd's file ")):
        raise B.Refused(f"{task}: {said}")
    return back


def _state(app):
    """(the "was" of app's task, the fields that differ, whether it has yet to run)."""
    from rawlayer import schedule  # noqa: PLC0415
    from rawlayer.registry import default_config  # noqa: PLC0415
    s = schedule.task_settings(app)
    back = registered(s.task)
    if back is None:
        return "absent", [], False
    d = schedule.definition_state(s, app, back, default_config(app).resolve())
    info = schedule._run_info(s.task)
    # "foreign" names no field; an interpreter that is gone does not show in a comparison with itself
    differs = d.get("differs") or (["arguments"] if d["definition"] == "foreign" else
                                   ["command"] if schedule.python_problem(d["python"]) else [])
    return ("disabled" if not d["enabled"] else "differs" if differs else "current", differs,
            bool(info) and B.run_state(info)["never_ran"])


def _schedule_all(step, apps, replace):
    """`manage.py schedule` for each app, one step after the other: the "apps" of the answer."""
    from rawlayer.registry import default_config  # noqa: PLC0415
    out, start = {}, set()

    def do(step, app, *options):
        rc, text, err = B._run(B._manage("schedule", step, app, *options), timeout=600)
        out[app][step] = 1 if rc is None else rc
        # without the command line and the folder of the task, which are paths
        out[app]["lines"] += [ln for ln in (text + err).splitlines() if not re.match(r"\s+(runs|in): ", ln)]

    config = {app: ("--config", str(default_config(app))) for app in apps}
    for app in apps:
        out[app] = {"was": None, "differs": [], "install": None, "status": None, "run": None, "lines": []}
        try:
            out[app]["was"], out[app]["differs"], never_ran = _state(app)
        except B.Refused as e:
            out[app]["lines"].append(str(e))
        else:
            if never_ran and out[app]["was"] == "current":
                start.add(app)
    if step in ("run", "remove"):
        for app in apps:
            if step == "remove" or out[app]["was"] == "current":        # another task is another program, as SYSTEM
                do(step, app)
        return out
    if step == "install":
        for app in apps:
            if app in replace or out[app]["was"] == "absent":
                do("install", app, *config[app], "--python", sys.executable)
                start.add(app)
    for app in apps:
        if not out[app]["install"]:         # after an install that failed it says nothing new
            do("status", app, *config[app])
    for app in apps:
        if step == "install" and app in start and not out[app]["install"]:
            do("run", app)
    return out


# ---------------------------------------------------------------------------------------------------- protect

def _data_folder():
    from rawlayer.capture import paths  # noqa: PLC0415
    folder = Path(paths.DATA_PARENT)
    if not folder.is_dir():
        raise B.Refused("there is no data folder yet: python -s -B manage.py setup <app> makes it")
    return folder


def _protect(folder):
    """Give `folder` the ACL of a new data folder. What is still wrong with it, or None."""
    from rawlayer import conf  # noqa: PLC0415
    from rawlayer.commands import setup  # noqa: PLC0415
    if B.MAC:
        with contextlib.suppress(OSError):
            setup.protect(folder)
            if setup.search_problem(folder) and not folder.is_symlink():
                folder.rename(setup.unindexed(folder))      # refused when there is one that holds something
                folder.symlink_to(setup.unindexed(folder).name)
        return _unprotected(folder)
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        # setup.protect leaves an entry that somebody added
        subprocess.run([str(conf.system_dir() / "icacls.exe"), str(folder), "/reset"], capture_output=True, timeout=60)
        setup.protect(folder)
    return _unprotected(folder)


def _unprotected(folder):
    """What is wrong with the folder's ACL, or None. That of another Windows can have all that capture asks for but this
    account's entry."""
    from rawlayer.commands.setup import acl_problem, search_problem  # noqa: PLC0415
    return "this account may not read the folder" if B.locked(folder) else \
        acl_problem(folder) or (search_problem(folder) if B.MAC else None)


def protect(_a):
    folder, how = _data_folder(), None
    if _unprotected(folder) is None:
        raise B.Refused("the data folder's ACL is as setup makes it")
    left = _protect(folder)
    if left:
        how, _sent = _asked("protect")
        left = _unprotected(folder)         # as this account sees it, like doctor
    print(json.dumps({"elevated": how, "acl": left or "ok"}))
    return 3 if left else 0


# ---------------------------------------------------------------------------------------------------- vault

def vault(a):
    """The folder is made beside its place and renamed: it is there whole, or not at all."""
    from rawlayer.collect import is_vault  # noqa: PLC0415
    data = _data_folder()
    if (data / a.name).exists():
        raise B.Refused(f"{a.name} is there already" if is_vault(data / a.name) else f"{a.name}: the data folder has "
                        "something of that name that is no vault (schema.md and wiki/): the owner moves or renames it")
    part, today = data / f".{a.name}.part", datetime.date.today().isoformat()
    rules = (TEMPLATES / "rules.md").read_text(encoding="utf-8").rstrip("\n")
    for folder in ("raw/sources", *(f"wiki/{name}" for name in VAULTS[a.name])):
        (part / folder).mkdir(parents=True, exist_ok=True)
    for f in (TEMPLATES / a.name).rglob("*.md"):
        text = f.read_text(encoding="utf-8").replace("{{RULES}}", rules).replace("{{TODAY}}", today)
        (part / f.relative_to(TEMPLATES / a.name)).write_text(text, encoding="utf-8", newline="\n")
    part.rename(data / a.name)
    B._out(f"vault: made {data / a.name}")
    return 0


# ---------------------------------------------------------------------------------------------------- main

def parser():
    ap = B.Parser(prog="tools/bootstrap.py")
    sub = ap.add_subparsers(dest="command", required=True)
    told = {"description": __doc__, "formatter_class": argparse.RawDescriptionHelpFormatter}
    p = sub.add_parser("elevated", **told)
    p.add_argument("step", choices=STEPS)
    p.add_argument("apps", nargs="+", metavar="app")
    p.add_argument("--replace", action="append", default=[], metavar="app")
    p = sub.add_parser("_elevated")
    p.add_argument("step", choices=(*STEPS, "protect"))
    p.add_argument("apps", nargs="*")
    p.add_argument("--replace", action="append", default=[])
    p.add_argument("--answer", required=True)
    sub.add_parser("protect", **told)
    p = sub.add_parser("vault", **told)
    p.add_argument("name", choices=VAULTS)
    return ap


def main(argv):
    if argv[0] == "tasks":
        from tools import wikitasks  # noqa: PLC0415
        return wikitasks.main(argv[1:])
    a = parser().parse_args(argv)
    return B.guarded(lambda: {"elevated": elevated, "_elevated": _elevated, "protect": protect, "vault": vault}[
        a.command](a))
