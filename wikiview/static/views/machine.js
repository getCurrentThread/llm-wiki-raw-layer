// What this PC still lacks of the programs the project needs, what it has, and the vaults that are set up. The server
// looks it up at each question, so "다시 확인" sees what was installed a moment ago.
import {h, icon, placeLink} from "../dom.js";

const STATES = {missing: "없음", old: "다시 설치 필요"};
const DONE = "M5 12.5l4.5 4.5L19 7";

function mount(root, ctx) {
  let gone = false;
  const again = h("button", {class: "btn", onclick: ask}, "다시 확인");
  const said = h("p", {class: "found", role: "status"});
  const rows = h("div");

  async function ask() {
    again.disabled = true;
    said.textContent = "확인하는 중입니다.";
    try {
      const answer = await ctx.api.get("/api/machine");
      if (gone) return;
      if (answer.vaults.length && !ctx.vault) return location.reload();     // the first vault: the shell starts with it
      rows.replaceChildren(...draw(ctx, answer));
      said.textContent = `${new Date().toLocaleTimeString("ko")}에 확인했습니다.`;
    } catch (error) {
      if (!gone) said.textContent = `확인하지 못했습니다. ${error.message}`;
    }
    again.disabled = false;
  }

  root.replaceChildren(h("div", {class: "machine"}, h("div", {class: "asked"}, said, again), rows));
  ask();
  return () => { gone = true; };
}

function draw(ctx, {programs, vaults}) {
  const {true: there = [], false: lacking = []} = Object.groupBy(programs, program => program.state === "ok");
  return [
    lacking.length ? h("section", null, h("h2", null, `설치할 프로그램 ${lacking.length}개`), lacking.map(card))
      : h("p", {class: "big"}, "필요한 프로그램이 모두 있습니다."),
    there.length > 0 && h("section", null, h("h2", null, "설치된 프로그램"),
      h("ul", null, there.map(program => h("li", null, icon(DONE), program.name, h("small", null, program.version))))),
    h("section", null, h("h2", null, "위키"), vaults.length
      ? h("ul", null, vaults.map(name =>
          h("li", null, icon(DONE), placeLink({class: "wikilink"}, () => ctx.go("wiki", "", name), name))))
      : h("p", null, "아직 없습니다. 설정 화면은 다음 버전에 들어갑니다. 지금은 프로젝트 폴더의 ", h("code", null, "llm.md"),
          "를 Claude Code에 읽혀 설정을 맡깁니다.")),
  ].filter(Boolean);
}

const card = ({name, state, version, why, how, url}) => h("div", {class: "card"},
  h("h3", null, name, h("span", {class: "chip"}, version ? `${STATES[state]} · 지금 ${version}` : STATES[state])),
  h("p", {class: "why"}, why), h("p", null, code(how)),
  h("a", {class: "btn btn-primary", href: url, target: "_blank", rel: "noreferrer",
          "aria-label": `${name} 설치 페이지 열기`}, "설치 페이지 열기"));

/** The text with what stands between ` ` as code: a command to copy. */
const code = text => text.split("`").map((part, i) => i % 2 ? h("code", null, part) : part);

export default {title: "이 PC", css: "views/machine.css", mount};
