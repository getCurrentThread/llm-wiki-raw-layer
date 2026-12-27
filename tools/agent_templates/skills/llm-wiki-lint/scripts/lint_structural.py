"""Structural lint for a wiki vault (after llm_wiki v0.6.13's lint-structural-core.ts). Report only.

Findings: orphan (no inbound [[link]]), no-outlinks, broken-link (with a close-match suggestion), bad-frontmatter,
missing-source (a `sources` entry that is no file and no page), index-duplicate and index-path (index.md's list lines).
Links from the aggregate pages index/log/overview do not count as inbound, so a page listed only in
index.md is still an orphan. Honors <project>/lint-config.json: ignoreOrphan, ignoreNoOutlinks,
ignorePages (slugs or wiki-relative paths).

python -s -B lint_structural.py [--project DIR] [--json]
"""
import argparse
import collections
import contextlib
import difflib
import json
import pathlib
import re
import sys

DATA = pathlib.Path.home() / "llm-wiki-data"
DEFAULT_PROJECT = str(DATA / "second-brain")
LINK = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|(?:(?!\[\[)[^\]])*)?\]\]")     # [[ ends it: else many take minutes
CODE = re.compile(r"^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[`~]*[ \t]*\r?$|\Z)|`[^`\n]*`", re.S | re.M)
AGGREGATE = {"index", "log", "overview"}
FM = re.compile(r"^---\r?\n(.*?)\r?\n---", re.S)
QUOTED = re.compile(r'"(?:[^"\\]|\\(?:[0abtnvfre "/\\N_LP]|x[\da-fA-F]{2}|u[\da-fA-F]{4}|U[\da-fA-F]{8}))*"|\'(?:[^\']|\'\')*\'')
STRING = r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\''            # a quoted value, whatever it escapes
ITEM = re.compile(STRING + r'|#.*|[^\s,\[\]"\'][^,\]]*')     # of an inline list, or the comment that ends the line
RECENT = "Recently Updated"     # the section of index.md the former desktop app wrote: it repeats the others' lines


def norm(target):
    t = target.strip().replace("\\", "/")
    t = t[5:] if t.lower().startswith("wiki/") else t
    return (t[:-3] if t.lower().endswith(".md") else t).lower()


def base(key):
    return key.rsplit("/", 1)[-1]


def _plain(v):
    """The text of a one-line YAML value: unquoted, or without the comment after it."""
    if not (m := re.match(STRING, v)):
        return re.sub(r"(^|\s)#.*", "", v).strip()
    with contextlib.suppress(ValueError):       # single quotes, an escape JSON lacks, half of a surrogate pair
        return json.loads(m[0]).encode("utf-8").decode("utf-8")
    return m[0][1:-1].replace("''", "'")


def frontmatter(text):
    """The frontmatter of a page, {key: its text, or its list of texts}, in the shape the vaults write: a one-line
    value, an inline list, a block list, a block text (joined to one line). A line YAML cannot read (frontmatter_error)
    spoils its own key only; of a repeated key the first counts."""
    m, out, key, block = FM.match(text), {}, None, None
    for line in m[1].splitlines() if m else ():
        if new := re.match(r"([\w-]+):\s*(.*)$", line):
            key, block = new[1] if new[1] not in out else None, re.match(r"[|>][-+\d]*(\s+#.*)?$", new[2])
            if key:
                v = "" if block else new[2]
                out[key] = [_plain(x) for x in ITEM.findall(v) if x[0] != "#"] if v.startswith("[") else _plain(v)
        elif not block and line.lstrip().startswith("#"):
            continue
        elif key and (item := re.match(r"\s*- +(.*)$", line)):
            out[key] = [*as_list(out[key]), _plain(item[1])]
        elif key and line[:1] == " " and isinstance(out[key], str):
            out[key] = f"{out[key]} {line.strip()}".strip()
    return out


def as_list(value):
    """A frontmatter value as a list: `tags: stub` is a list of one, an absent or empty one none."""
    return value if isinstance(value, list) else [value] if value else []


def plain(text):
    """Mask code without moving headings or links in the original text."""
    return CODE.sub(lambda m: re.sub(r"[^\r\n]", "\0", m[0]), text)


def is_stub(text):
    return "stub" in as_list(frontmatter(text).get("tags"))


def page_sources(text):
    return as_list(frontmatter(text).get("sources"))


def bad_value(v, flow=False):
    """Why YAML cannot read the one-line value `v` of a key or list item, or None. `flow`: `v` is inside [ ] or { }."""
    if v[:1] in ('"', "'"):
        m = QUOTED.match(v)
        if not m:
            return "a quoted value that does not end, or a backslash in double quotes that is no YAML escape"
        return None if re.match(r"\s*$|\s+#", v[m.end():]) else "text after the closing quote"
    if v[:1] in ("[", "{") and not flow:
        depth, rest = 0, QUOTED.sub("x", v)
        for i, c in enumerate(rest):
            depth += (c in "[{") - (c in "]}")
            if not depth:
                return None if re.match(r"\s*$|\s+#", rest[i + 1:]) else "text after the closing bracket"
        return "a list that does not end on its line"
    if v[:1] in ("@", "`", "%", "]", "}", ",", "*") or re.match(r"[-?:](\s|$)", v):
        return f"an unquoted value that starts with {v[0]}"
    v = re.split(r"\s#", v)[0].rstrip()
    return 'an unquoted value that holds ": "' if re.search(r":(\s|$)", v) else None


def frontmatter_error(text):
    """Why a page's frontmatter cannot be used, or None: no --- block, a line YAML cannot read (checked for the shape
    the vaults write: keys with a one-line value, a block text or an indented list), no type or no title."""
    m = FM.match(text)
    if not m:
        return "no --- block"
    keys, block = {}, False
    for n, line in enumerate(m[1].splitlines(), 2):
        if not line.strip() or line.lstrip().startswith("#") or (block and line[0] == " "):
            continue
        key = re.match(r"([\w-]+):(?:\s+(.*))?$", line)
        item = re.match(r"\s*- +(.*)$", line) or re.match(r"\s+[\w-]+:(?:\s+(.*))?$", line)
        if not (key or item):
            return f"line {n} is no `key: value`"
        value = (key[2] if key else item[1]) or ""
        if key:
            keys[key[1]] = value.strip()
        block = bool(re.match(r"[|>][-+\d]*\s*(#.*)?$", value))
        why = None if block else bad_value(value.strip())
        if why:
            return f"line {n}: {why}"
    lost = [k for k in ("type", "title") if keys.get(k, "") in ("", '""', "''")]
    return f"no {' and no '.join(lost)}" if lost else None


def index_lines(text):
    """(section, link as written) of each list line of index.md: its first link is the page it lists."""
    section = ""
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
        elif line.startswith("- ") and (m := LINK.search(line)):
            yield section, m[1].strip()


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
    # dev-brain's sources stayed there or moved there: second-brain was split, a project vault holds pages only
    dev = (DATA if project.name == ".dev-brain" else project.parent) / "dev-brain"
    roots = [v / "raw" / "sources" for v in (project, dev)]

    inbound = dict.fromkeys(pages, 0)
    outlinks = {}
    findings = []
    for key, path in pages.items():
        raw = path.read_text(encoding="utf-8", errors="replace")
        text = plain(raw)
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
        if skip or base(key) in AGGREGATE or is_stub(raw):
            continue
        why = frontmatter_error(raw)
        if why:
            findings.append({"type": "bad-frontmatter", "severity": "warning", "page": key, "detail": why})
        for s in () if why else page_sources(raw):      # a line YAML cannot read gives cut-off names
            rel = pathlib.PurePath(s)       # looked for below the roots only: Windows would sign in to a \\server\share
            inside = not (rel.anchor or ".." in rel.parts)
            if not (inside and any((r / rel).is_file() for r in roots) or norm(s) in resolve):
                findings.append({"type": "missing-source", "severity": "info", "page": key,
                                 "detail": f"source {s} not found"})

    for key in pages:
        if key in ignored or base(key) in ignored or base(key) in AGGREGATE:
            continue
        if not cfg.get("ignoreOrphan") and inbound[key] == 0:
            findings.append({"type": "orphan", "severity": "info", "page": key,
                             "detail": "No other content page links to this page."})
        if not cfg.get("ignoreNoOutlinks") and not outlinks[key]:
            findings.append({"type": "no-outlinks", "severity": "info", "page": key,
                             "detail": "This page has no [[wikilink]] references."})

    listed = collections.defaultdict(list)
    for section, link in index_lines(pages["index"].read_text(encoding="utf-8", errors="replace")) \
            if "index" in pages else ():
        key = norm(link)
        target = resolve.get(key) or resolve.get(base(key))
        if not target or target in ignored or base(target) in ignored:
            continue                                   # no such page: broken-link
        if "/" in key and key != target:
            findings.append({"type": "index-path", "severity": "warning", "page": target,
                             "detail": f"index.md names it as [[{link}]]", "suggestedTarget": target})
        if section != RECENT:
            listed[target].append(section)
    findings += [{"type": "index-duplicate", "severity": "info", "page": key,
                  "detail": f"{len(at)} lines of index.md list it: {', '.join(at)}"}
                 for key, at in listed.items() if len(at) > 1]
    return {"pages": len(pages), "findings": findings}


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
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
