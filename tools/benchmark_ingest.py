"""Opt-in real model comparison on synthetic vaults. Prints usage and checks only."""
import argparse
import json
import random
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "agent_templates/skills/llm-wiki-ingest/scripts"))
import engines
import ingest_runner as runner

TODAY = "2026-12-27"
LONG = "mattermost/시설 점검 (abcd1234)/2026-10.md"
ONE = "mattermost/운영 회의 (01234567)/2026-11.md"
TWO = "mattermost/운영 회의 (01234567)/2026-12.md"
OLD = "archive/2025.md"


def put(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def fixture(root, case):
    templates = ROOT / "vault_templates"
    rules = (templates / "rules.md").read_text("utf-8").rstrip("\n")
    for name in ("schema.md", "purpose.md", "wiki/overview.md", "wiki/index.md", "wiki/log.md"):
        text = (templates / "second-brain" / name).read_text("utf-8")
        put(root, name, text.replace("{{RULES}}", rules).replace("{{TODAY}}", TODAY))
    if case in ("long", "prose"):
        rng = random.Random(723)
        lines = ["# 시설 정기 점검 일지", "정상 점검과 별도로 조치가 필요한 예외 세 건을 기록했다."]
        for day in range(1, 31):
            lines.append(f"## 2026-10-{day:02}")
            if case == "long":
                for i in range(48):
                    action = rng.choice(("inspected seals", "tested switch", "checked cable", "cleared vents"))
                    lines.append(f"- {i//2:02}:{30*(i%2):02} Bay {rng.randrange(1, 21):02}: {action}, normal operation.")
            else:
                for i in range(12):
                    site = rng.choice(("gallery", "workshop", "service corridor", "hall", "warehouse"))
                    task = rng.choice(("inspected the door seals", "checked the roof drain", "tested the window latch",
                                       "checked the lighting", "examined the ventilation grilles"))
                    method = rng.choice(("a visual check", "a routine walk-through", "the morning review", "a second pass"))
                    status = rng.choice(("The area remained open.", "No disruption was necessary.",
                                         "The room was available as usual.", "Normal service continued."))
                    lines.append(f"\nIn {site} {day}-{i+1}, the maintenance team {task} during {method}. "
                                 f"All results were within the normal range and no repairs were required. {status}")
            if day == 1:
                lines.append("예외. 2026-10-01 오전 8시 누수로 A-173 창구를 폐쇄하고 임시 창구 B-258로 옮겼다.")
            if day == 15:
                lines.append("예외. 2026-10-15 환기 오류로 C-492의 점검 기한을 2026-10-18에서 2026-10-22로 연장했다.")
            if day == 30:
                lines.append("예외. 2026-10-30 배선 교체 후 D-681 창구를 17:45에 다시 열었다.")
        put(root, "raw/sources/" + LONG, "\n".join(lines))
        return {LONG: ["A-173", "B-258", "C-492", "2026-10-18", "2026-10-22", "D-681", "17:45"]}
    put(root, "raw/sources/" + OLD, "기존 설비 기록")
    index = root / "wiki/index.md"
    for key, code in (("은하공방", "E-371"), ("구름창고", "G-896")):
        put(root, f"wiki/entities/{key}.md",
            f'---\ntype: entity\ntitle: {key}\ncreated: 2025-01-01\nupdated: 2025-01-01\ntags: [시설]\n'
            f'related: []\nsources: ["{OLD}"]\n---\n# {key}\n\n기존 시설 코드 {code}.\n\n## Related\n')
        put(root, "wiki/index.md", index.read_text("utf-8").replace("## Entities\n", f"## Entities\n- [[entities/{key}|{key}]] — 시설\n"))
    put(root, "raw/sources/" + ONE, "## 2026-11-10\n은하공방과 구름창고의 합동 운영 회의. 은하공방은 장비 X-314를 "
        "2026-12-08 구름창고에 인계하기로 확정했다. 구름창고는 하역장 R-53을 예약했다.")
    put(root, "raw/sources/" + TWO, "## 2026-12-01\n은하공방과 구름창고가 합동 운영 회의에서 인계일을 변경했다. "
        "폭설 예보로 은하공방 장비 X-314의 구름창고 인계일은 2026-12-08에서 2026-12-11로 연기됐다. 구름창고 하역장은 R-53 그대로다.")
    return {ONE: ["X-314", "2026-12-08", "R-53"], TWO: ["X-314", "2026-12-08", "2026-12-11", "폭설", "R-53"]}


def trial(case, draft):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        expected = fixture(root, case)
        state = {"files": {}}
        pending, held = runner.scan(root, state, apps=["mattermost"])
        records = []
        session = engines.Session("claude-code", "sonnet")
        for batch, part in runner.jobs(state, runner.plan(pending), [x["path"] for x in held["oversize"]]):
            rec = runner.run_batch(root, state, batch, TODAY, root / "reject", session, part, allow_draft=draft)
            records.append(rec)
            print(json.dumps({k: rec[k] for k in ("outcome", "model", "turns", "tokens", "draft", "verified",
                                                  "calls", "done")}), flush=True)
            if rec["outcome"] != "ok":
                break
        wiki = root / "wiki"
        named = runner.named(root)
        index = (wiki / "index.md").read_text("utf-8")
        checks = {"completed": all(state["files"][s]["status"] == "done" for s in expected),
                  "logged": "ingest |" in (wiki / "log.md").read_text("utf-8")}
        for i, (s, facts) in enumerate(expected.items()):
            # A correction can cause a previous month's page to cite the new source as well.
            slug = re.sub(r"[\W_]+", "-", s[:-3].lower()).strip("-")
            files = named[s]
            page = (wiki / "sources" / (slug + ".md")).read_text("utf-8") if slug + ".md" in files else ""
            checks[f"facts{i}"] = [x in page for x in facts]
            checks[f"indexed{i}"] = index.count("[[sources/" + slug) == 1
            if case == "complex":
                checks[f"links{i}"] = all("[[" + k in page or "[[entities/" + k in page for k in ("은하공방", "구름창고"))
        if case == "complex":
            for key, code in (("은하공방", "E-371"), ("구름창고", "G-896")):
                page = (wiki / f"entities/{key}.md").read_text("utf-8")
                checks[code] = [x in page for x in (code, "2025-01-01", OLD, ONE, TWO, "2026-12-08", "2026-12-11")]
        lint = [f["type"] for f in runner.lint(root)["findings"]]
        checks["structural"] = not (set(lint) - ({"orphan", "no-outlinks"} if case != "complex" else set()))
        if draft:
            checks["verified"] = bool(records) and all(r["verified"] for r in records)
        checks["usage"] = all(r["tokens"] and r["outcome"] == "ok" and not r["restored"] for r in records)
        print(json.dumps(dict(case=case, draft=draft, chars=sum(len((root / "raw/sources" / s).read_text("utf-8")) for s in expected),
                              checks=checks, lint=lint, citations=[len(named[s]) for s in expected],
                              total=sum(r["tokens"]["total"] for r in records) if all(r["tokens"] for r in records) else None)), flush=True)
        return all(all(v) if isinstance(v, list) else v for v in checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true", help="use the signed-in Claude plan")
    parser.add_argument("case", choices=["long", "prose", "complex"])
    parser.add_argument("mode", choices=["editor", "draft"])
    args = parser.parse_args()
    engines.engine_cli.claude_plan()
    sys.exit(0 if trial(args.case, args.mode == "draft") else 1)
