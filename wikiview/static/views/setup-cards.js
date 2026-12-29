// What each card of the setup says and asks, one entry of CARDS for each card of /api/setup. setup.js draws them.
//
// step: its name in the list of steps. mine: the owner does something outside this window, or answers Windows there.
// title, text (paragraphs), warn (what costs, sends, restarts or prompts: it stands above the button), more (further
//   buttons), done (paragraphs once it is done): functions of c.
// form: c => {nodes, body}. body, of the form or without one of the card: () => what the button sends, AGAIN, or null
//   after it has marked what is missing.
// press: the label of the button. ready: whether it may be pressed. result: what is so far known, above the button.
//   ask: [question, label of the yes, ...further paragraphs] when it is asked once more first. no: what "나중에" sends
//   in place of a skip.
// after: told of what was sent once the server took it; what it gives is sent next. picked: what is chosen on the card,
//   for one that the server may refuse to send without a further yes. wrong: what is said when the server does not take
//   what was chosen. go: a function, when the button only leads elsewhere and sends nothing.
// jobs: the `what` of the jobs that are this card's. about: whether the bad end of the last one is about what is chosen
//   now. skip: the label of the button that puts the card off.
// again: the label that opens a card that is done; always: it is never closed; wants: it is open again for now.
//
// c: {ctx, state, app, name (the app's), info (its entry), wiki, job (the last one of this card), refused, kept,
// changed, loaded, open, go}. refused: the last press was answered that it would replace something: what was picked
// then, or true. kept holds what the owner chose or typed on this card, never a secret or a code, until the window
// closes; what it does not name is as the state says. changed() and loaded() draw the button again, after a choice of
// the owner and after something the card had to wait for. open(what) opens a window of another program, go(card) one of
// the app's cards.
import {h, icon} from "../dom.js";
import {appName as nameOf} from "./messages.js";
import {count, dollars} from "./runs.js";

/** In place of a request: what is there is looked up once more. */
export const AGAIN = "again";
/** The server runs on the computer that shows this. */
export const MAC = /Mac/.test(navigator.platform);
const FOLDER = "내 사용자 폴더의 llm-wiki-data";
/** What a card warns of that asks Windows for the administrator's rights; a Mac needs none for that. */
const UAC = MAC ? [] : ["Windows 권한 창이 한 번 뜹니다. ‘예’를 눌러야 진행됩니다."];
const names = apps => apps.map(nameOf).join(", ");
const chosen = state => Object.keys(state.apps).filter(app => state.apps[app].chosen);
/** The vault an app's texts go to. */
export const vaultOf = app => app === "claudecode" ? "dev-brain" : "second-brain";
/** What a found or collected thing of an app is called. */
export const unit = app => ({gmail: "메일", notion: "글"}[app] ?? "메시지");
export const engineOf = (wiki, vault) => wiki.engines.find(engine => engine.id === wiki.uses[vault]);

// ---------- pieces

const link = (url, text) => h("a", {class: "outside", href: url, target: "_blank", rel: "noreferrer"}, text);
const opener = (c, what, label) => h("button", {class: "btn", onclick: () => c.open(what)}, label);
const steps = (...items) => h("ol", {class: "todo"}, items.map(item => h("li", null, item)));

/** Text fields, {id, label, hint, wrong, once, ...attributes}: wrong(value) says what is wrong with it, or "". body()
 *  is {id: value} of all, or null once the first wrong one is marked. What is good for one try, a password or a code,
 *  is not kept. */
function fields(c, all) {
  const rows = all.map(({id, label, hint, wrong = () => "", once = false, ...props}) => {
    const secret = once || props.type === "password";
    const input = h("input", {type: "text", spellcheck: "false", ...props, id: `setup-${id}`, autocomplete: "off",
                              class: secret && "once", "aria-describedby": `setup-${id}-hint`, oninput: () => {
                                if (!secret) c.kept[id] = input.value;
                                say("");
                              }});
    const said = h("p", {class: "bad", role: "alert"});
    const say = text => {
      said.textContent = text;
      input.ariaInvalid = text ? "true" : null;
    };
    input.value = c.kept[id] ?? "";
    return {id, input, wrong, say, node: h("div", {class: "field"}, h("label", {for: input.id}, label), input,
                                           h("small", {id: `setup-${id}-hint`}, hint), said)};
  });
  return {nodes: rows.map(row => row.node), body() {
    for (const {input, wrong, say} of rows) {
      const text = wrong(input.value.trim());
      if (!text) continue;
      say(text);
      input.focus();
      return null;
    }
    return Object.fromEntries(rows.map(({id, input}) => [id, input.value.trim()]));
  }};
}

const needed = text => value => value ? "" : text;

function tick({type = "checkbox", ...props}, label, ...more) {
  return h("label", {class: "tick"}, h("input", {type, ...props}),
           h("span", null, h("strong", null, label), more));
}

// ---------- the programs, also on a PC where nothing else can be set up

export const LACKING = {missing: "없음", old: "다시 설치 필요"};
export function programs(rows) {
  const {true: there = [], false: lacking = []} = Object.groupBy(rows, row => row.state === "ok");
  return [lacking.map(({id, name, state, version, why, how, url}) => h("section", {class: "program"},
    h("h3", null, name, LATER.includes(id) ? h("span", {class: "chip"}, "나중에 설치해도 됩니다")
      : h("span", {class: "chip bad"}, version ? `${LACKING[state]}, 지금 ${version}` : LACKING[state])),
    h("p", null, why), h("p", null, code(how)),
    h("a", {class: "btn", href: url, target: "_blank", rel: "noreferrer", "aria-label": `${name} 설치 페이지 열기`},
      "설치 페이지 열기"))),
    there.length > 0 && h("ul", {class: "there"}, there.map(row =>
      h("li", null, icon(DONE), row.name, h("small", null, row.version))))];
}

export const DONE = "M5 12.5l4.5 4.5L19 7";
/** The text with what stands between ` ` as code: a command to copy. */
const code = text => text.split("`").map((part, i) => i % 2 ? h("code", null, part) : part);
const LATER = ["claude"];                               // nothing before the wiki needs it
const lacking = state => state.programs.filter(row => row.state !== "ok" && !LATER.includes(row.id));
/** What is wrong with the project's folder, by folder.problem, where the card `programs` waits for it. */
const PLACE = {place: "프로젝트 폴더를 옮겨야 합니다", git: "프로젝트 폴더를 Git으로 다시 받아야 합니다"};

/** Whether the data is there and this account has no right to it yet: the server tells of no app then, and has
 *  no card for one. folder.problem says so too, unless the project's folder has to be moved first. */
export const locked = state => !Object.keys(state.apps).length;
/** Whether the rights of the data folder have to be set anew; on a Mac that keeps Spotlight out of it, too. */
const rights = c => ["acl", "locked", ...MAC ? ["search"] : []].includes(c.state.folder.problem);
/** Whether the data folder was not looked at yet, for something about the project's folder comes first. */
const unseen = c => Object.hasOwn(PLACE, c.state.folder.problem);

// ---------- the owner's part of each app: `need` of its entry

const desktop = (app, url, more) => ({
  title: `PC용 ${app} 앱에 로그인합니다`,
  text: [`llm-wiki는 ${app} 앱이 이 PC에 저장해 둔 내용을 읽기만 합니다. 그래서 이 PC에 앱이 있어야 합니다.`],
  list: [[link(url, `${app} 받는 곳`), `에서 ${MAC ? "Mac" : "Windows"}용 앱을 받아 설치합니다.`], ...more, "여기로 돌아와 ‘다시 확인’을 누릅니다."],
  press: "다시 확인"});

/** Whether the last sign-in ended with the server asking for the code of an authenticator app. */
const coded = c => c.job?.reason === "mfa_required";
const NEEDS = {
  "claude-folder": {
    title: "Claude Code를 한 번 실행합니다",
    text: ["Claude Code의 대화는 내 사용자 폴더의 .claude에 저장됩니다. 이 PC에는 아직 그 폴더가 없습니다."],
    list: [`아래 버튼으로 Claude Code를 설치합니다. ${MAC ? "터미널" : "까만"} 창이 열리고 설치가 진행됩니다.`,
           "로그인 창을 열어 Claude 계정으로 로그인합니다.", "‘다시 확인’을 누릅니다."],
    more: c => [opener(c, "claude-install", "설치 창 열기"), opener(c, "claude-signin", "로그인 창 열기")],
    press: "다시 확인"},
  "discord-app": desktop("Discord", "https://discord.com/download",
    ["앱에 로그인하고, 모으고 싶은 채널을 한 번씩 열어 봅니다. 열어 본 적이 없는 채널은 이 PC에 저장되어 있지 않습니다."]),
  "notion-app": desktop("Notion", "https://www.notion.com/desktop",
    ["앱에 로그인하고, 문서를 다 내려받을 때까지 열어 둡니다. Microsoft Store에서 받은 앱은 저장하는 곳이 달라 찾지 못할 수 "
     + "있습니다."]),
  "kakaotalk-app": desktop("카카오톡", "https://www.kakaocorp.com/page/service/all",
    ["카카오톡에 로그인합니다. 이 PC에 받아 둔 대화만 모을 수 있습니다."]),
  "gmail-account": {
    title: "Gmail 주소와 앱 비밀번호를 넣습니다",
    text: ["앱 비밀번호는 Google이 프로그램 하나에 따로 만들어 주는 16자리 비밀번호입니다. Google 계정 비밀번호는 여기에 넣지 "
           + "않습니다."],
    list: ["Google 계정에 2단계 인증이 켜져 있어야 합니다.",
           [link("https://myaccount.google.com/apppasswords", "Google의 앱 비밀번호 페이지"),
            "를 열어 앱 이름(예: llm-wiki)을 입력하고 ‘만들기’를 누릅니다."],
           "표시된 16자리 앱 비밀번호를 아래에 붙여 넣습니다."],
    after: ["앱 비밀번호는 이 PC의 데이터 폴더에 파일로 저장하고, Gmail에서 메일을 읽어 올 때만 씁니다.",
            h("details", null, h("summary", null, "앱 비밀번호 페이지에 ‘만들기’가 없을 때"),
              h("p", null, "2단계 인증을 보안 키로만 쓰는 계정, 회사나 학교 같은 조직의 계정, 고급 보호를 켠 계정에서는 이 항목이 보이지 않을 수 "
                + "있습니다. 앱 비밀번호가 없으면 메일을 모을 수 없으니 이 앱을 건너뜁니다."))],
    fields: () => [
      {id: "address", label: "Gmail 주소", type: "email",
       wrong: value => /^[\w.%+'-]+@[a-z0-9.-]+$/i.test(value) ? "" : "Gmail 주소 전체를 적습니다. 예: name@gmail.com"},
      {id: "password", label: "앱 비밀번호", type: "password", hint: "16자리, 띄어쓰기는 있어도 됩니다",
       wrong: value => /^(\s*[a-z0-9]){16}$/i.test(value) ? ""
         : "앱 비밀번호는 16자리입니다. Google 계정 비밀번호가 아니라 앱 비밀번호를 넣습니다."}],
    press: "저장하고 로그인 확인"},
  "mattermost-server": {
    title: "Mattermost에 로그인합니다",
    text: ["서버에 한 번 로그인해서 내가 볼 수 있는 채널의 글을 읽어 옵니다. 비밀번호는 저장하지 않습니다. 로그인하고 받은 "
           + "접속 권한만 이 PC의 데이터 폴더에 저장합니다."],
    fields: c => [
      {id: "server", label: "서버 주소", type: "url", placeholder: "https://",
       hint: c.info.need !== "mattermost-server" ? "비워 두면 이미 저장된 주소를 씁니다"
         : "브라우저에서 Mattermost를 열었을 때 주소창에 보이는 주소",
       wrong: value => /^https:\/\/[a-z0-9.-]+(:\d+)?(\/[\w.~\/-]*)?$/i.test(value)
         || !value && c.info.need !== "mattermost-server" ? ""
         : "https://로 시작하는 서버 주소만 적습니다. 예: https://chat.example.com"},
      {id: "login", label: "아이디 또는 이메일", wrong: needed("Mattermost에 로그인하는 아이디나 이메일을 적습니다.")},
      {id: "password", label: "비밀번호", type: "password", wrong: needed("비밀번호를 적습니다."),
       hint: "저장하지 않으므로 로그인할 때마다 다시 적습니다. 여러 번 틀리면 계정이 잠길 수 있습니다"},
      {id: "code", label: coded(c) ? "인증 코드" : "인증 코드 (쓰는 계정만)", inputmode: "numeric", once: true,
       hint: coded(c) ? "인증 앱에 지금 보이는 숫자 6자리" : "로그인할 때 인증 앱의 숫자를 묻는 계정만 적습니다",
       wrong: value => /^(\s*\d){6}$/.test(value) || !value && !coded(c) ? "" : "인증 앱에 보이는 숫자 6자리를 적습니다."}],
    press: "로그인"},
};
NEEDS["mattermost-login"] = NEEDS["mattermost-server"];
const SIGNIN = {gmail: "gmail-account", mattermost: "mattermost-login"};
const need = c => NEEDS[c.info.need || SIGNIN[c.app]];
/** Whether there is a secret that the button would replace. */
const held = c => c.refused || ["password", "token", "key"].includes(c.info.replace);

// ---------- the cards of the apps

/** config/apps.py GMAIL_EXCLUDED. */
const LEFT_OUT = "스팸, 휴지통, 임시보관함의 메일과 Gmail이 프로모션, 소셜, 업데이트로 나눈 메일은 모으지 않습니다. 업데이트에는 영수증, "
  + "청구서, 예약 확인 같은 메일이 들어 있습니다. 이런 메일도 모으려면 Claude Code에 ‘Gmail에서 업데이트 메일도 모으게 설정’을 부탁합니다.";
const WHAT = {
  claudecode: "이 PC에서 Claude Code와 나눈 대화입니다. 보통 따로 할 일이 없습니다.",
  discord: "PC용 Discord 앱이 이 PC에 저장해 둔 메시지입니다. 앱에 로그인되어 있어야 합니다.",
  notion: "PC용 Notion 앱이 이 PC에 저장해 둔 문서입니다. 앱에 로그인되어 있어야 합니다.",
  gmail: `내 Gmail의 메일입니다. Google 앱 비밀번호를 만들어 넣어야 합니다. ${LEFT_OUT}`,
  mattermost: "Mattermost 서버에서 내가 볼 수 있는 채널의 글입니다. 서버 주소와 로그인이 필요합니다.",
  kakaotalk: "PC용 카카오톡이 이 PC에 저장해 둔 대화입니다. 도중에 카카오톡이 다시 시작되고 최대 20분이 걸립니다.",
};
export const stepOf = ({card, app}) => {
  const {step} = CARDS[card];
  return typeof step === "function" ? step({app, name: nameOf(app)}) : step;
};
const LITTLE = {claudecode: "대화 파일 20개", discord: "채널 5개", notion: "문서 3개", gmail: "메일 200통",
                mattermost: "채널 20개"};
/** Days without a run from which on something is wrong with a task. */
const QUIET = 2;
/** The chosen apps whose task has not run for that long, and does not run now. Only one that has a task can be late: its
 *  last check on this Windows was good, or the card `register` is done. */
export function quiet(state) {
  const all = state.cards.some(row => row.card === "register" && row.state === "done") && ripe(state).ready || [];
  return chosen(state).filter(app => state.apps[app].quiet_days >= QUIET && !state.apps[app].unfinished
    && (state.apps[app].checked || state.apps[app].task === "registered" || all.includes(app)));
}
/** The chosen apps that a press of a card of all apps is for now. The card itself stays open while another app is still
 *  on its way to it. */
export const standing = (state, card) => chosen(state).filter(app => state.apps[app].at === card);
/** Whether a task is still to be registered: that comes before a look at them. */
export const unregistered = state => standing(state, "register").length > 0;
/** What the last look at an app's task said of it: only an administrator's process sees the task. */
const taskOf = (c, app) => c.job?.apps?.[app] ?? c.state.apps[app].task;
export const TASK = {current: "이미 등록되어 있습니다", differs: "내용이 다른 예약이 이미 있어 그대로 두었습니다",
                     disabled: "꺼 둔 예약이 이미 있어 그대로 두었습니다", failed: "등록하지 못했습니다",
                     unread: `${MAC ? "예약 파일을 읽지 못해" : "Windows가 답하지 않아"} 등록되어 있는지 모릅니다. 다시 누르면 다시 물어봅니다`};
const FIELDS = {command: "실행할 Python", arguments: "실행할 내용", working_directory: "프로젝트 폴더", start: "실행 시각",
                interval: "실행 간격", time_limit: "제한 시간", user: "실행하는 계정"};
/** The apps whose task was left alone. */
const strangers = c => (ripe(c.state).ready ?? []).filter(app => ["differs", "disabled"].includes(c.state.apps[app].task));
/** What such a task has of its own. */
function unlike(c, app) {
  if (taskOf(c, app) === "disabled") return "꺼 둔 예약입니다. 새로 등록하면 다시 켜집니다.";
  const fields = new Set((c.state.apps[app].differs ?? []).map(field => FIELDS[field] ?? "세부 설정"));
  return fields.size ? `지금 설정과 다른 것: ${[...fields].join(", ")}` : "지금 설정과 내용이 다릅니다.";
}
/** The steps an app has of its own. */
export const OWN = ["make", "moved", "yours", "key", "first", "all"];
export const open = card => card.state !== "done" && card.state !== "skipped";
/** The chosen apps by how far they are with their own: ready, waiting or skipped. */
const ripe = state => Object.groupBy(chosen(state), app => {
  const own = state.cards.filter(card => card.app === app && OWN.includes(card.card));
  return own.some(card => card.state === "skipped") ? "skipped" : own.some(open) ? "waiting" : "ready";
});

/** What the last job of the card said at its good end, when it was this one. */
const told = (c, what) => c.job?.what === what && c.job.state === "done" && c.job.message;
/** KakaoTalk was read, with a key that opens nothing. */
const nothing = c => c.app === "kakaotalk" && c.info.total === 0;
const found = c => c.info.total > 0 && h("p", null,
  h("strong", null, `검색할 수 있는 ${unit(c.app)} ${count(c.info.total)}개`), "가 있습니다. ",
  h("a", {class: "wikilink", href: `#/${c.ctx.vault}/messages/`}, "메시지 화면에서 찾아보기"));

const kindOf = c => ({kakaotalk: "대화방", notion: "문서", claudecode: "대화"}[c.app] ?? "채널");

function rooms(c) {
  const kind = kindOf(c), {kept} = c;
  const box = h("div", {class: "rooms", tabindex: "-1"}), half = h("p", {class: "bad", role: "status"});
  // A month of which only a part is typed has no value either, like an empty field, which means all months: what counts
  // is the last whole one, and until it is whole there is no button.
  const take = () => {
    const {validity: {valid}, value} = month;
    if (kept.half === !valid && (!valid || (kept.since ?? "") === value)) return;
    kept.half = !valid;
    if (valid) kept.since = value;
    half.textContent = valid ? "" : "연도와 월을 모두 적습니다. 이번 달보다 뒤는 고를 수 없습니다. 처음부터 보내려면 둘 다 지웁니다.";
    c.changed();
  };
  const month = h("input", {type: "month", id: "setup-since", "aria-describedby": "setup-since-hint",
                            min: "1970-01", max: new Date().toLocaleDateString("sv").slice(0, 7),
                            oninput: take, onkeyup: take, onblur: take});
  month.value = kept.since ?? "";
  kept.half = false;

  async function load() {
    box.replaceChildren(h("p", {role: "status"}, `${kind} 목록을 읽는 중입니다.`));
    let got;
    try {
      got = await c.ctx.api.get("/api/setup/rooms", {app: c.app});
    } catch (error) {
      return box.replaceChildren(h("p", {class: "bad", role: "alert"}, error.message),
        h("div", {class: "buttons"}, h("button", {class: "btn", onclick() {
          box.focus();
          load();
        }}, "목록 다시 읽기")));
    }
    if (!box.isConnected) return;                       // the card was drawn anew, and its list asked for again
    if (kept.since === undefined) {
      month.value = kept.since = got.since ?? "";
      take();
    }
    kept.rooms ??= new Set(got.chosen);
    kept.some ??= got.chosen.length > 0;
    kept.known = got.rooms.length;
    kept.same = got.same ?? {};
    if (c.app === "kakaotalk") kept.some = true;        // its talks go one by one, never all
    else if (!kept.known) kept.some = false;            // the mails are one stream
    const lost = [...kept.rooms].filter(room => !got.rooms.includes(room));
    for (const room of lost) kept.rooms.delete(room);
    draw(got.rooms);
    if (kept.some && lost.length)
      box.prepend(h("p", {role: "status"}, `고른 ${kind} 가운데 이제 목록에 없는 것은 뺐습니다: ${lost.join(", ")}`));
    c.loaded();
  }
  load();

  function draw(all) {
    if (!all.length) return box.replaceChildren(c.app === "kakaotalk" ? h("p", null, "보낼 수 있는 대화방이 아직 없습니다. 대화가 모이면 "
      + "여기에 나옵니다. 지금은 ‘이 앱은 보내지 않기’를 누르고 넘어갈 수 있습니다.") : "");
    // hundreds of them are one stop of the Tab key: the arrows go from one to the next
    const list = h("div", {class: "scroll", role: "group", "aria-label": `보낼 ${kind}, 위아래 화살표로 옮깁니다`,
                           onkeydown: event => {
                             const all = [...list.querySelectorAll("input")];
                             const to = all[all.indexOf(event.target) + {ArrowDown: 1, ArrowUp: -1}[event.key]];
                             if (!to) return;
                             event.preventDefault();
                             event.target.tabIndex = -1;
                             to.tabIndex = 0;
                             to.focus();
                           }});
    const filter = h("input", {type: "search", placeholder: `${kind} 이름으로 찾기`, "aria-label": `${kind} 이름으로 찾기`,
                               autocomplete: "off", spellcheck: "false", oninput: () => fill()});
    const total = h("small", {role: "status"});
    const say = () => { total.textContent = `${count(all.length)}개 가운데 ${count(kept.rooms.size)}개를 골랐습니다`; };
    const fill = () => list.replaceChildren(...all.filter(room =>
      room.toLowerCase().includes(filter.value.trim().toLowerCase())).map((room, i) =>
        tick({checked: kept.rooms.has(room), tabindex: i ? "-1" : "0", onchange: event => {
          kept.rooms[event.target.checked ? "add" : "delete"](room);
          say();
          c.changed();
        }}, room, alike(c, room) && h("small", null, `이름이 같은 ${kind} ${alike(c, room)}개를 함께 보냅니다`))));
    const some = h("div", {class: "some", hidden: !kept.some}, filter, list, total);
    const pick = value => {
      kept.some = value;
      some.hidden = !value;
      c.changed();
    };
    const which = (value, label, more) => tick({type: "radio", name: "rooms", checked: kept.some === value,
                                                onchange: () => pick(value)}, label, h("small", null, more));
    fill();
    say();
    box.replaceChildren(...c.app === "kakaotalk" ? [h("p", null, "보낼 대화방을 하나씩 고릅니다. 고르지 않은 대화방은 이 PC에만 남습니다.")]
      : [which(false, `모든 ${kind}`, `앞으로 새로 생기는 ${kind}도 함께 보냅니다`),
         which(true, `고른 ${kind}만`, "나머지는 이 PC에만 남습니다")], some);
  }
  return [h("div", {class: "field"}, h("label", {for: "setup-since"},
              c.app === "notion" ? "언제부터 바뀐 문서를 보낼까요?" : "언제부터의 글을 보낼까요?"), month, half,
            h("small", {id: "setup-since-hint"}, "비워 두면 처음부터 보냅니다.", c.app !== "notion" && " 글이 적은 달은 앞뒤 달과 한 "
              + "파일에 묶이므로, 고른 달보다 앞선 글이 조금 함께 갈 수 있습니다.")), box];
}

const choice = ({since, some, rooms}) => ({since: since || null, rooms: some ? [...rooms].sort() : null});
const picked = c => JSON.stringify(choice(c.kept));
/** What is sent, in words: from which month, and of how many rooms. */
function range(c) {
  const {since, some, rooms} = c.kept, [year, month] = (since || "").split("-").map(Number), kind = kindOf(c);
  return `보내는 범위: ${since ? `${year}년 ${month}월부터` : "처음부터"}, ${
    some ? `고른 ${kind} ${count(rooms.size)}개` : `모든 ${c.app === "gmail" ? "메일" : kind}`}`;
}
/** How many rooms have this name, when it is more than one: what is sent is told by the name alone. */
const alike = (c, room) => c.kept.same?.[room] > 1 && c.kept.same[room];
/** The number of files that was counted for what is chosen now, or null. */
const counted = c =>
  c.job?.what === "count" && c.job.state === "done" && c.kept.asked === picked(c) ? c.job.counts : null;
const receiver = (c, engine = engineOf(c.wiki, vaultOf(c.app))) =>
  engine ? `${engine.company}(${engine.country})` : "고른 엔진의 회사";

// ---------- the engines

/** The engine whose last sign-in was refused: the message of that job begins with its name. */
const refusedOf = ({jobs, wiki}) => jobs.pc?.what === "signin" && jobs.pc.state === "failed"
  && wiki.engines.find(engine => jobs.pc.message.startsWith(engine.label)) || null;
/** Whether a wiki uses that engine. */
export const unusable = (state, vault) => Boolean(refusedOf(state)) && refusedOf(state).id === state.wiki.uses[vault];
/** The engine that is picked on the card: by the owner, else one in use, first one that cannot be used. */
function engineAt({state, wiki, kept}) {
  const vault = wiki.vaults.find(vault => unusable(state, vault)) ?? wiki.vaults[0];
  return wiki.engines.find(engine => engine.id === (kept.engine ?? wiki.uses[vault] ?? "claude-code"));
}
/** Whether that wiki is to use it. */
const using = (c, vault) => c.kept.vaults?.[vault] ?? true;

function engines(c) {
  const {wiki, kept} = c, rest = h("div", {class: "engine"});
  let form;
  const draw = () => {
    const engine = engineAt(c);
    const facts = {"글을 받는 회사": `${engine.company} (${engine.country})`, "보내는 것": wiki.sent_text,
                   "그 회사가 쓰는 방법": engine.data, "비용": engine.billed
      ? `쓴 만큼 ${engine.company} API 계정에 청구됩니다. 실행 한 번에 ${dollars(wiki.cap_usd)}에 닿으면 멈춥니다.`
      : `${engine.label}에 로그인한 요금제의 사용량을 씁니다. 한도를 넘으면 계정에 사 둔 크레딧을 쓸 수 있습니다.`};
    const key = engine.billed && (!engine.key || kept.newKey);
    form = fields(c, [
      ...key ? [{id: "key", label: `${engine.label} 키`, type: "password",
                 wrong: value => /^[!-~]{8,}$/.test(value) ? "" : "API 키를 빠진 글자나 띄어쓰기 없이 붙여 넣습니다.",
                 hint: [link(KEYS[engine.id], "키 만드는 곳"), ". 키는 이 PC의 데이터 폴더에 파일로 저장합니다."]}] : [],
      ...engine.confirmed ? [] : [
        {id: "company", label: `허용하려면 회사 이름(${engine.company})을 그대로 적습니다`,
         wrong: value => value.toLowerCase() === engine.company.toLowerCase() ? "" : `${engine.company}라고 적습니다.`}]]);
    rest.replaceChildren(h("dl", null, Object.entries(facts).map(([name, value]) =>
        h("div", null, h("dt", null, name), h("dd", null, value)))),
      engine.billed && engine.key ? tick({checked: kept.newKey, onchange: event => {
        kept.newKey = event.target.checked;
        draw();
      }}, "저장된 키를 새 키로 바꾸기") : "", ...form.nodes);
    c.changed();
  };
  const row = engine => tick({type: "radio", name: "engine", checked: engine === engineAt(c),
                              disabled: Boolean(engine.locked), onchange: () => {
                                Object.assign(kept, {engine: engine.id, company: "", newKey: false});
                                draw();
                              }},
    engine.label, h("small", null, `${engine.company}, ${engine.billed ? "쓴 만큼 청구" : "로그인한 요금제 사용"}${
      engine.locked ? `. 아직 고를 수 없습니다. ${engine.locked}` : ""}`));
  const nodes = [h("div", {class: "ticks", role: "radiogroup", "aria-label": "엔진"}, wiki.engines.map(row)), rest,
    wiki.vaults.length > 1 && h("div", {class: "ticks", role: "group", "aria-label": "이 엔진을 쓸 위키"},
      wiki.vaults.map(vault => tick({checked: using(c, vault), onchange: event => {
        (kept.vaults ??= {})[vault] = event.target.checked;
        c.changed();
      }}, `${vault}에 쓰기`, h("small", null, VAULTS[vault]))))];
  draw();
  return {nodes, body() {
    const typed = form.body();
    return typed && {do: "engine", vaults: wiki.vaults.filter(vault => using(c, vault)), engine: engineAt(c).id,
                     ...typed, ...kept.newKey ? {replace: true} : {}};
  }};
}

/** Why the engine that is picked could not be used at the last try, or false. */
const unready = c => refusedOf(c.state) === engineAt(c) && c.job.reason;
const KEYS = {"claude-api": "https://platform.claude.com/keys/api-keys",
              "openai-api": "https://platform.openai.com/api-keys"};

// ---------- the tasks of the wiki

/** [name, when it runs, what it does] of the tasks that belong to the owner. */
export const TASKS = {
  "wiki-ingest": ["위키 정리", "매일 새벽 3시", "새로 보낸 글을 엔진이 읽고 위키 페이지를 씁니다."],
  "hub-sync": ["새 페이지 분류", "15분마다", "새 페이지를 알맞은 목록 페이지에 넣습니다. AI를 쓰지 않습니다."],
  "schedule-refresh": ["일정 페이지 갱신", "일요일 밤 9시", "일정을 찾아 정리하고 톡캘린더에 등록합니다."],
  "morning-brief": ["아침 브리핑", "평일 아침 6시 57분", "오늘 일정을 내 카카오톡으로 보냅니다."],
  images: ["사진 속 글 읽기", "매일 새벽 3시 45분", "대화방의 사진을 Claude에 보내 글자를 읽어 옵니다."],
};
export const OFFERED = ["wiki-ingest", "hub-sync"];
const VAULTS = {"second-brain": "메시지, 메일, 문서를 정리하는 위키", "dev-brain": "Claude Code 작업을 정리하는 위키"};
const STATES = {absent: "새로 만듦", stale: "새 판으로 바꿈", modified: "설치한 뒤에 고친 파일", foreign: "llm-wiki가 만들지 않은 파일"};
/** What the owner ticked here, else what is so: another window may have chosen more meanwhile. */
const ticked = (c, app) => c.kept.apps?.[app] ?? c.state.apps[app]?.chosen ?? false;
/** Whether files that somebody changed keep all of them from being installed. */
const stuck = c => c.wiki.skills.blocked.length > 0;

// ----------

export const CARDS = {
  programs: {
    step: "필요한 프로그램", mine: true,
    title: c => lacking(c.state).length ? `프로그램 ${lacking(c.state).length}개를 설치합니다`
      : PLACE[c.state.folder.problem] ?? "필요한 프로그램이 모두 있습니다",
    text: c => [lacking(c.state).length ? "글을 모으고 위키를 만들 때 쓰는 프로그램입니다. 설치 페이지에서 직접 설치하고 여기로 돌아와 ‘다시 "
      + "확인’을 누릅니다." : c.state.folder.text],
    form: c => ({nodes: programs(c.state.programs)}),
    done: c => c.state.programs.some(row => row.state !== "ok")
      ? ["글을 모으는 데 필요한 것은 모두 있습니다. 아래 프로그램은 위키를 만들 때 필요하니 나중에 설치해도 됩니다."] : [],
    press: () => "다시 확인", body: () => AGAIN},

  apps: {
    step: "모을 앱",
    title: () => "어떤 앱의 글을 모을까요?",
    text: () => [`고른 앱을 하나씩 차례로 설정합니다. 모은 글은 ${FOLDER} 폴더에만 저장하고, 여기서는 아직 아무것도 가져오지 않습니다. `
      + "나중에 다시 고를 수 있습니다."],
    form(c) {
      const list = Object.keys(WHAT).filter(app => !c.state.apps[app]?.unsupported);
      const none = Object.keys(WHAT).filter(app => c.state.apps[app]?.unsupported);
      return {nodes: [h("div", {class: "ticks", role: "group", "aria-label": "모을 앱"}, list.map(app =>
        tick({checked: ticked(c, app), onchange: event => {
          (c.kept.apps ??= {})[app] = event.target.checked;
          c.changed();
        }}, nameOf(app), h("small", null, WHAT[app])))),
        none.length > 0 && h("p", {class: "hint"}, `${names(none)}: Mac에서는 모을 수 없습니다. Windows에서만 지원합니다.`),
        list.some(app => c.state.apps[app]?.configured) && h("p", {class: "hint"},
          "이미 모으고 있는 앱의 선택을 지워도 모은 글과 예약은 그대로 남습니다. 이 화면에서만 빠집니다.")],
              body: () => ({do: "choose", apps: list.filter(app => ticked(c, app))})};
    },
    after: c => { c.kept.apps = {}; },
    always: true, press: () => "고른 앱 설정하기", ready: c => Object.keys(WHAT).some(app => ticked(c, app))},

  folder: {
    step: "데이터 폴더",
    mine: true,
    title: c => ({acl: "데이터 폴더를 나만 볼 수 있게 합니다", locked: "모아 둔 자료를 이 계정에서 열 수 있게 합니다",
                  search: `${MAC ? "Spotlight" : "Windows 검색"}에서 데이터 폴더를 뺍니다`})[c.state.folder.problem]
      ?? "데이터 폴더를 확인합니다",
    text: c => [{
      locked: MAC ? "지금 계정에는 데이터 폴더를 열 권한이 없습니다. 폴더의 권한을 지금 계정에 맞게 새로 정합니다. 폴더 안의 파일은 지우지 않습니다."
        : "데이터 폴더는 전에 쓰던 Windows 계정이 만든 것이라 지금 계정에는 아직 열 권한이 없습니다. Windows를 다시 설치했거나 폴더를 다른 "
        + "PC에서 복사해 오면 이렇게 됩니다. 폴더의 권한을 지금 계정에 맞게 새로 정합니다. 폴더 안의 파일은 지우지 않습니다.",
      acl: "모은 글이 든 폴더를 이 PC의 다른 계정이 열 수 있거나, 폴더의 권한이 수집이 요구하는 것과 다릅니다. 폴더의 권한을 새로 정합니다. "
        + "파일의 내용은 바뀌지 않습니다.",
      search: MAC ? "그대로 두면 Spotlight가 모은 글의 내용을 따로 저장하고, 수집도 시작되지 않습니다. 폴더의 이름을 Spotlight가 읽지 않는 "
        + "llm-wiki-data.noindex로 바꾸고, 원래 이름은 그 폴더를 가리키는 링크로 남깁니다."
        : "그대로 두면 Windows 검색이 모은 글의 내용을 따로 저장하고, 수집도 시작되지 않습니다. 이 설정은 직접 바꿔야 합니다.",
    }[c.state.folder.problem] ?? c.state.folder.text, unseen(c) && "데이터 폴더는 이것을 고친 뒤에 확인합니다."],
    warn: c => !rights(c) ? [] : MAC ? ["내 계정만 폴더를 열 수 있게 됩니다."]
      : ["Windows(SYSTEM), 이 PC의 관리자, 내 계정만 폴더를 열 수 있게 됩니다. 따로 허용해 둔 다른 계정과 프로그램은 모두 빠집니다.",
         locked(c.state) ? UAC[0]
           : "내 권한으로 바꿀 수 없을 때만 Windows 권한 창이 한 번 뜹니다. 그때는 ‘예’를 눌러야 바뀝니다."],
    form: c => MAC || c.state.folder.problem !== "search" ? null : {nodes: [steps(
      "‘색인 옵션 열기’를 누르고, 열린 창에서 ‘수정’을 누릅니다.",
      ["위쪽 목록에서 C 드라이브, 사용자, 내 이름 순서로 펼쳐 ", h("strong", null, "llm-wiki-data"), "의 체크를 지웁니다."],
      "‘확인’을 누르고 여기로 돌아와 ‘다시 확인’을 누릅니다.")]},
    more: c => !MAC && c.state.folder.problem === "search" ? [opener(c, "search-options", "색인 옵션 열기")] : [],
    press: c => rights(c) ? "나만 볼 수 있게 바꾸기" : "다시 확인", body: c => rights(c) ? {do: "protect"} : AGAIN,
    jobs: ["protect"], wants: unseen,
    done: () => [`${MAC ? "내 계정만 데이터 폴더를 열 수 있고 Spotlight는"
      : "Windows, 이 PC의 관리자, 내 계정만 데이터 폴더를 열 수 있고 Windows 검색은"} 읽지 않습니다. 폴더가 아직 없으면 첫 앱을 설정할 때 만듭니다.`]},

  make: {
    step: "폴더와 설정",
    title: c => `${c.name}의 글을 담을 폴더를 만듭니다`,
    text: () => [`${FOLDER} 폴더 안에 이 앱의 폴더와 설정 파일을 만듭니다. 이미 있는 것은 그대로 두고, 글은 아직 가져오지 않습니다.`],
    press: () => "만들기", body: c => ({do: "make", app: c.app}), jobs: ["make"],
    done: () => ["폴더와 설정 파일이 있습니다."]},

  moved: {
    step: "이 PC에 맞추기",
    title: c => `옮겨 온 ${c.name} 설정을 이 PC에 맞춥니다`,
    text: () => ["설정 파일에 예전 PC나 예전 사용자 이름의 폴더가 적혀 있습니다. 이 PC의 폴더로 고치고, 이 PC에 없는 것은 비웁니다. 비운 "
      + "것은 다음 단계에서 채웁니다. 모은 글은 바뀌지 않고, 고치기 전의 설정도 옆에 남겨 둡니다."],
    press: () => "이 PC에 맞추기", body: c => ({do: "moved", app: c.app}), jobs: ["moved"],
    done(c) {
      const {moved, unset} = c.job?.counts ?? {}, next = c.state.cards.find(card => card.app === c.app && open(card));
      return [moved ? `설정의 폴더 ${moved}곳을 이 PC의 것으로 고쳤습니다.` : "설정이 이 PC의 폴더를 가리킵니다.",
              unset > 0 && `이 PC에 없는 ${unset}곳은 비웠습니다.${next ? ` ‘${stepOf(next)}’ 단계에서 채웁니다.` : ""}`,
              c.app === "kakaotalk" && "카카오톡의 열쇠는 이 PC에서 다시 찾아야 할 수 있습니다."];
    }},

  yours: {
    step: c => SIGNIN[c.app] ? "로그인" : "앱 준비", mine: true,
    title: c => need(c)?.title ?? `${c.name} 준비를 확인합니다`,
    text: c => need(c)?.text ?? ["가져올 내용이 이 PC에 있는지 확인합니다. 바뀌는 것은 없습니다."],
    form(c) {
      const {list, after = [], fields: made} = need(c) ?? {}, form = made && fields(c, made(c));
      return {nodes: [list && steps(...list), form?.nodes, after.map(part =>
        typeof part === "string" ? h("p", {class: "hint"}, part) : part)],
              body() {
                if (!form) return {do: "look", app: c.app};
                const typed = form.body();
                return typed && {do: c.app, ...typed, ...held(c) ? {replace: true} : {}};
              }};
    },
    more: c => need(c)?.more?.(c) ?? [],
    press: c => need(c)?.press ?? "확인",
    ask: c => held(c) && ["저장된 로그인이 이미 있습니다. 새로 적은 것으로 바꿀까요?", "바꾸기"],
    jobs: ["look", "gmail", "mattermost"],
    done: c => [SIGNIN[c.app] ? `${c.name}에 로그인되어 있습니다.` : `${c.name}의 내용을 읽을 준비가 되었습니다.`],
    again: c => SIGNIN[c.app] && "로그인 정보 바꾸기"},

  key: {
    step: "카카오톡 열쇠", mine: true,
    title: c => c.info.need === "library" ? "카카오톡 대화를 여는 도구를 설치합니다" : "카카오톡 대화를 여는 열쇠를 찾습니다",
    text: c => c.info.need === "library"
      ? ["카카오톡은 대화를 암호로 잠가 저장합니다. 그것을 풀 때 쓰는 공개 도구 pycryptodome을 인터넷(pypi.org)에서 내려받아 이 PC의 "
         + "Python에 추가합니다. 다른 프로그램은 바뀌지 않습니다."]
      : ["카카오톡은 대화를 암호로 잠가 저장합니다. 카카오톡을 다시 시작하고, 켜진 카카오톡에서 그 열쇠를 찾습니다. 열쇠는 이 PC의 "
         + "데이터 폴더에만 저장합니다."],
    warn: c => c.info.need === "library" ? []
      : ["카카오톡이 꺼졌다가 다시 켜집니다. 쓰던 글과 열어 둔 대화, 주고받던 파일을 먼저 정리합니다.",
         "최대 20분이 걸립니다. 끝날 때까지 PC를 끄지 않고, 카카오톡이 로그인을 물으면 로그인합니다."],
    press: c => c.info.need === "library" ? "도구 설치" : "카카오톡을 다시 시작하고 찾기",
    ask: c => c.info.need !== "library" && [held(c) ? "카카오톡을 지금 다시 시작할까요? 새 열쇠를 찾으면 저장된 열쇠를 그것으로 바꿉니다."
      : "카카오톡을 지금 다시 시작할까요?", "다시 시작"],
    body: c => c.info.need === "library" ? {do: "library", app: c.app}
      : {do: "key", app: c.app, confirm: "restart", ...held(c) ? {replace: true} : {}},
    jobs: ["library", "key"], wants: nothing, again: () => "열쇠 다시 찾기",
    done: c => [told(c, "key") || "카카오톡 대화를 여는 열쇠가 있습니다.", "다른 PC에서 데이터를 옮겨 왔거나 카카오톡에 다시 로그인한 뒤로 새 대화가 모이지 않으면 "
      + "열쇠를 다시 찾습니다."]},

  first: {
    step: "첫 수집",
    title: c => LITTLE[c.app] ? `${c.name}에서 조금만 먼저 가져옵니다` : `${c.name} 대화를 가져옵니다`,
    text: c => [LITTLE[c.app] ? `잘 되는지 보려고 ${LITTLE[c.app]}까지만 가져와 검색할 수 있게 만듭니다. 이 PC에만 저장하고, ${
      c.name}의 내용은 바뀌지 않습니다.`
      : "이 PC에 있는 대화를 모두 읽어 검색할 수 있게 만듭니다. 대화가 많으면 오래 걸립니다. 이 PC에만 저장하고, 카카오톡의 내용은 바뀌지 "
        + "않습니다."],
    result: c => nothing(c) && !c.job?.message
      ? ["지난번에는 읽을 수 있는 대화가 하나도 없었습니다. 그 뒤로 열쇠를 다시 찾지 않았다면 먼저 다시 찾습니다."] : [],
    more: c => nothing(c) ? [h("button", {class: "btn", onclick: () => c.go("key")}, "열쇠 다시 찾기")] : [],
    press: () => "첫 수집 시작", body: c => ({do: "first", app: c.app}), jobs: ["first"], done: c => [found(c)]},

  all: {
    step: "모두 가져오기",
    title: c => `${c.name}의 나머지도 모두 가져옵니다`,
    text: c => ["처음부터 지금까지의 글을 이 PC에 저장합니다. 양에 따라 몇 분에서 몇 시간이 걸립니다. 기다리는 동안 다음 앱을 설정하거나 "
      + "창을 닫아도 됩니다.", "다 가져오면 새 글도 계속 가져오도록 설정을 켭니다. 예약은 뒤에서 따로 등록합니다.",
      ...c.app === "gmail" ? [LEFT_OUT, "Gmail은 하루에 내려받을 수 있는 양을 제한합니다. 회사용 계정은 하루 2.5GB입니다. 도중에 막히면 "
        + "다음 날 이 버튼을 다시 누릅니다. 받은 메일은 그대로 남고 이어서 받습니다."] : []],
    press: () => "모두 가져오기", body: c => ({do: "all", app: c.app}), jobs: ["all"], done: c => [found(c)]},

  // ---------- of all apps

  register: {
    step: "예약 등록", mine: true,
    title: () => "새 글을 스스로 모으게 합니다",
    text: () => [`앱마다 새 글을 가져오는 일을 ${MAC ? "macOS의 launchd에 등록합니다. 내가 로그인해 있을 때 실행됩니다."
      : "Windows의 작업 스케줄러에 등록합니다. PC가 켜져 있으면 로그인하지 않아도 실행됩니다."} 등록하면 `
      + "바로 한 번씩 실행해 보고, 몇 분이 걸립니다. 이미 등록되어 있고 실행된 적이 있는 예약은 그대로 둡니다."],
    form(c) {
      c.kept.replace ??= new Set();
      const {ready = [], waiting = []} = ripe(c.state), other = strangers(c);
      const line = (app, more) => h("li", null, nameOf(app), h("small", null, more));
      return {nodes: [h("ul", {class: "files"}, ready.map(app => line(app, TASK[taskOf(c, app)]
            ?? `${c.state.apps[app].every_hours}시간마다`)),
          waiting.map(app => line(app, "앞 단계가 끝나면 여기서 다시 등록합니다"))),
        other.length > 0 && h("div", {class: "ticks", role: "group", "aria-label": "바꿀 예약"},
          h("p", null, "이미 있는 예약은 여기서 고른 것만 새로 등록합니다. 고르지 않은 것은 그대로 둡니다."),
          other.map(app => tick({checked: c.kept.replace.has(app), onchange: event =>
            c.kept.replace[event.target.checked ? "add" : "delete"](app)}, `${nameOf(app)}의 예약을 바꾸기`,
            h("small", null, unlike(c, app)))))],
              body: () => ({do: "register", replace: other.filter(app => c.kept.replace.has(app))})};
    },
    warn: () => UAC,
    press: () => "예약 등록", ready: c => Boolean(ripe(c.state).ready),
    result: c => ripe(c.state).ready ? [] : ["예약할 앱이 아직 없습니다. 앱 하나의 단계를 먼저 끝냅니다."],
    ask(c) {
      const apps = strangers(c).filter(app => c.kept.replace.has(app));
      return apps.length > 0 && [`${names(apps)}의 지금 예약을 지우고 새로 등록할까요?`, "바꾸기",
                                 ...apps.map(app => `${nameOf(app)}: ${unlike(c, app)}`)];
    },
    jobs: ["register"], skip: "나중에",
    done(c) {
      const before = chosen(c.state).filter(app => taskOf(c, app) === "current");
      return ["예약이 등록되어 있고 한 번씩 실행됐습니다.",
              before.length > 0 && `${names(before)}: 전에 등록되어 실행된 적이 있어 다시 실행하지 않았습니다.`];
    }},

  verify: {
    step: "예약 확인", mine: true,
    title: () => "예약이 잘 실행되는지 확인합니다",
    text: () => [MAC ? "등록한 예약이 있는지, 마지막 실행이 끝까지 됐는지 macOS에 물어봅니다. 바뀌는 것은 없습니다."
      : "등록한 예약이 있는지, 마지막 실행이 끝까지 됐는지 Windows에 물어봅니다. 바뀌는 것은 없습니다. 다른 계정으로 실행되는 예약이라 권한이 필요합니다."],
    warn: c => unregistered(c.state) ? [] : UAC,
    result: c => unregistered(c.state) ? ["아직 등록하지 않은 예약이 있습니다. 예약부터 등록합니다."] : [],
    go: c => unregistered(c.state) && (() => c.go("register")),
    press: c => unregistered(c.state) ? "예약 등록으로 가기" : "예약 확인", body: () => ({do: "verify"}), jobs: ["verify"],
    skip: "나중에", wants: c => quiet(c.state).length > 0,
    done: () => ["모든 예약이 마지막까지 잘 실행됐습니다."], again: () => "다시 확인하기"},

  // ---------- the wiki

  wiki: {
    step: "위키 만들기",
    title: () => "위키도 만들까요?",
    text: () => ["위키는 AI가 모은 글을 읽고 사람, 주제, 일정별로 정리한 문서 모음입니다. 검색만 쓸 때는 없어도 됩니다."],
    warn: () => ["위키를 만들면 고른 글이 AI 회사로 나갑니다. 어느 회사에 어떤 글을 보낼지는 뒤에서 고르고, 확인하기 전에는 아무것도 "
      + "보내지 않습니다."],
    always: true, press: () => "위키 만들기", body: () => ({do: "wiki", yes: true}), no: {do: "wiki", yes: false},
    skip: "나중에"},

  skills: {
    step: "정리 도구 설치",
    title: () => "위키를 정리하는 도구를 설치합니다",
    text: c => [`위키를 정리하고 찾는 스크립트와 설명서 ${count(c.wiki.skills.changes.length)}개를 내 사용자 폴더의 .claude에 넣습니다. Claude `
      + "Code에서도 이 도구를 쓸 수 있게 됩니다.",
      stuck(c) && `그 자리에 직접 고친 파일 ${count(c.wiki.skills.blocked.length)}개가 있어 아직 설치할 수 없습니다. 아래 파일을 다른 폴더로 `
        + "옮기고 ‘다시 확인’을 누릅니다."],
    form({wiki: {skills: {changes, blocked}}}) {
      const list = rows => h("ul", {class: "files"}, rows.map(({path, state}) =>
        h("li", null, path, h("small", null, STATES[state]))));
      return {nodes: [blocked.length > 0 && list(blocked),
                      h("details", null, h("summary", null, "설치할 파일 보기"), list(changes))],
              body: () => blocked.length ? AGAIN : {do: "skills", changes: changes.length}};
    },
    press: c => stuck(c) ? "다시 확인" : "설치", jobs: ["skills"], skip: "나중에",
    done: () => ["도구가 모두 설치되어 있습니다."]},

  vault: {
    step: "위키 폴더",
    title: () => "빈 위키를 만듭니다",
    text: () => [`${FOLDER} 폴더 안에 만듭니다. 글을 보내기 전까지는 비어 있습니다.`],
    form: c => ({nodes: [h("ul", {class: "files"}, c.wiki.missing.map(vault =>
      h("li", null, vault, h("small", null, VAULTS[vault]))))], body: () => ({do: "vault"})}),
    press: () => "만들기", jobs: ["vault"], skip: "나중에", done: c => [`${c.wiki.vaults.join(", ")} 폴더가 있습니다.`]},

  engine: {
    step: "엔진 고르기", mine: true,
    title: () => "어느 AI가 위키를 정리할까요?",
    text: c => [`글을 읽고 정리할 AI를 여기서는 엔진이라고 부릅니다.${
      c.wiki.tasks["wiki-ingest"] ? "" : " 고르는 것만으로는 아무것도 보내지 않습니다."}`, c.wiki.problem],
    warn: c => c.wiki.tasks["wiki-ingest"] ? [`위키 정리가 ${TASKS["wiki-ingest"][1]}로 예약되어 있습니다. 여기서 고른 엔진에 다음 ${
      TASKS["wiki-ingest"][1].replace("매일 ", "")}부터 글을 보냅니다.`] : [],
    form: engines, press: c => unready(c) ? "다시 확인" : "이 엔진 쓰기",
    ready: c => c.wiki.vaults.some(vault => using(c, vault)),
    ask(c) {
      const {label, key} = engineAt(c);
      return c.kept.newKey && key && [`저장된 ${label} 키를 새로 적은 키로 바꿀까요?`, "바꾸기",
        "지금 키는 이 PC에서 지워집니다. 다시 쓰려면 그 키를 다시 붙여 넣어야 합니다."];
    },
    after(c, {engine}) {
      Object.assign(c.kept, {engine: undefined, company: "", newKey: false});     // it is so now
      return c.wiki.engines.find(row => row.id === engine).billed ? null : {do: "signin", engine};
    },
    more: c => unready(c) === "setup" && engineAt(c).id === "claude-code"
      ? [opener(c, "claude-install", "Claude Code 설치 창 열기")] : unready(c) !== "signin" ? []
      : [opener(c, engineAt(c).id === "codex" ? "codex-signin" : "claude-signin", "로그인 창 열기")],
    result: c => engineAt(c).id === "codex" && {setup: [
      h("p", null, link("https://learn.chatgpt.com/docs/codex/cli", "Codex 설치 안내"),
        `를 열어 ${MAC ? "macOS에 설치하는 방법대로 합니다. 터미널" : "Windows에 설치하는 방법대로 합니다. PowerShell"} 창에 `,
        ...code(MAC ? "`curl -fsSL https://chatgpt.com/codex/install.sh | sh`"
          : "`powershell -ExecutionPolicy ByPass -c \"irm https://chatgpt.com/codex/install.ps1 | iex\"`"),
        "를 붙여 넣는 방법입니다. 설치가 끝나면 여기로 돌아와 ‘다시 확인’을 누릅니다.")],
      signin: ["방금 설치했다면 로그인 창이 열리지 않을 수 있습니다. 그때는 llm-wiki를 끄고 다시 실행한 뒤 이 단계를 엽니다."]}[unready(c)],
    jobs: ["signin"], about: c => [null, engineAt(c)].includes(refusedOf(c.state)), skip: "나중에", again: () => "엔진 바꾸기",
    wants: c => c.wiki.problem || c.kept.engine,
    done: c => [...c.wiki.vaults.map(vault => `${vault}: ${engineOf(c.wiki, vault)?.label ?? "아직 고르지 않음"}`),
                told(c, "signin")]},

  send: {
    step: c => `${c.name} 보내기`,
    title: c => `${c.name}의 어떤 글을 위키로 보낼까요?`,
    text: c => [`${c.app === "notion" ? "고른 문서를 위키의 원본 폴더에 파일로 적습니다. 나중에 바뀐 문서는 여기서 다시 보낼 수 있습니다."
      : "고른 글을 위키의 원본 폴더에 파일로 적습니다. 이번 달 글은 빠지고, 달이 바뀐 뒤 여기서 다시 보낼 수 있습니다."} 먼저 파일이 몇 `
      + "개인지 세어 봅니다."],
    warn: c => [`여기서 보낸 글은 다음 위키 정리 때 ${receiver(c)}에 그대로 보냅니다. 다른 사람이 쓴 글도 들어 있습니다.`],
    form: c => ({nodes: rooms(c), body() {
      const {files} = counted(c) ?? {}, count = {app: c.app, ...choice(c.kept)};
      return files === undefined ? {do: "count", ...count}
        : {do: "send", ...count, files, ...c.refused === picked(c) ? {replace: true} : {}};
    }}),
    picked, after: (c, {since, rooms}) => { c.kept.asked = JSON.stringify({since, rooms}); },
    wrong(c) {
      if (!c.kept.some) return "";                      // no room was named
      c.kept.known = undefined;                         // no button before the list was read again
      return `고른 ${kindOf(c)} 가운데 이름이 바뀌었거나 없어진 것이 있어 세거나 보내지 않았습니다. 목록을 다시 읽었습니다. 고른 것을 보고 다시 `
        + "누릅니다.";
    },
    press: c => !counted(c) ? "파일 수 세기" : counted(c).files ? `파일 ${count(counted(c).files)}개 보내기` : "이 범위로 정하기",
    ready: c => c.kept.known !== undefined && !c.kept.half && !(c.kept.some && !c.kept.rooms.size),
    result: c => counted(c) && [
      counted(c).files ? `파일 ${count(counted(c).files)}개를 보내게 됩니다. 파일이 많을수록 위키 정리에 시간과 사용량이 더 듭니다.`
        : `${c.job.message} 지금 범위를 정해 두고, 보낼 글이 생기면 여기서 보냅니다.`,
      counted(c).held > 0 && `이번 달 글 ${count(counted(c).held)}개는 빠집니다.`],
    ask(c) {
      if (!counted(c)) return false;
      const {files} = counted(c), other = c.refused === picked(c);
      const twins = c.kept.some ? [...c.kept.rooms].filter(room => alike(c, room)) : [];
      const more = [range(c), files > 0 && `다음 위키 정리 때 ${receiver(c)}에 보냅니다.`, twins.length > 0
        && `이름이 같으면 서로 다른 ${kindOf(c)}도 함께 보냅니다: ${
          twins.map(room => `${room}(${alike(c, room)}개)`).join(", ")}`, other && "전에 보낸 글은 위키에 그대로 남습니다."];
      return other ? [`전에 정한 범위와 다릅니다. 저장된 범위를 이번 것으로 바꾸${
          files ? `고 파일 ${count(files)}개를 보낼` : ""}까요?`, files ? "바꾸고 보내기" : "바꾸기", ...more]
        : files > 0 && [`${c.name}의 파일 ${count(files)}개를 위키로 보낼까요?`, "보내기", ...more];
    },
    jobs: ["count", "send"], skip: "이 앱은 보내지 않기", again: () => "다시 골라서 보내기",
    done: c => [told(c, "send") || "보낼 범위를 정해 두었습니다. 그 뒤에 모인 글은 여기서 다시 보냅니다."]},

  tasks: {
    step: "위키 예약",
    title: () => "위키 정리도 예약할까요?",
    text: c => [`${MAC ? "macOS의 launchd" : "Windows의 작업 스케줄러"}에 두 가지를 등록합니다. 내가 로그인해 있을 때만 실행되고, 관리자 `
      + "권한은 필요 없습니다.",
      c.wiki.vaults.includes("dev-brain") && "dev-brain의 정리는 예약하지 않습니다. 진행 화면에서 직접 시작합니다."],
    warn(c) {
      const engine = engineOf(c.wiki, "second-brain");
      return [`위키 정리는 매일 ${receiver(c, engine)}에 글을 보내고, 한 번에 AI를 최대 150번 부릅니다. ${engine?.billed
        ? `${engine.company} API 계정에 쓴 만큼 청구되고, 실행 한 번에 ${dollars(c.wiki.cap_usd)}에 닿으면 멈춥니다.`
        : "로그인한 요금제의 사용량을 씁니다."}`];
    },
    form: c => ({nodes: [h("ul", {class: "files"}, OFFERED.map(task => h("li", null,
      `${TASKS[task][0]}, ${TASKS[task][1]}`, h("small", null, c.wiki.tasks[task] ? "이미 등록됨" : TASKS[task][2]))))],
                 body: () => ({do: "tasks"})}),
    press: () => "예약 등록", jobs: ["tasks"], skip: "나중에",
    done: () => [`위키 정리는 ${TASKS["wiki-ingest"][1]}, 새 페이지 분류는 ${TASKS["hub-sync"][1]} 실행됩니다.`]},

  ingest: {
    step: "첫 위키 정리",
    title: () => "첫 위키 정리를 시작합니다",
    text: () => ["진행 화면에서 AI를 몇 번 부를지 정하고 예상 비용과 시간을 봅니다. 거기서 한 번 더 확인해야 시작합니다."],
    go: c => () => c.ctx.go("progress", "", c.wiki.vaults.includes("second-brain") ? "second-brain" : c.wiki.vaults[0]),
    press: () => "진행 화면으로 가기", skip: "나중에", done: () => ["위키 정리를 시작한 적이 있습니다."]},
};
