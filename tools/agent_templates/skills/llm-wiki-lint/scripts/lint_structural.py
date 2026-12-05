"""Structural lint for the second-brain wiki vault (after llm_wiki v0.6.13's lint-structural-core.ts).

Findings: orphan (no inbound [[link]]), no-outlinks, broken-link (with a close-match suggestion).
Links from the aggregate pages index/log/overview do not count as inbound, so a page listed only in
index.md is still an orphan. Honors <project>/lint-config.json: ignoreOrphan, ignoreNoOutlinks,
ignorePages (slugs or wiki-relative paths).

python -s -B lint_structural.py [--project DIR] [--json]
"""
import argparse
import collections
import difflib
import json
import pathlib
import re
import sys

DEFAULT_PROJECT = str(pathlib.Path.home() / "llm-wiki-data" / "second-brain")
LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
AGGREGATE = {"index", "log", "overview"}


def norm(target):
    t = target.strip().replace("\\", "/")
    t = t[5:] if t.lower().startswith("wiki/") else t
    return (t[:-3] if t.lower().endswith(".md") else t).lower()


def base(key):
    return key.rsplit("/", 1)[-1]


def lint(project):
    wiki = project / "wiki"
    cfg_path = project / "lint-config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    ignored = {norm(p) for p in cfg.get("ignorePages", [])}

    pages = {}
    for p in sorted(wiki.rglob("*.md")):
        if any(part.startswith(".") for part in p.relative_to(wiki).parts):
            continue
        pages[norm(str(p.relative_to(wiki)))] = p
    resolve = {}
    for key in pages:
        resolve.setdefault(key, key)
        resolve.setdefault(base(key), key)
    names = sorted({base(k) for k in pages})

    inbound = dict.fromkeys(pages, 0)
    outlinks = {}
    findings = []
    for key, path in pages.items():
        text = CODE.sub("", path.read_text(encoding="utf-8", errors="replace"))
        links = [norm(m) for m in LINK.findall(text)]
        outlinks[key] = links
        skip = key in ignored or base(key) in ignored
        for link in links:
            target = resolve.get(link) or resolve.get(base(link))
            if target:
                if target != key and base(key) not in AGGREGATE:
                    inbound[target] += 1
            elif not skip:
                close = difflib.get_close_matches(base(link), names, n=1, cutoff=0.6)
                findings.append({"type": "broken-link", "severity": "warning", "page": key,
                                 "detail": f"[[{link}]] target not found", "brokenTarget": link,
                                 "suggestedTarget": resolve[close[0]] if close else None})

    for key in pages:
        if key in ignored or base(key) in ignored or base(key) in AGGREGATE:
            continue
        if not cfg.get("ignoreOrphan") and inbound[key] == 0:
            findings.append({"type": "orphan", "severity": "info", "page": key,
                             "detail": "No other content page links to this page."})
        if not cfg.get("ignoreNoOutlinks") and not outlinks[key]:
            findings.append({"type": "no-outlinks", "severity": "info", "page": key,
                             "detail": "This page has no [[wikilink]] references."})
    return {"pages": len(pages), "findings": findings}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=DEFAULT_PROJECT)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    result = lint(pathlib.Path(args.project))
    counts = collections.Counter(f["type"] for f in result["findings"])
    if args.json:
        print(json.dumps({**result, "counts": counts}, ensure_ascii=False, indent=1))
    else:
        print(f"pages={result['pages']} " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))
        for f in result["findings"]:
            hint = f" -> {f['suggestedTarget']}" if f.get("suggestedTarget") else ""
            print(f"[{f['severity']}] {f['type']} {f['page']}: {f['detail']}{hint}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
