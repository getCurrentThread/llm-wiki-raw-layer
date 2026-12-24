# -*- coding: utf-8 -*-
"""What Edge makes of the pages, on toy data: the start of an ingest asks before it sends anything, an open page notices
a run that starts elsewhere, a query the search refuses is answered in the reader's words, and what the setup says, asks
and sends of a PC that is made up."""
import html
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.wikiview import fixtures, test_server
from tests.wikiview.test_machine import EDGE
from wikiview import ingest, status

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
const api = {
  get: async path => structuredClone({"/api/setup": state, "/api/setup/jobs": {jobs: state.jobs},
                                      "/api/setup/rooms": given.rooms, "/api/vaults": {vaults: []}}[path]),
  post: async (_path, body) => {
    posts.push(structuredClone(body));
    const got = answer(body);
    if (got.error) throw Object.assign(new Error(got.message), {body: got});
    return got;
  }};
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
    """An answer of GET /api/setup. cards: "first:discord done"; the state "later" can be left out."""
    rows = []
    for ref, how in ((text.split() + ["later"])[:2] for text in cards):
        card, _, app = ref.partition(":")
        rows.append({"card": card, "app": app or None, "state": how})
    entry = {"chosen": True, "configured": True, "step": "5.5", "why": "", "need": "", "total": None, "replace": "",
             "task": "unknown", "checked": None, "last_run": None, "quiet_days": 0, "sent": False}
    used = {row["app"] for row in rows if row["app"]}
    apps = {app: entry | (apps or {}).get(app, {}) for app in sorted(used | set(apps or {}))}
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
            ("register", {}, ("작업 스케줄러", "Windows 권한 창")),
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
            "notion": {"replace": "task", "task": "differs", "differs": ["command", "duration"]},
            "mattermost": {"replace": "task", "task": "disabled"}}, jobs={"pc": {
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
        self.assertRegex(steps[2][1], "(?s)Discord의 파일 2개를 위키로 보낼까요.*Anthropic\\(미국\\)")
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
        for files, text in zip((9, 2), asked, strict=True):
            self.assertRegex(text, f"저장된 범위를 이번 것으로 바꾸고 파일 {files}개를 보낼까요")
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
            "discord": {"quiet_days": 1, "total": 1234}, "notion": {"quiet_days": 2}, "mattermost": {"chosen": False}})
        said, at = self.done(state | {"started": False}, "overview", """
const said = root.innerText;
await press("예약 확인");
tell([said, card()]);""")
        self.assertRegex(said, "다음은 Gmail의 ‘로그인’ 단계입니다")
        self.assertRegex(said, "Notion의 예약이 2일 동안 실행되지 않았습니다")
        self.assertRegex(said, "Discord\n+메시지 1,234개")
        self.assertRegex(said, "Mattermost\n+여기서 고르지 않은 앱입니다")
        self.assertRegex(at, "(?s)Windows 권한 창.*예약 확인")

    def test_another_folder(self):
        """that the viewer shows is never set up: the programs are all there is."""
        said, fields = self.done({"elsewhere": True, "programs": PROGRAMS}, "", """
tell([root.innerText, root.querySelectorAll("input").length]);""")
        self.assertIn("여기서는 설정할 수 없습니다", said)
        self.assertIn("Git", said)
        self.assertEqual(fields, 0)


if __name__ == "__main__":
    unittest.main()
