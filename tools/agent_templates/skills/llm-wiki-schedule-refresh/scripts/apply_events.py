"""Rebuild the schedule pages (wiki/schedules/, type: schedule) from events.json and the timeline pages.

python -s -B apply_events.py --today YYYY-MM-DD [--events FILE] [--wiki DIR] [--dry-run]

events.json is a list of {date, end_date?, time?, title, certainty (확정|추정|미정-월만), detail?,
provenance: [{app, container, timestamp}], status? (active|cancelled)}.
- 일정-일간-D gets active events whose [date, end_date] covers D, except 미정-월만.
- 일정-주간-M gets active events overlapping M..M+6, plus 미정-월만 events whose month overlaps that week.
On daily and weekly pages only the block between the markers is rewritten; a page with no events loses its block.
- 일정-월간-YYYY-MM is generated whole, one per month that has a weekly page or a timeline page (*-타임라인.md; period
  from period_start/period_end, else the YYYY-MM[-MM] in the name): the month's weekly pages, its active events and
  its timelines by kind. The hub page 일간-일정 gets the month list between its auto:months markers. (Claude Code
  worklogs live in the dev-brain vault; its monthly digests cover them.)
Unchanged pages are not written, so hub-sync and Obsidian see no change. Changed pages get `updated: <today>`.
"""
import argparse
import datetime as dt
import json
import pathlib
import re
import sys

DATA = pathlib.Path.home() / "llm-wiki-data" / "jobs" / "schedule-refresh"
WIKI = pathlib.Path.home() / "llm-wiki-data" / "second-brain" / "wiki"
HEAD = "## 자동 갱신 일정"
START = "<!-- auto:events:start (llm-wiki-schedule-refresh 관리 영역, 직접 수정 금지) -->"
END = "<!-- auto:events:end -->"
BLOCK = re.compile(r"\n?## 자동 갱신 일정\n<!-- auto:events:start.*?<!-- auto:events:end -->\n", re.S)
WD = "월화수목금토일"
SCHED = "schedules"
HUB = "일간-일정"
M_START = "<!-- auto:months:start (llm-wiki-schedule-refresh 관리 영역, 직접 수정 금지) -->"
M_BLOCK = re.compile(r"<!-- auto:months:start.*?<!-- auto:months:end -->", re.S)
KINDS = ("커리큘럼", "운영", "사건", "개인")
LINK = re.compile(r"\[\[([^\]|]+)")


def day(s):
    return dt.date.fromisoformat(s[:10])


def span(e):
    return day(e["date"]), day(e.get("end_date") or e["date"])


def line(e, with_date):
    start, end = span(e)
    when = ""
    if with_date:
        when = f"{start:%m/%d}({WD[start.weekday()]})"
        if end != start:
            when += f"~{end:%m/%d}({WD[end.weekday()]})"
        if e.get("certainty") == "미정-월만":
            when = f"{start.month}월 중"
        when += " "
    time = f"{e['time']} " if e.get("time") else ""
    detail = f" — {e['detail']}" if e.get("detail") else ""
    src = "; ".join(f"{p.get('app', '')} {p.get('container', '')} {p.get('timestamp', '')}".strip()
                    for p in e.get("provenance", []))
    return f"- {when}{time}{e['title']} ({e.get('certainty', '추정')}){detail}" + (f" · 출처: {src}" if src else "")


def active(events):
    return sorted((e for e in events if e.get("status", "active") == "active"),
                  key=lambda e: (e["date"], e.get("time") or "", e["title"]))


def events_for(kind, d, live):
    last = d if kind == "daily" else d + dt.timedelta(days=6)
    months = {(d.year, d.month), (last.year, last.month)}

    def hit(e):
        start, end = span(e)
        if e.get("certainty") == "미정-월만":
            return kind == "weekly" and (start.year, start.month) in months
        return start <= last and end >= d
    return [e for e in live if hit(e)]


def render(text, kind, lines):
    text = BLOCK.sub("\n", text)
    if not lines:
        return text
    block = "\n".join([HEAD, START, *lines, END]) + "\n"
    anchor = "\n## 확실도" if kind == "daily" else "\n## 미확정"
    i = text.find(anchor)
    if i < 0:
        i = text.rfind("\n←")
    if i < 0:
        return text.rstrip("\n") + "\n\n" + block
    return text[:i].rstrip("\n") + "\n\n" + block + text[i:]


def apply(events, wiki, today, dry_run=False):
    live, changed = active(events), []
    for path in sorted((wiki / SCHED).glob("일정-*-*.md")):
        m = re.fullmatch(r"일정-(일간|주간)-(\d{4}-\d{2}-\d{2})\.md", path.name)
        if not m:
            continue
        kind = "daily" if m.group(1) == "일간" else "weekly"
        text = read(path)
        new = render(text, kind, [line(e, kind == "weekly") for e in events_for(kind, day(m.group(2)), live)])
        if new == text:
            continue
        changed.append(path.name)
        if not dry_run:
            write(path, new, today)
    return changed + months(live, wiki, today, dry_run)


def read(p):
    return p.read_bytes().decode("utf-8").replace("\r\n", "\n")


def write(path, text, today):
    """Stamp `updated`, keep the file's line endings."""
    text = re.sub(r"^updated: .*$", f"updated: {today}", text, count=1, flags=re.M)
    if b"\r\n" in path.read_bytes():
        text = text.replace("\n", "\r\n")
    path.write_bytes(text.encode("utf-8"))


def front(text):
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    return {k: v.strip().strip("\"'") for k, v in re.findall(r"^(\w+):[ \t]*(.*)$", m[1], re.M)} if m else {}


def month_end(y, m):
    return dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)


def timeline_period(stem, fm):
    """(start, end) from period_start/period_end, else the YYYY-MM or YYYY-MM-MM in the name; None if neither."""
    try:
        return day(fm["period_start"]), day(fm["period_end"])
    except (KeyError, ValueError):
        pass
    m = re.search(r"(20\d\d)-(\d\d)(?:-(\d\d))?(?!\d)", stem)
    if not m or not 1 <= int(m[2]) <= 12:
        return None
    last = int(m[3]) if m[3] and int(m[2]) < int(m[3]) <= 12 else int(m[2])
    return dt.date(int(m[1]), int(m[2]), 1), month_end(int(m[1]), last)


def month_keys(a, b):
    y, m = a.year, a.month
    while (y, m) <= (b.year, b.month):
        yield f"{y}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def months(live, wiki, today, dry_run):
    """Write each 일정-월간-YYYY-MM page whose content changed, and the hub's month list. Returns changed names."""
    weeks, tls = {}, {}
    for p in sorted((wiki / SCHED).glob("일정-주간-*.md")):
        text = read(p)
        start, h1 = day(p.stem[-10:]), re.search(r"^# (?:주간 일정 )?(.*)$", text, re.M)
        end = front(text).get("week_end") or str(start + dt.timedelta(days=4))
        for k in month_keys(start, day(end)):
            weeks.setdefault(k, []).append(f"- [[{p.stem}]] — {h1[1] if h1 else p.stem}")
    for p in sorted(wiki.rglob("*-타임라인.md")):
        fm = front(read(p))
        period = None if p.parent.name == SCHED else timeline_period(p.stem, fm)
        if period:
            row = (period[0], f"- [[{p.stem}|{fm.get('title') or p.stem}]] ({period[0]} ~ {period[1]})")
            for k in month_keys(*period):
                tls.setdefault(k, {}).setdefault(fm.get("kind") or "운영", []).append(row)
    keys = sorted(set(weeks) | set(tls))
    changed = []
    for i, k in enumerate(keys):
        first = dt.date.fromisoformat(f"{k}-01")
        last = month_end(first.year, first.month)
        evs = [e for e in live if span(e)[0] <= last and span(e)[1] >= first]
        groups = tls.get(k, {})
        body = [f"# {k} 월간 일정", "", "이 달의 주간 일정, 자동 갱신 일정, 타임라인을 모은 페이지다. "
                "llm-wiki-schedule-refresh의 apply_events.py가 통째로 다시 쓰므로 직접 고치지 않는다.", ""]
        if weeks.get(k):
            body += ["## 주간 일정", *weeks[k], ""]
        if evs:
            body += [HEAD, *[line(e, True) for e in evs], ""]
        if groups:
            body.append("## 타임라인")
            for kind in [*KINDS, *sorted(set(groups) - set(KINDS))]:
                if groups.get(kind):
                    body += ["", f"### {kind}", *[r for _, r in sorted(groups[kind])]]
            body.append("")
        prev = f"[[일정-월간-{keys[i - 1]}]] · " if i else ""
        nxt = f" · [[일정-월간-{keys[i + 1]}]]" if i + 1 < len(keys) else ""
        body.append(f"← {prev}[[{HUB}]]{nxt} →")
        rows = weeks.get(k, []) + [r for g in groups.values() for _, r in sorted(g)]
        related = ", ".join(dict.fromkeys([HUB, *(LINK.search(r)[1] for r in rows)]))
        path = wiki / SCHED / f"일정-월간-{k}.md"
        old = read(path) if path.exists() else ""
        ofm = front(old)

        def page(updated):
            return "\n".join(["---", "type: schedule", f'title: "월간 일정 {k}"', f"tags: [일정, 월간, {k}]",
                              f"related: [{related}]", f"created: {ofm.get('created') or today}",
                              f"updated: {updated}", f"month: {k}", "---", *body]) + "\n"

        if page(ofm.get("updated") or today) == old:
            continue
        changed.append(path.name)
        if not dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(page(today).encode("utf-8"))
    hub = wiki / SCHED / f"{HUB}.md"
    if hub.exists():
        text = read(hub)
        rows = [f"- [[일정-월간-{k}|{k}]] — 주간 {len(weeks.get(k, []))} · "
                f"타임라인 {sum(len(v) for v in tls.get(k, {}).values())}" for k in keys]
        new = M_BLOCK.sub(lambda _: "\n".join([M_START, *rows, "<!-- auto:months:end -->"]), text)
        if new != text:
            changed.append(hub.name)
            if not dry_run:
                write(hub, new, today)
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", required=True)
    ap.add_argument("--events", default=str(DATA / "events.json"))
    ap.add_argument("--wiki", default=str(WIKI))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    events = json.loads(pathlib.Path(args.events).read_text(encoding="utf-8"))
    for e in events:
        span(e)  # fail fast on a malformed date before touching any page
    changed = apply(events, pathlib.Path(args.wiki), args.today, args.dry_run)
    print(json.dumps({"events": len(events), "changed": changed, "dry_run": args.dry_run}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
