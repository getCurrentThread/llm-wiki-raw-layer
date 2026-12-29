r"""Project vaults (plan D, jobs\project-vaults\plan.md): move dev-brain's Claude Code pages into a vault in the project
folder their session ran in (<folder>\.dev-brain\); the rest stays central. Prints counts and folder paths only (page
names can hold people's names): page lists stay under the data parent (plan-run.json, manifest-*.json, registry.json).

python -s -B project_vaults.py plan                        # what apply --attic would do; details in plan-run.json
python -s -B project_vaults.py apply [--only ID] [--attic]  # move (ingest_runner.py runs it after a dev-brain run)
python -s -B project_vaults.py mirror                      # copy every vault into jobs\project-vaults\mirror\<id>\

- Target of a session's working folder (cwd, from the claudecode index's `sessions`): registry.json first; else a temp
  folder -> attic; a gone folder -> the moved-folder table (jobs\project-vaults\moved.json), or the one known repo of
  an orca workspace or .claude\worktrees name, else attic; then the git toplevel (a worktree's or submodule's .git file
  leads to the main repo). Central instead of a vault: not a repo, generic, held, cloud, ~\.claude, the data parent or
  the raw layer, a package root (npm, vsce), a served root, a Docker build context (a Dockerfile* within depth 4 and no
  `.dev-brain` in the root .dockerignore).
- A target's id is opaque: the registered target whose `folder` is the repository, whatever its id, else a new id from
  the folder's path. For a repository that moved, correct `folder` in registry.json, leave its id and `aliases`, and
  put old -> new in moved.json (sessions of the old place whose folder is not an alias).
- Pages: a worklog or source summary follows its sessions (<h8> = sha256(session_id)[:8]): all to one place, else
  central; central while its oversize source is not done. A project's entity page (stem == safe(project)) goes where
  most of the project's worklogs go. A digest follows its worklogs: all to one live place (attic aside), else the
  majority, the others counted as digests to write again; all attic -> attic. Everything else stays central. Bytes of
  moved pages never change.
- Stubs (tags [stub], one line): in a vault for each page its moved pages link to that is not in it (central page:
  vault=dev-brain link, a central stub is copied as is; another vault's page: path= link); in central for each moved
  page a remaining page links to, and for each moved project entity (path= link). Links to attic pages stay (counted).
- index.md lines and log.md entries that point only to pages moved to one place move with them; a mixed log entry
  stays with those links as plain text, a mixed index line keeps vault links (central stubs) and plain-texts attic ones.
- apply holds the dev ingest lock; skips what is already moved, a target whose folder is gone and a registered target
  whose vault is gone (warnings: never made again by itself); keeps a page whose stem the vault already has central
  (warning; a stub there gives way to the real page); before moving into a vault, makes or repairs its protections
  (owner-only ACL by this account's SID, or mode 0700 on a Mac, git repository inside, .npmignore, schema.md,
  purpose.md, `.dev-brain/` in the repo's .git\info\exclude; not indexed as best effort: Spotlight leaves out a name
  that begins with a dot) and moves nothing into one it cannot protect (warning);
  seeds the digest states (jobs\digest\<id>\, jobs\digest\) for digests that were done and stay complete; writes
  manifest-<time>.json before the first move and marks it complete at the end (a run after a crash finishes the
  bookkeeping of the moves already made), then registry.json. --only ID moves one target; --attic the attic pages.
- mirror copies changed files only and never deletes there; a gone vault keeps its mirror.
  shortcut: overwriting means a bad edit is mirrored too, keep generations when history is needed
- hook is a command for a SessionStart hook; nothing here registers it, the ingest skill has the settings.json entry.
  It reads the hook's JSON on stdin and, when the session's folder (`cwd`) is in a repository of registry.json whose
  vault exists, prints one line of context naming the vault; otherwise, or on any error, it prints nothing. Always
  exit code 0.

Exit codes: 0 | 1 an error, or a warning (apply, mirror) | 75 the dev ingest lock is held.
"""
import argparse
import collections
import datetime
import csv
import hashlib
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "llm-wiki-lint" / "scripts"))
sys.path.insert(0, str(HERE))
from lint_structural import CODE, base, is_stub, norm  # noqa: E402
import digest_runner as D  # noqa: E402
import ingest_runner as R  # noqa: E402
import vault_tools  # noqa: E402

HOME = pathlib.Path.home()
DATA = HOME / "llm-wiki-data"
if os.name != "nt":         # a link on a Mac: a session names the folder behind it
    DATA = DATA.resolve()
DB = DATA / "dev-brain"
JOB = DATA / "jobs" / "project-vaults"
INGEST_DEV = DATA / "jobs" / "ingest-dev"
DIGEST = DATA / "jobs" / "digest"
INDEX = DATA / "raw" / "claudecode" / "index" / "claudecode.sqlite"
RAW_LAYER = "tools/agent_templates/skills/llm-wiki-raw-layer"   # a checkout of the raw layer holds it, whatever its name
ATTIC = DATA / "_attic" / "dev-brain-trash-20261202"
VD = ".dev-brain"
GENERIC = [HOME, HOME / "Downloads", HOME / "Desktop", HOME / "Documents", *map(
    pathlib.Path, ("C:\\", r"C:\Users") if os.name == "nt" else ("/", "/Users", "/Volumes"))]
CLOUD = ("\\dropbox", "\\onedrive") if os.name == "nt" else ("/dropbox", "/onedrive", "/library/mobile documents",
                                                              "/library/cloudstorage")


def table(name, empty):
    """What a file of JOB holds, `empty` without the file. One that does not parse is an error, not an empty one."""
    p = JOB / name
    try:
        return json.loads(p.read_text("utf-8"))
    except FileNotFoundError:
        return empty


def served():
    """The folders a web server publishes, where no vault may be made: the list of paths in served.json of JOB."""
    return [pathlib.Path(x) for x in table("served.json", [])]


def by_path(pattern):
    r"""A regex over paths, written with \\ between their parts."""
    return re.compile(pattern if os.name == "nt" else pattern.replace("\\\\", "/"), re.I)


TEMP = by_path(r"\\(temp|tmp)(\\|$)|scratchpad|^(\\private)?\\var\\folders\\")
WORKTREE = by_path(r"(.*?)\\\.claude\\worktrees(\\|$)")
ORCA = by_path(r"\\orca\\workspaces\\([^\\]+)")
LATE = by_path(r"\\orca\\workspaces\\|\\\.claude\\worktrees")     # these look up known repos: last
H8 = re.compile(r"\(([0-9a-f]{8})\)/")
LINK = re.compile(r"\[\[([^\[\]|#]+)(#[^\[\]|]*)?(\|(?:(?!\[\[)[^\]])*)?\]\]")
TITLE = re.compile(r"^title:[ \t]*(.*?)[ \t]*\r?$", re.M)
TYPE = re.compile(r"^type:[ \t]*(.*?)[ \t]*\r?$", re.M)
DIRS = ("sources", "worklogs", "entities", "concepts", "digests", "queries")
OBSIDIAN = ("app.json", "appearance.json", "core-plugins.json", "graph.json")
SECTION = {"entities": "Entities", "concepts": "Concepts", "sources": "Sources", "queries": "Queries",
           "comparisons": "Comparisons", "synthesis": "Synthesis", "schedules": "Schedules", "worklogs": "Worklogs",
           "digests": "Digests"}
ROOT = {"index", "log", "overview"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WHOAMI = pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"   # not Git's whoami
SKIP_DIRS = {"node_modules", ".git", "build", "target", ".venv"}


# ---------- pages (links resolve as lint_structural.py does, outside code spans) ----------

def frontmatter(text):
    m = re.match(r"---\r?\n(.*?)\r?\n---", text, re.S)
    return m.group(1) if m else ""


def scalar(pattern, text):
    m = pattern.search(frontmatter(text))
    v = m.group(1) if m else ""
    if v.startswith('"'):
        try:
            return str(json.loads(v))
        except ValueError:
            pass
    return v.strip("\"'")


def links(text):
    code = [m.span() for m in CODE.finditer(text)]
    return [m for m in LINK.finditer(text) if not any(a <= m.start() < b for a, b in code)]


def sub_links(text, ms, fn):
    out, at = [], 0
    for m in ms:
        out += [text[at:m.start()], fn(m)]
        at = m.end()
    return "".join(out + [text[at:]])


def plain(m):
    return m.group(3)[1:] if m.group(3) else m.group(1).split("/")[-1]


def stem(rel):
    return base(norm(rel))


class Vault:
    def __init__(self, root, extra=None):
        """extra: {rel: bytes} read as if they were here (the pages an unfinished apply already moved)."""
        self.root, self.wiki = pathlib.Path(root), pathlib.Path(root) / "wiki"
        raw = {}
        for p in self.wiki.rglob("*.md") if self.wiki.is_dir() else []:
            rel = p.relative_to(self.wiki).as_posix()
            if not any(x.startswith(".") for x in rel.split("/")):
                raw[rel] = p.read_bytes()
        raw.update(extra or {})
        self.raw = {r: raw[r] for r in sorted(raw, key=lambda r: self.wiki / r)}   # path order, as lint_structural
        self.text = {rel: b.decode("utf-8", errors="replace") for rel, b in self.raw.items()}
        self.res = {}
        for rel in self.raw:   # sorted, as lint_structural: the first page of a stem wins
            self.res.setdefault(norm(rel), rel)
            self.res.setdefault(stem(rel), rel)

    def resolve(self, target):
        t = norm(target)
        return self.res.get(t) or self.res.get(base(t))

    def title(self, rel):
        return " ".join((scalar(TITLE, self.text[rel]) or rel.rsplit("/", 1)[-1][:-3]).split())

    def is_stub(self, rel):
        return is_stub(self.text[rel])


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    vault_tools.write(path, data if isinstance(data, bytes) else data.encode("utf-8"))


def sha(b):
    return hashlib.sha256(b).hexdigest()


# ---------- targets ----------

def under(p, root):
    a, b = str(p).casefold().rstrip(os.sep), str(root).casefold().rstrip(os.sep)
    return a == b or a.startswith(b + os.sep)


def pid(folder):
    return sha(str(folder).casefold().encode("utf-8"))[:8]


def id_of(folder, targets):
    """The id of the registered target whose folder this is (its path may have changed since the id was made), else
    pid(folder), hashed again while a target that has moved away from this path holds that id."""
    new = pid(folder)
    for i, t in targets.items():
        if pid(pathlib.Path(t["folder"])) == new:
            return i
    while new in targets:
        new = pid(new)
    return new


def sessions():
    """{<h8>: cwd} from the claudecode index, read-only, the sessions table only."""
    c = sqlite3.connect(f"file:{INDEX.as_posix()}?mode=ro", uri=True)
    try:
        return {sha(s.encode("utf-8"))[:8]: p for s, p in c.execute("SELECT session_id, project FROM sessions") if p}
    finally:
        c.close()


def toplevel(folder):
    """The folder holding the .git directory of `folder`; a worktree's or a submodule's .git file leads to the main
    repository. None when it is not in a repository."""
    for d in [folder, *folder.parents]:
        g = d / ".git"
        if g.is_dir():
            return d
        if g.is_file():
            m = re.match(r"gitdir:\s*(.+)", g.read_text("utf-8", errors="replace").strip())
            s = (d / m.group(1).strip()).resolve().as_posix() if m else ""
            for k in ("/.git/worktrees/", "/.git/modules/"):
                if k in s:
                    return toplevel(pathlib.Path(s.split(k, 1)[0]))
            return None
    return None


def excluded(folder, repo, hold):
    """Why a folder gets no vault (None: it gets one)."""
    f = str(folder).casefold()
    if any(under(folder, h) for h in hold):
        return "hold"
    if any(x in f for x in CLOUD):
        return "cloud"
    if any(f.rstrip(os.sep) == str(g).casefold().rstrip(os.sep) for g in GENERIC):
        return "generic"
    if not repo:
        return "nonrepo"
    if under(folder, HOME / ".claude"):
        return "claude-home"
    if under(folder, DATA) or (folder / RAW_LAYER).is_dir():
        return "data"
    if any(under(folder / VD, s) for s in served()):
        return "served"
    if (folder / "package.json").is_file():
        try:
            j = json.loads((folder / "package.json").read_text("utf-8-sig"))
        except ValueError:
            return "package"
        if not isinstance(j, dict) or j.get("private") is not True or "vscode" in (j.get("engines") or {}):
            return "package"
    if docker(folder):
        return "docker"
    return None


def docker(folder):
    """A Dockerfile* within depth 4 and no `.dev-brain` line in the root .dockerignore: a build context may copy the
    vault into an image."""
    ign = folder / ".dockerignore"
    lines = ign.read_text("utf-8", errors="replace").splitlines() if ign.is_file() else []
    if any(x.strip().strip("/*").strip() == VD for x in lines):
        return False
    for d, dirs, files in os.walk(folder):
        depth = len(pathlib.Path(d).relative_to(folder).parts)
        if any(f.lower().startswith("dockerfile") for f in files):
            return True
        dirs[:] = [x for x in dirs if x.lower() not in SKIP_DIRS] if depth < 3 else []
    return False


def target(cwd, known, rules, targets):
    """(place: "attic", "central" or a vault id, folder or None, reason, moved) for a session's cwd."""
    if TEMP.search(cwd):
        return "attic", None, "temp", False
    hold = [pathlib.Path(h) for h in rules["hold"]]
    if any(under(cwd, h) for h in hold):   # central whether the folder is there or not
        return "central", None, "hold", False
    p, moved = pathlib.Path(cwd), False
    if not p.is_dir():
        new = None
        for old in sorted(rules["moved"], key=len, reverse=True):
            if under(cwd, old):
                rest = cwd[len(old):].strip(os.sep)
                new = pathlib.Path(rules["moved"][old])
                new = new / rest if rest and (new / rest).is_dir() else new
                break
        else:
            m = WORKTREE.match(cwd)
            if m and pathlib.Path(m.group(1)).is_dir():
                new = pathlib.Path(m.group(1))
            else:
                m = m or ORCA.search(cwd)
                name = pathlib.Path(m.group(1)).name.casefold() if m else None
                hits = [k for k in known if k.name.casefold() == name]
                new = hits[0] if len(hits) == 1 else None
        if new is None or not new.is_dir():
            return "attic", None, "missing", False
        p, moved = new, True
    top = toplevel(p)
    why = excluded(top or p, top is not None, hold)
    return ("central", None, why, moved) if why else (id_of(top, targets), top, "repo", moved)


def classify(cwds, rules, reg):
    """{cwd: target(...)}: existing folders first, so that a gone orca or worktree folder can find its known repo."""
    out, fixed, targets = {}, reg.get("fixed", {}), reg.get("targets", {})
    alias = {c: (i, pathlib.Path(t["folder"])) for i, t in targets.items() for c in t.get("aliases", [])}
    known = set()
    for c in sorted(cwds, key=lambda c: (not pathlib.Path(c).is_dir(), bool(LATE.search(c)), c)):
        if c in alias:
            out[c] = (alias[c][0], alias[c][1], "repo", False)
        elif c in fixed:
            out[c] = (fixed[c], None, "registry", False)
        else:
            out[c] = target(c, known, rules, targets)
        if out[c][1]:
            known.add(out[c][1])
    return out


# ---------- the plan ----------

def majority(counter):
    """The place most counted; a tie goes to central, else to the first by name."""
    top = max(counter.values())
    best = sorted(k for k, n in counter.items() if n == top)
    return "central" if "central" in best else best[0]


def decide(v, sess, place, open_h8, reg, where):
    """{rel: place} for every central page, and counts."""
    n, dest, why = collections.Counter(), {}, collections.Counter()
    proj = collections.defaultdict(collections.Counter)
    for rel, text in v.text.items():
        d = rel.split("/")[0]
        dest[rel] = "central"
        if d not in ("worklogs", "sources"):
            continue
        hs = set(H8.findall(" ".join(R.page_sources(text))))
        n["unmapped_h8"] += sum(h not in sess for h in hs)
        ps = {place[sess[h]][0] for h in hs if h in sess}
        if hs & open_h8:
            n[f"held_oversize_{d}"] += 1
        elif len(ps) == 1 and all(h in sess for h in hs):
            dest[rel] = ps.pop()
        elif len(hs) > 1:
            n[f"split_sessions_{d}"] += 1
        if d == "worklogs":
            t = [place[sess[h]] for h in hs if h in sess]
            if len(hs) > 1:
                why["two-sessions"] += 1
            elif t:
                why[t[0][2] + ("(moved)" if t[0][3] else "")] += 1
            else:
                why["unmapped"] += 1
            pr = D.front(text).get("project")
            if pr:
                proj[pr][dest[rel]] += 1
    # project entity pages
    ents = {stem(r): r for r in v.text if r.startswith("entities/") and not v.is_stub(r)}
    by_key = collections.defaultdict(list)
    for s, r in ents.items():
        by_key[key(s)].append(r)
    votes = collections.defaultdict(collections.Counter)
    for pr, c in proj.items():
        hits = by_key.get(key(pr), [])
        if len(hits) == 1:
            rel = hits[0]
            n["entity_by_key"] += 1
        else:   # none, or two entity names with this key: the plain file-name match
            rel = ents.get(D.safe(pr).lower())
            n["entity_key_ambiguous" if hits else "entity_key_none"] += 1
            n["entity_by_name_fallback"] += bool(rel)
        if rel:
            votes[rel].update(c)
            n["projects_with_entity"] += 1
    for rel, c in votes.items():
        dest[rel] = reg.get("entities", {}).get(rel) or majority(c)
        n["project_entities"] += 1
    # digests
    for rel, text in v.text.items():
        if not rel.startswith("digests/"):
            continue
        c = collections.Counter()
        for s in R.page_sources(text):
            k = stem(pathlib.PurePosixPath(s.replace("\\", "/")).name)
            w = v.resolve(k)
            # a central stub stands for a page moved earlier: its recorded place counts
            p = dest.get(w) if w and w.startswith("worklogs/") and not v.is_stub(w) else where.get(k)
            if p:
                c[p] += 1
        live = collections.Counter({k: x for k, x in c.items() if k != "attic"})
        dest[rel] = majority(live) if live else "attic" if c else "central"
        if len(live) > 1:
            n["digests_split"] += 1
            n["digests_to_write_again"] += len(live) - 1
    return dest, n, why


def stub_text(v, rel, line):
    return "\n".join(["---", f"type: {scalar(TYPE, v.text[rel]) or 'entity'}",
                      f"title: {json.dumps(v.title(rel), ensure_ascii=False)}", "tags: [stub]", "---", line, ""])


def attic_stub(v, rel):
    return stub_text(v, rel, f"이 페이지는 `_attic`으로 옮겼다(폴더를 찾지 못한 세션). 여기에는 내용을 쓰지 않는다: "
                             f"[attic에서 열기]({uri_path(ATTIC / 'wiki' / rel)})")


def key(name):
    """A project or entity name as one key: lowercase, every run of other characters (also `_`) one `-`."""
    return re.sub(r"[\W_]+", "-", name.lower()).strip("-")


def uri_central(rel):
    return f"obsidian://open?vault=dev-brain&file={urllib.parse.quote('wiki/' + rel[:-3], safe='')}"


def uri_path(p):
    return f"obsidian://open?path={urllib.parse.quote(str(p)[:-3], safe='')}"


def wiki_of(p, folders):
    return ATTIC / "wiki" if p == "attic" else DB / "wiki" if p == "central" else folders[p] / VD / "wiki"


def build(reg, only=None, attic=True, plan_only=False, pending=None, skip=()):
    """Everything a run does, computed before anything moves. pending: {rel: (place, bytes)} that an unfinished apply
    already moved (read as central pages and moved again: only the bookkeeping is left); skip: places that get
    nothing (their vault could not be protected)."""
    pending = pending or {}
    rules = table("moved.json", {"moved": {}, "hold": []})
    v, sess = Vault(DB, {r: x for r, (_, x) in pending.items()}), sessions()
    st = R.load_state(INGEST_DEV)
    open_h8 = {h for k, e in st["files"].items() if e.get("parts_total") and e.get("status") != "done"
               for h in H8.findall(k)}
    cwds = {sess[h] for t in v.text.values() for h in H8.findall(" ".join(R.page_sources(t))) if h in sess}
    place = classify(cwds, rules, reg)
    folders = {p: f for p, f, *_ in place.values() if f}
    folders.update({i: pathlib.Path(t["folder"]) for i, t in reg.get("targets", {}).items()})
    vaults = {i: Vault(f / VD) for i, f in folders.items()}     # pages already moved by earlier runs
    where = {stem(r): i for i, x in vaults.items() for r in x.text if r.startswith("worklogs/")}
    dest, n, why = decide(v, sess, place, open_h8, reg, where)
    warn = collections.Counter()

    # what moves in this run
    moving, gone = {}, set()
    for rel, p in dest.items():
        if rel in pending:
            moving[rel] = pending[rel][0]
            continue
        if p == "central" or (p == "attic" and not attic) or (p != "attic" and only and p != only):
            continue
        if p != "attic" and not plan_only and not folders[p].is_dir():
            warn["target_folder_gone_pages"] += 1   # a gone folder is an alarm, never a deletion
        elif p in reg.get("targets", {}) and not (folders[p] / VD).is_dir():
            gone.add(p)                             # a deleted vault is never made again by itself
        elif p in skip:
            warn["vault_unprotected_pages"] += 1
        else:
            moving[rel] = p
    if gone:
        warn["vault_gone"] = len(gone)
    by = collections.defaultdict(set)
    for rel, p in moving.items():
        by[p].add(rel)
    for p, rels in by.items():   # a stem the place already has stays central (a stub there gives way)
        x = vaults[p] if p in vaults else Vault(ATTIC)
        have = {stem(r) for r in x.text if not x.is_stub(r)}
        clash = {r for r in rels if stem(r) in have and r not in pending}
        n["stem_collisions"] += len(clash)
        for r in clash:
            del moving[r]
        rels -= clash
    if n["stem_collisions"]:
        warn["stem_collisions"] = n["stem_collisions"]
    final = {p: {stem(r) for r in (vaults[p].text if p in vaults else {})} | {stem(r) for r in rels}
             for p, rels in by.items()}

    # stubs in each vault, links left dangling
    vstubs, dangling = collections.defaultdict(dict), collections.Counter()
    for rel, p in moving.items():
        if p == "attic":
            continue
        for m in links(v.text[rel]):
            k = stem(m.group(1))
            t = v.resolve(m.group(1))
            if k in final[p] or k in ROOT or (t and stem(t) in final[p]):
                continue
            if t is None:
                dangling[p] += 1
            elif t not in vstubs[p]:
                if dest[t] == "attic":
                    vstubs[p][t] = attic_stub(v, t)
                elif dest[t] == "central":
                    vstubs[p][t] = v.raw[t] if v.is_stub(t) else stub_text(
                        v, t, f"중앙 dev-brain에 있는 페이지의 자리표시(stub)다. 여기에는 내용을 쓰지 않는다: "
                              f"[중앙 dev-brain에서 열기]({uri_central(t)})")
                else:
                    vstubs[p][t] = stub_text(v, t, f"다른 프로젝트 vault(`{folders[dest[t]] / VD}`)에 있는 페이지의 "
                                                   f"자리표시(stub)다. 여기에는 내용을 쓰지 않는다: "
                                                   f"[그 vault에서 열기]({uri_path(folders[dest[t]] / VD / 'wiki' / t)})")
    for p, s in vstubs.items():
        n["vault_stubs"] += len(s)
        n["vault_stubs_copied"] += sum(v.is_stub(t) for t in s)

    # index.md: lines move with their pages
    idx_keep, idx_add, sec = [], collections.defaultdict(lambda: collections.defaultdict(list)), "Other"
    for ln in v.text.get("index.md", "").splitlines(keepends=True):
        if ln.startswith("## "):
            sec = ln.strip()[3:]
        ms = links(ln)
        c = [m for m in ms if v.resolve(m.group(1)) in moving]
        others = [m for m in ms if m not in c and v.resolve(m.group(1))]
        ps = {moving[v.resolve(m.group(1))] for m in c}
        if c and not others and len(ps) == 1:
            idx_add[ps.pop()][sec].append(ln.rstrip("\r\n"))
            n["index_lines_moved"] += 1
            continue
        n["index_lines_mixed"] += bool(c)   # its links stay: central stubs answer them
        idx_keep.append(ln)

    # central stubs: moved pages (vault or attic) that remaining pages (and kept index lines) link to, and moved
    # project entities
    cstubs = {}
    rest = {rel: t for rel, t in v.text.items() if rel not in moving and rel not in ("index.md", "log.md")}
    rest["index.md"] = "".join(idx_keep)
    for rel, text in rest.items():
        for m in links(text):
            t = v.resolve(m.group(1))
            n["central_dangling"] += t is None and stem(m.group(1)) not in ROOT
            if t in moving:
                cstubs[t] = moving[t]
                n["central_links_to_attic_stubbed"] += moving[t] == "attic"
    for rel, p in moving.items():
        if p != "attic" and rel.startswith("entities/"):
            cstubs[rel] = p
    cstubs = {t: attic_stub(v, t) if p == "attic" else stub_text(
        v, t, f"프로젝트 vault(`{folders[p] / VD}`)로 옮긴 페이지의 자리표시(stub)다. 여기에는 "
              f"내용을 쓰지 않는다: [그 vault에서 열기]({uri_path(folders[p] / VD / 'wiki' / t)})")
              for t, p in cstubs.items()}
    n["central_attic_stubs"] = sum(moving[t] == "attic" for t in cstubs)
    n["central_stubs"] = len(cstubs)

    # log.md: whole entries move, in order
    log_lines = v.text.get("log.md", "").splitlines(keepends=True)
    starts = [i for i, ln in enumerate(log_lines) if ln.startswith("## [")] + [len(log_lines)]
    log_keep, log_add = ["".join(log_lines[:starts[0]])], collections.defaultdict(list)
    for a, b in zip(starts, starts[1:]):
        chunk = "".join(log_lines[a:b])
        ms = links(chunk)
        c = [m for m in ms if v.resolve(m.group(1)) in moving]
        others = [m for m in ms if m not in c and v.resolve(m.group(1)) and stem(v.resolve(m.group(1))) not in ROOT]
        ps = {moving[v.resolve(m.group(1))] for m in c}
        if c and not others and len(ps) == 1:
            log_add[ps.pop()].append(chunk.replace("\r\n", "\n"))
            n["log_entries_moved"] += 1
        elif c:
            log_keep.append(sub_links(chunk, c, plain))
            n["log_entries_mixed"] += 1
            n["log_links_to_plain"] += len(c)
        else:
            log_keep.append(chunk)
    return {"v": v, "rules": rules, "place": place, "folders": folders, "vaults": vaults, "dest": dest,
            "moving": moving, "vstubs": vstubs, "cstubs": cstubs, "dangling": dangling, "idx": ("".join(idx_keep), idx_add),
            "log": ("".join(log_keep), log_add), "n": n, "why": why, "warn": warn}


def registry(b, reg, today, made=None):
    """The registry after this run: every cwd and entity decision (an existing entry is never flipped), and the
    targets whose vault exists (made: those ids; None: every target, for the plan)."""
    out = {"v": 1, "targets": dict(reg.get("targets", {})), "fixed": dict(reg.get("fixed", {})),
           "entities": dict(reg.get("entities", {}))}
    v = b["v"]
    for c, (p, f, *_) in b["place"].items():
        if f and made is not None and p not in made and p not in out["targets"]:
            continue   # no vault yet: decided again next time
        if f:
            t = out["targets"].setdefault(p, {"id": p, "folder": str(f), "aliases": [], "projects": [],
                                              "created": today})
            t["aliases"] = sorted(set(t["aliases"]) | {c})
        else:
            out["fixed"].setdefault(c, p)
    for rel, p in b["dest"].items():
        if rel.startswith("worklogs/") and p in out["targets"]:
            pr = D.front(v.text[rel]).get("project")
            if pr and pr not in out["targets"][p]["projects"]:
                out["targets"][p]["projects"] = sorted(out["targets"][p]["projects"] + [pr])
        if rel.startswith("entities/") and (p == "attic" or p in out["targets"]):
            out["entities"].setdefault(rel, p)
    return out


def due_after(b, fresh):
    """{place: project-months digest_runner --dry-run will count as remaining once every page has moved}."""
    v, dest, gs = b["v"], b["dest"], collections.defaultdict(list)
    for rel, p in dest.items():
        fm = D.front(v.text[rel]) if rel.startswith("worklogs/") and p != "attic" else {}
        span = D.period(fm) if fm.get("project") else None
        for mo in D.months(*span) if span else ():
            gs[(p, fm["project"], mo)].append(stem(rel))
    names = {p: D.bases({pr for q, pr, _ in gs if q == p}) for p, *_ in gs}
    due = collections.Counter()
    for (p, pr, mo), stems in gs.items():
        name = D.page_name(pr, mo, names[p])
        page = v.resolve("digests/" + name)
        got = {stem(pathlib.PurePosixPath(s.replace("\\", "/")).name) for s in R.page_sources(v.text[page])} \
            if page else set()
        due[p] += not (fresh.get(f"{pr}|{mo}") == name and dest.get(page) == p and set(stems) <= got)
    return due


def summary(b, reg):
    """Counts per place (folder paths, no page names)."""
    per = collections.defaultdict(collections.Counter)
    for p, x in due_after(b, fresh_digests()).items():
        per[p]["digests_due_after"] = x
    for rel, p in b["moving"].items():
        per[p][rel.split("/")[0]] += 1
    for p, s in b["vstubs"].items():
        per[p]["stubs"] = len(s)
    for p, x in b["dangling"].items():
        per[p]["dangling_links"] = x
    for p, x in b["idx"][1].items():
        per[p]["index_lines"] = sum(len(y) for y in x.values())
    for p, x in b["log"][1].items():
        per[p]["log_entries"] = len(x)
    kept = collections.Counter(r.split("/")[0] for r in b["v"].text if r not in b["moving"])
    total = collections.Counter(r.split("/")[0] for r in b["v"].text)
    moved_all = collections.Counter(r.split("/")[0] for r, p in b["dest"].items() if p != "central")
    return {"targets": {f"{b['folders'][p]} [{p}]": dict(sorted(c.items())) for p, c in sorted(per.items())
                        if p not in ("attic", "central")},
            "attic": dict(sorted(per.get("attic", {}).items())),
            "central": {"kept": dict(sorted(kept.items())), "stubs_to_create": b["n"]["central_stubs"],
                        "dangling_links": b["n"]["central_dangling"],
                        "digests_due_after": per["central"]["digests_due_after"]},
            "worklog_reasons": dict(sorted(b["why"].items())),
            "gate": {"worklogs": total["worklogs"], "digests": total["digests"],
                     "worklogs_by_place": dict(collections.Counter(
                         "attic" if p == "attic" else "central" if p == "central" else "vault"
                         for r, p in b["dest"].items() if r.startswith("worklogs/"))),
                     "digests_by_place": dict(collections.Counter(
                         "attic" if p == "attic" else "central" if p == "central" else "vault"
                         for r, p in b["dest"].items() if r.startswith("digests/"))),
                     "moved_anywhere": dict(moved_all)},
            "counts": dict(sorted(b["n"].items())), "warnings": dict(b["warn"]),
            "registry_targets": len({p for p, f, *_ in b["place"].values() if f} | set(reg.get("targets", {})))}


# ---------- apply ----------

def user_sid():
    """The SID of the account this process runs as (whoami /user, not the environment's user name)."""
    p = subprocess.run([str(WHOAMI), "/user", "/fo", "csv", "/nh"], capture_output=True, timeout=60,
                       creationflags=NO_WINDOW)
    return next(csv.reader([p.stdout.decode("utf-8", errors="replace").strip()]))[1]


def has_exclude(folder):
    ex = folder / ".git" / "info" / "exclude"
    return ex.is_file() and b".dev-brain/" in ex.read_bytes().replace(b"\r", b"").split(b"\n")


def close(vd):
    """Let nobody but this account (and Windows and its administrators) into the vault; whether that went well."""
    if os.name != "nt":
        vd.chmod(0o700)
        return vd.stat().st_uid == os.getuid() != 0
    sid = user_sid()
    if not sid.startswith("S-1-5-21-"):   # not a real account: as SYSTEM the owner would be locked out of the vault
        return False
    return subprocess.run(["icacls", str(vd), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F",
                           "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"], capture_output=True,
                          timeout=600, creationflags=NO_WINDOW).returncode == 0


def make_vault(folder, pid_, today):
    """Make <folder>\\.dev-brain, or repair it: owner-only ACL (this account's SID, Administrators, SYSTEM; nothing
    inherited), a git repository inside, .npmignore, schema.md, purpose.md, wiki\\, .obsidian settings, and
    `.dev-brain/` in the repository's .git\\info\\exclude. Only what is missing is written (the ACL is set again).
    Returns the protections still missing (empty: the vault may take pages)."""
    vd, acl = folder / VD, False
    try:
        vd.mkdir(exist_ok=True)
        acl = close(vd)
        if not (vd / ".git").is_dir():
            subprocess.run(["git", "-C", str(vd), "init", "-q"], capture_output=True, timeout=120,
                           creationflags=NO_WINDOW)
        if not (vd / ".npmignore").is_file():
            (vd / ".npmignore").write_bytes(b"*\n")
        for d in DIRS:
            (vd / "wiki" / d).mkdir(parents=True, exist_ok=True)
        (vd / ".obsidian").mkdir(exist_ok=True)
        for f in OBSIDIAN:
            if (DB / ".obsidian" / f).exists() and not (vd / ".obsidian" / f).exists():
                shutil.copy2(DB / ".obsidian" / f, vd / ".obsidian" / f)
        if not (vd / "schema.md").is_file():
            write_schema(vd, pid_, today)
        if not (vd / "purpose.md").is_file():
            write_purpose(vd, folder)
        if not (vd / "wiki" / "overview.md").is_file():
            write(vd / "wiki" / "overview.md", f"---\ntype: overview\ntitle: {json.dumps(folder.name + ' 프로젝트 vault')}"
                  f"\ntags: []\nrelated: []\ncreated: {today}\nupdated: {today}\n---\n# {folder.name} 프로젝트 vault\n\n"
                  f"저장소 `{folder}`의 Claude Code 작업 위키다. 입구는 프로젝트 entity 페이지와 [[index]]의 Digests다.\n")
        if not has_exclude(folder):
            ex = folder / ".git" / "info" / "exclude"
            old = ex.read_bytes() if ex.exists() else b""
            ex.parent.mkdir(parents=True, exist_ok=True)
            ex.write_bytes(old + (b"" if not old or old.endswith(b"\n") else b"\n") + b".dev-brain/\n")
    except (OSError, ValueError, StopIteration, IndexError, subprocess.SubprocessError):
        pass   # what is missing is reported below
    return [k for k, ok in (("acl", acl), (".git", (vd / ".git").is_dir()), (".npmignore", (vd / ".npmignore").is_file()),
                            ("schema.md", (vd / "schema.md").is_file()), ("purpose.md", (vd / "purpose.md").is_file()),
                            ("exclude", has_exclude(folder))) if not ok]


def write_schema(vd, pid_, today):
    write(vd / "schema.md", (DB / "schema.md").read_text("utf-8").rstrip("\n") + f"""

## Project vault

This is `{vd}`, the project vault of one repository (plan D, {today}). Its pages are moved here from the central
dev-brain (`{DB}`) by `project_vaults.py` (skill llm-wiki-ingest); ingest never runs here, and there is no `raw/`: the
sources stay in `{DB / 'raw' / 'sources'}`. A stub here stands for a page of the central dev-brain
(`obsidian://open?vault=dev-brain&file=…`), of another project vault or of the attic (`obsidian://open?path=…`):
never edit it. Digests: `digest_runner.py --vault {vd} --state {DIGEST / pid_}`.
""")


def write_purpose(vd, folder):
    write(vd / "purpose.md", no_account((DB / "purpose.md").read_text("utf-8")).rstrip("\n") + f"""

## 프로젝트 vault

이 vault는 저장소 `{folder}` 하나의 작업 위키다. 페이지는 중앙 dev-brain에서 `project_vaults.py`가 옮겨 오고,
인제스트는 여기서 돌지 않는다. 원문 소스는 중앙 `{DB / 'raw' / 'sources'}`에 있다. stub은 중앙 dev-brain이나 다른
프로젝트 vault의 페이지를 가리킨다.
""")


def no_account(text):
    """purpose.md without the sentence that names a messenger account (계정 + a backquoted name), a vault leaves the
    data parent; with the next sentence ("두 이름은 [[X]] …") it becomes one sentence: the owner is that page link."""
    text = re.sub(r"([ \t]*)[^.\n]*계정 `[^`]*`[^.\n]*\.\s*소스에서 두 이름은 (\[\[[^\]]+\]\]) 한 사람으로 확정해 쓴다"
                  r"([^.\n]*)\.", r"\1위키 소유자는 \2이고, 소스에서 소유자를 가리키는 이름은 모두 이 한 페이지 링크로 쓴다\3.",
                  text)
    return re.sub(r"[^.\n]*계정 `[^`]*`[^.\n]*\.", "", text)


def merge_index(text, secs):
    lines = (text or "# Index\n").splitlines()
    for s, new in secs.items():
        new = [x for x in new if x not in lines]   # a resumed run adds nothing twice
        if not new:
            continue
        heads = [i for i, ln in enumerate(lines) if ln.strip() == f"## {s}"]
        if heads:
            j = heads[0] + 1
            while j < len(lines) and not lines[j].startswith("## "):
                j += 1
            while j > heads[0] + 1 and not lines[j - 1].strip():
                j -= 1
            lines[j:j] = new
        else:
            lines += ["", f"## {s}", *new]
    return "\n".join(lines) + "\n"


def add_log(text, entries):
    text = (text or "# Log\n").rstrip("\n") + "\n\n"
    return text + "\n".join(e.rstrip("\n") + "\n" for e in entries if e.rstrip("\n") not in text)


def seed(root, state_dir, fresh, now):
    """Mark done, without a call, each digest of `root` that was done before the move and still names all its
    worklogs: {sha256 of this vault's bundle, done}. Returns (seeded, page name differs)."""
    st, (gs, _) = D.load_state(state_dir), D.groups(root)
    names, n, odd = D.bases({pr for pr, _ in gs}), 0, 0
    for (pr, mo), rows in gs.items():
        k = f"{pr}|{mo}"
        if k not in fresh:
            continue
        name = D.page_name(pr, mo, names)
        if name != fresh[k]:
            odd += 1
            continue
        h = D.bundle(rows)
        e = st["digests"].get(k) or {}
        if D.covered(root, name, [s for s, _ in rows]) and not (e.get("sha256") == h and e.get("status") == "done"):
            st["digests"][k] = {"sha256": h, "status": "done", "attempts": 0, "at": now,
                                "page_ns": (root / "wiki" / "digests" / name).stat().st_mtime_ns}
            n += 1
    if n:
        state_dir.mkdir(parents=True, exist_ok=True)
        R.save_state(state_dir, st)
    return n, odd


def fresh_digests():
    """{"<project>|<month>": page name} of central digests that are done for the current bundle and complete."""
    st, (gs, _) = D.load_state(DIGEST), D.groups(DB)
    names, out = D.bases({pr for pr, _ in gs}), {}
    for (pr, mo), rows in gs.items():
        e, name = st["digests"].get(f"{pr}|{mo}") or {}, D.page_name(pr, mo, names)
        if e.get("status") == "done" and e.get("sha256") == D.bundle(rows) and D.covered(DB, name, [s for s, _ in rows]):
            out[f"{pr}|{mo}"] = name
    return out


def resume():
    """({rel: (place, bytes)}, fresh digests) of the newest manifest when its run did not finish: the moves whose copy
    is in place. Their bookkeeping (stubs, index, log, digest states) is done again by this run."""
    ms = sorted(JOB.glob("manifest-*.json"))
    m = json.loads(ms[-1].read_text("utf-8")) if ms else {}
    if m.get("complete") is not False:
        return {}, {}
    out = {}
    for x in m["moves"]:
        to = pathlib.Path(x["to"])
        if to.is_file() and sha(to.read_bytes()) == x["sha256"]:
            out[x["page"]] = (x["place"], to.read_bytes())
    return out, m.get("fresh", {})


def is_stub_file(p):
    return p.is_file() and is_stub(p.read_text("utf-8", errors="replace"))


def apply(only, attic, today, stamp):
    reg = table("registry.json", {})
    pending, fresh_before = resume()
    b = build(reg, only, attic, pending=pending)
    unprotected = {}
    for p in sorted({p for p in b["moving"].values() if p != "attic"}):
        miss = make_vault(b["folders"][p], p, today)
        if miss:
            unprotected[p] = miss
    if unprotected:   # nothing goes into a vault that is not protected; the other targets go on
        b = build(reg, only, attic, pending=pending, skip=set(unprotected))
    v, moving, folders = b["v"], b["moving"], b["folders"]
    rep = {"time": stamp, "kind": "apply", **summary(b, reg)}
    if unprotected:
        rep["unprotected"] = {f"{folders[p]} [{p}]": m for p, m in unprotected.items()}
    if pending:
        rep["resumed"] = len(pending)
    places = sorted(set(moving.values()))
    new_reg = registry(b, reg, today, {p for p in places if p != "attic"})
    if not moving:
        write(JOB / "registry.json", json.dumps(new_reg, ensure_ascii=False, indent=1))
        return rep
    for rel in ("index.md", "log.md"):
        v.raw[rel].decode("utf-8")   # strict: a page that is not clean UTF-8 must not be rewritten
    fresh = {**fresh_digests(), **fresh_before}
    manifest = {"time": stamp, "complete": False, "fresh": fresh,
                "moves": [{"page": rel, "place": p, "from": str(DB / "wiki" / rel),
                           "to": str(wiki_of(p, folders) / rel), "sha256": sha(v.raw[rel])}
                          for rel, p in sorted(moving.items())],
                "vault_stubs": {str(folders[p]): sorted(s) for p, s in b["vstubs"].items()},
                "central_stubs": sorted(b["cstubs"])}
    mpath = JOB / f"manifest-{stamp}.json"
    write(mpath, json.dumps(manifest, ensure_ascii=False, indent=1))   # before the first move: a re-run resumes
    # pages, byte for byte (copy, compare, then remove the central one); a stub in the vault gives way
    for rel, p in moving.items():
        src, dst = DB / "wiki" / rel, wiki_of(p, folders) / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or is_stub_file(dst):
            shutil.copy2(src, dst)
        if sha(dst.read_bytes()) != sha(v.raw[rel]):
            raise RuntimeError("a moved page's bytes differ: the central page is kept, see the manifest")
        if src.is_file() and sha(src.read_bytes()) == sha(v.raw[rel]):   # a resumed page may be a stub here by now
            if not vault_tools.in_time(src.unlink):
                src.unlink()
    for p, s in b["vstubs"].items():
        for t, text in s.items():
            if not (wiki_of(p, folders) / t).exists():
                write(wiki_of(p, folders) / t, text)
    for t, text in b["cstubs"].items():
        write(DB / "wiki" / t, text)
    # index and log of every place, then central's
    idx_keep, idx_add = b["idx"]
    log_keep, log_add = b["log"]
    for p in places:
        w = wiki_of(p, folders)
        secs = collections.defaultdict(list, {k: list(x) for k, x in idx_add.get(p, {}).items()})
        for t in sorted(b["vstubs"].get(p, {})):
            secs[SECTION.get(t.split("/")[0], t.split("/")[0].title())].append(
                f"- [[{t[:-3]}|{v.title(t).replace('|', '/')}]] — 다른 vault 페이지의 자리표시(stub)")
        write(w / "index.md", merge_index((w / "index.md").read_text("utf-8") if (w / "index.md").exists() else None,
                                          secs))
        k = sum(x == p for x in moving.values())
        entry = (f"## [{today}] relocate | 중앙 dev-brain에서 옮겨 옴\n\n- 페이지 {k}개를 옮겨 옴(project_vaults.py). "
                 f"자리표시(stub) {len(b['vstubs'].get(p, {}))}개를 만듦.\n")
        write(w / "log.md", add_log((w / "log.md").read_text("utf-8") if (w / "log.md").exists() else None,
                                    log_add.get(p, []) + [entry]))
    write(DB / "wiki" / "index.md", idx_keep)
    eol = "\r\n" if "\r\n" in log_keep else "\n"
    entry = (f"## [{today}] relocate | 프로젝트 vault로 옮김\n\n- 페이지 {len(moving)}개를 옮김: 프로젝트 vault "
             f"{len([p for p in places if p != 'attic'])}곳, attic {sum(x == 'attic' for x in moving.values())}개"
             f"(project_vaults.py). 자리표시(stub) {len(b['cstubs'])}개를 만듦.\n")
    write(DB / "wiki" / "log.md", log_keep.rstrip("\r\n") + eol * 2 + entry.replace("\n", eol))
    # digest states, then the registry
    now = datetime.datetime.now().isoformat(timespec="seconds")
    seeded = collections.Counter()
    for p in places:
        x, odd = seed(folders[p] / VD, DIGEST / p, fresh, now) if p != "attic" else (0, 0)
        seeded["vaults"] += x
        seeded["name_differs"] += odd
    seeded["central"], odd = seed(DB, DIGEST, fresh, now)
    seeded["name_differs"] += odd
    write(JOB / "registry.json", json.dumps(new_reg, ensure_ascii=False, indent=1))
    hidden = 0
    for p in places:
        if p != "attic" and os.name == "nt":   # not content-indexed: best effort (plan: "되면 한다")
            vd = folders[p] / VD
            hidden += sum(subprocess.run(c, capture_output=True, timeout=300, creationflags=NO_WINDOW).returncode != 0
                          for c in (["attrib", "+I", str(vd)], ["attrib", "+I", str(vd / "*"), "/S", "/D"]))
    rep["done"] = {"moved": len(moving), "vaults": len([p for p in places if p != "attic"]),
                   "vault_stubs": sum(len(s) for s in b["vstubs"].values()), "central_stubs": len(b["cstubs"]),
                   "digest_states_seeded": dict(seeded), "attrib_failures": hidden, "manifest": str(mpath)}
    write(mpath, json.dumps(dict(manifest, complete=True), ensure_ascii=False, indent=1))
    return rep


# ---------- mirror ----------

def mirror():
    reg = table("registry.json", {})
    n = collections.Counter()
    for i, t in sorted(reg.get("targets", {}).items()):
        vd, dst = pathlib.Path(t["folder"]) / VD, JOB / "mirror" / i
        if not vd.is_dir():
            n["vault_gone"] += 1   # its mirror stays as it was: apply never makes it again by itself
            continue
        files = [vd / "schema.md", vd / "purpose.md"] + sorted(p for p in (vd / "wiki").rglob("*") if p.is_file())
        have = set()
        for p in files:
            if not p.exists():
                continue
            rel = p.relative_to(vd)
            have.add(rel.as_posix())
            q = dst / rel
            if not q.exists() or q.read_bytes() != p.read_bytes():
                q.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, q)
                n["copied"] += 1
            n["files"] += 1
        n["gone_from_vault"] += sum(1 for q in dst.rglob("*") if q.is_file() and q.relative_to(dst).as_posix() not in have)
        n["vaults"] += 1
    return dict(n), int(bool(n["vault_gone"] or n["gone_from_vault"]))


# ---------- SessionStart hook ----------

def announce(cwd):
    """The context line for a session started in `cwd`: its repository's project vault, or "" when it has none."""
    top = toplevel(pathlib.Path(cwd))
    targets = json.loads((JOB / "registry.json").read_text("utf-8")).get("targets", {})
    t = targets.get(id_of(top, targets)) if top else None
    vd = pathlib.Path(t["folder"]) / VD if t else None   # the registered spelling, however the session wrote it
    if not vd or not (vd / "wiki" / "index.md").is_file():
        return ""
    return (f"This repository has a dev-brain project vault at {vd} (its past Claude Code worklogs, monthly digests "
            f"and project page; entry point {pathlib.Path('wiki', 'index.md')}). For a question about earlier work "
            f"here use the llm-wiki-query skill, which reads this vault first and then {DB}. Do not edit, commit, "
            f"publish or delete the vault: a script moves its pages in, and git ignores it on purpose.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", default="plan", choices=("plan", "apply", "mirror", "hook"))
    ap.add_argument("--only", help="apply: move only this target (registry id)")
    ap.add_argument("--attic", action="store_true", help="apply: also move the attic pages")
    a = ap.parse_args(argv)
    if a.cmd == "hook":
        try:   # the hook's stdin is UTF-8 whatever the console code page is; a session start must never see an error
            event = {} if sys.stdin.isatty() else json.loads(sys.stdin.buffer.read() or b"{}")
            text = announce(event.get("cwd") or os.getcwd())
        except Exception:
            text = ""
        if text:   # ASCII JSON: a folder name in Korean survives any console encoding
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
        return 0
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    today, stamp = datetime.date.today().isoformat(), datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    rc = 0
    if a.cmd == "plan":
        reg = table("registry.json", {})
        b = build(reg, attic=True, plan_only=True)
        rep = {"time": stamp, "kind": "plan", **summary(b, reg)}
        write(JOB / "plan-run.json", json.dumps(dict(rep, registry=registry(b, reg, today), dest=b["dest"]),
                                                ensure_ascii=False, indent=1))
    elif a.cmd == "mirror":
        rep, rc = mirror()
    else:
        with R.locked(INGEST_DEV / "ingest.lock") as got:
            if not got:
                rep, rc = {"status": "busy", "reason": "a dev ingest or digest run holds the lock"}, 75
            else:
                rep = apply(a.only, a.attic, today, stamp)
                rc = int(bool(rep.get("warnings")))
    if sys.stdout:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
