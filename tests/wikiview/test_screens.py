# -*- coding: utf-8 -*-
"""What Edge makes of the pages, on toy data: the start of an ingest asks before it sends anything, an open page notices
a run that starts elsewhere, a query the search refuses is answered in the reader's words, a message search leaves
nothing in the browser's history, and what the setup says, asks and sends of a PC that is made up."""
import contextlib
import html
import json
import re
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote, unquote

from config.apps import GMAIL_EXCLUDED
from rawlayer.capture import fsio
from tests.wikiview import fixtures, ledgers, test_server, test_setup
from tests.wikiview.edge import Edge
from tests.wikiview.test_machine import EDGE
from wikiview import ingest, setup, setup_run, status

import engines

PLAN = {"engine": "claude-api", "model": "claude-sonnet-5-6", "label": "Claude API", "company": "Anthropic",
        "country": "미국", "billed": True, "calls": 7, "files": 11, "parts": 1, "cap_usd": 1.0}
OFFER = {"by": "", "plan": PLAN, "refused": None, "started": None,
         "per_call": {"usd": 0.2, "seconds": 60, "basis": "vault", "calls": 9}}


@unittest.skipUnless(EDGE.is_file(), "Edge draws the page")
class Drawn(test_server.Served):
    def draw(self, script, given=None):
        """The page after 25 s of its own time, which is much shorter here, in a tab that has the token. `script` is a
        module and finds `given`."""
        with tempfile.TemporaryDirectory(prefix="llmw-screen-", ignore_cleanup_errors=True) as disk:
            for name, text in (("start.html", '<body><script type="module" src="/static/start.js"></script>'),
                               ("start.js", f"sessionStorage.setItem('token', {json.dumps(self.httpd.token)});\n"
                                            f"const given = {json.dumps(given)};\n{script}")):
                fixtures.write(Path(disk, name), text)
                self.httpd.files[f"/static/{name}"] = Path(disk, name)
                self.addCleanup(self.httpd.files.pop, f"/static/{name}", None)
            return subprocess.run(
                [EDGE, "--headless=new", "--no-first-run", f"--user-data-dir={disk}/profile",
                 "--virtual-time-budget=25000", "--dump-dom", f"http://{self.host}/static/start.html"],
                capture_output=True, timeout=120).stdout.decode()

    def told(self, script, given=None):
        """What `script` gives to tell()."""
        dom = self.draw("const tell = what => { const p = document.createElement('pre'); p.textContent = "
                        "JSON.stringify(what); document.body.replaceChildren(p); };\n" + script, given)
        return json.loads(html.unescape(re.search("<pre>(.*?)</pre>", dom, re.S)[1]))


class Screens(Drawn):
    def test_a_start_is_asked_for_and_confirmed(self):
        steps = self.told("""
const {makePanel} = await import("/static/views/ingest.js");
let answer = given;
const posts = [], steps = [];
const api = {get: async () => answer, post: async (_path, body) => posts.push(body)};
const panel = makePanel({api, vault: "second-brain"}, () => {});
document.body.append(panel.node);
const button = name => [...panel.node.querySelectorAll("button")].find(b => b.textContent === name);
const step = () => steps.push({text: panel.node.innerText, sent: structuredClone(posts), off: button("정리 시작")?.disabled});
await panel.look();
step();
const calls = panel.node.querySelector("input");
calls.value = 3;
calls.dispatchEvent(new Event("input"));
step();
button("정리 시작").click();
step();
button("시작").click();
await 0;
step();
answer = {by: "other", plan: null, refused: null, per_call: null, started: null};
await panel.look();
step();
tell(steps);""", OFFER)
        offered, fewer, asked, sent, busy = steps
        for word in ("Claude API", "claude-sonnet-5-6", "Anthropic (미국)", "약 $1.40", "약 7분"):
            self.assertIn(word, offered["text"])
        self.assertIn("약 $0.60", fewer["text"])
        for word in ("Claude API", "호출 3번", "약 $0.60", "$1.00 한도", "시작할까요?"):
            self.assertIn(word, asked["text"])
        self.assertEqual([offered["sent"], fewer["sent"], asked["sent"]], [[], [], []])
        self.assertEqual(sent["sent"], [{"vault": "second-brain", "engine": "claude-api", "model": "claude-sonnet-5-6",
                                         "calls": 3, "cap_usd": 1.0}])
        self.assertEqual((offered["off"], busy["off"]), (False, True))
        self.assertIn("실행 중입니다", busy["text"])

    def test_an_open_page_notices_a_run_from_elsewhere(self):
        """as the scheduled task: it starts when the page has read all there is and asks for nothing more."""
        answered = []

        def noting(name, handler):
            def answer(*args):
                got = handler(*args)
                answered.append(name)
                return got
            return answer

        def held(_data, name):
            return name == "second-brain" and "progress" in answered and "tree" in answered[answered.index("progress"):]
        noted = {("GET", f"/api/{name}"): noting(name, self.httpd.routes["GET", f"/api/{name}"])
                 for name in ("tree", "progress")}
        with mock.patch.object(ingest, "_plan", return_value=PLAN), mock.patch.object(status, "held", held), \
                mock.patch.dict(self.httpd.routes, noted):
            dom = self.draw("location.replace('/#/second-brain/progress')")
        panel = re.search('<section class="card start".*?</section>', dom)[0]
        self.assertRegex(panel, "다른 곳에서 시작한 위키 정리가 실행 중입니다.*<button [^>]*disabled")
        self.assertIn(">실행 중</span>", dom)
        self.assertNotIn("hidden", re.search("<span ([^>]*)>위키 정리 중</span>", dom)[1])

    def test_a_refused_query(self):
        said = []
        for query in ('"회의', "-회의 떡볶이", "회의 OR -떡볶이", "-떡볶이 OR 회의", "RE:회의", "가" * 1001):
            code, answer = self.get("/api/messages", q=query)
            self.assertEqual((code, answer["error"]), (400, "query"), query[:20])
            said.append(answer)
        shown = self.told("""
const {refusal} = await import("/static/results.js");
tell(given.map(body => refusal({body, message: body.message})));""", said)
        for body, text in zip(said, shown, strict=True):
            self.assertNotIn(body["message"], text)
        self.assertEqual(len(set(shown)), 5)                    # "-회의 떡볶이" and "-떡볶이 OR 회의" are one mistake


# The view of the setup at the card given.at of a PC that says given.state; answer(body) answers a request and makes of
# the state what comes of it. No answer is ever new enough not to be asked for again. press(), pick() and fill() are the
# owner.
SETUP = """
const {default: view} = await import("/static/views/setup.js");
const posts = [], root = document.createElement("main"), wait = ms => new Promise(done => setTimeout(done, ms));
document.body.append(root);
let state = given.state, answer = () => ({ok: true}), clock = 0, unmount;
performance.now = () => clock += 10000;
const give = got => {
  if (got.error) throw Object.assign(new Error(got.message), {status: got.status, body: got});
  return structuredClone(got);
};
const api = {
  get: async path => give({"/api/setup": state, "/api/setup/jobs": given.jobs ?? {jobs: state.jobs},
                           "/api/setup/rooms": given.rooms, "/api/vaults": {vaults: []}}[path]),
  post: async (_path, body) => {
    posts.push(structuredClone(body));
    return give(answer(body));
  }};
const again = async told => {                           // the owner comes back to the window, where that is so by now
  state = told;
  window.dispatchEvent(new Event("focus"));
  await wait(100);
};
const open = async arg => {
  unmount?.();
  unmount = view.mount(root, {vault: "second-brain", arg, api, go: (_view, to) => open(to), rename() {}, toast() {}});
  await wait(100);
};
const show = async (told, at) => {                      // a PC that says something else
  state = told;
  await open("");
  await open(at);
};
const find = name => [...root.querySelectorAll("button")].find(b => b.textContent === name);
const press = async name => { find(name).click(); await wait(100); };
const pick = text => [...root.querySelectorAll(".tick")].find(tick => tick.innerText.startsWith(text))
  .querySelector("input").click();
const fill = (name, value) => {
  const input = root.querySelector("#setup-" + name);
  input.value = value;
  input.dispatchEvent(new Event("input"));
};
const card = () => root.querySelector("article").innerText;
const job = (what, app, state, more) => ({
  [app ?? "pc"]: {what, app, state, step: "", seconds: 3, message: "", ...more}});
await open(given.at);
"""


PROGRAMS = [{"id": "git", "name": "Git", "state": "ok", "version": "2.56.1", "why": "", "how": "", "url": ""}]
WIKI_TASKS = ("hub-sync", "wiki-ingest", "morning-brief", "schedule-refresh", "images")


def setup_state(*cards, apps=None, wiki=None, **more):
    """An answer of GET /api/setup. cards: "first:discord done"; the state "later" can be left out. An app is at its own
    first card that is not done, else at that of the cards of all apps."""
    rows = []
    for ref, how in ((text.split() + ["later"])[:2] for text in cards):
        card, _, app = ref.partition(":")
        rows.append({"card": card, "app": app or None, "state": how})
    entry = {"chosen": True, "configured": True, "step": "5.5", "why": "", "need": "", "total": None, "replace": "",
             "task": "unknown", "every_hours": 3, "checked": None, "last_run": None, "unfinished": False, "quiet_days": 0,
             "sent": False}
    used = {row["app"] for row in rows if row["app"]}
    left = [row for row in rows if row["card"] in setup.PATH and row["state"] != "done"]
    apps = {app: entry | {"at": next((row["card"] for row in left if row["app"] in (app, None)), "")}
            | (apps or {}).get(app, {}) for app in sorted(used | set(apps or {}))}
    return {"elsewhere": False, "started": True, "now": next((r for r in rows if r["state"] == "now"), None),
            "cards": rows, "folder": {"problem": "", "text": ""}, "apps": apps, "jobs": {},
            "programs": PROGRAMS,
            "wiki": {"wanted": None, "vaults": [], "missing": [], "skills": {"changes": [], "blocked": []}, "engines": [
                {"id": name, "label": e.label, "company": e.company, "country": e.country, "data": e.data,
                 "billed": e.billed, "model": e.model, "locked": e.locked, "confirmed": not e.billed, "key": False}
                for name, e in engines.ENGINES.items()], "uses": {}, "sent_text": engines.SENT, "cap_usd": 1.0,
                "tasks": dict.fromkeys(WIKI_TASKS, False),
                **(wiki or {})}, **more}


ROOMS = {"rooms": ["공지", "잡담", "질문"], "chosen": [], "since": "2026-10"}


class Setup(Drawn):
    def done(self, state, at, script, **given):
        """What `script` gives to tell(), on the view of the setup at that card."""
        return self.told(SETUP + script, {"state": state, "at": at, **given})

    def test_a_card_says_first_what_the_button_does(self):
        """what restarts, costs, goes to a company or raises a prompt stands above it."""
        ready = {"vaults": ["second-brain"], "uses": {"second-brain": "claude-api"}}
        cases = [
            ("folder", {"folder": {"problem": "acl", "text": ""}}, ("SYSTEM", "내 계정만", "모두 빠집니다", "Windows 권한 창")),
            ("register", {"apps": {"discord": {"every_hours": 5}}}, ("작업 스케줄러", "Windows 권한 창", "5시간마다")),
            ("verify", {}, ("바뀌는 것은 없습니다", "Windows 권한 창")),
            ("key:kakaotalk", {"apps": {"kakaotalk": {"need": "key"}}}, ("꺼졌다가 다시 켜집니다", "최대 20분")),
            ("wiki", {}, ("AI 회사로 나갑니다",)),
            ("engine", {"wiki": ready}, ("Anthropic (미국)", engines.SENT, "청구", "$1.00")),
            ("send:discord", {"wiki": ready}, ("Anthropic(미국)", "다른 사람이 쓴 글")),
            ("tasks", {"wiki": ready}, ("매일 새벽 3시", "15분마다", "최대 150번", "Anthropic API 계정", "$1.00")),
        ]
        states = [setup_state("make:discord done", at + " now", **more) for at, more, _words in cases]
        said, posts = self.done(states[0], "", """
const all = [];
for (const told of given.states) {
  await show(told, "");
  const range = document.createRange(), article = root.querySelector("article");
  range.setStart(article, 0);
  range.setEndBefore(article.querySelector(".btn-primary"));
  all.push(range.toString());
}
tell([all, posts]);""", states=states, rooms=ROOMS)
        for (at, _more, words), text in zip(cases, said, strict=True):
            for word in words:
                self.assertIn(word, text, at)
        self.assertEqual(posts, [])

    def test_a_secret_is_sent_and_gone(self):
        """from the page, its address and what the browser keeps; the next try begins with an empty field."""
        state = setup_state("make:gmail done", "yours:gmail now", apps={"gmail": {"need": "gmail-account"}})
        steps = self.done(state, "yours:gmail", """
const holds = () => [root.innerHTML, ...[...root.querySelectorAll("input")].map(field => field.value), location.href,
  JSON.stringify([{...localStorage}, {...sessionStorage}, history.state])].some(text => text.includes("ijkl"));
const step = () => ({holds: holds(), sent: posts.length, text: card(), on: document.activeElement.id,
  fields: Object.fromEntries([...root.querySelectorAll("input")].map(field => [field.type, field.value]))});
const steps = [root.querySelector("form")];
fill("address", "owner@example.com");
fill("password", "a password of the account");
await press("저장하고 로그인 확인");
steps.push(step());
fill("password", "abcd efgh ijkl mnop");
steps.push(step());
answer = body => { state.jobs = job(body.do, body.do, "running", {step: "로그인을 확인하는 중입니다."}); return {started: true}; };
root.querySelector("#setup-password").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
await wait(1200);
steps.push(step());
state.jobs = job("gmail", "gmail", "failed", {reason: "auth_required", message: "로그인하지 못했습니다. 다시 적습니다."});
await wait(1500);
steps.push(step());
tell([steps, posts]);""")
        [form, short, typed, sent, failed], posts = steps
        self.assertIsNone(form)
        self.assertEqual((short["sent"], short["on"]), (0, "setup-password"))
        self.assertIn("16자리입니다", short["text"])
        self.assertTrue(typed["holds"])
        self.assertEqual((sent["holds"], failed["holds"]), (False, False))
        self.assertIn("로그인을 확인하는 중입니다.", sent["text"])
        self.assertIn("로그인하지 못했습니다. 다시 적습니다.", failed["text"])
        self.assertEqual((failed["fields"], failed["on"]), ({"email": "owner@example.com", "password": ""},
                                                            "setup-password"))
        self.assertEqual(posts, [{"do": "gmail", "address": "owner@example.com", "password": "abcd efgh ijkl mnop"}])

    def test_a_code_that_is_wanted(self):
        """An account of Mattermost with a second factor: the password is to be typed again, with the code."""
        job = {"what": "mattermost", "app": "mattermost", "state": "failed", "reason": "mfa_required", "message": ""}
        state = setup_state("make:mattermost done", "yours:mattermost now", jobs={"mattermost": job},
                            apps={"mattermost": {"need": "mattermost-login"}})
        first, posts = self.done(state, "yours:mattermost", """
fill("login", "owner");
fill("password", "secret");
await press("로그인");
const first = [posts.length, document.activeElement.id];
fill("code", "123 456");
await press("로그인");
tell([first, posts]);""")
        self.assertEqual(first, [0, "setup-code"])
        self.assertEqual(posts, [{"do": "mattermost", "server": "", "login": "owner", "password": "secret",
                                  "code": "123 456"}])

    def test_a_server_that_is_not_stored(self):
        """has to be typed before anything is sent."""
        state = setup_state("make:mattermost done", "yours:mattermost now",
                            apps={"mattermost": {"need": "mattermost-server"}})
        said, on, posts = self.done(state, "yours:mattermost", """
fill("login", "owner");
fill("password", "secret");
await press("로그인");
tell([card(), document.activeElement.id, posts]);""")
        self.assertIn("https://로 시작하는 서버 주소만 적습니다", said)
        self.assertEqual((on, posts), ("setup-server", []))

    def test_kakaotalk_is_restarted_after_a_yes(self):
        """the first time, and when the key is looked for once more: after a capture that read nothing, or by choice."""
        state = setup_state("yours:kakaotalk done", "key:kakaotalk now", "first:kakaotalk",
                            apps={"kakaotalk": {"need": "key"}})
        nothing, some = (setup_state("yours:kakaotalk done", "key:kakaotalk done", f"first:kakaotalk {how}",
                                     apps={"kakaotalk": {"replace": "key", "total": total}})
                         for how, total in (("now", 0), ("done", 9)))
        steps, posts = self.done(state, "key:kakaotalk", """
const steps = [], step = () => steps.push([posts.length, card()]);
await press("카카오톡을 다시 시작하고 찾기");
step();
await press("취소");
step();
await press("카카오톡을 다시 시작하고 찾기");
await press("다시 시작");
await show(given.nothing, "first:kakaotalk");
step();
await press("열쇠 다시 찾기");
step();
await press("카카오톡을 다시 시작하고 찾기");
step();
await press("다시 시작");
await show(given.some, "key:kakaotalk");
step();
await press("열쇠 다시 찾기");
step();
tell([steps, posts]);""", nothing=nothing, some=some)
        counts, texts = zip(*steps)
        self.assertEqual(counts, (0, 0, 1, 1, 1, 2, 2))
        self.assertIn("지금 다시 시작할까요?", texts[0])
        self.assertNotIn("지금 다시 시작할까요?", texts[1])
        self.assertIn("하나도 없었습니다", texts[2])
        for text in (texts[3], texts[6]):
            self.assertRegex(text, r"(?s)꺼졌다가 다시 켜집니다.*최대 20분.*카카오톡을 다시 시작하고 찾기")
        self.assertIn("저장된 열쇠를 그것으로 바꿉니다", texts[4])
        self.assertIn("열쇠가 있습니다", texts[5])
        key = {"do": "key", "app": "kakaotalk", "confirm": "restart"}
        self.assertEqual(posts, [key, key | {"replace": True}])

    def test_what_was_found_of_the_tasks(self):
        """A task that is there is replaced after a question that names its app and what differs. Of one that Windows
        did not tell of nobody says that it is missing."""
        told = {"discord": "current", "gmail": "unread", "notion": "differs", "mattermost": "disabled"}
        state = setup_state(*(f"all:{app} done" for app in told), "first:claudecode", "register now", apps={
            "notion": {"task": "differs", "differs": ["command", "duration"]},
            "mattermost": {"replace": "token", "task": "disabled"}}, jobs={"pc": {
                "what": "register", "app": None, "state": "failed", "reason": "differs", "apps": told,
                "message": "이미 있는 예약은 그대로 두었습니다."}})
        before, asked, posts = self.done(state, "register", """
const before = card();
pick("Notion");
await press("예약 등록");
const asked = root.querySelector(".confirm").innerText;
await press("바꾸기");
tell([before, asked, posts]);""")
        for app, said in (("Discord", "이미 등록되어 있습니다"), ("Gmail", "등록되어 있는지 모릅니다"), ("Notion", "그대로 두었습니다"),
                          ("Mattermost", "꺼 둔 예약"), ("Claude Code", "앞 단계가 끝나면")):
            self.assertRegex(before, f"{app}\\s*.*{said}")
        self.assertIn("이미 있는 예약은 그대로 두었습니다.", before)
        self.assertRegex(asked, "(?s)Notion의 지금 예약.*실행할 Python, 세부 설정")
        self.assertNotIn("Mattermost", asked)
        self.assertEqual(posts, [{"do": "register", "replace": ["notion"]}])

    def test_a_skipped_app(self):
        """leaves no task to register: the card says so, and another one that can be done now comes next. What was put
        off is found again in the overview."""
        state = setup_state("folder done", "make:gmail skipped", "register now", "verify", "wiki")
        said, off, after, still = self.done(state, "register", """
const said = [card(), find("예약 등록").disabled];
await open("folder");
await press("다음");
said.push(card());
state.cards.find(row => row.card === "register").state = "skipped";
await open("overview");
await press("예약 등록");
await press("이 단계 하기");
tell([...said, card()]);""")
        self.assertIn("예약할 앱이 아직 없습니다", said)
        self.assertTrue(off)
        self.assertIn("위키도 만들까요?", after)
        self.assertIn("건너뛴 앱의 단계부터 합니다", still)

    def test_what_is_sent_to_the_wiki_is_counted_first(self):
        """and counted again once something else is chosen; the rooms of KakaoTalk are picked one by one."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        state = setup_state("send:discord now", "send:kakaotalk", wiki=wiki)
        steps, posts, alone = self.done(state, "send:discord", """
const steps = [], step = () => steps.push([root.querySelector(".btn-primary").textContent, card()]);
answer = body => {
  state.jobs = job(body.do, body.app, "done", {counts: {files: body.rooms ? 2 : 9, held: 4}});
  return {started: true};
};
await press("파일 수 세기");
await wait(1500);
step();
pick("고른 채널만");
pick("잡담");
step();
await press("파일 수 세기");
await wait(1500);
await press("파일 2개 보내기");
step();
await press("보내기");
await open("send:kakaotalk");
tell([steps, posts, card()]);""", rooms=ROOMS)
        self.assertEqual([label for label, _text in steps], ["파일 9개 보내기", "파일 수 세기", "보내기"])
        self.assertIn("이번 달 글 4개는 빠집니다", steps[0][1])
        self.assertRegex(steps[2][1], "(?s)Discord의 파일 2개를 위키로 보낼까요.*2026년 10월부터, 고른 채널 1개.*Anthropic\\(미국\\)")
        chosen = {"app": "discord", "since": "2026-10", "rooms": ["잡담"]}
        self.assertEqual(posts, [{"do": "count", **chosen, "rooms": None}, {"do": "count", **chosen},
                                 {"do": "send", **chosen, "files": 2}])
        self.assertNotIn("모든 대화방", alone)
        self.assertIn("공지", alone)

    def test_another_choice_than_the_one_that_is_stored(self):
        """replaces it after one more question, which holds for that choice alone."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        state = setup_state("send:discord done", wiki=wiki)
        asked, posts = self.done(state, "send:discord", """
await press("다시 골라서 보내기");
const asked = [], count = async files => {
  await press("파일 수 세기");
  await wait(1500);
  await press(`파일 ${files}개 보내기`);
  await press("보내기");
  asked.push(card());
};
answer = body => {
  if (body.do === "send" && !body.replace) return {error: "replace", message: "전에 고른 범위와 다릅니다."};
  state.jobs = job(body.do, body.app, "done", {counts: {files: body.rooms ? 2 : 9, held: 0}});
  return {started: true};
};
await count(9);
await press("취소");
pick("고른 채널만");
pick("잡담");
await count(2);
await press("바꾸고 보내기");
tell([asked, posts]);""", rooms=ROOMS)
        for files, rooms, text in zip((9, 2), ("모든 채널", "고른 채널 1개"), asked, strict=True):
            self.assertRegex(text, f"(?s)저장된 범위를 이번 것으로 바꾸고 파일 {files}개를 보낼까요.*2026년 10월부터, {rooms}")
        self.assertEqual([(body["do"], body["rooms"], body.get("replace")) for body in posts], [
            ("count", None, None), ("send", None, None), ("count", ["잡담"], None), ("send", ["잡담"], None),
            ("send", ["잡담"], True)])

    def test_rooms_of_the_same_name(self):
        """go together, and may be another person's talk: that is said beside the name and once more before it is
        sent."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        listed, asked = self.done(setup_state("send:kakaotalk now", wiki=wiki), "send:kakaotalk", """
const listed = [...root.querySelectorAll(".scroll .tick")].map(tick => tick.innerText);
answer = body => {
  state.jobs = job(body.do, body.app, "done", {counts: {files: 2, held: 0}});
  return {started: true};
};
pick("잡담");
pick("질문");
await press("파일 수 세기");
await wait(1500);
await press("파일 2개 보내기");
tell([listed, root.querySelector(".confirm").innerText]);""", rooms=ROOMS | {"same": {"공지": 3, "잡담": 2}})
        self.assertRegex(listed[0], "(?s)공지.*이름이 같은 대화방 3개를 함께 보냅니다")
        self.assertEqual(listed[2], "질문")
        self.assertRegex(asked, "서로 다른 대화방도 함께 보냅니다: 잡담\\(2개\\)")

    def test_a_choice_with_nothing_to_send_yet(self):
        """is kept. What the server no longer counts the same way is counted once more."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        texts, posts = self.done(setup_state("send:gmail now", wiki=wiki), "send:gmail", """
const texts = [], why = "아직 보낼 글이 없습니다.";
answer = body => {
  if (posts.length === 2) return {error: "changed", message: "그사이 내용이 바뀌었습니다."};
  if (body.do === "send") state.cards[0].state = "done";
  state.jobs = job(body.do, body.app, "done", {message: why, counts: {files: 0, held: 4}});
  return {started: true};
};
for (const _twice of [1, 2]) {
  await press("파일 수 세기");
  await wait(1500);
  texts.push(card());
  await press("이 범위로 정하기");
  await wait(1500);
  texts.push(card());
}
tell([texts, posts]);""", rooms={"rooms": [], "chosen": [], "since": ""})
        for text, says in zip(texts, ("아직 보낼 글이 없습니다", "내용이 바뀌었습니다", "아직 보낼 글이 없습니다", "아직 보낼 글이 없습니다"),
                              strict=True):
            self.assertIn(says, text)
        self.assertIn("파일 수 세기", texts[1])
        self.assertIn("끝난 단계", texts[3])
        self.assertEqual([(body["do"], body.get("files")) for body in posts],
                         [("count", None), ("send", 0), ("count", None), ("send", 0)])

    def test_a_skill_that_was_changed_by_hand(self):
        """keeps the others from being installed: the card names it, and asks for nothing that would fail."""
        file = ".claude/skills/llm-wiki-lint/SKILL.md"
        skills = {"changes": [{"path": "x", "state": "absent"}], "blocked": [{"path": file, "state": "modified"}]}
        said, posts = self.done(setup_state("skills now", wiki={"wanted": True, "skills": skills}), "skills", """
await press("다시 확인");
tell([card(), posts]);""")
        self.assertRegex(said, f"(?s)아직 설치할 수 없습니다.*{re.escape(file)}")
        self.assertEqual(posts, [])

    def test_an_engine_that_costs(self):
        """is used once the company's name is typed and there is a key, which is sent and not kept."""
        state = setup_state("engine now", wiki={"wanted": True, "vaults": ["second-brain"]})
        wrong, posts, left = self.done(state, "engine", """
pick("OpenAI API");
fill("key", "sk-0123456789");
fill("company", "Anthropic");
await press("이 엔진 쓰기");
const wrong = [posts.length, card()];
fill("company", "openai");
await press("이 엔진 쓰기");
tell([wrong, posts, root.innerHTML.includes("0123456789")]);""")
        self.assertEqual(wrong[0], 0)
        self.assertIn("OpenAI라고 적습니다", wrong[1])
        self.assertEqual(posts, [{"do": "engine", "vaults": ["second-brain"], "engine": "openai-api",
                                  "key": "sk-0123456789", "company": "openai"}])
        self.assertFalse(left)

    def test_a_config_of_another_pc(self):
        """The card is none any more once it is done, and still says what changed and where the rest is filled in."""
        state = setup_state("make:notion done", "moved:notion now", "yours:notion",
                            apps={"notion": {"need": "notion-app"}})
        said, first = self.done(state, "moved:notion", """
answer = body => {
  state.cards = state.cards.filter(row => row.card !== "moved");
  state.now = state.cards[1];
  state.jobs = job("moved", "notion", "done", {counts: {moved: 3, unset: 1}});
  return {started: true};
};
await press("이 PC에 맞추기");
await wait(1500);
const said = card();
await press("다음");
tell([said, card()]);""")
        self.assertRegex(said, "(?s)폴더 3곳을.*없는 1곳은 비웠습니다.*‘앱 준비’ 단계에서 채웁니다")
        self.assertIn("PC용 Notion 앱에 로그인합니다", first)

    def test_the_overview(self):
        """What comes next, and a warning for an app that has not run for two days: its task may be gone."""
        state = setup_state("all:discord done", "all:notion done", "yours:gmail", "register done", "verify done", apps={
            "discord": {"quiet_days": 1, "total": 1234}, "notion": {"quiet_days": 2}, "mattermost": {"chosen": False}},
            programs=[*PROGRAMS, PROGRAMS[0] | {"name": "PowerShell", "state": "old", "version": "7.2.0"},
                      PROGRAMS[0] | {"name": "Node.js", "state": "missing", "version": ""}])
        said, at = self.done(state | {"started": False}, "overview", """
const said = root.innerText;
await press("예약 확인");
tell([said, card()]);""")
        self.assertRegex(said, "다음은 Gmail의 ‘로그인’ 단계입니다")
        self.assertRegex(said, "Notion의 예약이 2일 동안 실행되지 않았습니다")
        self.assertRegex(said, "Discord\n+메시지 1,234개")
        self.assertRegex(said, "Mattermost\n+여기서 고르지 않은 앱입니다")
        self.assertIn("Git 2.56.1, PowerShell 다시 설치 필요, Node.js 없음", said)
        self.assertRegex(at, "(?s)Windows 권한 창.*예약 확인")

    def test_an_app_whose_run_is_not_over(self):
        """The task runs at night and by day: nothing is wrong with it. The one that was cut off is an error."""
        own = ("all:discord done", "all:notion done", "register done", "verify done")
        nine = {"step": "9", "why": "the newest run has no step=index line", "quiet_days": 3, "checked": "x"}
        state = setup_state(*own, apps={"discord": {**nine, "unfinished": True}, "notion": nine})
        said, chips = self.done(state, "overview", """
tell([root.innerText, [...root.querySelectorAll(".chip")].map(chip => [chip.innerText, chip.className])]);""")
        self.assertRegex(said, "Discord\n+수집 중이거나 중간에 멈췄습니다.\n+켜짐")
        self.assertRegex(said, "Notion\n+마지막 수집이 오류로 끝났거나")
        self.assertIn("\n\nNotion의 예약이 3일 동안", said)
        self.assertEqual(said.count("보여 줄 내용"), 1)
        self.assertEqual(chips[:2], [["켜짐", "chip on"], ["확인 필요", "chip bad"]])

    def test_a_question_is_of_one_card_and_one_text(self):
        """It closes when the look of a window that comes back finds another card in its place, or something else to
        ask, or nothing to ask."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        how = {"wiki": wiki, "apps": {"kakaotalk": {"need": "key"}}}
        send = setup_state("send:discord now", "key:kakaotalk", "make:gmail", **how)
        cases = {"a card that asks too": setup_state("key:kakaotalk now", **how),
                 "a card that asks nothing": setup_state("make:gmail now", **how), "another number": send,
                 "a job": send}
        ends = {name: self.done(send, "send:discord", """
const count = files => job("count", "discord", "done", {counts: {files, held: 0}});
answer = body => {
  state.jobs = count(9);
  return {started: true};
};
await press("파일 수 세기");
await wait(1500);
await press("파일 9개 보내기");
const asked = Boolean(root.querySelector(".confirm"));
if (given.name === "another number") given.then.jobs = count(2);
await again(given.then);
if (given.name === "a job") {
  await again({...state, jobs: job("count", "discord", "running")});
  await again({...state, jobs: count(9)});
}
tell([asked, Boolean(root.querySelector(".confirm")), root.querySelector(".foot").innerText,
      root.contains(document.activeElement), posts.length]);""", rooms=ROOMS, then=then, name=name)
            for name, then in cases.items()}
        for name, (asked, still, foot, focused, posts) in ends.items():
            with self.subTest(name):
                self.assertEqual((asked, still, focused, posts), (True, False, True, 1), foot)
        self.assertIn("카카오톡을 다시 시작하고 찾기", ends["a card that asks too"][2])
        self.assertIn("만들기", ends["a card that asks nothing"][2])
        self.assertIn("파일 2개 보내기", ends["another number"][2])

    def test_a_task_that_is_no_stranger_any_more(self):
        """while the question to replace it stands there."""
        state = setup_state("all:notion done", "register now", apps={
            "notion": {"replace": "task", "task": "differs", "differs": []}})
        known = setup_state("all:notion done", "register now", apps={"notion": {"task": "registered"}})
        asked, foot = self.done(state, "register", """
pick("Notion");
await press("예약 등록");
const asked = Boolean(root.querySelector(".confirm"));
await again(given.known);
tell([asked, root.querySelector(".foot").innerText]);""", known=known)
        self.assertTrue(asked)
        self.assertEqual(foot, "예약 등록")

    def test_an_answer_that_was_asked_for_before_a_press(self):
        """is that of another state: it neither lets the button be pressed again nor hides the job that has begun."""
        slow_press, slow_look = self.done(setup_state("all:discord now"), "all:discord", """
const get = api.get, post = api.post, before = state, foot = () => root.querySelector(".foot").innerText;
const back = () => window.dispatchEvent(new Event("focus"));
let look, takes;
api.get = async path => {
  const got = await get(path);
  await wait(path === "/api/setup" ? look : 0);
  return got;
};
api.post = async (...given) => {
  await wait(takes);
  return post(...given);
};
answer = () => {
  state = {...state, jobs: job("all", "discord", "running", {step: "나머지를 가져오는 중입니다."})};
  return {started: true};
};
[look, takes] = [400, 900];
back();
find("모두 가져오기").click();
await wait(100);
back();
await wait(600);
const off = [...root.querySelectorAll("article button, footer button")].map(b => b.matches(":disabled"));
await wait(300);
const first = [off, foot()];
[look, takes] = [0, 0];
await show(before, "all:discord");
[look, takes] = [600, 0];
back();
find("모두 가져오기").click();
await wait(700);
tell([first, foot()]);""")
        self.assertEqual(slow_press[0], [True] * 3)
        for foot in (slow_press[1], slow_look):
            self.assertIn("지남", foot)

    def test_a_number_is_of_what_was_counted(self):
        """not of the choice whose count was refused."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        labels, said = self.done(setup_state("send:discord now", wiki=wiki), "send:discord", """
const label = () => root.querySelector(".btn-primary").textContent, labels = [];
answer = () => {
  if (posts.length === 2) return {error: "refused", message: "검색 자료를 지금 읽을 수 없습니다."};
  state.jobs = job("count", "discord", "done", {counts: {files: 9, held: 0}});
  return {started: true};
};
await press("파일 수 세기");
await wait(1500);
labels.push(label());
pick("고른 채널만");
pick("잡담");
await press("파일 수 세기");
labels.push(label());
tell([labels, card()]);""", rooms=ROOMS)
        self.assertEqual(labels, ["파일 9개 보내기", "파일 수 세기"])
        self.assertIn("검색 자료를 지금 읽을 수 없습니다", said)

    def test_a_chosen_room_that_is_gone(self):
        """is left out and named once. When the server is the first to miss one, the text is of the rooms, and the list
        comes anew."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        gone, once, refused, posts = self.done(setup_state("send:discord now", wiki=wiki), "send:discord", """
answer = body => {
  if (!body.rooms.every(room => given.rooms.rooms.includes(room))) return {error: "request"};
  state.jobs = job("count", "discord", "done", {counts: {files: 9, held: 0}});
  return {started: true};
};
const without = room => { given.rooms = {...given.rooms, rooms: given.rooms.rooms.filter(name => name !== room)}; };
pick("고른 채널만");
for (const room of ["공지", "잡담", "질문"]) pick(room);
without("공지");
await open("overview");
await open("send:discord");
const gone = card();
await open("overview");
await open("send:discord");
const once = card();
without("잡담");
await press("파일 수 세기");
const refused = card();
await press("파일 수 세기");
tell([gone, once, refused, posts.map(body => body.rooms)]);""", rooms=ROOMS)
        self.assertRegex(gone, "이제 목록에 없는 것은 뺐습니다: 공지\n")
        self.assertNotIn("뺐습니다", once)
        self.assertRegex(refused, "(?s)이제 목록에 없는 것은 뺐습니다: 잡담.*고른 채널 가운데 이름이 바뀌었거나 없어진 것")
        self.assertNotIn("잘못 적은 글자", refused)
        self.assertEqual(posts, [["잡담", "질문"], ["질문"]])

    def test_a_list_of_rooms_that_cannot_be_read(self):
        """is asked for again by a button."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        said, off, listed, on = self.done(setup_state("send:discord now", wiki=wiki), "send:discord", """
const said = card(), off = find("파일 수 세기").disabled;
given.rooms = given.later;
await press("목록 다시 읽기");
tell([said, off, card(), find("파일 수 세기").disabled]);""", later=ROOMS,
                                              rooms={"error": "refused", "message": "검색 자료를 지금 읽을 수 없습니다."})
        self.assertIn("검색 자료를 지금 읽을 수 없습니다.", said)
        self.assertEqual((off, on), (True, False))
        self.assertIn("모든 채널", listed)

    def test_kakaotalk_without_any_room(self):
        """has nothing to send: the card says so, and offers no count that the server refuses."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        said, off = self.done(setup_state("send:kakaotalk now", wiki=wiki), "send:kakaotalk", """
tell([card(), find("파일 수 세기").disabled]);""", rooms={"rooms": [], "chosen": [], "since": ""})
        self.assertIn("보낼 수 있는 대화방이 아직 없습니다", said)
        self.assertTrue(off)

    def test_a_server_that_has_ended(self):
        """while a job runs: the running card says that the job goes on, and what to do."""
        state = setup_state("all:discord now", jobs={"discord": {
            "what": "all", "app": "discord", "state": "running", "step": "가져오는 중입니다.", "seconds": 3, "message": ""}})
        said, alert, back = self.done(state, "all:discord", """
await wait(1500);
const said = card(), alert = root.querySelector(".foot [role=alert]")?.innerText;
given.jobs = null;
await wait(1500);
tell([said, alert, card()]);""", jobs={"error": "offline", "message": "서버가 답하지 않습니다.", "status": 0})
        self.assertIn("가져오는 중입니다.", said)
        self.assertRegex(alert or "", "시작한 작업은 계속됩니다.*다시 실행합니다")
        self.assertNotIn("작업은 계속됩니다", back)

    def test_what_gmail_leaves_out(self):
        """is all of what config/apps.py excludes, said where the app is chosen and before all of it is fetched."""
        names = {"SPAM": "스팸", "TRASH": "휴지통", "DRAFT": "임시보관함", "CATEGORY_PROMOTIONS": "프로모션",
                 "CATEGORY_SOCIAL": "소셜", "CATEGORY_UPDATES": "업데이트"}
        self.assertEqual(list(names), GMAIL_EXCLUDED)
        texts = self.done(setup_state("apps now", "all:gmail"), "apps", """
const texts = [card()];
await open("all:gmail");
tell([...texts, card()]);""")
        for text in texts:
            for word in (*names.values(), "영수증", "Claude Code에"):
                self.assertIn(word, text)

    def test_the_way_after_a_new_windows(self):
        """leads to the registration, for a look at tasks that are gone helps nobody; and days without a run are not
        counted for an app that has no task yet."""
        own = ("make:discord done", "all:discord done", "all:notion done")
        apps = {"discord": {"quiet_days": 5, "total": 9}, "notion": {"quiet_days": 3, "total": 9}}
        never = setup_state(*own, "register now", "verify", apps=apps)
        ran = setup_state(*own, "register done", "verify done", apps=apps)
        gone = setup_state(*own, "register now", "verify", apps=apps, jobs={"pc": {
            "what": "verify", "app": None, "state": "failed", "reason": "absent", "seconds": 3, "step": "",
            "apps": {"discord": "failed"}, "message": "Discord: 예약이 없습니다. ‘예약 등록’ 단계에서 다시 등록합니다."}})
        first, days, failed, there, posts = self.done(never, "overview", """
const first = root.innerText;
await show(given.ran, "overview");
const days = root.innerText;
await press("예약 확인");
answer = () => {
  state = given.gone;
  return {started: true};
};
await press("예약 확인");
await wait(1500);
const failed = card();
await press("예약 등록으로 가기");
tell([first, days, failed, card(), posts]);""", ran=ran, gone=gone)
        self.assertNotIn("일 동안", first)
        self.assertNotIn("예약 확인", first)
        self.assertIn("Discord의 예약이 5일, Notion의 예약이 3일 동안 실행되지 않았습니다", days)
        self.assertIn("예약이 없습니다", failed)
        self.assertNotIn("Windows 권한 창", failed)
        self.assertIn("새 글을 스스로 모으게 합니다", there)
        self.assertEqual(posts, [{"do": "verify"}])

    def test_no_button_without_its_card(self):
        """dev-brain alone has no tasks of the wiki to register."""
        cards = ("send:claudecode done", "register done", "wiki done", "engine done")
        states = [setup_state(*cards, *more, wiki={"wanted": True, "vaults": ["dev-brain"], "uses": {
            "dev-brain": "claude-code"}}) for more in ((), ("tasks",))]
        found = self.done(states[0], "overview", """
const found = [Boolean(find("등록"))];
await show(given.states[1], "overview");
tell([...found, Boolean(find("등록"))]);""", states=states)
        self.assertEqual(found, [False, True])

    def signed_out(self, engine, reason, **uses):
        """A PC whose last sign-in was refused, in the words of the job."""
        return setup_state("engine done", "send:discord now", wiki={"wanted": True, "vaults": list(uses), "uses": uses},
                           jobs={"pc": {"what": "signin", "app": None, "state": "failed", "reason": reason, "step": "",
                                        "seconds": 3, "message": setup_run.text(reason, engine=engine)}})

    def test_an_engine_that_could_not_be_used(self):
        """is told of on its card and in the overview, and not on that of another engine."""
        state = self.signed_out("claude-code", "signin", **{"second-brain": "claude-code"})
        overview, own, other, posts, after = self.done(state, "overview", """
const overview = root.innerText;
await open("engine");
const own = [card(), Boolean(find("로그인 창 열기"))];
pick("OpenAI API");
const other = [card(), Boolean(find("로그인 창 열기"))];
fill("key", "sk-0123456789");
fill("company", "OpenAI");
answer = () => {
  state.wiki.uses["second-brain"] = "openai-api";
  return {ok: true};
};
await press("이 엔진 쓰기");
await open("overview");
const after = [root.innerText];
await open("engine");
tell([overview, own, other, posts.length, [...after, card()]]);""")
        refused = "로그인되어 있지 않거나"
        self.assertRegex(overview, "Claude Code. 마지막으로 확인했을 때 쓸 수 없었습니다")
        self.assertIn(refused, own[0])
        self.assertNotIn(refused, other[0])
        self.assertEqual((own[1], other[1], posts), (True, False, 1))
        self.assertNotIn("쓸 수 없었습니다", after[0])
        self.assertRegex(after[1], "(?s)끝난 단계.*second-brain: OpenAI API")

    def test_codex_that_is_not_installed(self):
        """The card has the way to it. The engine picked is the one that is to be seen to, of whichever wiki."""
        state = self.signed_out("codex", "setup", **{"second-brain": "claude-code", "dev-brain": "codex"})
        said, links = self.done(state, "engine", """
tell([card(), [...root.querySelectorAll(".foot a")].map(a => a.href)]);""")
        self.assertRegex(said, "(?s)Codex 프로그램을 찾지 못했습니다.*codex/install.ps1.*‘다시 확인’")
        self.assertEqual(links, ["https://learn.chatgpt.com/docs/codex/cli"])

    def test_a_key_that_is_stored(self):
        """is replaced after a question, and by that one press only."""
        state = setup_state("engine done", wiki={"wanted": True, "vaults": ["second-brain"],
                                                 "uses": {"second-brain": "claude-api"}})
        for engine in state["wiki"]["engines"]:
            if engine["id"] == "claude-api":
                engine.update(key=True, confirmed=True)
        asked, sent, ticked = self.done(state, "engine", """
await press("엔진 바꾸기");
pick("저장된 키를 새 키로");
fill("key", "sk-0123456789");
await press("이 엔진 쓰기");
const asked = [posts.length, root.querySelector(".confirm")?.innerText];
await press("바꾸기");
await open("engine");
await press("엔진 바꾸기");
tell([asked, posts, [...root.querySelectorAll(".engine .tick input")].map(input => input.checked)]);""")
        self.assertEqual(asked[0], 0)
        self.assertRegex(asked[1], "저장된 Claude API 키를 새로 적은 키로 바꿀까요")
        self.assertEqual(sent, [{"do": "engine", "vaults": ["second-brain"], "engine": "claude-api",
                                 "key": "sk-0123456789", "replace": True}])
        self.assertEqual(ticked, [False])

    def test_an_engine_under_a_nightly_task(self):
        """gets texts by being chosen."""
        wiki = {"wanted": True, "vaults": ["second-brain"]}
        tasks = dict.fromkeys(WIKI_TASKS, False)
        before, after = self.done(setup_state("engine now", wiki=wiki), "engine", """
const before = card();
await show(given.task, "engine");
tell([before, card()]);""", task=setup_state("engine now", wiki=wiki | {"tasks": tasks | {"wiki-ingest": True}}))
        self.assertIn("고르는 것만으로는 아무것도 보내지 않습니다", before)
        self.assertNotIn("보내지 않습니다", after)
        self.assertRegex(after, "새벽 3시부터 글을 보냅니다")

    def test_a_code_is_good_for_one_try(self):
        """The next one begins without it, whether the first was refused or its job failed."""
        state = setup_state("yours:mattermost now", apps={"mattermost": {"need": "mattermost-server"}})
        left = self.done(state, "yours:mattermost", """
const left = [], type = () => {
  const typed = {server: "https://chat.example.com", login: "me", password: "pw", code: "123456"};
  for (const [name, value] of Object.entries(typed))
    fill(name, value);
};
const values = () => ["server", "login", "password", "code"].map(name => root.querySelector("#setup-" + name).value);
type();
answer = () => ({error: "refused", message: "아닙니다."});
await press("로그인");
left.push(values());
type();
answer = () => {
  state.jobs = job("mattermost", "mattermost", "failed", {reason: "auth_failed", message: "맞지 않습니다."});
  return {started: true};
};
await press("로그인");
await wait(1500);
tell([...left, values()]);""")
        self.assertEqual(left, [["https://chat.example.com", "me", "", ""]] * 2)

    def test_looking_again(self):
        """keeps the place of somebody who works with the keyboard."""
        state = setup_state("folder now", folder={"problem": "search", "text": ""})
        self.assertEqual(self.done(state, "folder", """
find("다시 확인").focus();
await press("다시 확인");
tell([document.activeElement.textContent, root.innerText.includes("다시 확인했습니다")]);"""), ["다시 확인", True])

    def test_an_app_that_another_window_added(self):
        """stays when this one adds another: the ticks are what was changed here."""
        state = setup_state("apps done", "make:discord now", apps={
            app: {"chosen": app == "discord", "configured": False} for app in ("discord", "gmail", "notion")})
        posts = self.done(state, "apps", """
pick("Notion");
state.apps.gmail.chosen = true;
await again(state);
await press("고른 앱 설정하기");
state.apps.notion.chosen = false;                       // and what was sent is no change any more
await show(state, "apps");
await press("고른 앱 설정하기");
tell(posts.map(body => body.apps));""")
        self.assertEqual([sorted(apps) for apps in posts], [["discord", "gmail", "notion"], ["discord", "gmail"]])

    def test_a_folder_that_was_not_looked_at(self):
        """is not said to be the owner's alone: what is wrong with the project's folder hides it."""
        texts = self.done(setup_state("programs now", "folder done", folder={"problem": "place", "text": "밖에 있습니다."}),
                          "folder", """
const texts = [card()];
await show(given.fine, "folder");
tell([...texts, card()]);""", fine=setup_state("folder done"))
        self.assertNotIn("내 계정만", texts[0])
        self.assertRegex(texts[0], "(?s)밖에 있습니다.*고친 뒤에 확인합니다")
        self.assertIn("내 계정만", texts[1])

    def test_a_project_folder_of_another_account(self):
        """keeps nothing from being set up: the overview says what does not work, as a note, and no card waits."""
        state = setup_state("programs done", "folder done", "all:discord done",
                            folder={"problem": "owner", "text": "Git이 새 버전을 받지 않습니다."})
        notes, alerts, ways, card = self.done(state, "overview", """
const texts = css => [...root.querySelectorAll(css)].map(node => node.innerText);
const overview = [texts("article .warn li"), texts("[role=alert], .bad"), texts("article button")];
await show(state, "programs");
tell([...overview, card()]);""")
        self.assertEqual((notes, alerts, ways), (["Git이 새 버전을 받지 않습니다."], [], []))
        self.assertIn("필요한 프로그램이 모두 있습니다", card)

    def locked(self, *cards, problem="locked"):
        """What is told of a PC whose Windows was installed anew: the data is there, and this account has no right to
        it yet, so nothing is known of the apps."""
        return setup_state(*cards or ("programs done", "folder now"), folder={"problem": problem, "text": "x"})

    def test_the_overview_of_data_that_cannot_be_read_yet(self):
        """does not tell of a PC without apps and without a wiki: the owner would take the data for lost."""
        misplaced = self.locked("programs now", "folder", problem="place")      # it is told of first
        for state, step, title in ((self.locked(), "데이터 폴더", "모아 둔 자료를 이 계정에서 열 수 있게 합니다"),
                                   (misplaced, "필요한 프로그램", "프로젝트 폴더를 옮겨야 합니다")):
            said, ways, at = self.done(state, "overview", """
const said = root.innerText, ways = [...root.querySelectorAll("button")].map(b => b.textContent);
await press("이어서 설정");
tell([said, ways, root.querySelector("h2").innerText]);""")
            self.assertRegex(said, f"(?s)자료는 그대로 있습니다.*Windows 계정.*권한이 없습니다.*‘{step}’ 단계.*Git 2")
            self.assertNotRegex(said, "만들지 않았습니다|모두 끝났습니다|\n앱\n|위키\n")
            self.assertEqual((ways, at), (["이어서 설정", "프로그램 확인"], title))

    def test_the_folder_of_the_windows_before(self):
        """asks for the right as a folder does that others can open, and says that nothing is deleted."""
        said, posts = self.done(self.locked(), "folder", """
const said = card();
await press("나만 볼 수 있게 바꾸기");
tell([said, posts]);""")
        for words in ("전에 쓰던 Windows 계정", "다시 설치", "지우지 않습니다", "내 계정만", "모두 빠집니다",
                      "Windows 권한 창이 한 번 뜹니다. ‘예’를 눌러야"):
            self.assertIn(words, said)
        self.assertNotIn("없을 때만", said)                # it always comes here
        self.assertEqual(posts, [{"do": "protect"}])

    def test_a_press_that_the_folder_does_not_let_through(self):
        """leads to the card that asks for the right."""
        before = setup_state("programs done", "folder done", "apps now", apps={"discord": {"chosen": False}})
        title, said, on, off = self.done(before, "apps", """
answer = () => {
  state = given.after;
  return {error: "locked", message: "locked"};
};
pick("Discord");
await press("고른 앱 설정하기");
tell([root.querySelector("h2").innerText, card(), document.activeElement.tagName,
      find("나만 볼 수 있게 바꾸기")?.disabled]);""", after=self.locked())
        self.assertEqual((title, on, off), ("모아 둔 자료를 이 계정에서 열 수 있게 합니다", "H2", False))
        self.assertIn("방금 누른 것은 하지 않았습니다", said)
        self.assertNotIn("locked", said)

    def test_another_folder(self):
        """that the viewer shows is never set up: the programs are all there is."""
        said, fields = self.done({"elsewhere": True, "programs": PROGRAMS}, "", """
tell([root.innerText, root.querySelectorAll("input").length]);""")
        self.assertIn("여기서는 설정할 수 없습니다", said)
        self.assertIn("Git", said)
        self.assertEqual(fields, 0)


def job(what, app, state, **more):
    return {app or "pc": {"what": what, "app": app, "state": state, "step": "", "seconds": 3, "message": "",
                          "reason": "", "counts": {}, **more}}


@unittest.skipUnless(EDGE.is_file(), "Edge draws the page")
class Shell(test_server.Served):
    """The whole page in an Edge with a profile of its own."""

    def setUp(self):
        self.profile = self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-press-", ignore_cleanup_errors=True))
        self.edge = Edge(self.profile)
        self.addCleanup(self.edge.close)

    def start(self, size=(1360, 860)):
        self.edge.open(f"http://{self.host}/#t={self.httpd.token}", *size)
        self.until("document.querySelector('.view[data-view]')")

    def until(self, script):
        for _ in range(200):
            if self.edge.run(f"Boolean({script})"):
                return
            time.sleep(.05)
        self.fail(f"not so after 10 s: {script}: {self.edge.run('location.hash + document.body.innerText')}")


class Searched(Shell):
    """The message search, on the toy messages."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ledgers.make(cls.data)

    def go(self, view, there):
        self.edge.run(f"location.hash = '#/second-brain/{view}'")
        self.until(there)

    def told(self):
        """What the browser is told of the place it is at."""
        return [unquote(told) for told in
                self.edge.run("[location.href, document.title, JSON.stringify(history.state)]")]

    def test_a_search_is_not_in_the_history(self):
        """of the browser, which outlives the window; Back comes to it as long as that is open."""
        found = "document.querySelector('.messages .result')?.innerText.includes('떡볶이')"
        fields = "[...document.querySelectorAll('.messages input:not([type=checkbox])')].map(input => input.value)"
        search = ["떡볶이", "gildong", "2026-11-01", "2026-11-30"]
        self.start()
        self.go("messages/", "document.activeElement.ariaLabel === '검색어'")
        self.edge.run("""for (const [name, value] of [["보낸 사람", "gildong"], ["시작 날짜", "2026-11-01"],
                                                      ["끝 날짜", "2026-11-30"]]) {
  const input = document.querySelector(`.messages [aria-label="${name}"]`);
  input.value = value;
  for (const event of ["input", "change"]) input.dispatchEvent(new Event(event));
}""")
        self.edge.type("떡볶이")
        self.edge.key("Enter")
        self.until(found)
        told = self.told()
        self.go("lint/", "document.querySelector('.view').dataset.view === 'lint'")
        self.edge.run("history.back()")
        self.until(found)
        self.assertEqual(self.edge.run(fields), search)
        told += self.told()
        self.edge.close()                               # it writes the history down at its end
        with contextlib.closing(sqlite3.connect(Path(self.profile, "Default", "History"))) as db:
            kept = [unquote(text) for row in db.execute("SELECT url, title FROM urls") for text in row]
        self.assertTrue([text for text in kept if "/second-brain/messages/" in text], kept)
        self.assertEqual([text for text in told + kept if any(word in text for word in search)], [])

    def test_an_old_address_with_words(self):
        self.start()
        self.go(f"messages/{quote('회의')}", "document.querySelector('.messages .empty, .messages .result')")
        self.assertEqual(self.edge.run("document.querySelector('.messages input').value"), "")
        self.assertIn("누가 언제 무슨 말을 했는지 찾습니다", self.edge.run("document.querySelector('.messages').innerText"))
        self.assertEqual(self.told()[0], f"http://{self.host}/#/second-brain/messages/")


class Pressed(Shell):
    """The setup in the shell, over made-up answers, with a real mouse and real keys: what is under the pointer at the
    second click of a double click takes it."""

    def setUp(self):
        self.posts, self.slow, self.answer = [], 0, lambda _body: (200, {"ok": True})
        self.enterContext(mock.patch.dict(self.httpd.routes, {
            ("GET", "/api/setup"): lambda *_: (200, self.state), ("POST", "/api/setup"): self.press_,
            ("GET", "/api/setup/jobs"): lambda *_: (200, {"jobs": self.state["jobs"]}),
            ("GET", "/api/setup/rooms"): lambda *_: (200, ROOMS)}))
        super().setUp()

    def press_(self, _site, _query, body):
        self.posts.append(body)
        time.sleep(self.slow)
        return self.answer(body)

    def open(self, state, card, size=(1360, 860)):
        self.state, self.posts[:] = state, []
        self.start(size)
        at = f"encodeURIComponent({json.dumps(card)})"
        self.edge.run(f"location.hash = '#/second-brain/setup/' + {at}")
        self.until(f"location.hash.endsWith({at}) && document.querySelector('.setup h2')")

    def text(self):
        return self.edge.run("document.querySelector('.setup')?.innerText")

    def place(self, name, tag="button"):
        """The middle of a button, or of a tick, once it can be pressed and was there long enough to be read."""
        found = (f"[...document.querySelectorAll('.setup {tag}:not(:disabled)')]"
                 f".find(node => node.innerText.startsWith({json.dumps(name)}))")
        self.until(found)
        time.sleep(.6)
        return self.edge.run(f"""(node => {{
  node.scrollIntoView({{block: "nearest"}});
  const {{x, y, width, height}} = node.getBoundingClientRect();
  return [x + Math.min(width / 2, 60), y + height / 2];
}})({found})""")

    def press(self, name, tag="button", **how):
        self.edge.click(*self.place(name, tag), **how)

    def asked(self):
        return self.edge.run("Boolean(document.querySelector('.setup .confirm'))")

    def sent(self):
        time.sleep(.5)                                  # what a press sends is there by then
        return [(body["do"], body.get("card")) for body in self.posts]

    def cases(self):
        """(state, card, what is done on it, the button, the yes) of three cards that ask."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}

        def count():
            self.press("잡담", ".scroll .tick")
            self.press("파일 수 세기")
            self.until("document.querySelector('.setup').innerText.includes('보내게 됩니다')")
            self.posts.clear()
        yield (setup_state("key:kakaotalk now", "first:kakaotalk", apps={"kakaotalk": {"need": "key"}}),
               "key:kakaotalk", lambda: None, "카카오톡을 다시 시작하고 찾기", "다시 시작")
        yield (setup_state("all:notion done", "register now", "verify", apps={"notion": {
            "replace": "task", "task": "differs", "differs": []}}), "register", lambda: self.press("Notion", ".tick"),
               "예약 등록", "바꾸기")
        yield (setup_state("send:kakaotalk now", "send:discord", wiki=wiki, apps={"kakaotalk": {"total": 9}}),
               "send:kakaotalk", count, "파일 2개 보내기", "보내기")

    def started(self, body):
        if body["do"] == "count":
            self.state["jobs"] = job("count", body["app"], "done", counts={"files": 2, "held": 0})
        elif body["do"] in ("skip", "unskip"):
            return 200, {"ok": True}
        return 202, {"started": True}

    def test_a_double_click_on_a_yes(self):
        """is one yes: not what comes under the pointer when the question is gone, as "나중에" did."""
        self.answer, self.slow = self.started, .4
        for size in ((1360, 860), (420, 700)):
            for state, card, ready, first, yes in self.cases():
                with self.subTest(card, size=size):
                    self.open(state, card, size)
                    ready()
                    self.press(first)
                    self.press(yes, times=2)
                    self.assertEqual([do for do, _card in self.sent()], [card.partition(":")[0]])

    def test_a_double_click_on_what_puts_a_card_off(self):
        """puts off one card: the next one has the same button at the same place."""
        cards = ["make:discord", "make:notion", "make:gmail"]

        def skip(body):
            left = [ref for ref in cards if ref != f"make:{body['app']}"]
            self.state = setup_state(f"{left[0]} now", *left[1:], f"make:{body['app']} skipped")
            return 200, {"ok": True}
        self.answer = skip
        for slow, gap in ((0, .3), (.4, 0)):
            self.slow = slow
            self.open(setup_state(f"{cards[0]} now", *cards[1:]), cards[0])
            self.press("이 앱 건너뛰기", times=2, gap=gap)
            self.assertEqual(self.sent(), [("skip", "make")])

    def test_a_question_can_be_read_before_it_is_answered(self):
        """At these sizes the yes comes to lie under the pointer that opened it. A double click opens it, also one that
        the system takes for two clicks, and a held Enter."""
        self.answer = self.started
        *_others, (state, card, ready, first, yes) = self.cases()
        for size in ((1000, 700), (560, 860)):
            with self.subTest(size):
                self.open(state, card, size)
                ready()
                self.press(first, times=2)
                self.assertEqual((self.sent(), self.asked()), ([], True))
                self.press("취소")
                at = self.place(first)
                self.edge.click(*at)
                time.sleep(.15)
                self.edge.click(*at)
                self.assertEqual((self.sent(), self.asked()), ([], True))
                self.press("취소")
                self.place(first)
                self.edge.run("document.querySelector('.setup .foot .btn-primary').focus()")
                self.edge.key("Enter", times=20)
                self.assertEqual((self.sent(), self.asked()), ([], True))
                self.press(yes)
                self.assertEqual(self.sent(), [("send", None)])

    def test_nothing_moves_until_the_answer(self):
        """and nothing on the card or under it can be pressed; the field of the password that is on its way stays."""
        self.slow = .8
        self.answer = lambda _body: (409, {"error": "refused", "message": "아닙니다."})
        self.open(setup_state("yours:gmail now", apps={"gmail": {"need": "gmail-account"}}), "yours:gmail")
        buttons = "[...document.querySelectorAll('.setup :is(article, footer) button')]"
        where = f"{buttons}.map(button => button.getBoundingClientRect().y)"
        self.press("Gmail 주소", ".field")
        for name, text in (("address", "owner@example.com"), ("password", "abcdabcdabcdabcd")):
            self.edge.run(f"document.querySelector('#setup-{name}').focus()")
            self.edge.type(text)
        before = self.edge.run(where)
        self.press("저장하고 로그인 확인")
        time.sleep(.2)
        self.assertEqual(self.edge.run(where), before)
        self.assertEqual(self.edge.run(f"{buttons}.filter(button => button.matches(':enabled')).length"), 0)
        self.until("document.querySelector('.setup').innerText.includes('아닙니다.')")
        self.assertEqual(self.edge.run("document.querySelector('#setup-password').matches(':enabled')"), True)

    def test_a_month_of_which_a_part_is_typed(self):
        """does not count as "from the beginning": there is no button until it is whole or empty."""
        wiki = {"wanted": True, "vaults": ["second-brain"], "uses": {"second-brain": "claude-code"}}
        self.answer = self.started
        self.open(setup_state("send:discord now", wiki=wiki), "send:discord")
        off = "document.querySelector('.setup .foot .btn-primary').disabled"
        value = "document.querySelector('#setup-since').value"
        self.place("파일 수 세기")
        self.edge.run("document.querySelector('#setup-since').focus()")
        self.edge.key("Delete")
        self.assertEqual((self.edge.run(value), self.edge.run(off)), ("", True))
        self.assertIn("연도와 월을 모두 적습니다", self.text())
        self.edge.key("ArrowRight")
        self.edge.key("Delete")                         # now both parts are empty
        self.press("파일 수 세기")
        self.press("파일 2개 보내기")
        self.assertIn("보내는 범위: 처음부터, 모든 채널", self.text())
        self.assertEqual([body["since"] for body in self.posts], [None])
        self.press("취소")
        self.edge.run("document.querySelector('#setup-since').focus()")
        self.edge.type("2026")                          # to an empty field: no event of a changed value
        self.edge.key("Tab")
        self.assertEqual(self.edge.run(off), True)

    def test_a_question_is_read_out(self):
        """to somebody who does not see it: what is asked, and what comes of it."""
        self.answer = self.started
        *_others, (state, card, ready, first, _yes) = self.cases()
        self.open(state, card)
        ready()
        self.press(first)
        role, name, description = self.edge.focused()
        self.assertEqual((role, name), ("group", "카카오톡의 파일 2개를 위키로 보낼까요?"))
        self.assertRegex(description, "보내는 범위: 2026년 10월부터, 고른 대화방 1개.*Anthropic")

    def pc(self):
        """A home of test_setup.py behind the pages, whose answers and jobs are the real ones."""
        pc = test_setup.World()
        pc.setUp()
        self.addCleanup(pc.doCleanups)

        def press(_site, query, body):
            self.posts.append(body)
            return setup.press(pc.site, query, body)
        self.enterContext(mock.patch.dict(self.httpd.routes, {
            ("POST", "/api/setup"): press, **{("GET", path): lambda _site, query, body, give=give: give(pc.site, query, body)
                                              for path, give in (("/api/setup", setup.look),
                                                                 ("/api/setup/jobs", setup.running))}}))
        return pc

    def goes(self, *steps):
        """Each button, and what the card says after it."""
        for button, says in steps:
            self.press(button)
            self.until(f"document.querySelector('.setup').innerText.includes({json.dumps(says)})")

    def test_the_tasks_while_another_app_is_still_collecting(self):
        """Gmail takes hours: the app that is ready is registered and looked at, and the way leads on from there."""
        pc = self.pc()
        pc.install()
        pc.press(do="choose", apps=["discord", "gmail"])
        while (now := pc.at()) != ("all", "gmail"):
            pc.press_card(*now)
        jobs = setup.folder(pc.data) / "jobs"
        fixtures.write(jobs / "gmail.json", json.dumps({**setup.jobs(pc.data)["gmail"], "what": "all", "state": "running"}))
        with (jobs / "gmail.lock").open("ab") as lock:
            fsio.lock_fd(lock.fileno())
            self.open(None, "register")
            self.goes(("예약 등록", "첫 실행도 잘 끝났습니다"), ("다음", "마지막 실행이 끝까지 됐는지"),
                      ("예약 확인", "예약이 모두 잘 실행됐습니다"), ("다음", "위키도 만들까요?"))
            self.assertEqual(self.sent(), [("register", None), ("verify", None)])
            pc.press(do="wiki", yes=False)
            self.open(None, "overview")
            self.assertRegex(self.text(), r"(?s)^실행 중인 작업이 있습니다.*Discord\n.*\n켜짐")

    def test_a_task_that_is_gone_while_another_app_is_new(self):
        pc = self.pc()
        pc.set_up("discord", to="wiki")
        pc.press(do="wiki", yes=False)
        pc.press(do="choose", apps=["discord", "gmail"])
        pc.store.clear()
        pc.ahead = 3 * 24 * 60
        self.open(None, "overview")
        self.assertRegex(self.text(), "(?s)다음은 Gmail의.*Discord의 예약이 3일 동안 실행되지 않았습니다")
        self.goes(("예약 확인", "마지막 실행이 끝까지 됐는지"), ("예약 확인", "Discord: 예약이 없습니다"),
                  ("예약 등록으로 가기", "작업 스케줄러에 등록합니다"), ("예약 등록", "첫 실행도 잘 끝났습니다"),
                  ("다음", "Gmail의 글을 담을 폴더"))
        self.assertEqual([do for do, _card in self.sent()], ["verify", "register"])
        self.assertEqual((len(pc.store), pc.look()["apps"]["discord"]["quiet_days"]), (1, 0))

    def tearDown(self):
        self.assertEqual(self.edge.errors, [])
        super().tearDown()


if __name__ == "__main__":
    unittest.main()
