"""Hub sync for the second-brain wiki: put pages that no hub links to into the best-matching hub section.

Ingest writes source, entity and concept pages but never adds them to the hub pages (synthesis pages tagged
`hub`). This script reads every hub, scores each page no hub lists by the hubs of the pages it links to or
is linked from (plus tags and slug words learned from current hub members), and appends `- [[stem|title]]` to the
best hub section. Source pages go to that hub's `## 출처` (under their channel when the section has channel
subsections). Pages with too little evidence wait for a later run.

python -s -B hub_sync.py [--project DIR] [--state DIR] [--dry-run] [--force] [--eval]
- Task Scheduler runs it every 15 minutes (\\llm-wiki\\hub-sync, pythonw); ingest_runner.py runs it (--force) after
  its calls.
- Skips while an ingest run holds its lock (ingest_runner.py), while wiki files are still changing, and when nothing
  changed since the last run (unless --force).
- Never moves a page that is already in a hub. A page someone removed from a hub by hand is not re-added
  (state.json "user_removed"); pages in config.json "exclude" are never placed.
- If a hub drops many members at once and they end up in no hub (an ingest rewrote it), the last snapshot is
  restored and the damaged copy kept in damaged/.
- --eval: hides each ingest's pages from the hubs and checks where this script would put them back; writes nothing.
"""
import argparse
import collections
import copy
import datetime
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import sys
import time
import traceback

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "llm-wiki-lint" / "scripts"))
from lint_structural import CODE, LINK, base, norm  # noqa: E402
from ingest_runner import held, log  # noqa: E402  (this folder is on sys.path: it holds this script)

DATA = pathlib.Path.home() / "llm-wiki-data"
PROJECT = DATA / "second-brain"
STATE = DATA / "jobs" / "hub-sync"
FM = re.compile(r"^---\r?\n(.*?)\r?\n---[ \t]*(\r?\n|$)", re.S)
LINE_LINK = re.compile(r"^- \[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
H2 = re.compile(r"^## (.+?)\s*$")
H3 = re.compile(r"^### (.+?)\s*$")
NAV = {"related", "하위 허브", "주제 허브"}
SKIP_PREFIX = ("일정-일간-", "일정-주간-", "일정-월간-")  # schedule pages, managed by llm-wiki-schedule-refresh
AGGREGATE = {"index", "log", "overview"}
CHANNEL = {"mattermost": "Mattermost", "kakaotalk": "카카오톡", "xlsx": "엑셀 시트", "gdrive": "Google Drive",
           "gmail": "Gmail", "notion": "Notion", "discord": "Discord"}
TRAINEE_TAGS = {"교육생", "구직자", "수료생"}
DEFAULT_CONFIG = {
    "super_nodes": [],     # pages linked from everywhere (the owner, the organisation): not evidence for a hub
    "exclude": [],
    "min_score": 0.8,      # best hub score needed to place a content page
    "min_share": 0.5,      # best hub's share of all hub scores (both tuned with --eval: ~90% right hub, ~52% placed)
    "src_min_share": 0.6,  # a source page goes to the hub holding this share of its placed neighbours
    "tag_weight": 0.6,
    "token_weight": 0.4,
    "settle_seconds": 120,  # wait until no wiki file changed for this long
    "damage_ratio": 0.3,   # a hub orphaning this share of its members (and >= damage_min) at once is restored
    "damage_min": 5,
}


# ---------- reading the wiki ----------

class Wiki:
    def __init__(self, project, cfg):
        self.project, self.cfg = project, cfg
        self.dir = project / "wiki"
        self.paths = {}
        for p in sorted(self.dir.rglob("*.md")):
            if not any(part.startswith(".") for part in p.relative_to(self.dir).parts):
                self.paths[norm(str(p.relative_to(self.dir)))] = p
        self.res = {}
        for k in self.paths:
            self.res.setdefault(k, k)
            self.res.setdefault(base(k), k)
        self.fm, self.raw = {}, {}
        for k, p in self.paths.items():
            t = p.read_bytes().decode("utf-8", errors="replace")
            self.raw[k] = t
            m = FM.match(t)
            try:
                fm = yaml.safe_load(m.group(1)) if m else {}
            except yaml.YAMLError:
                fm = {}
            self.fm[k] = fm if isinstance(fm, dict) else {}
        self.hubs = {k for k in self.paths if k.startswith("synthesis/")
                     and ("hub" in self.tags(k) or base(k).endswith("허브"))}
        self.super = {self.resolve(x) for x in cfg["super_nodes"]} - {None}
        self.nbrs = collections.defaultdict(set)
        for k in self.paths:
            if base(k) in AGGREGATE:
                continue
            for y in self.outlinks(k):
                if y != k:
                    self.nbrs[k].add(y)
                    self.nbrs[y].add(k)
        self.parse_hubs()

    def resolve(self, target):
        t = norm(str(target))
        return self.res.get(t) or self.res.get(base(t))

    def tags(self, k):
        tags = self.fm[k].get("tags") or []
        return [str(t).strip().lower() for t in (tags if isinstance(tags, list) else [tags]) if str(t).strip()]

    def title(self, k):
        t = " ".join(str(self.fm[k].get("title") or self.paths[k].stem).split())  # a block-scalar title has newlines
        return t.replace("[", "(").replace("]", ")").replace("|", "/")

    def outlinks(self, k):
        out = {self.resolve(m) for m in LINK.findall(CODE.sub("", self.raw[k]))}
        rel = self.fm[k].get("related") or []
        out |= {self.resolve(str(r).strip("[]")) for r in (rel if isinstance(rel, list) else [rel])}
        return out - {None}

    def content(self, k):
        """A page hubs are meant to list."""
        return (k not in self.hubs and base(k) not in AGGREGATE and not base(k).startswith(SKIP_PREFIX)
                and "/" in k)

    def parse_hubs(self):
        """member[k] -> [(hub, section)] for content sections; src_member[k] -> [hub] for 출처 sections;
        nav: pages a hub lists only under Related (a cohort hub's own cohort entity), which need no placing."""
        self.member, self.src_member = collections.defaultdict(list), collections.defaultdict(list)
        self.dead, self.nav = collections.defaultdict(list), set()
        for h in self.hubs:
            sec = None
            for ln in self.raw[h].replace("\r\n", "\n").split("\n"):
                m2 = H2.match(ln)
                if m2:
                    sec = m2.group(1)
                    continue
                m = LINE_LINK.match(ln)
                if not m or sec is None:
                    continue
                k = self.resolve(m.group(1))
                if sec.casefold() in NAV:
                    self.nav.add(k)
                elif k is None:
                    self.dead[h].append(ln)
                elif k in self.hubs:
                    continue
                elif "출처" in sec:
                    self.src_member[k].append(h)
                else:
                    self.member[k].append((h, sec))

    def in_hub(self, k):
        return k in self.member or k in self.src_member or k in self.nav

    def hub_members(self, h):
        return ({k for k, v in self.member.items() if any(x[0] == h for x in v)}
                | {k for k, v in self.src_member.items() if h in v})


# ---------- scoring ----------

def tokens(k):
    return {w for w in re.split(r"[-_]", base(k)) if len(w) >= 2 and not w.isdigit()}


class Model:
    """Per-hub counts of tags, slug words and (hub, section) for every content member."""

    def __init__(self, wiki):
        self.w = wiki
        self.tag = collections.defaultdict(collections.Counter)
        self.tok = collections.defaultdict(collections.Counter)
        self.tag_sec = collections.defaultdict(collections.Counter)
        self.tok_sec = collections.defaultdict(collections.Counter)
        self.type_sec = collections.defaultdict(collections.Counter)
        for k, mem in wiki.member.items():
            self.add(k, mem, 1)

    def add(self, k, mem, sign):
        n = len(mem)
        for h, s in mem:
            for t in self.w.tags(k):
                self.tag[t][h] += sign / n
                self.tag_sec[(h, t)][s] += sign / n
            for t in tokens(k):
                self.tok[t][h] += sign / n
                self.tok_sec[(h, t)][s] += sign / n
            self.type_sec[(h, k.split("/")[0])][s] += sign / n

    def score(self, k, member, src_member):
        """(hub scores, section votes) for page k from neighbours, tags and slug words."""
        w, cfg = self.w, self.w.cfg
        hs, secs = collections.Counter(), collections.Counter()
        for n in w.nbrs[k] - w.super - w.hubs:
            wt = 2 / math.log2(max(len(w.nbrs[n]), 2) + 1)  # a timeline linking 60 pages says little about each
            mem = member.get(n)
            if mem:
                for h, s in mem:
                    hs[h] += wt / len(mem)
                    secs[(h, s)] += wt / len(mem)
            elif src_member.get(n):
                for h in src_member[n]:
                    hs[h] += wt * 0.5 / len(src_member[n])
        for table, keys, weight in ((self.tag, w.tags(k), cfg["tag_weight"]), (self.tok, tokens(k), cfg["token_weight"])):
            for t in keys:
                dist = {h: c for h, c in table[t].items() if c > 1e-9}
                tot = sum(dist.values())
                if tot >= 3:
                    for h, c in dist.items():
                        hs[h] += weight * c / tot
        return hs, secs

    def section(self, k, h, secs, sections):
        """Best content section of hub h for page k. Each signal (neighbours' sections, tags, slug words, where pages
        of this type sit) is normalised and summed; weights 1/1/1/2 were tuned with --eval."""
        cands = [s for s in sections if s.casefold() not in NAV and "출처" not in s]
        total = collections.Counter()
        for weight, votes in ((1, {s: v for (hh, s), v in secs.items() if hh == h}),
                              (1, sum((self.tag_sec[(h, t)] for t in self.w.tags(k)), collections.Counter())),
                              (1, sum((self.tok_sec[(h, t)] for t in tokens(k)), collections.Counter())),
                              (2, self.type_sec[(h, k.split("/")[0])])):
            votes = {s: v for s, v in votes.items() if s in cands and v > 1e-9}
            for s, v in votes.items():
                total[s] += weight * v / sum(votes.values())
        if k.startswith("queries/"):
            for s in cands:
                if "질문" in s:
                    total[s] += 2
        return max(sorted(total), key=total.get) if total else (cands[-1] if cands else None)

    def decide(self, hs):
        if not hs:
            return None
        best = max(sorted(hs), key=hs.get)
        if hs[best] >= self.w.cfg["min_score"] and hs[best] / sum(hs.values()) >= self.w.cfg["min_share"]:
            return best
        return None


# ---------- editing hub pages ----------

def hub_sections(text):
    return [m.group(1) for m in map(H2.match, text.split("\n")) if m]


def put(lines, at, block):
    """Insert block at `at`, separated by one blank line from any non-blank neighbour."""
    pre = [""] if at > 0 and lines[at - 1].strip() else []
    post = [""] if at < len(lines) and lines[at].strip() else []
    lines[at:at] = pre + block + post


def content_end(lines, start, end):
    """Index just after the last non-blank line in lines[start+1:end]."""
    r = end
    while r > start + 1 and not lines[r - 1].strip():
        r -= 1
    return r


def insert(text, section, line, sub=None):
    """Append `line` at the end of `## section` (or of its `### sub`), creating either if missing."""
    lines = text.split("\n")
    heads = [(n, H2.match(ln).group(1)) for n, ln in enumerate(lines) if H2.match(ln)]
    i = next((n for n, s in heads if s == section), None)
    if i is None:
        rel = next((n for n, s in heads if s.casefold() == "related"), len(lines))
        put(lines, content_end(lines, -1, rel), [f"## {section}", ""] + ([f"### {sub}", ""] if sub else []) + [line])
        return "\n".join(lines)
    j = next((n for n, _ in heads if n > i), len(lines))
    if sub:
        a = next((n for n in range(i + 1, j) if H3.match(lines[n]) and H3.match(lines[n]).group(1) == sub), None)
        if a is None:
            put(lines, content_end(lines, i, j), [f"### {sub}", "", line])
            return "\n".join(lines)
        i, j = a, next((n for n in range(a + 1, j) if H3.match(lines[n])), j)
    r = content_end(lines, i, j)
    if r == i + 1:  # empty section
        put(lines, r, [line])
    else:
        lines[r:r] = [line] + ([""] if r < len(lines) and lines[r].strip() else [])
    return "\n".join(lines)


def touch_updated(text, day):
    m = FM.match(text)
    if not m:
        return text
    head = re.sub(r"(?m)^updated: .*$", f"updated: {day}", text[:m.end()], count=1)
    return head + text[m.end():]


def channel(w, k):
    m = re.match(r"^\d+-([a-z]+)--", base(k))
    app = m.group(1) if m else None
    if not app:
        srcs = w.fm[k].get("sources") or []
        app = str(srcs[0]).split("/")[0].lower() if isinstance(srcs, list) and srcs else "기타"
    return CHANNEL.get(app, app)


def source_target(text):
    """(section, has channel subsections) for source links in a hub."""
    lines = text.split("\n")
    heads = [(n, H2.match(ln).group(1)) for n, ln in enumerate(lines) if H2.match(ln)]
    for idx, (n, s) in enumerate(heads):
        if "출처" in s:
            end = heads[idx + 1][0] if idx + 1 < len(heads) else len(lines)
            return s, any(H3.match(lines[x]) for x in range(n + 1, end))
    return "출처", True


# ---------- run ----------

def load_json(p, default):
    """`default` if p is missing. Raises if p exists but is not JSON of default's type: a corrupt state or config
    must stop the run, not silently drop user_removed or the exclude list."""
    if not p.exists():
        return default
    v = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(v, type(default)):
        raise ValueError(f"{p} is not a JSON {type(default).__name__}")
    return v


def save_json(p, obj):
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def busy(project, settle):
    if held():
        return "an ingest run is going"
    newest = max((p.stat().st_mtime for p in (project / "wiki").rglob("*.md")), default=0)
    if time.time() - newest < settle:
        return "wiki files changed in the last %ds" % settle
    return None


def signature(project):
    h = hashlib.sha1()
    for p in sorted((project / "wiki").rglob("*.md")):
        st = p.stat()
        h.update(f"{p}|{st.st_mtime_ns}|{st.st_size}\n".encode("utf-8"))
    return h.hexdigest()


def write_atomic(path, text, crlf, expect_raw, tmpdir):
    """Replace path with text (keeping its EOL) unless it changed since it was read. The temp file lives outside
    the wiki so the app never sees it."""
    if path.read_bytes().decode("utf-8", errors="replace") != expect_raw:
        raise RuntimeError(f"{path.name} changed during the run; retry next time")
    tmp = tmpdir / (path.name + ".tmp")
    tmp.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    os.replace(tmp, path)


def plan(w, state):
    """Decide what to add. Returns (adds {hub: [(section, sub, key)]}, pending [key], skipped {key: reason})."""
    model = Model(w)
    member = {k: list(v) for k, v in w.member.items()}
    src_member = {k: list(v) for k, v in w.src_member.items()}
    blocked = {w.resolve(x) for x in w.cfg["exclude"]} | {w.resolve(x) for x in state.get("user_removed", [])}
    adds, skipped = collections.defaultdict(list), {}
    todo = []
    for k in sorted(w.paths):
        if not w.content(k) or w.in_hub(k):
            continue
        if k in blocked or k in w.super:
            skipped[k] = "excluded"
        elif w.resolve(w.paths[k].stem) != k:  # [[stem]] would point at another folder's page of the same name
            skipped[k] = "ambiguous stem"
        elif k.startswith("entities/") and set(w.tags(k)) & TRAINEE_TAGS:
            skipped[k] = "trainee page"
        else:
            todo.append(k)
    content = [k for k in todo if not k.startswith("sources/")]
    for _ in range(3):  # pages placed in one pass are evidence for their neighbours in the next
        placed = False
        for k in content:
            if k in member:
                continue
            hs, secs = model.score(k, member, src_member)
            h = model.decide(hs)
            s = h and model.section(k, h, secs, hub_sections(w.raw[h].replace("\r\n", "\n")))
            if s:
                member[k] = [(h, s)]
                adds[h].append((s, None, k))
                placed = True
        if not placed:
            break
    sources = [k for k in todo if k.startswith("sources/")]
    for k in sources:
        votes = collections.Counter()
        for n in w.nbrs[k] - w.super - w.hubs:
            for h, _ in member.get(n, []):
                votes[h] += 1 / len(member[n])
        h = max(sorted(votes), key=votes.get) if votes else None
        if h and votes[h] / sum(votes.values()) >= w.cfg["src_min_share"]:
            sec, by_channel = source_target(w.raw[h].replace("\r\n", "\n"))
            adds[h].append((sec, channel(w, k) if by_channel else None, k))
            src_member[k] = [h]
    pending = [k for k in content + sources if k not in member and k not in src_member]
    return adds, pending, skipped


def check_damage(w, state, cfg):
    """Compare hubs with the last snapshot. Returns (hubs to restore, pages someone removed from a hub by hand).
    Only members that left a hub and are now in no hub count; moving a page between hubs is fine."""
    restore, removed_by_user = [], []
    for h in sorted(w.hubs):
        snap = set(state.get("members", {}).get(h, []))
        if not snap:
            continue
        lost = {k for k in snap - w.hub_members(h) if k in w.paths and not w.in_hub(k)}
        if lost and len(lost) >= max(cfg["damage_min"], cfg["damage_ratio"] * len(snap)):
            restore.append((h, sorted(lost)))
        else:
            removed_by_user += sorted(lost)
    return restore, removed_by_user


def run(project, state_dir, dry, force):
    cfg = dict(DEFAULT_CONFIG, **load_json(state_dir / "config.json", {}))
    state = load_json(state_dir / "state.json", {})
    now = datetime.datetime.now()
    if not force:
        why = busy(project, cfg["settle_seconds"])
        if why:
            return {"status": "skipped", "reason": why}
        if state.get("signature") == signature(project):
            return {"status": "skipped", "reason": "no wiki change since last run"}
    tmpdir = state_dir / "tmp"
    if not dry:
        tmpdir.mkdir(parents=True, exist_ok=True)
    w = Wiki(project, cfg)
    restore, removed_by_user = check_damage(w, state, cfg)
    restored = []
    for h, lost in restore:
        snap = state_dir / "hubs" / w.paths[h].name
        if not snap.exists():
            removed_by_user += lost
            continue
        restored.append(h)
        if not dry:
            dmg = state_dir / "damaged" / f"{w.paths[h].stem}-{now:%Y%m%d-%H%M%S}.md"
            dmg.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(w.paths[h], dmg)
            write_atomic(w.paths[h], snap.read_bytes().decode("utf-8"), False, w.raw[h], tmpdir)
    if restored and not dry:
        w = Wiki(project, cfg)  # re-read with the restored hubs
    state["user_removed"] = sorted(set(state.get("user_removed", [])) | set(removed_by_user))
    adds, pending, skipped = plan(w, state)

    changed = {}
    for h in sorted(set(adds) | set(w.dead)):
        dead = set(w.dead.get(h, []))
        text = "\n".join(ln for ln in w.raw[h].replace("\r\n", "\n").split("\n") if ln not in dead)
        for s, sub, k in adds.get(h, []):
            text = insert(text, s, f"- [[{w.paths[k].stem}|{w.title(k)}]]", sub)
        changed[h] = touch_updated(text, f"{now:%Y-%m-%d}")
    report = {"status": "ok", "time": now.isoformat(timespec="seconds"), "dry_run": dry,
              "added": [{"page": k, "hub": h, "section": f"{s} › {sub}" if sub else s}
                        for h, v in sorted(adds.items()) for s, sub, k in v],
              "pending": pending, "skipped": skipped, "restored": restored,
              "removed_dead": {h: len(v) for h, v in w.dead.items()}, "user_removed_new": removed_by_user}
    if dry:
        return report

    for h, text in changed.items():
        write_atomic(w.paths[h], text, "\r\n" in w.raw[h], w.raw[h], tmpdir)
    new_pending = [k for k in pending if k not in set(state.get("pending", []))]
    if report["added"] or restored or any(report["removed_dead"].values()) or new_pending:
        append_log(w, report, new_pending, tmpdir)
    w2 = Wiki(project, cfg)  # snapshot hubs as they are now
    (state_dir / "hubs").mkdir(parents=True, exist_ok=True)
    state["members"] = {}
    for h in w2.hubs:  # via tmp: a half-copied snapshot would later be "restored" over a hub
        shutil.copy2(w2.paths[h], tmpdir / w2.paths[h].name)
        os.replace(tmpdir / w2.paths[h].name, state_dir / "hubs" / w2.paths[h].name)
        state["members"][h] = sorted(w2.hub_members(h))
    state.update(pending=pending, signature=signature(project), last_run=report["time"])
    save_json(state_dir / "state.json", state)
    save_json(state_dir / "last-run.json", report)
    return report


def append_log(w, report, new_pending, tmpdir):
    p = w.dir / "log.md"
    raw = p.read_bytes().decode("utf-8")
    stem = lambda k: w.paths[k].stem if k in w.paths else base(k)  # noqa: E731
    lines = [f"## [{report['time'][:10]}] hub-sync | 허브 배치 {len(report['added'])}건", ""]
    lines += [f"- [[{stem(a['page'])}]] → [[{stem(a['hub'])}]] ({a['section']})" for a in report["added"]]
    lines += [f"- 스냅샷에서 복구한 허브: [[{stem(h)}]] (손상본은 jobs/hub-sync/damaged/)" for h in report["restored"]]
    lines += [f"- [[{stem(h)}]]에서 대상이 없는 링크 {n}줄 삭제" for h, n in report["removed_dead"].items() if n]
    if new_pending:
        lines.append("- 근거 부족으로 보류: " + ", ".join(f"[[{stem(k)}]]" for k in new_pending))
    text = raw.replace("\r\n", "\n").rstrip("\n") + "\n\n" + "\n".join(lines) + "\n"
    write_atomic(p, text, "\r\n" in raw, raw, tmpdir)


# ---------- evaluation ----------

def evaluate(project, cfg):
    """Leave-one-ingest-out: for each raw source, hide every page whose only source it is from all hubs at once
    (as right after its ingest), run plan() and compare with where the pages are now."""
    w0 = Wiki(project, cfg)
    groups = collections.defaultdict(list)
    for k in w0.paths:
        srcs = w0.fm[k].get("sources") or []
        if isinstance(srcs, list) and len(srcs) == 1 and w0.content(k):
            groups[str(srcs[0])].append(k)
    groups = [set(ks) for _, ks in sorted(groups.items()) if any(w0.in_hub(k) for k in ks)]
    out, wrong = {"ingests": len(groups)}, []
    for ms, sh in sorted({(cfg["min_score"], cfg["min_share"]), (0.6, 0.5), (1.0, 0.5), (0.8, 0.45), (0.8, 0.55)}):
        n = collections.Counter()
        for hide in groups:
            w = copy.copy(w0)
            w.cfg = dict(cfg, min_score=ms, min_share=sh)
            w.member = collections.defaultdict(list, {k: v for k, v in w0.member.items() if k not in hide})
            w.src_member = collections.defaultdict(list, {k: v for k, v in w0.src_member.items() if k not in hide})
            w.nav = w0.nav - hide
            got = {k: (h, s) for h, v in plan(w, {})[0].items() for s, _, k in v}
            for k in hide:
                true = [h for h, _ in w0.member.get(k, [])] + w0.src_member.get(k, [])
                if not true:
                    continue
                kind = "src" if k.startswith("sources/") else "page"
                n[kind] += 1
                if k in got:
                    n[kind + "_placed"] += 1
                    n[kind + "_ok"] += got[k][0] in true
                    n[kind + "_sec"] += got[k] in w0.member.get(k, [])
                    if kind == "page" and got[k][0] not in true and (ms, sh) == (cfg["min_score"], cfg["min_share"]):
                        wrong.append({"page": k, "now": [base(h) for h in true], "pred": base(got[k][0])})
        out[f"min_score={ms} min_share={sh}"] = {
            "pages": n["page"], "coverage": round(n["page_placed"] / max(n["page"], 1), 3),
            "hub_precision": round(n["page_ok"] / max(n["page_placed"], 1), 3),
            "section_precision": round(n["page_sec"] / max(n["page_ok"], 1), 3),
            "source_coverage": round(n["src_placed"] / max(n["src"], 1), 3),
            "source_hub_precision": round(n["src_ok"] / max(n["src_placed"], 1), 3)}
    out["wrong_at_config"] = wrong
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", type=pathlib.Path, default=PROJECT)
    ap.add_argument("--state", type=pathlib.Path, default=STATE)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="ignore the busy and no-change checks")
    ap.add_argument("--eval", action="store_true")
    a = ap.parse_args(argv)
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    a.state.mkdir(parents=True, exist_ok=True)
    if a.eval:
        cfg = dict(DEFAULT_CONFIG, **load_json(a.state / "config.json", {}))
        print(json.dumps(evaluate(a.project, cfg), ensure_ascii=False, indent=1))
        return 0
    try:
        rep = run(a.project, a.state, a.dry_run, a.force)
        line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {rep['status']} " + (
            rep.get("reason") or f"added={len(rep['added'])} pending={len(rep['pending'])} restored={len(rep['restored'])}")
        rc = 0
    except Exception:  # pythonw has no console: keep the traceback in run.log
        rep, rc = None, 1
        line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} error\n{traceback.format_exc()}"
    if not a.dry_run:
        log(a.state, line.rstrip("\n"))
    if sys.stdout:
        print(json.dumps(rep, ensure_ascii=False, indent=1) if rep else line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
