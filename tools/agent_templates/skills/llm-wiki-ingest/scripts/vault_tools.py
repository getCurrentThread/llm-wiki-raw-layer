"""The only tools an engine other than Claude Code gets: read, find, search, write, edit and append inside one vault,
each path checked here and not by the model or its CLI. Also a stdio MCP server, for a CLI that takes tools no other
way:

python -I -S -B vault_tools.py <vault> <scope> [most]      (scope: a name in SCOPES; most: the bytes of one answer)"""
import json
import os
import pathlib
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from fnmatch import fnmatch

# An answer of read_file, find_files or search holds at most MOST bytes of UTF-8 and says how to get the rest. A caller
# sets less for a CLI that cuts a longer answer by itself, in the middle and without the model seeing what is missing.
MOST = 36_000
NOTE = 120               # of them, for the line that says so
READ_LINES, FOUND, LINE_CHARS = 400, 200, 200


@dataclass(frozen=True)
class Scope:
    """What a call may touch: it reads `reads` (folders and files at the top of the vault), and writes .md files under
    wiki/ but none that matches `denied` (globs under wiki/)."""
    reads: tuple[str, ...]
    denied: tuple[str, ...]


# A CLI that works in the vault later would take a page of this name for its instructions, or one in a folder such as
# .claude or .agents.
ORDERS = ("claude.md", "claude.local.md", "agents.md", "agents.override.md", "gemini.md")
DENIED = ("schedules/**", "synthesis/*-허브.md", "overview.md")
SCOPES = {"ingest": Scope(("wiki", "raw", "schema.md", "purpose.md"), DENIED),
          "digest": Scope(("wiki", "schema.md", "purpose.md"), DENIED)}
# a name that Windows reads another way: a device (NUL, com1.md), an end it drops, a character no name holds (C:, a stream
# a.md:x). ntpath.isreserved, from Python 3.13 on, says the same but for a drive (C:)
RESERVED = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³]) *(?:\..*)?|.*[. ]|.*[\x00-\x1f\"*:<>?|].*",
                      re.IGNORECASE | re.DOTALL)


class Refused(Exception):
    pass


def in_time(step):
    """Whether step(), which Windows refuses while another program has its file open, went through within a second."""
    for _ in range(10):
        try:
            step()
            return True
        except PermissionError:
            time.sleep(0.1)
    return False


def write(p, data, tmp=None):
    """Write the bytes `data` to p in one step: a kill leaves the old file or the new one, never a part of it. Windows
    refuses that step while another program has p open (the viewer reads a page): when p is still open after a second,
    it is written in place. `tmp`: where the new file is made first, beside p by default."""
    tmp = tmp or p.with_name(p.name + ".tmp")
    tmp.write_bytes(data)
    if not in_time(lambda: os.replace(tmp, p)):
        tmp.unlink()
        p.write_bytes(data)


def same(page):
    """The form in which two names of one page are equal: NTFS ignores case, and a Korean name has two spellings in
    Unicode that look the same."""
    return unicodedata.normalize("NFC", page).casefold()


def place(vault, scope, rel, to_write=False):
    """The file `rel` names, or Refused. The name is judged before the disk is touched, and the resolved path after: a
    link may lead out of the vault, or to a page that is denied under its own name; a short name (SCHEDU~1) may too."""
    parts = rel.replace("\\", "/").split("/")
    if any(x in ("", ".", "..") or RESERVED.fullmatch(x) for x in parts):
        raise Refused("only a relative path inside the vault")
    if parts[0] not in scope.reads:
        raise Refused("outside the folders this run reads")
    real = pathlib.Path(os.path.realpath(vault.joinpath(*parts)))
    inside = real.relative_to(vault).parts if real.is_relative_to(vault) else ()
    if not inside or inside[0] not in scope.reads:
        raise Refused("outside the folders this run reads")
    if to_write:
        if inside[0] != "wiki" or real.suffix.lower() != ".md":
            raise Refused("this run writes only .md files under wiki/")
        page = pathlib.PurePosixPath(same("/".join(inside[1:])))
        if page.name in ORDERS or any(x.startswith(".") for x in page.parts) or any(
                matches(x.parts, same(glob).split("/")) for x in (page, *page.parents) for glob in scope.denied):
            raise Refused("no ingest writes this page")
    return real


def files(top):
    """The files at or under `top`. A link is left out: it may lead out of the vault."""
    if top.is_file():
        yield top
    for folder, folders, names in os.walk(top):
        folders[:] = sorted(x for x in folders if not os.path.isjunction(os.path.join(folder, x)))    # walk goes in
        yield from (p for p in (pathlib.Path(folder, x) for x in sorted(names)) if not p.is_symlink())


def matches(parts, pattern):
    if not pattern:
        return not parts
    if pattern[0] == "**" and matches(parts, pattern[1:]):
        return True
    return bool(parts) and (pattern[0] == "**" and matches(parts[1:], pattern)
                            or fnmatch(parts[0], pattern[0]) and matches(parts[1:], pattern[1:]))


def size(line):
    return len(line.encode("utf-8", "replace")) + 1


def lines_of(p):
    r"""The lines of a file as the runner counts them (ingest_runner.split): only \n ends one, a lone \r does not."""
    return p.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n").split("\n")


def read_file(vault, scope, path, offset=1, limit=READ_LINES, column=1, most=MOST):
    lines = lines_of(place(vault, scope, path))
    first, start, room, shown = max(offset, 1), max(column, 1), most - NOTE, []
    for i, line in enumerate(lines[first - 1:first - 1 + max(limit, 1)], first):
        line = f"{i}\t{line[start - 1:] if i == first else line}"
        if size(line) > room and not shown:
            part = line.encode()[:room].decode("utf-8", "ignore")
            return f"{part}\n[line {i} goes on; read on with offset {i}, column {start + len(part) - len(f'{i}\t')}]"
        if size(line) > room:
            break
        shown.append(line)
        room -= size(line)
    last = first - 1 + len(shown)
    if last < len(lines):
        shown.append(f"[lines {first}-{last} of {len(lines)}; read on with offset {last + 1}]")
    return "\n".join(shown) or f"[the file has {len(lines)} lines]"


def listed(lines, most, advice):
    shown, room = [], most - NOTE
    for line in lines:
        room -= size(line)
        if room < 0 or len(shown) == FOUND:
            return "\n".join([*shown, f"[{len(shown)} shown, there are more: {advice}]"])
        shown.append(line)
    return "\n".join(shown) or "(none)"


def find_files(vault, scope, pattern, most=MOST):
    want = pattern.replace("\\", "/").split("/")
    if any(x in ("", ".", "..") or ":" in x for x in want):
        raise Refused("only a relative pattern inside the vault, as wiki/**/*.md")
    want = [x for x, before in zip(want, [None, *want]) if not x == before == "**"]    # each more ** doubles the work
    tops = [place(vault, scope, x) for x in ([want[0]] if want[0] in scope.reads else scope.reads)]
    names = (p.relative_to(vault).parts for top in tops for p in files(top))
    return listed(("/".join(x) for x in names if matches(x, want)), most, "use a narrower pattern")


def search(vault, scope, text, folder="wiki", most=MOST):
    if not text.strip():
        raise Refused("no text to search")
    root, want = place(vault, scope, folder), text.casefold()
    found = (f"{p.relative_to(vault).as_posix()}:{i}: {line[:LINE_CHARS]}{'...' if len(line) > LINE_CHARS else ''}"
             for p in files(root) if p == root or p.suffix.lower() == ".md"
             for i, line in enumerate(lines_of(p), 1)
             if want in line.casefold())
    return listed(found, most, "use a longer text or a narrower folder")


def like(page, text):
    """`text` with the line ends of `page`."""
    text = text.replace("\r\n", "\n")
    return text.replace("\n", "\r\n") if "\r\n" in page else text


def write_file(vault, scope, path, content):
    p = place(vault, scope, path, True)
    data = like(p.read_bytes().decode("utf-8", "replace") if p.is_file() else "", content).encode("utf-8")
    p.parent.mkdir(parents=True, exist_ok=True)
    write(p, data)
    return "written"


def edit_file(vault, scope, path, old, new):
    p = place(vault, scope, path, True)
    text = p.read_bytes().decode("utf-8")
    # read_file shows no \r, so `old` has none where the page has one
    found = list(re.finditer("\r?\n".join(map(re.escape, re.split("\r?\n", old))), text)) if old else []
    if len(found) != 1:
        raise Refused(f"`old` is in the file {len(found)} times: it must be there exactly once")
    write(p, (text[:found[0].start()] + like(text, new) + text[found[0].end():]).encode("utf-8"))
    return "edited"


def append_file(vault, scope, path, text):
    p = place(vault, scope, path, True)
    old = p.read_bytes().decode("utf-8") if p.exists() else ""
    text = ("" if not old or old.endswith("\n") else "\n") + text.rstrip("\r\n") + "\n"
    write(p, (old + like(old, text)).encode("utf-8"))
    return "appended"


_S, _I = {"type": "string"}, {"type": "integer"}
TOOLS = {f.__name__: (f, says, takes, needs) for f, says, takes, needs in (
    (read_file, "Read lines of a file. `path` is relative to the vault: raw/sources/..., wiki/index.md, schema.md. "
     "An answer that is cut ends with the `offset` (line) and `column` (character of that line) to read on with.",
     {"path": _S, "offset": _I, "limit": _I, "column": _I}, ("path",)),
    (find_files, "List files by a glob pattern relative to the vault, e.g. wiki/**/*.md",
     {"pattern": _S}, ("pattern",)),
    (search, "Find the lines that hold a text, ignoring case, in the .md files of a folder (default wiki) or in one "
     "file.",
     {"text": _S, "folder": _S}, ("text",)),
    (write_file, "Create a page under wiki/, or replace its whole text.",
     {"path": _S, "content": _S}, ("path", "content")),
    (edit_file, "In a page under wiki/, replace `old`, which must be there exactly once, by `new`.",
     {"path": _S, "old": _S, "new": _S}, ("path", "old", "new")),
    (append_file, "Add text at the end of a page under wiki/.", {"path": _S, "text": _S}, ("path", "text")))}


def specs():
    """[(name, description, JSON schema of the arguments)] of the tools."""
    return [(name, says, {"type": "object", "properties": takes, "required": list(needs),
                          "additionalProperties": False})
            for name, (_f, says, takes, needs) in TOOLS.items()]


def run(vault, scope, name, args, most=None):
    """(answer, refused) of one tool call; the answer has at most `most` bytes. `vault` is a resolved path. Never raises
    for what a model asked."""
    if not isinstance(name, str) or name not in TOOLS:
        return "refused: no such tool", True
    f, _says, takes, needs = TOOLS[name]
    args = {k: v for k, v in args.items() if v is not None} if isinstance(args, dict) else {}
    kinds = {"string": str, "integer": int}
    if (not set(needs) <= set(args) <= set(takes)
            or any(type(v) is not kinds[takes[k]["type"]] for k, v in args.items())):
        wants = (f"{k} ({x['type']}{'' if k in needs else ', optional'})" for k, x in takes.items())
        return f"error: {name} takes a JSON object of {', '.join(wants)}", True
    if f in (read_file, find_files, search):
        args["most"] = most or MOST
    try:
        return f(vault, scope, **args), False
    except Refused as e:
        return f"refused: {e}", True
    except FileNotFoundError:
        return "error: no such file", True
    except (OSError, ValueError) as e:
        return f"error: {type(e).__name__}", True


def serve(vault, scope, most=None):
    """The MCP server: one JSON-RPC message per line, until stdin ends."""
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(newline="\n")
    for line in sys.stdin:
        m = json.loads(line)
        if "id" not in m:
            continue
        params, answer = m.get("params") or {}, {}
        if m.get("method") == "initialize":
            answer = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "vault", "version": "1"}}
        elif m.get("method") == "tools/list":
            answer = {"tools": [{"name": n, "description": d, "inputSchema": s} for n, d, s in specs()]}
        elif m.get("method") == "tools/call":
            text, refused = run(vault, scope, params.get("name"), params.get("arguments") or {}, most)
            answer = {"content": [{"type": "text", "text": text}], "isError": refused}
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": answer}), flush=True)


if __name__ == "__main__":
    serve(pathlib.Path(sys.argv[1]).resolve(), SCOPES[sys.argv[2]], *map(int, sys.argv[3:]))
