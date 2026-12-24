# -*- coding: utf-8 -*-
"""What Edge makes of the pages, on toy data: the start of an ingest asks before it sends anything, an open page notices
a run that starts elsewhere, and a query the search refuses is answered in the reader's words."""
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

PLAN = {"engine": "claude-api", "model": "claude-sonnet-5-6", "label": "Claude API", "company": "Anthropic",
        "country": "미국", "billed": True, "calls": 7, "files": 11, "parts": 1, "cap_usd": 1.0}
OFFER = {"by": "", "plan": PLAN, "refused": None, "started": None,
         "per_call": {"usd": 0.2, "seconds": 60, "basis": "vault", "calls": 9}}


@unittest.skipUnless(EDGE.is_file(), "Edge draws the page")
class Screens(test_server.Served):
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


if __name__ == "__main__":
    unittest.main()
