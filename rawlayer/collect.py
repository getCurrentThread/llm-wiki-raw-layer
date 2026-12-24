# -*- coding: utf-8 -*-
"""Feeds an app's raw ledger to the wiki vault (llm.md 13): renders the app's search index as Markdown sources under
<project>/raw/sources/<app>/, which the vault's headless ingest (the llm-wiki-ingest skill) turns into wiki pages.
Standard library only; the index is read as `search` reads it, through the app's search APP (chunk_units: each
container's units, without deleted, system or empty rows).

An app opts in with wiki = (prefix, layout) in its row of config/apps.py; the layout says what the containers of
its index are, and so what the files are:
  chat  conversations (a channel, a room, a session)
          per container  <label> (<h8>)/<YYYY-MM>.md, a "## <day>" heading per day
  mail  mails
          <YYYY-MM>.md, a "## <subject / sender> (<date>)" section per mail
  page  documents
          per container  <breadcrumb> (<h8>).md, headings kept
<h8> is a hash of the container id; the frontmatter holds the id itself. A chat or mail month is written once it is
over (+09:00): the open month would change, and be ingested again in full, on every capture. Closed months, oldest
first, fill a file up to PACK characters, and <YYYY-MM> is the file's first month: the newest file of a stream grows
(and is ingested again) as months close, until it is full; a file before it changes only when its records do. A chat
or mail record without a date has no month: it is counted as undated and never written.

The config's <p>_wiki_include and <p>_wiki_exclude (substrings of the container label, or "=" and the whole label,
casefolded; an empty include keeps all, an exclude wins) and <p>_wiki_since (YYYY-MM: a chat or mail file stays when its newest month is not
before it, a page by its newest unit) narrow what is written; <p> is the prefix of its wiki. --project,
--include, --exclude and --since replace them.

Every run renders everything and rewrites only the files whose bytes changed (tmp + replace), so the ingest's
SHA-256 state stays valid. The command owns <project>/raw/sources/<app>/: a file there that the run did not
produce (a renamed channel, a narrowed include, a purge) is counted as an orphan and kept; only --prune removes them,
and it refuses (exit 2, nothing deleted) when the index is not at the ledger's head or produced no file. It deletes
the files only: the wiki pages ingested from them stay, citing a missing source (nothing removes them yet). A month
that shrinks (deleted messages) can move the start of every later file of its stream, so their names change: the
old names become orphans while the renamed files are ingested again. Output is counts only, never a label, a path or
a text.

A secret of a known shape is masked in the rendered text (redact), as [redacted:<class>] inside its line: OpenAI and
Anthropic style (sk-), Stripe and npm keys, GitHub, Slack, GitLab, Hugging Face, Notion and Discord bot tokens, Slack
and Discord webhook URLs, AWS access key ids, Google keys and OAuth tokens, JWTs, the body of a PEM private key, the
user and password in a URL, Korean mobile numbers, and Korean resident registration numbers whose check digit is
right. Few vendors document a length: the minimums here follow their examples. Not masked: other passwords and
free-form secrets, e-mail addresses, other phone numbers, keys of any other shape (an AWS secret key), a PEM block
without its END line, resident numbers issued since October 2020 (they have no check digit) or written without the
hyphen, foreigner registration numbers, and a label in a file's name. The ledger and the search index keep the text as
it was. A change to the patterns changes the files that hold a match, which are then ingested again.

The command, its exit codes and when it may run: rawlayer/commands/collect.py."""
import hashlib
import json
import os
import re
import time
from pathlib import Path

from .capture import paths
from .core import search as core
from .registry import Option, RegistryError, identifiers, text

LAYOUTS = ("chat", "mail", "page")
TZ = "+09:00"
NAME_MAX = 80
# characters of closed months per chat/mail file: ingest pays an analysis and a generation pass per file, and reads a
# long source in 12k-60k character chunks; most channel months alone are far smaller (median ~800)
PACK = 16000
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_PREFIX = re.compile(r"[a-z][a-z0-9]{0,7}")
# render()'s frontmatter: up to the title, then the ids and dates
_FRONT = re.compile(r"(---\ntitle: .*\n)(source_app: (?:.*\n)*?---\n)")
_SEP = " ?[-.–)]? ?"
_JWT = r"eyJ[\w-]{15,}\.[\w-]{10,}\.[\w-]{20,}"
# what redact() masks, class: pattern (ASCII: a Korean particle right after a secret is no part of it). The lengths keep
# words, hashes, UUIDs and ids out; the guard before an open-ended run lets it be scanned once, not from every start.
_SECRETS = [re.compile(f"(?P<{kind}>{pattern})", re.ASCII) for kind, pattern in {
    "private_key": r"(?P<begin>-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----)"
                   r"(?=(?:[^-]|-(?!----))*?[a-zA-Z0-9+/]{40})(?P<body>(?:[^-]|-(?!----))*)(?=-{5,}END )",
    "api_key": r"(?<![a-zA-Z0-9])(?:sk-(?:(?:ant|proj|svcacct|admin|or)-[\w-]{40,}|[a-zA-Z0-9]{32,})"
               r"|[sr]k_(?:org_)?(?:live|test)_[a-zA-Z0-9]{16,}|npm_[a-zA-Z0-9]{36})",
    "github_token": rf"gh[pousr]_[a-zA-Z0-9]{{36,}}|github_pat_\w{{60,}}|(?<![\w-])ghs_\d+_{_JWT}",
    "slack_token": r"(?:xoxe\.)?(?:xox[a-z]|xapp)-[\w%-]{20,}",
    "aws_key_id": r"(?<![A-Z0-9])A[KS]IA[A-Z0-9]{16}(?![a-zA-Z0-9])",
    "google_key": r"AIza[\w-]{35}(?![\w-])|(?<![\w.-])(?:ya29\.[\w-]{20,}|AQ\.[\w-]{40,}|GOCSPX-[\w-]{20,})",
    "gitlab_token": r"glpat-[\w-]{20,}(?:(?:\.[a-z0-9]{2})?\.[a-z0-9]{9})?",
    "huggingface_token": r"(?<![a-zA-Z0-9])hf_[a-zA-Z0-9]{34,}",
    "notion_token": r"(?<![a-zA-Z0-9])(?:ntn_[a-zA-Z0-9]{40,}|secret_[a-zA-Z0-9]{43}(?![a-zA-Z0-9]))",
    "discord_token": r"(?<![\w.-])[MNO][\w-]{23,27}\.[\w-]{6}\.[\w-]{27,40}(?![\w-])",
    "webhook": r"hooks\.slack\.com/(?:services|workflows|triggers)/[\w/]{40,}"
               r"|discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{17,20}/[\w-]{50,}",
    "jwt": rf"(?<![\w-]){_JWT}",
    "url_password": r"(?<=://)[^\s/:@\[\"'`<>]{0,64}:[^\s/@\[\"'`<>]{3,128}(?=@)",
    "phone": rf"(?:\+82\)?{_SEP}(?:\(0\)|0)?|(?<![a-zA-Z0-9])(?<!\d[-.])(?:0|82-0?))"
             rf"1(?:0{_SEP}\d{{4}}|[16-9]{_SEP}\d{{3,4}}){_SEP}\d{{4}}(?![a-zA-Z0-9])",
    "resident_number": r"(?<![a-zA-Z0-9])\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]) ?- ?[1-4]\d{6}(?![a-zA-Z0-9])",
}.items()]


class Refused(Exception):
    """exit 2"""


def _project(value):
    if text(value) and not os.path.isabs(value):
        raise ValueError("wiki project: an absolute path")
    return value


def _since(value):
    if text(value) and not _MONTH.fullmatch(value):
        raise ValueError("wiki since: YYYY-MM")
    return value


def options(wiki):
    """The config keys an app's wiki = (prefix, layout) adds to its options (the registry calls this when it
    loads the app): the project root ('' = off), the label substrings to keep and to leave out, and the first month;
    RegistryError for a declaration of another shape."""
    if not (isinstance(wiki, tuple) and len(wiki) == 2 and wiki[1] in LAYOUTS and
            isinstance(wiki[0], str) and _PREFIX.fullmatch(wiki[0])):
        raise RegistryError("wiki must be (config key prefix, one of chat, mail, page)")
    prefix = wiki[0]
    return (Option(f"{prefix}_wiki_project", "", _project), Option(f"{prefix}_wiki_include", [], identifiers),
            Option(f"{prefix}_wiki_exclude", [], identifiers), Option(f"{prefix}_wiki_since", "", _since))


def settings(cfg, prefix, project=None, include=None, exclude=None, since=None):
    """(project, include, exclude, since): each from the command line when given, else from the config's
    <prefix>_wiki_* keys."""
    def get(key, default):
        return cfg.get(f"{prefix}_wiki_{key}", default)
    try:
        return (_project(get("project", "") if project is None else project),
                identifiers(get("include", []) if include is None else include),
                identifiers(get("exclude", []) if exclude is None else exclude),
                _since(get("since", "") if since is None else since))
    except ValueError as e:
        raise Refused(f"wiki settings: {e}") from None


def name(label, container):
    """A file or folder name: the label made safe for Windows and cut, plus a hash of the container id (no two
    containers share a name, and no name is a reserved device name)."""
    safe = " ".join(_UNSAFE.sub("_", label).split())[:NAME_MAX].rstrip(" .") or "untitled"
    return f"{safe} ({hashlib.sha256(str(container).encode('utf-8')).hexdigest()[:8]})"


def is_vault(folder):
    """Whether a folder is a wiki vault: what `collect` writes to, and what the viewer shows. None in a data folder that
    this account may not read: os.path says so, while Path raises before Python 3.14."""
    return os.path.isfile(Path(folder, "schema.md")) and os.path.isdir(Path(folder, "wiki"))


def target(project, data_parent, key="<p>_wiki_project"):
    """The vault root: set, under the protected data parent, and a wiki vault (schema.md and wiki/, llm.md 13.2)."""
    if not project:
        raise Refused(f"{key} is not set (llm.md 13)")
    p = Path(project)
    if not p.resolve().is_relative_to(Path(data_parent).resolve()):
        raise Refused("the wiki project is not under the data parent")
    if not is_vault(p):
        raise Refused("the wiki vault has no schema.md and wiki/: set it up first (llm.md 13.2)")
    return p


def named(label, parts):
    """True when one of parts names the label (casefolded): "=x" is the whole label x, any other a substring of it."""
    label = label.casefold()
    return any(p[1:] == label if p.startswith("=") else p in label for p in map(str.casefold, parts))


def plan(kind, items, tz, include, since, now_month, exclude=()):
    """({relative path: [(container, label, units)]}, records held in open months, records filtered out, chat or mail
    records without a date: never written)."""
    files, streams, held, filtered, undated = {}, {}, 0, 0, 0
    for c, label, units in items:
        if not units:
            continue
        keep = (not include or named(label, include)) and not named(label, exclude)
        if kind == "page":
            parts = {core.fmt_ts(max(u[1] for u in units), tz, "%Y-%m"): units}
        else:
            parts = {}
            for u in units:
                parts.setdefault(core.fmt_ts(u[1], tz, "%Y-%m"), []).append(u)
        for period, part in parts.items():
            if not keep or (kind == "page" and since and period < since):
                filtered += len(part)
            elif kind == "page":
                files[f"{name(label, c)}.md"] = [(c, label, part)]
            elif period == "?":       # fmt_ts of a missing date: no month holds it
                undated += len(part)
            elif period >= now_month:
                held += len(part)
            else:               # a stream: one channel (chat), or every mail (mail)
                stream = name(label, c) + "/" if kind == "chat" else ""
                streams.setdefault(stream, {}).setdefault(period, []).append((c, label, part))
    # a stream's closed months, oldest first, fill a file until it holds PACK characters; the file is named after its
    # first month, so a file keeps its name while the months after it close. since drops whole files (those whose
    # newest month is before it), so moving it never re-packs the files it keeps.
    for stream, months in streams.items():
        packs, size = [], PACK
        for period in sorted(months):
            if size >= PACK:
                packs.append([period, period, []])
                size = 0
            packs[-1][1] = period
            packs[-1][2].extend(months[period])
            size += sum(len(u[2]) for _, _, us in months[period] for u in us)
        for first, last, entries in packs:
            if since and last < since:
                filtered += sum(len(us) for _, _, us in entries)
            else:
                files[f"{stream}{first}.md"] = entries
    return files, held, filtered, undated


def _period(units, tz):
    first, last = (core.fmt_ts(f(u[1] for u in units), tz, "%Y-%m") for f in (min, max))
    return first if first == last else f"{first}..{last}"


def _front(**kv):
    # json.dumps of a str is a valid YAML double-quoted scalar
    return "---\n" + "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in kv.items()) + "---\n\n"


def render(app, kind, key, entries, tz):
    """One source file's Markdown."""
    units = [u for _, _, us in entries for u in us]
    span = dict(records=len({u[0] for u in units}), first=core.fmt_ts(min(u[1] for u in units), tz),
                last=core.fmt_ts(max(u[1] for u in units), tz))
    period = _period(units, tz)
    if kind == "mail":
        out = [_front(title=f"{app} {period}", source_app=app, period=period, **span), f"# {app} {period}\n"]
        for _, label, us in sorted(entries, key=lambda e: (e[2][0][1], str(e[0]))):
            out.append(f"\n## {' '.join(label.split())} ({core.fmt_ts(us[0][1], tz)})\n")
            out += [f"\n{u[2]}\n" for u in us]
        return "".join(out)
    c, label = entries[0][0], entries[-1][1]        # a chat file's months: one channel, its newest label
    if kind == "page":
        period = core.fmt_ts(max(u[1] for u in units), tz, "%Y-%m")
        out = [_front(title=label, source_app=app, container=str(c), period=period, **span), f"# {label}\n"]
        out += [f"\n## {' '.join(t.split())}\n" if brk else f"\n{t}\n" for _, _, t, brk in units]
        return "".join(out)
    out, day = [_front(title=f"{label} {period}", source_app=app, container=str(c), period=period, **span),
                f"# {label} {period}\n"], None
    for _, ts, t, _ in units:
        if core.fmt_ts(ts, tz, "%Y-%m-%d") != day:
            day = core.fmt_ts(ts, tz, "%Y-%m-%d")
            out.append(f"\n## {day}\n\n")
        out.append(f"- {core.fmt_ts(ts, tz, '%H:%M')} {t.strip().replace(chr(10), chr(10) + '  ')}\n")
    return "".join(out)


def _check_digit(number):
    """True when the last digit of a resident registration number is the check digit of the twelve before it."""
    d = [int(c) for c in number if c.isdigit()]
    return (11 - sum(a * b for a, b in zip(d, (2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5))) % 11) % 10 == d[12]


def redact(text):
    """(the text with its secrets masked, how many): the module docstring says which. No line is added or removed (the
    ingest reads a long source by line ranges), and of render()'s frontmatter only the title can change."""
    if front := _FRONT.match(text):
        (title, n), (body, k) = redact(front[1]), redact(text[front.end():])
        return title + front[2] + body, n + k
    found = 0

    def mask(m):
        nonlocal found
        kind = m.lastgroup
        if kind == "resident_number" and not _check_digit(m[0]):
            return m[0]
        found += 1
        tag = f"[redacted:{kind}]"
        return m["begin"] + re.sub(r"\S.*", tag, m["body"]) if kind == "private_key" else tag

    for pattern in _SECRETS:
        text = pattern.sub(mask, text)
    return text, found


def write(root, path, data, dry_run=False):
    """True when the file's bytes change. tmp + replace, so the wiki's watcher never reads a half-written source;
    the tmp name starts with a dot, which the watcher skips."""
    path = Path(path)
    if not paths.inside(path.resolve(), Path(root).resolve()):
        raise Refused("an output path leaves the wiki project's source folder")
    if path.is_file() and path.read_bytes() == data:
        return False
    if dry_run:
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    import uuid  # noqa: PLC0415 -- selecting an app imports this module (options()), a search never writes
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:     # the wiki app may hold it open for a moment
                if attempt == 9:
                    raise
                time.sleep(0.2)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def export(app, kind, search, con, project, include=(), since="", dry_run=False, prune=False, now=None, exclude=(),
           stale=False):
    """Render every container of the app's index (layout `kind`), redacted, into <project>/raw/sources/<app>/ -> the
    report (counts); search: the app's completed APP (rawlayer.core.search.complete), whose container and chunk_units it
    reads. prune is refused before anything is deleted on a stale index (stale=True), or when no file came out while
    orphans exist."""
    if prune and not dry_run and stale:
        raise Refused(f"--prune refused, nothing written or deleted: the index is not at the ledger's head -- run: "
                      f"python -s -B manage.py capture {app}, then collect again")
    tz = core.parse_tz(TZ)
    now_month = core.fmt_ts(time.time() if now is None else now, tz, "%Y-%m")
    items = ((c, *search["chunk_units"](con, c)) for c in core.containers(con, search))
    files, held, filtered, undated = plan(kind, items, tz, include, since, now_month, exclude)
    root = Path(project, "raw", "sources", app)
    rep = {"files": len(files), "written": 0, "unchanged": 0, "held": held, "filtered": filtered, "redacted": 0}
    if undated:
        rep["undated"] = undated
    for key, entries in sorted(files.items()):
        text, n = redact(render(app, kind, key, entries, tz))
        rep["redacted"] += n
        changed = write(root, root / key, text.encode("utf-8"), dry_run)
        rep["written" if changed else "unchanged"] += 1
    produced = {(root / k).resolve() for k in files}
    orphans = [p for p in root.rglob("*.md") if p.resolve() not in produced] if root.is_dir() else []
    rep["orphans"] = len(orphans)
    if prune and not dry_run and orphans and not files:
        raise Refused(f"--prune refused, nothing deleted: the index produced no file ({len(orphans)} orphans) -- "
                      f"check the index (manage.py check {app}) and the include/since settings")
    if prune and not dry_run:
        for p in orphans:
            p.unlink()
            try:
                p.parent.rmdir()        # a renamed channel's folder, once empty
            except OSError:
                pass
        rep["pruned"] = len(orphans)
    return rep
