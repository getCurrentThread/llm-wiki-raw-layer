# -*- coding: utf-8 -*-
"""Weekly schedule refresh: run the llm-wiki-schedule-refresh skill headless, allowed only what its SKILL.md does.

Task Scheduler \\llm-wiki\\schedule-refresh runs it through jobs\\schedule-refresh\\run.cmd in the data folder (llm.md
13.10), launchd on a Mac through run.sh there. Without the owner's sources.md and sources.json there no call is made.
Prints one JSON line for run.log.

Exit codes: 0 done | 1 the call failed | 2 sources.md or sources.json is missing.
"""
import datetime
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "llm-wiki-morning-brief" / "scripts"))
import morning_brief as mb  # noqa: E402

JOB = mb.DATA / "jobs" / "schedule-refresh"
WIKI = mb.DATA / "second-brain" / "wiki"
SCRIPTS = mb.SKILLS / "llm-wiki-schedule-refresh" / "scripts"
FOLDERS = (JOB, WIKI)
TIMEOUT = 6600                                # the task's own limit is 2 h: end first, so run.log gets the line


def allowed(today):
    """The call's allow rules (see morning_brief.allowed)."""
    return [mb.python("manage.py search:*"), mb.python(f"{SCRIPTS.as_posix()}/apply_events.py --today {today}"),
            mb.python(f"{SCRIPTS.as_posix()}/calendar_sync.py --today {today}"),
            *(mb.edit(p) for p in (JOB / "events.json", JOB / "state.json", JOB / "calendar_wanted.json",
                                   WIKI / "log.md")), "Skill(llm-wiki-schedule-refresh *)"]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    missing = [str(p) for p in (JOB / "sources.md", JOB / "sources.json") if not p.is_file()]
    if missing:
        print(json.dumps({"at": now, "status": "no_sources", "missing": missing}, ensure_ascii=False))
        return 2
    r = mb.claude(f"/llm-wiki-schedule-refresh {now[:10]} {now}", allowed(now[:10]), FOLDERS, TIMEOUT)
    print(json.dumps({"at": now, **r}, ensure_ascii=False))
    return 0 if r["claude"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
