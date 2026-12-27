"""python -s -B -m tools.token_usage — aggregate retained job logs without printing their contents."""
import json

from config.settings import DATA_PARENT

JOBS = ("ingest", "ingest-dev", "digest", "morning-brief", "schedule-refresh")
FIELDS = ("new", "cached", "written", "output")


def totals(path):
    counts = dict.fromkeys(FIELDS, 0)
    measured = unknown = 0
    with path.open("rb") as log:
        for line in log:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or not (row.get("kind") in ("batch", "part", "digest")
                                                 or "claude" in row or row.get("type") == "result"):
                continue
            usage = row.get("tokens")
            if not isinstance(usage, dict):
                raw = row.get("usage")
                raw = raw if isinstance(raw, dict) else {}
                usage = dict(new=raw.get("input_tokens"), cached=raw.get("cache_read_input_tokens", 0),
                             written=raw.get("cache_creation_input_tokens", 0), output=raw.get("output_tokens"))
            if any(type(usage.get(k)) is not int or usage[k] < 0 for k in FIELDS):
                unknown += 1
                continue
            measured += 1
            for k in FIELDS:
                counts[k] += usage[k]
    return dict(measured=measured, unknown=unknown, **counts, total=sum(counts.values()))


def main():
    jobs = {}
    for name in JOBS:
        path = DATA_PARENT / "jobs" / name / "run.log"
        if path.is_file():
            jobs[name] = totals(path)
    print(json.dumps(dict(jobs=jobs, measured_tokens=sum(v["total"] for v in jobs.values()),
                          unknown_records=sum(v["unknown"] for v in jobs.values())), indent=2))


if __name__ == "__main__":
    main()
