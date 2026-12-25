# -*- coding: utf-8 -*-
"""Keep the owner's Talk Calendar (primary calendar) in step with the events an AI step picked.

python -s -B calendar_sync.py --today YYYY-MM-DD [--dry-run]

The schedule-refresh run (SKILL.md step 6) writes calendar_wanted.json: a list of
  {"date": "YYYY-MM-DD", "start"?: "HH:MM", "end"?: "HH:MM", "category": <one of sources.json>,
   "title": ..., "detail"?: ..., "status"?: "cancelled"}
The categories are the owner's: sources.json beside it, {"categories": [...]}; without it nothing runs, exit 2.
No start means an all-day event (the time is not known yet). This script checks every entry (category, a date in
[today, today+30], within 09:00-18:00, 5-minute steps) and then creates, updates or deletes Talk Calendar events,
remembering what it made in calendar.json (key "<date>|<category>" -> event_id and what was sent). An event whose
time, title or detail changed is updated; one marked cancelled is deleted. A registered event the list no longer
names is only reported (orphans): an AI pass that misses an event must not delete it.
The Kakao token and HTTP helper come from the morning brief (llm-wiki-morning-brief/scripts/morning_brief.py).
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import sys

DATA = pathlib.Path.home() / "llm-wiki-data" / "jobs" / "schedule-refresh"
SOURCES = DATA / "sources.json"
WANTED = DATA / "calendar_wanted.json"
STATE = DATA / "calendar.json"
BRIEF = pathlib.Path(__file__).resolve().parents[2] / "llm-wiki-morning-brief" / "scripts"
API = "https://kapi.kakao.com/v2/api/calendar"
KST = dt.timezone(dt.timedelta(hours=9))     # Korea has no DST
WINDOW = 30                                  # days ahead of today
DAY_START, DAY_END = "09:00", "18:00"
# shortcut: one event per category per day (the key is date|category); give it a slot if two ever share a day


def hm(s):
    h, m = map(int, s.split(":"))
    return h * 60 + m


def check(e, today, categories):
    """None when the entry is usable, else the reason it is skipped."""
    if e.get("category") not in categories:
        return "category not in the list"
    try:
        d = dt.date.fromisoformat(e["date"])
    except (KeyError, ValueError):
        return "bad date"
    if not today <= d <= today + dt.timedelta(days=WINDOW):
        return f"outside today..+{WINDOW} days"
    if not e.get("title"):
        return "no title"
    if e.get("start"):
        try:
            s = hm(e["start"])
            t = hm(e["end"]) if e.get("end") else s + 60
        except ValueError:
            return "bad time"
        if s % 5 or t % 5:
            return "time not in 5-minute steps"
        if not hm(DAY_START) <= s < t <= hm(DAY_END):
            return f"not within {DAY_START}-{DAY_END}"
    return None


def event(e):
    """The Talk Calendar event object for an entry."""
    d = dt.date.fromisoformat(e["date"])
    if e.get("start"):
        start = dt.datetime.combine(d, dt.time.fromisoformat(e["start"]), KST)
        end = (dt.datetime.combine(d, dt.time.fromisoformat(e["end"]), KST) if e.get("end")
               else start + dt.timedelta(hours=1))
        z = dt.timezone.utc
        time = {"start_at": f"{start.astimezone(z):%Y-%m-%dT%H:%M:%SZ}", "end_at": f"{end.astimezone(z):%Y-%m-%dT%H:%M:%SZ}",
                "time_zone": "Asia/Seoul", "all_day": False}
    else:                                    # all-day: both ends at 00:00:00Z, the end on the next day
        time = {"start_at": f"{d}T00:00:00Z", "end_at": f"{d + dt.timedelta(days=1)}T00:00:00Z",
                "time_zone": "Asia/Seoul", "all_day": True}
    ev = {"title": e["title"][:50], "time": time}
    if e.get("detail"):
        ev["description"] = e["detail"][:5000]
    return ev


def plan(wanted, state, today, categories):
    """-> (actions, skipped, orphans). An action is (op, key, entry, event)."""
    actions, skipped, seen = [], [], set()
    for e in wanted:
        why = check(e, today, categories)
        key = f"{e.get('date')}|{e.get('category')}"
        if why:
            skipped.append({"key": key, "reason": why})
            continue
        seen.add(key)
        have = state.get(key)
        if e.get("status") == "cancelled":
            if have:
                actions.append(("delete", key, e, None))
            continue
        ev = event(e)
        if not have:
            actions.append(("create", key, e, ev))
        elif have["sent"] != ev:
            actions.append(("update", key, e, ev))
    orphans = [k for k, v in state.items() if k not in seen and v["date"] >= today.isoformat()]
    return actions, skipped, orphans


def save(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--today", required=True, help="YYYY-MM-DD (KST)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, call nothing")
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.today)
    try:
        categories = json.loads(SOURCES.read_text(encoding="utf-8"))["categories"]
    except (OSError, ValueError, KeyError) as e:
        print(json.dumps({"status": "no_sources", "file": str(SOURCES), "error": type(e).__name__}))
        return 2
    wanted = json.loads(WANTED.read_text(encoding="utf-8"))
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    actions, skipped, orphans = plan(wanted, state, today, categories)
    out = {"skipped": skipped, "orphans": orphans, "done": [], "failed": []}
    if a.dry_run:
        out["plan"] = [{"op": op, "key": key, "event": ev} for op, key, _, ev in actions]
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    if actions:
        sys.path.insert(0, str(BRIEF))
        import morning_brief as mb
        try:
            token = mb.access_token()
        except (OSError, ValueError, KeyError, RuntimeError) as e:
            out["failed"].append({"key": "*", "error": f"auth_failed: {type(e).__name__}: {e}"[:200]})
            print(json.dumps(out, ensure_ascii=False, indent=1))
            return 1
        for op, key, e, ev in actions:
            try:
                if op == "create":
                    code, j = mb.kakao(f"{API}/create/event", {"event": json.dumps(ev, ensure_ascii=False)}, token)
                elif op == "update":
                    code, j = mb.kakao(f"{API}/update/event/host", {"event_id": state[key]["event_id"],
                                                                     "event": json.dumps(ev, ensure_ascii=False)}, token)
                else:
                    code, j = mb.kakao(f"{API}/delete/event", {"event_id": state[key]["event_id"]}, token, "DELETE")
            except OSError as x:            # no answer: a create may have happened; stop so the state stays true
                out["failed"].append({"key": key, "op": op, "error": f"no answer: {type(x).__name__}"})
                break
            if code != 200 or (op == "create" and "event_id" not in j):
                out["failed"].append({"key": key, "op": op, "http": code, "error": j.get("msg") or j.get("code")})
                continue
            if op == "delete":
                state.pop(key)
            else:
                state[key] = {"event_id": j.get("event_id") or state[key]["event_id"], "date": e["date"],
                              "category": e["category"], "sent": ev}
            save(state)                     # after every call: a crash never forgets a created event
            out["done"].append({"op": op, "key": key, "title": e["title"]})
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 1 if out["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
