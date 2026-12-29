// The setup as one question per screen, and the overview of a PC that is set up. What is done, what comes next and what
// runs is the server's to say (/api/setup): this module draws it, and keeps in memory what is being chosen. What each
// card says and asks: setup-cards.js.
//
// The address holds the card (setup/first:discord), so the shell's Back goes back one. Without one it is the card that
// is next, or the overview.
import {reopen as openAgain} from "../api.js";
import {h, icon} from "../dom.js";
import {appName as nameOf} from "./messages.js";
import {count, length} from "./runs.js";
import {AGAIN, CARDS, DONE, engineOf, LACKING, locked, MAC, OFFERED, open, OWN, programs, quiet, standing, stepOf, TASK,
        TASKS, unit, unregistered, unusable, vaultOf} from "./setup-cards.js";

const FRESH = 3000;                                     // ms for which an answer is not asked for again
// ms in which a press cannot be meant for what has just come up: nobody reacts that fast, and a question has to be read
// first, for at least the time that Windows allows between the two clicks of a double click
const SOON = 300, READ = 500;
const GROUPS = [["준비", ["programs", "apps", "folder"]], ["자동 수집", ["register", "verify"]],
                ["위키", ["wiki", "skills", "vault", "engine", "send", "tasks", "ingest"]]];
/** What of an app that runs can be done afresh: the words of the button, and the card. */
const AFRESH = {gmail: ["로그인 바꾸기", "yours"], mattermost: ["로그인 바꾸기", "yours"], kakaotalk: ["열쇠 다시 찾기", "key"]};
const WAITS = "확인하는 중";
const REFUSED = "적은 내용을 받을 수 없습니다. 빠지거나 잘못 적은 글자가 없는지 보고 다시 누릅니다.";

let known = null, read = -Infinity;                     // the newest answer of /api/setup, and when it came
const memory = {};                                      // {address of a card: what is chosen or typed on it}

const address = ({card, app}) => app ? `${card}:${app}` : card;
const same = (a, b) => a?.card === b?.card && (a?.app ?? null) === (b?.app ?? null);
const paragraphs = all => all.filter(Boolean).map(part => typeof part === "string" ? h("p", null, part) : part);

function mount(root, ctx) {
  let state = known, at, gone = false, asked = 0, timer, problem = "";       // at: a card, or null for the overview
  let busy = "";                                        // what the card waits for: a "look" that was pressed, a "press"
  // Of the card on the screen, all of it gone when another one takes its place: what its functions are given
  // (setup-cards.js), and ran (the `what` of the job that was started here), asking (the question that stands there),
  // reopened, note (what was said to the last press), looked (when "다시 확인" found nothing new).
  let c = {}, card, form;
  let parts = {}, shown = {}, drawn = -Infinity;        // the pieces, what each was drawn from, and when the last was
  const box = h("div", {class: "setup"});
  root.replaceChildren(box);

  // ---------- what is so

  /** Only the answer to the newest request counts: a press outdates every look that is on its way. */
  async function look(told = false) {
    const call = ++asked;
    clearTimeout(timer);
    if (told) {
      busy = "look";
      draw();
    }
    let got, vaults = [], wrong = "";
    try {
      got = await ctx.api.get("/api/setup");
      if (!ctx.vault) ({vaults} = await ctx.api.get("/api/vaults"));
    } catch (error) {
      wrong = `확인하지 못했습니다. ${error.message}`;
    }
    if (gone || call !== asked) return;
    if (vaults.length) return location.reload();        // the first wiki: the shell starts with it
    if (got) {
      known = state = got;
      read = performance.now();
    }
    problem = wrong;
    busy = "";
    c.looked = told && got ? new Date().toLocaleTimeString("ko") : "";
    draw();
    if (told && at && unfocused()) turn().focus({preventScroll: true});
    poll();
  }

  const jobOf = ({card: name, app}) => {
    const job = state.jobs?.[app ?? "pc"];
    return CARDS[name].jobs?.includes(job?.what) ? job : null;
  };
  const running = ref => jobOf(ref)?.state === "running";
  const stateOf = ref => state.cards.find(row => same(row, ref))?.state ?? "later";

  function poll() {
    clearTimeout(timer);
    const going = Object.keys(state?.jobs ?? {}).filter(key => state.jobs[key].state === "running");
    if (gone || document.hidden || !going.length) return;
    timer = setTimeout(async () => {
      const call = asked;
      try {
        const {jobs} = await ctx.api.get("/api/setup/jobs");
        if (gone || call !== asked) return;
        state.jobs = jobs;
        problem = "";
      } catch (error) {
        if (gone || call !== asked) return;
        problem = error.status === 0 ? `llm-wiki가 답하지 않아 진행을 볼 수 없습니다. 시작한 작업은 계속됩니다. ${openAgain()}`
          : `진행을 읽지 못했습니다. ${error.message}`;
      }
      if (going.some(key => state.jobs[key]?.state !== "running")) return look();
      draw();
      poll();
    }, 1000);
  }

  // ---------- from card to card

  const to = ref => ctx.go("setup", ref ? address(ref) : "overview");
  const occupied = app => state.jobs?.[app ?? "pc"]?.state === "running";
  const shared = card => ["register", "verify"].includes(card);
  /** The card to go on with after `ref`: one that has to wait, for a job or for an app, is passed over. */
  const next = ref => [state.now, ...state.cards].find(row => row && !same(row, ref) && open({state: stateOf(row)})
    && !occupied(row.app) && !(shared(row.card) && !standing(state, row.card).length));

  /** Whether this PC has the card. `moved` is no card any more once it is done, and stays while it is looked at. */
  function there(ref) {
    if (state.cards.some(row => same(row, ref))) return true;
    const i = ref.card === "moved" ? state.cards.findIndex(row => row.card === "yours" && row.app === ref.app) : -1;
    if (i >= 0) state.cards.splice(i, 0, {...ref, state: "done"});
    return i >= 0;
  }

  /** The card that the address names, null for the overview. */
  function place() {
    const [card, app = null] = ctx.arg.split(":");
    return card === "overview" ? null : there({card, app}) ? {card, app} : state.now;
  }

  /** A press. Until its answer nothing on the card moves, and nothing on it or under it can be pressed. */
  async function send(body) {
    const sent = ctx.api.post("/api/setup", body), {do: what} = body, mine = c;
    const secrets = root.querySelectorAll(".once");
    for (const field of secrets) {                      // it is on its way: nothing here needs it
      field.value = "";
      field.replaceWith(field.cloneNode());
    }
    asked++;
    clearTimeout(timer);
    busy = "press";
    read = -Infinity;
    draw();
    let started, refused;
    try {
      ({started} = await sent);
    } catch (error) {
      refused = error;
    }
    if (gone) return;
    c.asking = c.note = "";
    const then = !refused && card.after?.(c, body);
    if (then && !started) return send(then);
    if (started) {
      const job = {what, app: at.app, state: "running", step: "시작하는 중입니다.", seconds: 0};
      state.jobs = {...state.jobs, [at.app ?? "pc"]: job};
      c.ran = what;
      busy = "";
      c.refused = false;
      c.reopened &&= what === "count";                  // it finishes nothing
      draw();
      parts.job?.focus();
      return poll();
    }
    await look();
    if (gone) return;
    if (refused?.body?.error === "locked" && locked(state)) {
      at = {card: "folder", app: null};                 // what was pressed waits for this card
      c = {note: "방금 누른 것은 하지 않았습니다. 데이터 폴더를 열 권한이 먼저 있어야 합니다."};
      ctx.rename(address(at));
      draw();
      return parts.title.focus();
    }
    if (c !== mine) return refused && ctx.toast(refused.message);
    if (refused) {
      const {error} = refused.body ?? {}, choice = error === "replace" && card.picked?.(c);
      const wrong = error === "request" && card.wrong?.(c);
      if (error === "replace") c.refused = choice || true;
      if (error === "changed") c.kept.asked = null;     // what was counted is no longer so
      if (choice) return ask(true);
      c.note = wrong || (error === "request" ? REFUSED : refused.message);
      if (secrets.length || wrong) shown.card = null;   // the fields that were emptied come back, a list is read again
      draw();
      turn().focus();
    } else if (what === "unskip" || same(state.now, at)) {
      if (stateOf(at) === "skipped") c.note = "앞 단계를 건너뛰어 아직 할 수 없습니다. 건너뛴 앱의 단계부터 합니다.";
      shown.card = null;
      draw();
      parts.title.focus();
    } else to(next(at));
  }

  async function press() {
    const body = (form?.body ?? card.body)(c);
    if (body === AGAIN) return look(true);
    if (!body) return;
    if (card.ask?.(c) && !c.asking) return ask(true);
    send(body);
  }

  /** To and from the question. The focus is on no button then: a second Enter starts nothing. */
  function ask(on) {
    const words = on && card.ask(c);
    c.asking = words ? JSON.stringify(words) : "";
    drawFoot();
    (parts.foot.querySelector(".confirm") ?? turn()).focus();
  }

  async function openWindow(what) {
    try {
      await ctx.api.post("/api/setup", {do: "open", what});
      ctx.toast("창을 열었습니다. 보이지 않으면 작업 표시줄을 봅니다.");
    } catch (error) {
      ctx.toast(error.message);
    }
  }

  // ---------- drawing

  function draw() {
    if (!state) return box.replaceChildren(h("div", {class: "empty"}, problem
      ? [h("p", {class: "big"}, "설정을 읽지 못했습니다"), h("p", {role: "alert"}, problem),
         h("button", {class: "btn btn-primary", onclick: () => look()}, "다시 시도")]
      : [h("p", {class: "big"}, "어디까지 되었는지 확인하는 중입니다"), h("div", {class: "spinner"})]));
    if (state.elsewhere) return drawPrograms();
    if (at === undefined || at && !there(at)) {
      at = place();
      c = {};                                           // and with it all that was of the card before
      if (at && ctx.arg !== address(at)) ctx.rename(address(at));
    }
    if (at) drawCard();
    else drawOverview();
  }

  /** Whether a piece has to be drawn anew: what is typed, open or read out stays while nothing changed. */
  function changed(piece, ...from) {
    const now = JSON.stringify(from);
    if (now === shown[piece]) return false;
    shown[piece] = now;
    drawn = performance.now();
    return true;
  }

  function drawCard() {
    if (!parts.card) {
      parts = {where: h("div", {class: "where"}), card: h("article", {class: "card"}), under: h("footer"),
               steps: h("nav", {"aria-label": "설정 단계"})};
      box.replaceChildren(parts.where,
                          h("div", {class: "columns"}, h("div", null, parts.card, parts.under), parts.steps));
    }
    const now = stateOf(at);
    card = CARDS[at.card];
    const info = state.apps[at.app] ?? {}, kept = memory[address(at)] ??= {};
    // one object as long as the card is there: its form keeps it
    Object.assign(c, {ctx, state, app: at.app, name: nameOf(at.app), info, wiki: state.wiki, job: jobOf(at),
                      kept, open: openWindow, changed: edited, loaded: drawFoot, go: card => to({card, app: at.app})});
    const skipped = now === "skipped" && !c.reopened;
    const over = now === "done" && !card.always && !c.reopened && !failed() && !running(at)
      && (c.ran || !card.wants?.(c));
    const face = running(at) ? "runs" : skipped ? "skipped" : over ? "done" : "open";
    drawSteps();
    if (changed("card", face, now, at, at.app ? info : state.apps, state.programs, state.folder, state.wiki)) {
      const inside = parts.card.contains(document.activeElement);
      form = face === "open" ? card.form?.(c) : null;
      parts.title = h("h2", {tabindex: "-1"}, card.title(c));
      parts.fields = h("fieldset", null, form?.nodes);
      parts.foot = h("fieldset", {class: "foot"});
      const says = face === "done" ? card.done(c) : face === "skipped" ? ["건너뛴 단계입니다."] : card.text(c);
      parts.card.replaceChildren(...[face === "done" && h("p", {class: "over"}, icon(DONE), "끝난 단계"), parts.title,
        ...paragraphs(says), at.card === "programs" && face === "done" && programs(state.programs), parts.fields,
        face === "open" && notes(card.warn?.(c) ?? []), parts.foot].flat(Infinity).filter(Boolean));
      parts.face = face;
      shown.foot = null;
      drawFoot();
      if (inside || unfocused()) focus(face);
    } else drawFoot();
  }

  const unfocused = () => [document.body, root].includes(document.activeElement);
  /** Whether the last job of the card ended badly, and that is about what is chosen on it now. */
  const failed = () => ["failed", "stopped"].includes(c.job?.state) && (card.about?.(c) ?? true);

  /** The owner has chosen something else on the card: what was said to the last press is over. What moves by that was
   *  read before. */
  function edited() {
    const before = drawn;
    c.note = "";
    drawFoot();
    drawn = before;
  }

  /** What is to be done now: the secret, to be typed again, or the button. */
  const turn = () => parts.fields.querySelector("[type=password]") ?? parts.foot.querySelector(".btn-primary:enabled")
    ?? parts.title;

  /** After a job what goes on, else the question: it is read first, and the first Tab is its first field. */
  const focus = face => ((c.ran || c.looked) && face !== "runs" ? turn() : parts.title)
    .focus({preventScroll: face !== "runs"});

  function drawFoot() {
    if (!parts.foot) return;
    const {face} = parts, {job} = c, label = face === "open" && card.press(c), says = card.result?.(c) || [];
    // a question holds for what it says: it closes when what is chosen, or what is so by now, makes another one of it
    const words = c.asking && face === "open" && card.ask?.(c), over = c.asking && JSON.stringify(words) !== c.asking;
    if (over) c.asking = "";
    parts.fields.disabled = Boolean(c.asking || busy);
    parts.foot.disabled = Boolean(busy);
    if (face === "runs") {
      if (!parts.job?.isConnected) {
        parts.job = h("div", {class: "job", tabindex: "-1"}, h("div", {class: "spinner"}),
                      h("div", null, h("strong", {role: "status"}), h("small")));
        parts.lost = h("p", {class: "bad", role: "alert"});
        parts.foot.replaceChildren(parts.job, parts.lost, h("p", {class: "hint"}, "창을 닫아도 계속 실행됩니다."));
      }
      if (parts.lost.textContent !== problem) parts.lost.textContent = problem;
      const [step, time] = parts.job.lastChild.children;
      if (step.textContent !== job.step) step.textContent = job.step;
      time.textContent = `${length(job.seconds ?? 0)} 지남`;
      return;
    }
    const wait = label && occupied(at.app), ready = !wait && (card.ready?.(c) ?? true);
    const more = face === "open" ? card.more?.(c) ?? [] : [], bad = c.note || problem || failed() && job.message;
    if (!changed("foot", face, job, label, ready, says, c.asking, bad, busy, c.looked, wait, more.length)) return;
    const good = !bad && !says.length && face === "open" && c.ran && job?.state === "done" && job.message;
    // a card of all apps stays open while one is on its way to it: the others go on
    const through = stateOf(at) === "done" || shared(at.card) && c.ran && job?.state === "done";
    const forward = !same(state.now, at) && through && next(at);
    const go = (words, onclick, kind = "btn btn-primary", off = false) =>
      h("button", {class: kind, onclick, disabled: off}, words);
    parts.foot.replaceChildren(...[
      bad && h("p", {class: "bad", role: "alert"}, bad), good && h("p", {class: "well", role: "status"}, good),
      c.looked && !bad && face === "open"
        && h("p", {class: "hint", role: "status"}, `${c.looked}에 다시 확인했습니다. 아직 끝나지 않았습니다.`),
      ...paragraphs(says),
      wait && h("p", {class: "hint"}, "지금 실행 중인 작업이 끝나면 누를 수 있습니다."),
      c.asking ? question(words) : h("div", {class: "buttons"},
        face === "skipped" ? go("이 단계 하기", () => send({do: "unskip", ...at}))
          : face === "done" ? [go(next(at) ? "다음" : "전체 보기", () => to(next(at))),
                               card.again?.(c) && go(card.again(c), reopen, "btn")]
            : [more, go(busy ? WAITS : label, card.go?.(c) || press, "btn btn-primary", !ready),
               forward && !card.always && go("다음", () => to(forward), "btn")]),
    ].flat(Infinity).filter(Boolean));
    if (over && unfocused()) turn().focus({preventScroll: true});
  }

  function reopen() {
    c.reopened = true;
    c.ran = null;
    draw();
    parts.title.focus();
  }

  function question([words, yes, ...more]) {
    return h("div", {class: "confirm", role: "group", tabindex: "-1", "aria-labelledby": "setup-asked",
                     "aria-describedby": "setup-told"},
      h("p", {id: "setup-asked"}, words), h("div", {id: "setup-told"}, paragraphs(more)),
      h("button", {class: "btn btn-primary", onclick: press}, busy ? WAITS : yes),
      h("button", {class: "btn", onclick: () => ask(false)}, "취소"));
  }

  function drawSteps() {
    const groups = grouped(state), {name, rows} = groups.find(group => group.rows.some(row => same(row, at)));
    const i = state.cards.findIndex(row => same(row, at)), off = Boolean(busy);
    if (!changed("steps", state.cards, at, state.cards.map(running), busy)) return;
    parts.where.replaceChildren(
      h("p", null, h("strong", null, name), `, ${rows.length}단계 중 ${rows.findIndex(row => same(row, at)) + 1}단계`),
      Object.values(state.apps).some(app => app.chosen || app.configured)
        && h("button", {class: "btn small", onclick: () => to(null)}, "전체 보기") || "",
      h("div", {class: "bar", "aria-hidden": "true"}, rows.map(row =>
        h("i", {class: same(row, at) ? "now" : row.state === "done" ? "done" : null}))));
    const mark = row => running(row) ? h("span", {class: "spinner"}) : stateOf(row) === "done" ? icon(DONE, 15)
      : h("span", {class: "dot"});
    parts.steps.replaceChildren(...groups.map(group => {
      const over = group.rows.filter(row => !open(row)).length, inside = group.name === name;
      return h("section", {class: inside ? "open" : null},
        h("button", {class: "group", onclick: () => to(group.rows.find(open) ?? group.rows[0])}, group.name,
          h("small", null, over < group.rows.length ? `${over}/${group.rows.length}`
            : group.rows.at(-1).state === "skipped" ? "건너뜀" : [icon(DONE, 13), h("span", {class: "unseen"}, "끝남")])),
        inside && h("ol", null, group.rows.map(row => {
          const {mine} = CARDS[row.card], reach = stateOf(row) !== "later" || running(row);
          const label = [mark(row), h("span", null, stepOf(row)), mine && open(row) && h("small", null, "직접"),
                         stateOf(row) === "skipped" && h("small", null, "건너뜀"),
                         stateOf(row) === "done" && h("span", {class: "unseen"}, "끝남")];
          return h("li", {class: stateOf(row), "aria-current": same(row, at) ? "step" : null},
                   reach && !same(row, at) ? h("button", {onclick: () => to(row)}, label) : h("div", null, label));
        })));
    }));
    const {skip = OWN.includes(at.card) && "이 앱 건너뛰기", no} = CARDS[at.card];
    parts.under.replaceChildren(
      h("button", {class: "btn", disabled: off || i < 1, onclick: () => to(state.cards[i - 1])}, "이전"),
      skip && open({state: stateOf(at)}) && !running(at)
        ? h("button", {class: "btn", disabled: off, onclick: () => send(no ?? {do: "skip", ...at})}, skip) : "",
      running(at) && next(at)
        ? h("button", {class: "btn", disabled: off, onclick: () => to(next(at))}, "기다리는 동안 다음 단계 하기") : "",
      h("p", {class: "hint"}, "언제 닫아도 됩니다. 다시 열면 이어서 합니다."));
  }

  function drawPrograms() {
    if (!changed("card", state)) return;
    box.replaceChildren(h("article", {class: "card"}, h("h2", null, "여기서는 설정할 수 없습니다"),
      h("p", null, "이 창은 프로젝트의 데이터 폴더가 아닌 다른 폴더를 보여 주고 있습니다. 설정하려면 llm-wiki를 옵션 없이 다시 실행합니다. "
        + "여기서는 이 PC에 필요한 프로그램이 있는지만 확인합니다."),
      programs(state.programs).filter(Boolean),
      h("div", {class: "buttons"}, h("button", {class: "btn", onclick: () => look()}, "다시 확인"))));
  }

  // ---------- the overview

  function drawOverview() {
    const {apps, wiki, cards} = state, going = Object.values(state.jobs ?? {}).filter(job => job.state === "running");
    if (!changed("card", {...state, jobs: null}, going.map(job => [job.app, job.what]), problem)) return;
    const first = next(null), silent = quiet(state), tasks = {card: unregistered(state) ? "register" : "verify"};
    /** The way to a card, none to one that this PC does not have. */
    const button = (words, ref, kind = "btn") =>
      cards.some(row => same(row, ref)) && h("button", {class: kind, onclick: () => to(ref)}, words);
    const cardOf = job => ({card: Object.keys(CARDS).find(name => CARDS[name].jobs?.includes(job.what)), app: job.app});
    const shut = locked(state);
    const title = h("h2", {tabindex: "-1"}, shut ? "모아 둔 자료는 그대로 있습니다" : first ? "아직 끝나지 않은 단계가 있습니다"
      : going.length ? "실행 중인 작업이 있습니다" : "설정이 모두 끝났습니다");
    const pc = going.find(job => !job.app), late = cards.filter(row => row.state === "skipped" && !row.app);
    box.replaceChildren(...[
      h("article", {class: "card"}, title, problem && h("p", {class: "bad", role: "alert"}, problem),
        shut && h("p", null, `이 ${MAC ? "" : "Windows "}계정에 아직 데이터 폴더를 열 권한이 없습니다. `
          + "그래서 모아 둔 글과 위키가 여기에 보이지 않습니다. 권한을 받으면 "
          + "다시 보입니다."),
        pc && h("p", null, `‘${stepOf(cardOf(pc))}’ 단계를 실행하고 있습니다.`),
        first ? h("p", null, `다음은 ${first.app ? `${nameOf(first.app)}의 ` : ""}‘${stepOf(first)}’ 단계입니다.`)
          : !going.length && h("p", null, "앱을 더하거나 고른 것을 바꿀 때 이 화면을 다시 엽니다."),
        silent.length > 0 && notes([`${silent.map(app => `${nameOf(app)}의 예약이 ${apps[app].quiet_days}일`).join(", ")} `
          + `동안 실행되지 않았습니다. ${MAC ? "macOS" : "Windows"}를 다시 설치했거나 PC를 옮겼다면 예약이 사라졌을 수 있습니다.`]),
        state.folder.problem === "owner" && notes([state.folder.text]),         // nothing waits for that
        late.length > 0 && h("div", {class: "buttons"}, h("span", {class: "hint"}, "미뤄 둔 단계"),
          late.map(row => button(stepOf(row), row, "btn small"))),
        h("div", {class: "buttons"}, first && button("이어서 설정", first, "btn btn-primary"),
          pc && button("진행 보기", cardOf(pc)),
          silent.length > 0 && !same(first, tasks) && button(stepOf(tasks), tasks, first ? "btn" : "btn btn-primary"))),
      !shut && h("section", null, h("h2", null, "앱"),
        Object.keys(apps).filter(app => apps[app].chosen || apps[app].configured).map(app => appRow(app)),
        h("div", {class: "buttons"}, button("앱 추가", {card: "apps"}))),
      !shut && wiki && h("section", null, h("h2", null, "위키"), wiki.vaults.length
        ? wiki.vaults.map(vault => row(vault, wiki.problem || `엔진: ${engineOf(wiki, vault)?.label ?? "아직 고르지 않음"}${
              unusable(state, vault) ? ". 마지막으로 확인했을 때 쓸 수 없었습니다. ‘엔진 바꾸기’에서 다시 확인합니다." : ""}`,
            h("button", {class: "btn small", onclick: () => ctx.go("wiki", "", vault)}, "위키 열기"),
            button("엔진 바꾸기", {card: "engine"}, "btn small")))
        : [h("p", null, "아직 만들지 않았습니다. 검색만 쓸 때는 없어도 됩니다."),
           h("div", {class: "buttons"}, button("위키 만들기", {card: "wiki"}))]),
      !shut && wiki?.vaults.length > 0 && h("section", null, h("h2", null, "위키의 예약"),
        Object.entries(TASKS).map(([task, [name, when, what]]) => {
          const there = wiki.tasks[task];
          const enter = !there && OFFERED.includes(task) && button("등록", {card: "tasks"}, "btn small");
          return row(name, [`${when}. ${what}`, !there && !enter && " 이 화면에서는 등록하지 않습니다."],
                     h("span", {class: there ? "chip on" : "chip"}, there ? "등록됨" : "없음"), enter);
        })),
      h("section", null, h("h2", null, "프로그램"), h("p", null, state.programs.map(row =>
        `${row.name} ${LACKING[row.state] ?? row.version}`).join(", ")),
        h("div", {class: "buttons"}, button("프로그램 확인", {card: "programs"}))),
    ].filter(Boolean));
    if ([document.body, root].includes(document.activeElement)) title.focus({preventScroll: true});

    function appRow(app) {
      const info = apps[app], own = cards.filter(row => row.app === app && OWN.includes(row.card));
      const todo = own.find(open), back = own.find(row => row.state === "skipped");
      const job = going.find(job => job.app === app);
      const [chip, kind, more] = job ? ["실행 중", "", `‘${stepOf(cardOf(job))}’ 단계를 실행하고 있습니다.`]
        : !info.chosen ? ["빠짐", "", "여기서 고르지 않은 앱입니다. 모은 글과 예약은 그대로 있습니다."]
        : info.step === "9" && info.unfinished ? ["켜짐", "on", "수집 중이거나 중간에 멈췄습니다."]
        : info.step === "9" ? ["확인 필요", "bad", "마지막 수집이 오류로 끝났거나 설정을 읽지 못했습니다."]
        : back ? ["건너뜀", "", "이 앱의 설정을 건너뛰었습니다."]
        : todo ? ["설정 중", "", [`다음은 ‘${stepOf(todo)}’ 단계입니다.`, CARDS[todo.card].mine && " 직접 할 일이 있습니다."]]
        : TASK[info.task] ? ["확인 필요", "bad", `${TASK[info.task]}.`]
        : silent.includes(app) ? ["멈춤", "bad", `${info.quiet_days}일 동안 실행되지 않았습니다.`]
        : info.at === "register" ? ["예약 전", "", "예약을 등록하면 스스로 모읍니다."]
        : ["켜짐", "on", ""];
      const facts = [info.total > 0 && `${unit(app)} ${count(info.total)}개`,
                     info.last_run && `마지막 실행 ${when(info.last_run)}`].filter(Boolean).join(", ");
      const small = (words, ref) => button(words, ref, "btn small"), [word, card] = AFRESH[app] ?? [];
      const ask = info.step === "9" && !info.unfinished && info.why;
      return row(nameOf(app), [facts, facts && more && ". ", more, ask && h("details", null,
          h("summary", null, "Claude Code에 물어볼 때 보여 줄 내용"), h("code", null, `llm.md ${app}: ${ask}`))],
        h("span", {class: `chip ${kind}`}, chip),
        job ? small("진행 보기", cardOf(job)) : back ? small("다시 하기", back) : todo && small("이어서 설정", todo),
        info.chosen && [word && !todo && !back && small(word, {card, app}),
                        wiki?.vaults.includes(vaultOf(app)) && info.total > 0
                          && small(info.sent ? "위키로 더 보내기" : "위키로 보내기", {card: "send", app})]);
    }
  }

  // ---------- start

  function seen() {
    if (document.hidden) clearTimeout(timer);
    else if (!busy) performance.now() - read > FRESH ? look() : poll();
  }
  document.addEventListener("visibilitychange", seen);
  window.addEventListener("focus", seen);               // back from an installer or a page of Google
  // A press is for what was there before it. So the second click of a double click is none, for something else may be
  // under the pointer by then, nor is one right after something has come up, and a held key is one.
  box.addEventListener("click", event => {
    if (event.detail < 2 && performance.now() - drawn > (c.asking ? READ : SOON)) return;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  box.addEventListener("keydown", event => {
    if (event.key !== "Enter") return;
    if (event.repeat) event.preventDefault();
    else if (!event.isComposing && event.target.matches(".field input"))
      parts.foot.querySelector(".btn-primary:enabled")?.click();
  });
  draw();
  seen();
  return () => {
    gone = true;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", seen);
    window.removeEventListener("focus", seen);
  };
}

const notes = all => all.length ? h("ul", {class: "warn"}, all.map(note => h("li", null, note))) : null;

const row = (name, more, ...buttons) => h("div", {class: "line"},
  h("div", null, h("strong", null, name), h("div", null, more)), h("div", {class: "buttons"}, buttons));

/** The cards as [{name, rows}]: of the preparation, of each app, of the tasks and of the wiki. */
function grouped({cards}) {
  const [before, ...after] = GROUPS.map(([name, all]) => ({name, rows: cards.filter(row => all.includes(row.card))}));
  const apps = Object.entries(Object.groupBy(cards.filter(row => OWN.includes(row.card)), row => row.app));
  return [before, ...apps.map(([app, rows]) => ({name: nameOf(app), rows})), ...after]
    .filter(group => group.rows.length);
}

const when = time => new Date(time).toLocaleString("ko", {month: "long", day: "numeric", hour: "numeric",
                                                         minute: "2-digit"});

export default {title: "설정", css: "views/setup.css", mount};
