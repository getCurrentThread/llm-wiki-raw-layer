// Who said what, when and where in the captured messages. A search starts a process for every app, so it waits for a
// pause in the typing, or for Enter.
import {h} from "../dom.js";
import {counted, marked, refusal, searchBox} from "../results.js";

const LIMIT = 50, AROUND = 3;                           // rows, and messages before and after each
const PAUSE = 400;                                      // ms
const APPS = {gmail: "Gmail", discord: "Discord", notion: "Notion", mattermost: "Mattermost", claudecode: "Claude Code",
              kakaotalk: "카카오톡"};
const FAILED = {timeout: "시간 안에 답하지 않음", busy: "색인을 고치는 중", usage: "색인이나 설정을 읽지 못함"};
export const appName = app => APPS[app] ?? app;
const names = apps => apps.map(app => appName(app.name)).join(", ");
// What was looked for stays here until the window closes. The browser keeps every address and title: none of it goes there.
const chosen = {words: "", app: "", sender: "", since: "", until: "", sort: "rank", around: false};

function mount(root, ctx) {
  let asked = 0, apps = [], totals = {}, timer;
  const input = h("input", {type: "search", value: chosen.words, placeholder: "메시지에서 찾기", "aria-label": "검색어",
                            autocomplete: "off", spellcheck: "false"});
  const filters = h("div", {class: "filters", role: "group", "aria-label": "앱"});
  const order = h("div", {class: "filters", role: "group", "aria-label": "순서"});
  const count = h("p", {class: "found", role: "status"});
  const list = h("div", {class: "results"});

  function choose(change) {
    Object.assign(chosen, change);
    drawChips();
    ask();
  }

  function drawChips() {
    const chip = (key, value, ...label) =>
      h("button", {class: "chip", "aria-pressed": String(chosen[key] === value),
                   onclick: () => choose({[key]: value})}, label);
    filters.replaceChildren(chip("app", "", "전체"), ...apps.filter(app => app.ready).map(({name}) =>
      chip("app", name, appName(name), totals[name] ? h("small", null, totals[name].toLocaleString("ko")) : null)));
    order.replaceChildren(chip("sort", "rank", "관련 높은 순"), chip("sort", "newest", "최신순"));
  }

  const sender = h("input", {type: "text", value: chosen.sender, placeholder: "보낸 사람", "aria-label": "보낸 사람",
                             autocomplete: "off", spellcheck: "false"});
  const day = (key, label) => h("input", {type: "date", value: chosen[key], max: "9999-12-31", "aria-label": label,
                                          onchange: event => {
                                            chosen[key] = event.target.value;
                                            later();
                                          }});
  const around = h("input", {type: "checkbox", checked: chosen.around,
                             onchange: () => choose({around: around.checked})});

  function say(...lines) {
    count.replaceChildren(...lines.map(line => h("span", null, line)));
  }

  const nothing = () => !(input.value.trim() || chosen.sender || chosen.since || chosen.until);

  /** Before there is something to look for. */
  function start() {
    const ready = apps.filter(app => app.ready), missing = apps.filter(app => !app.ready);
    totals = {};
    drawChips();
    say();
    list.replaceChildren(apps.length ? h("div", {class: "empty"},
      h("p", {class: "big"}, ready.length ? "누가 언제 무슨 말을 했는지 찾습니다" : "찾을 메시지가 아직 없습니다"),
      ready.length > 0 && h("p", null, `${names(ready)}에서 수집한 메시지를 찾습니다.`),
      missing.length > 0 && h("p", null, `아직 수집하지 않은 앱: ${names(missing)}`)) : "");
  }

  function draw(answer) {
    list.replaceChildren(...answer.rows.map(result));
    if (answer.ended) return say("다른 창에서 찾기 시작해 여기서는 멈췄습니다. Enter를 누르면 다시 찾습니다.");
    const states = Object.entries(answer.apps), {total, rows} = answer;
    totals = Object.fromEntries(states.map(([app, state]) => [app, state.total]));
    drawChips();
    say(!total ? "찾은 메시지가 없습니다."
        : answer.relaxed ? `모든 낱말이 있는 메시지는 없어서 일부만 있는 메시지를 찾았습니다: ${counted(total, rows.length)}`
          : `찾은 메시지 ${counted(total, rows.length)}`,
        ...states.filter(([, state]) => state.error).map(([app, state]) => h("span", {title: state.message},
          `${appName(app)}에서는 답을 받지 못했습니다 (${FAILED[state.error] ?? "오류"}).`)),
        ...states.filter(([, state]) => state.stale).map(([app]) =>
          `${appName(app)}의 색인이 오래되어 가장 새 메시지는 빠졌을 수 있습니다.`));
  }

  function ask() {
    const query = input.value.trim(), call = ++asked, {app, since, until, sort} = chosen;
    Object.assign(chosen, {words: query, sender: sender.value.trim()});
    order.hidden = !query;                              // without words the newest are first
    clearTimeout(timer);
    list.ariaBusy = null;
    if (nothing()) return start();
    if (since && until && since > until) {
      list.replaceChildren();
      return say("시작 날짜가 끝 날짜보다 늦습니다.");
    }
    say("찾는 중입니다.");
    list.ariaBusy = "true";
    const params = {q: query, sender: chosen.sender, app, since, until, sort, limit: LIMIT,
                    context: chosen.around ? AROUND : null};
    ctx.api.get("/api/messages", params).then(answer => call === asked && draw(answer)).catch(error => {
      if (call !== asked) return;
      list.replaceChildren();
      say(refusal(error));
    }).finally(() => {
      if (call === asked) list.ariaBusy = null;
    });
  }

  function later() {
    clearTimeout(timer);
    timer = setTimeout(ask, PAUSE);
    asked++;                                            // an answer that is under way is to other words
  }

  for (const field of [input, sender]) {
    field.addEventListener("input", later);
    field.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.isComposing) ask();   // composing: the Enter is the Korean input's
    });
  }

  root.replaceChildren(h("div", {class: "search messages"}, searchBox(input), filters,
    h("div", {class: "options"}, sender, h("span", null, day("since", "시작 날짜"), " ~ ", day("until", "끝 날짜")), order,
      h("label", null, around, " 앞뒤 메시지도 보기")),
    count, list));
  if (ctx.arg) ctx.rename("");                          // words in an address of an older version
  ctx.api.get("/api/messages/apps").then(answer => {
    ({apps} = answer);
    if (!apps.some(app => app.ready && app.name === chosen.app)) chosen.app = "";
    drawChips();
    if (nothing()) start();
  }).catch(error => say(error.message));
  ask();
  input.select();
  return () => {
    asked = -1;
    clearTimeout(timer);
  };
}

function result(row) {
  const near = said => h("p", {class: "near"},
    h("time", null, said.date.slice(0, 10) === row.date.slice(0, 10) ? said.date.slice(11) : said.date),
    h("b", null, said.sender), marked(said.text));
  return h("article", {class: "result"},
    h("div", {class: "result-top"}, h("span", {class: "chip"}, appName(row.app)),
      h("strong", null, row.sender ? marked(row.sender) : "이름 모름"), h("time", null, row.date)),
    h("small", null, marked(row.place)),
    row.context ? row.context.map(said => said.hit ? message(row) : near(said)) : message(row));
}

/** The text of a hit; a long one is folded to the part with the words. */
function message(row) {
  const text = h("p", {class: "said"}, marked(row.snippet ?? row.text));
  if (!row.snippet) return text;
  const button = h("button", {class: "btn small", "aria-expanded": "false", onclick: () => {
    const open = button.ariaExpanded === "false";
    button.ariaExpanded = String(open);
    button.textContent = open ? "접기" : "모두 보기";
    text.replaceChildren(...marked(open ? row.text : row.snippet));
    if (open && row.cut) text.append(h("small", null, "\n글이 길어서 여기까지만 보입니다."));
    if (!open) text.parentNode.scrollIntoView({block: "nearest"});
  }}, "모두 보기");
  return [text, button];
}

export default {title: "메시지", css: "views/messages.css", mount};
