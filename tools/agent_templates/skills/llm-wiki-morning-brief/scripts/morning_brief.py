# -*- coding: utf-8 -*-
"""Weekday morning brief: today's daily schedule page -> headless Claude summary -> KakaoTalk self-chat.

Task Scheduler \\llm-wiki\\morning-brief runs it through jobs\\morning-brief\\run.cmd in the data folder (llm.md 13.10),
launchd on a Mac through run.sh there.
No daily page (weekend, holiday) sends nothing. At most one send per date: out/<date>.sent.json is written once
any write may have reached Kakao, and blocks every later send of that date. out/sources.md (owner-written: what the
skill searches and keeps) must exist: without it no brief is written and nothing is sent, exit 2.

Sending uses Kakao's official "send to me" API (talk/memo/default/send). One-time setup: the owner writes the
Kakao app's REST API key (and its client secret on a second line, if the app uses one) into kakao_app.txt,
then `--auth` signs in through the browser and keeps the refresh token in kakao_token.json. Every send
refreshes the access token first; Kakao rotates the refresh token in its last month, so a weekday run keeps it
alive. Neither file's content is ever printed.
"""
import argparse
import datetime
import http.server
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

MAC = sys.platform == "darwin"
DATA = pathlib.Path.home() / "llm-wiki-data"
if MAC:                                       # a link there: Claude Code's rules look at the folder behind it, too
    DATA = DATA.resolve()
HOME = DATA / "jobs" / "morning-brief"
OUT = HOME / "out"
SOURCES = OUT / "sources.md"                   # not beside the key: OUT holds all the skill reads and writes here
PAGES = DATA / "second-brain" / "wiki" / "schedules"
APP = HOME / "kakao_app.txt"                  # owner-written: REST API key, then the client secret if used
TOKEN = HOME / "kakao_token.json"             # written by --auth, rotated by Kakao on refresh
# written by `tools/bootstrap.py agents install`; its "project" is the checkout, whatever its folder is called
MANIFEST = ((pathlib.Path.home() / "Library" / "Application Support" if MAC else
             pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home() / "AppData" / "Local"))
            / "llm-wiki-raw-layer" / "agentkit" / "manifest.json")
CLAUDE = pathlib.Path.home() / ".local" / "bin" / ("claude" if MAC else "claude.exe")
if MAC and not CLAUDE.is_file():              # Homebrew's, or npm's
    CLAUDE = next((p for p in map(pathlib.Path, ("/opt/homebrew/bin/claude", "/usr/local/bin/claude")) if p.is_file()),
                  CLAUDE)
SKILLS = pathlib.Path.home() / ".claude" / "skills"
FOLDERS = (OUT, PAGES)                       # what the call may read besides the checkout: never HOME, it holds APP and TOKEN
PORT = 8765                                   # redirect URI registered in the Kakao app: http://localhost:8765
SCOPE = "talk_message,talk_calendar"          # send to me; Talk Calendar (in-use consent) asked in the same sign-in
AUTH_URL = "https://kauth.kakao.com/oauth/authorize"
TOKEN_URL = "https://kauth.kakao.com/oauth/token"
MEMO_URL = "https://kapi.kakao.com/v2/api/talk/memo/default/send"
LINK = "http://localhost"                     # the text template requires a link; an unregistered domain shows no button
# shortcut: Kakao documents 200 characters; 1000 was accepted and shown whole, unfolded, on 2026-11-02 - back to
# 200 if sends start failing or arrive cut
LIMIT = 1000
INSIDE = "LLM_WIKI_UNATTENDED_CALL"           # set for the headless call: it must not start another one
TAG = "아침 브리핑"                            # schedule-refresh skips self-chat messages starting "[아침 브리핑"
FAIL_TEXT = f"[{TAG}] 요약 실패, morning-brief run.log 확인"

MD = [(re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]"), r"\1"),   # [[page|label]] / [[page]] -> label / page
      (re.compile(r"\*\*|__|`"), ""),
      (re.compile(r"^#+\s*"), ""),
      (re.compile(r"^- \[[ xX]\] "), "- ")]


def size(s):
    """Characters as Kakao counts them (UTF-16 units: an emoji counts 2, which only makes us stricter)."""
    return len(s.encode("utf-16-le")) // 2


def clean(line):
    """One line of plain text: KakaoTalk shows markdown symbols as typed."""
    line = line.strip()
    if line.startswith("|"):
        cells = [c.strip() for c in line.strip("|").split("|")]
        line = "" if all(set(c) <= set("-: ") for c in cells) else " ".join(c for c in cells if c)
    for rx, rep in MD:
        line = rx.sub(rep, line)
    return line.strip()


def cut(line, room):
    if size(line) <= room:
        return line
    return line.encode("utf-16-le")[:(room - 1) * 2].decode("utf-16-le", "ignore") + "…"


def pack(text, width=1):
    """Blank-line separated blocks -> messages of at most LIMIT characters: '[아침 브리핑] ...' when one does,
    else '[아침 브리핑 n/N] ...'. Blocks share a message while they fit; a block that does not fit starts the next
    one, and an over-long block continues there line by line."""
    nines = "9" * width
    room = LIMIT - size(f"[{TAG} {nines}/{nines}] ")
    chunks, cur = [], ""
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [cut(line, room) for line in filter(None, map(clean, block.splitlines()))]
        whole = "\n".join(lines)
        if not lines:
            continue
        if cur and size(f"{cur}\n\n{whole}") <= room:
            cur = f"{cur}\n\n{whole}"
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        for line in lines:
            cand = f"{cur}\n{line}" if cur else line
            if size(cand) > room:
                chunks.append(cur)
                cand = line
            cur = cand
    if cur:
        chunks.append(cur)
    if len(chunks) >= 10 ** width:                    # the n/N prefix grew a digit: repack with less room
        return pack(text, width + 1)
    if len(chunks) == 1:
        return [f"[{TAG}] {chunks[0]}"]
    return [f"[{TAG} {i}/{len(chunks)}] {c}" for i, c in enumerate(chunks, 1)]


def python(script):
    """The rule for a command that starts `script`: as SKILL.md writes it, on a Mac with the Python that installed
    it."""
    name = "python"
    if MAC:
        try:
            name = shlex.quote(json.loads(MANIFEST.read_text(encoding="utf-8"))["python"])
        except (OSError, ValueError, KeyError, TypeError):
            name = shlex.quote(sys.executable)
    return f"Bash({name} -s -B {script})"


def edit(path):
    """The rule that lets Write and Edit change this one file: //c/... is an absolute path."""
    if MAC:
        return f"Edit(/{path.as_posix()})"
    drive, rest = path.as_posix().split(":", 1)
    return f"Edit(//{drive.lower()}{rest})"


def allowed(date):
    """The call's allow rules: each command as SKILL.md types it (tests/tools/test_skills.py compares them), the file
    it writes. No rule for Read, Grep and Glob: they work in the working folder and FOLDERS only, and a bare one would
    open every file."""
    return [python("manage.py search:*"),
            python(f"{SKILLS.as_posix()}/llm-wiki-morning-brief/scripts/morning_brief.py --date {date} --print"),
            edit(OUT / f"{date}.txt"), "Skill(llm-wiki-morning-brief *)"]


def checkout():
    """The raw-layer checkout these skills were installed from, or None when none is recorded or it is gone."""
    try:
        project = pathlib.Path(json.loads(MANIFEST.read_text(encoding="utf-8"))["project"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return project if (project / "manage.py").is_file() else None


def claude(prompt, rules, folders, timeout):
    """One headless Claude call in the raw-layer repository -> its outcome for run.log. Also used by schedule-refresh's
    schedule_refresh.py. The messages it reads are other people's text: dontAsk denies whatever `rules` do not name."""
    raw = checkout()
    if raw is None:
        return {"claude": "no_checkout", "fix": "run tools/bootstrap.py agents install in the raw-layer checkout"}
    cmd = [str(CLAUDE), "-p", prompt, "--model", "sonnet", "--effort", "medium", "--permission-mode", "dontAsk",
           "--allowedTools", *rules, "--add-dir", *map(str, folders), "--output-format", "json",
           "--no-session-persistence"]  # a saved transcript would come back as a claudecode source
    try:
        p = subprocess.run(cmd, cwd=raw, env={**os.environ, INSIDE: "1"}, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"claude": "timeout"}
    except OSError as e:
        return {"claude": "not_started", "error": type(e).__name__}
    try:
        j = json.loads(p.stdout)
    except ValueError:
        return {"claude": "bad_output", "claude_exit": p.returncode, "stderr": p.stderr[-300:]}
    fields = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    usage = j.get("usage") or {}
    counts = [usage.get(k, 0 if k.startswith("cache_") else None) for k in fields]
    metrics = {"tokens": dict(zip(("new", "cached", "written", "output"), counts), total=sum(counts)),
               "turns": j.get("num_turns")} if all(type(n) is int and n >= 0 for n in counts) else {}
    return {**metrics, "claude": "error" if j.get("is_error") else "ok", "cost_usd": j.get("total_cost_usd"),
            "denied": len(j.get("permission_denials") or []), "claude_result": (j.get("result") or "")[:2000]}


def summarize(date):
    """Run the llm-wiki-morning-brief skill headless; it writes out/<date>.txt."""
    return claude(f"/llm-wiki-morning-brief {date}", allowed(date), FOLDERS, 900)


def kakao(url, fields, token=None, method="POST"):
    """Send a form to Kakao (a DELETE as a query string) -> (HTTP status, JSON body). An HTTP error answer is
    returned, not raised; no answer at all (timeout, network) raises OSError. Also used by schedule-refresh's
    calendar_sync.py."""
    headers = {"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = urllib.parse.urlencode(fields)
    if method == "DELETE":
        url, body = f"{url}?{body}", ""
    req = urllib.request.Request(url, body.encode() or None, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def app():
    key, *secret = APP.read_text(encoding="utf-8-sig").split()
    return {"client_id": key} | ({"client_secret": secret[0]} if secret else {})


def save_token(j):
    left = datetime.timedelta(seconds=j.get("refresh_token_expires_in", 0))
    tmp = TOKEN.with_suffix(".tmp")
    tmp.write_text(json.dumps({"refresh_token": j["refresh_token"], "refresh_expires": (
        datetime.datetime.now().astimezone() + left).isoformat(timespec="seconds")}), encoding="utf-8")
    os.replace(tmp, TOKEN)


def access_token():
    """A fresh access token from the stored refresh token; a rotated refresh token is saved."""
    refresh = json.loads(TOKEN.read_text(encoding="utf-8"))["refresh_token"]
    code, j = kakao(TOKEN_URL, app() | {"grant_type": "refresh_token", "refresh_token": refresh})
    if code != 200 or "access_token" not in j:
        raise RuntimeError(f"refresh failed: HTTP {code} {j.get('error')} {j.get('error_code')}")
    if "refresh_token" in j:
        save_token(j)
    return j["access_token"]


def auth():
    """One-time Kakao Login: the owner consents in the browser, the redirect lands on localhost:PORT, and the
    refresh token goes to TOKEN. Prints only the outcome and the granted scope."""
    redirect = f"http://localhost:{PORT}"
    got = {}

    class Catch(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.update(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("카카오 로그인 처리 완료. 이 탭을 닫으세요.".encode())

        def log_message(self, *args):         # the request line carries the authorization code: never log it
            pass

    with http.server.HTTPServer(("127.0.0.1", PORT), Catch) as srv:
        srv.timeout = 5
        webbrowser.open(f"{AUTH_URL}?" + urllib.parse.urlencode({
            "client_id": app()["client_id"], "redirect_uri": redirect, "response_type": "code",
            "scope": SCOPE}))
        deadline = time.monotonic() + 300
        while not {"code", "error"} & got.keys() and time.monotonic() < deadline:
            srv.handle_request()
    if "code" not in got:
        print(json.dumps({"auth": "failed", "error": got.get("error", ["timeout"])[0]}))
        return 2
    code, j = kakao(TOKEN_URL, app() | {"grant_type": "authorization_code", "redirect_uri": redirect,
                                        "code": got["code"][0]})
    if code != 200 or "refresh_token" not in j:
        print(json.dumps({"auth": "failed", "http": code, "error": j.get("error"), "error_code": j.get("error_code")}))
        return 2
    save_token(j)
    print(json.dumps({"auth": "ok", "scope": j.get("scope")}))
    return 0


def send(messages, dry_run):
    """Kakao 'send to me', one message at a time; stop at the first non-ok so nothing is ever resent.
    exit 0 sent; 2 not sent (no token, or Kakao answered with a 4xx); 1 unknown (no answer or a 5xx: may be out)."""
    try:
        token = access_token()
    except (OSError, ValueError, KeyError, RuntimeError) as e:     # OSError: a missing file or no network
        return [{"status": "auth_failed", "error": f"{type(e).__name__}: {e}"[:200], "exit": 2}]
    if dry_run:
        return [{"status": "dry_run", "chars": size(m), "exit": 0} for m in messages]
    results = []
    for m in messages:
        obj = {"object_type": "text", "text": m, "link": {"web_url": LINK, "mobile_web_url": LINK}}
        try:
            code, j = kakao(MEMO_URL, {"template_object": json.dumps(obj, ensure_ascii=False)}, token)
        except OSError:
            results.append({"status": "no_answer", "exit": 1})
            break
        ok = code == 200 and j.get("result_code") == 0
        results.append({"status": "sent" if ok else "rejected", "chars": size(m), "http": code,
                        "err_code": j.get("code"), "exit": 0 if ok else 2 if code < 500 else 1})
        if not ok:
            break
        time.sleep(1)
    return results


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", default=datetime.date.today().isoformat(), help="YYYY-MM-DD (default: today)")
    ap.add_argument("--print", action="store_true", help="print the messages, send nothing")
    ap.add_argument("--dry-run", action="store_true", help="refresh the Kakao token, send nothing")
    ap.add_argument("--auth", action="store_true", help="one-time Kakao Login in the browser (needs kakao_app.txt)")
    a = ap.parse_args(argv)
    if a.auth:
        return auth()
    datetime.date.fromisoformat(a.date)
    log = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "date": a.date}
    out, sent = OUT / f"{a.date}.txt", OUT / f"{a.date}.sent.json"
    real = not (a.print or a.dry_run)

    def done(code=0, **kw):
        print(json.dumps({**log, **kw}, ensure_ascii=False))
        return code

    if not (PAGES / f"일정-일간-{a.date}.md").exists():
        return done(status="no_page")
    if real and sent.exists():
        return done(status="already_sent")
    OUT.mkdir(parents=True, exist_ok=True)
    if not out.exists():
        if INSIDE in os.environ:                          # the call's own --print: it has not written the brief
            return done(2, status="no_brief")
        if not SOURCES.is_file():
            return done(2, status="no_sources", missing=str(SOURCES))
        log.update(summarize(a.date))
    text = out.read_text(encoding="utf-8") if out.exists() else ""
    messages = pack(text) if text.strip() else [FAIL_TEXT]
    sizes = [size(m) for m in messages]
    if a.print:
        print("\n\n".join(messages))
        return done(status="printed", chars=sizes)
    results = send(messages, a.dry_run)
    if real and any(r["exit"] != 2 for r in results):     # exit 2 = not sent; anything else may be out
        sent.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = len(results) == len(messages) and all(r["exit"] == 0 for r in results)
    return done(0 if ok else 1, status=("dry_run_ok" if a.dry_run else "sent") if ok else "failed",
                fallback=not text.strip(), chars=sizes, results=results)


if __name__ == "__main__":
    sys.exit(main())
