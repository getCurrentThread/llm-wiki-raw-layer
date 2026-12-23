// How far the ingest of a vault is, and its last runs: counts, times and costs of the state folder. Nothing here starts,
// stops or changes a run.
import {h} from "../dom.js";

const STATUSES = {done: "완료", oversize: "나눠 처리 중", pending: "대기", failed: "실패"};
const OUTCOMES = {ok: "성공", error: "실패", stop: "한도나 로그인 때문에 멈춤"};
const ENDS = {running: "실행 중", error: "오류로 끝남", killed: "중단됨", recovered: "중단됨 (마지막 호출은 되돌림)"};
const EVERY = 10_000;                                   // ms between two looks at a run that goes
const RUNS = 14;                                        // the server sends no more (status.RUNS)
const [SLOT, BAR, HEIGHT, LEFT] = [22, 14, 84, 44];     // of a chart, in px

function mount(root, ctx) {
  let timer, state, shown, gone = false;
  const look = async () => {
    let content, now;
    try {
      const answer = await ctx.api.get("/api/progress", {vault: ctx.vault});
      now = JSON.stringify(answer);
      ({state} = answer);
      content = screen(answer, ctx.vault);
    } catch (error) {
      content = h("div", {class: "empty"}, h("p", {class: "big"}, "진행 상황을 읽지 못했습니다"), h("p", null, error.message));
    }
    if (gone) return;
    if (!now || now !== shown) {                        // else what is scrolled or marked stays so
      root.replaceChildren(content);
      if (now) ctx.refresh().catch(() => {});           // the shell's chip and mark say the same
    }
    shown = now;
    clearTimeout(timer);
    if (state === "running" && !document.hidden) timer = setTimeout(look, EVERY);
  };
  const seen = () => document.hidden ? clearTimeout(timer) : look();
  document.addEventListener("visibilitychange", seen);
  window.addEventListener("focus", seen);               // the shell reads its chip and mark again then
  look();
  return () => {
    gone = true;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", seen);
    window.removeEventListener("focus", seen);
  };
}

function screen({state, failed, ingest, digest}, vault) {
  const held = state === "running", last = ingest.runs.at(-1)?.last ?? digest?.runs.at(-1)?.last;
  return h("div", {class: "progress"},
    h("p", {class: "now"}, h("span", {class: held ? "chip busy" : "chip"}, held ? "실행 중" : "실행 중이 아님"),
      held && (last ? `마지막 호출 ${clock(last.time)}, ${OUTCOMES[last.outcome]}, ${length(last.seconds)}, ${dollars(last.cost_usd ?? 0)}.`
        : "아직 끝난 호출이 없습니다."), held && " 10초마다 다시 읽습니다.",
      failure("소스 정리", ingest, "소스"), digest && failure("월간 요약", digest, "요약"),
      failed.filter(name => name !== vault).map(name =>
        h("a", {class: "bad", href: `#/${name}/progress`}, `${name}에 실패한 수집이 있습니다.`))),
    part("소스 정리", "소스", "파일이", ingest), digest && part("월간 요약", "요약", "작업기록이", digest));
}

/** How the last run ended, when that needs a look. */
function failure(title, {runs}, unit) {
  const run = runs.at(-1), none = run?.calls && !run.done && !run.parts && `, 끝낸 ${unit} 없음`;
  return run?.failed && h("span", {class: "bad"}, `${title}의 마지막 실행 ${clock(run.time)}, ${result(run)}${none || ""}.`);
}

function part(title, unit, origin, {statuses, parts, runs}) {
  const total = Object.values(statuses).reduce((a, b) => a + b, 0);
  return h("section", null, h("h2", null, title),
    h("div", {class: "tiles"}, Object.entries(STATUSES).map(([status, name]) =>
      h("div", {class: "card tile"}, h("span", null, h("i", {class: `key ${status}`}), name), h("strong", null, count(statuses[status]))))),
    total > 0 && whole(statuses, total),
    statuses.failed > 0 && h("p", {class: "found"}, `실패한 ${unit} ${count(statuses.failed)}개는 정해진 횟수를 모두 시도해, ${
      origin} 바뀔 때까지 다시 시도하지 않습니다.`),
    parts.files > 0 && h("p", {class: "found"}, `긴 ${unit} ${count(parts.files)}개를 ${count(parts.total)}조각으로 나눠 ${
      count(parts.done)}조각을 끝냈습니다.`),
    !runs.length ? h("p", {class: "found"}, "아직 실행 기록이 없습니다.") : [
      runs.some(run => run.calls) ? h("div", {class: "charts"},
        chart(runs, "실행별 호출", "calls", run => run.calls, count), chart(runs, "실행별 비용", "cost", run => run.cost_usd, dollars))
        : h("p", {class: "found"}, `최근 실행 ${runs.length}번에는 호출이 없었습니다.`),
      table(runs, unit)]);
}

// ---------- numbers and times

const count = n => n.toLocaleString();
const dollars = n => `$${n.toFixed(2)}`;
const clock = time => time.slice(5, 16).replace("T", " ");              // 2026-11-20T03:04:09 -> 11-20 03:04
const length = seconds => seconds < 60 ? `${seconds}초` : seconds < 3600 ? `${Math.floor(seconds / 60)}분 ${seconds % 60}초`
  : `${Math.floor(seconds / 3600)}시간 ${Math.floor(seconds % 3600 / 60)}분`;

function result(run) {
  const outcomes = Object.entries(run.outcomes).map(([outcome, n]) => `${OUTCOMES[outcome]} ${count(n)}`);
  const end = ENDS[run.end] && ENDS[run.end] + (run.error && ` (${run.error})`);
  return [end, ...outcomes].filter(Boolean).join(", ") || "호출 없음";
}

function table(runs, unit) {
  const columns = {"시각": run => clock(run.time), "결과": result, "호출": run => count(run.calls),
                   [`끝낸 ${unit}`]: run => count(run.done), "끝낸 조각": run => count(run.parts),
                   "비용": run => dollars(run.cost_usd), "걸린 시간": run => length(run.seconds),
                   "되돌린 파일": run => count(run.restored)};
  return h("div", {class: "table-scroll"}, h("table", {class: "table runs"},
    h("caption", null, `최근 실행 ${runs.length}번`),
    h("thead", null, h("tr", null, Object.keys(columns).map(name => h("th", {scope: "col"}, name)))),
    h("tbody", null, runs.toReversed().map((run, i) => h("tr", {
      class: !i && run.failed ? "bad" : run.calls || ENDS[run.end] ? null : "idle"},
      Object.values(columns).map(cell => h("td", null, cell(run))))))));
}

// ---------- drawings

/** An SVG element, as h() makes an HTML one. */
function svg(tag, props, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(props)) node.setAttribute(name, value);
  node.append(...children.flat().filter(Boolean));
  return node;
}

/** All entries as one bar, a piece per status. */
function whole(statuses, total) {
  let x = 0;
  const name = Object.entries(STATUSES).map(([status, label]) => `${label} ${count(statuses[status])}`).join(", ");
  return svg("svg", {class: "whole", role: "img", "aria-label": name}, Object.keys(STATUSES).map(status => {
    const width = statuses[status] / total * 100, from = x;
    x += width;
    return width && svg("rect", {class: status, x: `${from}%`, width: `${width}%`, height: "100%"});
  }));
}

/** One value of each run as columns, the oldest left. The table below holds every number; a column tells its own. */
function chart(runs, title, name, value, show) {
  const most = Math.max(...runs.map(value)), top = round(most), right = LEFT + runs.length * SLOT;
  const columns = runs.map((run, i) => {
    const height = Math.max(value(run) / top * HEIGHT, value(run) && 2), x = LEFT + i * SLOT;
    return svg("g", {}, svg("title", {}, `${clock(run.time)}: ${show(value(run))}`),
      svg("rect", {class: "hit", x, y: 8, width: SLOT, height: HEIGHT}),
      height > 0 && svg("path", {class: name, d: column(x + (SLOT - BAR) / 2, 8 + HEIGHT, BAR, height)}));
  });
  const text = (x, y, words, anchor) => svg("text", {x, y, "text-anchor": anchor}, words);
  return h("figure", null, h("figcaption", null, title),
    svg("svg", {width: LEFT + RUNS * SLOT + 4, height: HEIGHT + 28, role: "img", "aria-label": `${title}, 가장 큰 값 ${show(most)}`},
      svg("path", {class: "grid", d: `M${LEFT} 8.5H${right}`}), columns,
      svg("path", {class: "axis", d: `M${LEFT} ${HEIGHT + 8.5}H${right}`}),
      text(LEFT - 6, 12, show(top), "end"), text(LEFT - 6, HEIGHT + 12, "0", "end"),
      text(LEFT, HEIGHT + 24, clock(runs[0].time).slice(0, 5), "start"),
      runs.length > 3 && text(right, HEIGHT + 24, clock(runs.at(-1).time).slice(0, 5), "end")));
}

/** A column that stands on y, its two upper corners round. */
function column(x, y, width, height) {
  const r = Math.min(4, height);
  return `M${x} ${y}v${r - height}q0 ${-r} ${r} ${-r}h${width - 2 * r}q${r} 0 ${r} ${r}v${height - r}z`;
}

/** The next of 1, 2, 5, 10, 20, ... that is no less than n. */
function round(n) {
  const unit = 10 ** Math.floor(Math.log10(n || 1));
  return [1, 2, 5, 10].map(step => step * unit).find(step => step >= n);
}

export default {title: "진행", css: "views/progress.css", mount};
