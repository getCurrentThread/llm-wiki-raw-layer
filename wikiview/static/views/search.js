// Ranked search over the vault's pages: it answers while the reader types; the arrow keys choose and Enter opens.
import {h, icon, TYPES, typeIcon, typeName} from "../dom.js";

const LIMIT = 50;
const [START, END] = ["\ue010", "\ue011"];              // around a match in a snippet (find.MARK)
let type = "";                                          // the filter stays while the reader goes to a page and back

function mount(root, ctx) {
  let asked = 0, chosen = -1, rows = [], timer;
  let waits = false, enter = false;                     // the rows are not yet those of the words; Enter came before them
  const input = h("input", {type: "search", value: ctx.arg, placeholder: `${ctx.vault}에서 찾기`, "aria-label": "검색어",
                            autocomplete: "off", spellcheck: "false",
                            role: "combobox", "aria-expanded": "true", "aria-controls": "results"});
  const filters = h("div", {class: "filters", role: "group", "aria-label": "유형"});
  const count = h("p", {class: "found", role: "status"});
  const list = h("div", {class: "results", id: "results", role: "listbox", "aria-label": "찾은 페이지"});

  function drawFilters() {
    const there = new Set([...ctx.tree.values()].map(page => page.type));
    if (!there.has(type)) type = "";                    // that of another vault
    filters.replaceChildren(...["", ...Object.keys(TYPES).filter(name => there.has(name))].map(name =>
      h("button", {class: "chip", "aria-pressed": String(name === type), onclick: () => {
        type = name;
        clearTimeout(timer);
        enter = false;
        drawFilters();
        ask();
      }}, name ? [typeIcon(name, 13), typeName(name)] : "전체")));
  }

  function draw(found, title) {
    rows = found.map((row, i) => h("div", {class: "result", role: "option", id: `result-${i}`, onclick: () => open(i)},
      h("div", {class: "result-top"}, typeIcon(row.type), h("strong", null, title(row.title)),
        h("time", null, row.updated)),
      row.snippet && h("p", null, marked(bare(row.snippet))), h("small", null, `${typeName(row.type)} · ${row.path}`)));
    rows.forEach((row, i) => row.dataset.key = found[i].key);
    list.replaceChildren(...rows);
    choose(rows.length ? 0 : -1);
    const go = enter && rows.length;
    waits = enter = false;
    if (go) open(0);
  }

  function choose(i) {
    rows[chosen]?.removeAttribute("aria-selected");
    chosen = i;
    rows[i]?.setAttribute("aria-selected", "true");
    rows[i]?.scrollIntoView({block: "nearest"});
    if (rows[i]) input.setAttribute("aria-activedescendant", `result-${i}`);
    else input.removeAttribute("aria-activedescendant");
  }

  const open = i => ctx.go("wiki", rows[i].dataset.key);

  /** Until the answer is there the rows of the words before stay on the screen, but no key chooses one. */
  function wait() {
    waits = true;
    choose(-1);
  }

  function ask() {
    const query = input.value.trim(), call = ++asked;
    ctx.rename(query);                                  // back from a page comes to these results
    ctx.setTitle(query ? `검색: ${query}` : "검색");
    if (!query) {
      const recent = [...ctx.tree.values()].filter(page => page.updated && (!type || page.type === type))
        .sort((a, b) => b.updated.localeCompare(a.updated)).slice(0, 20);
      count.textContent = "최근에 고친 페이지";
      return draw(recent, title => title);
    }
    wait();
    ctx.api.get("/api/search", {vault: ctx.vault, q: query, type, limit: LIMIT}).then(answer => {
      if (call !== asked) return;
      const {total, rows: {length}} = answer, more = total > length ? `${total}개 가운데 ${length}개` : `${total}개`;
      count.textContent = !total ? "찾은 페이지가 없습니다."
        : answer.relaxed ? `모든 낱말이 있는 페이지는 없어서 일부만 있는 페이지를 찾았습니다: ${more}` : `찾은 페이지 ${more}`;
      draw(answer.rows, titleMarks(answer.normalized_query ?? query));
    }).catch(error => {
      if (call !== asked) return;
      count.textContent = error.body?.error === "query" ? `이 검색어는 읽을 수 없습니다 (${error.message})` : error.message;
      draw([], null);
    });
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(ask, 120);
    asked++;                                            // an answer that is under way is to other words
    enter = false;
    wait();
  });
  input.addEventListener("keydown", event => {
    if (event.isComposing) return;                      // Enter and the arrows belong to the Korean input first
    if (event.key === "Enter" && waits) enter = true;
    else if (event.key === "Enter" && rows[chosen]) open(chosen);
    else if (event.key === "ArrowDown") waits || choose(Math.min(chosen + 1, rows.length - 1));
    else if (event.key === "ArrowUp") waits || choose(Math.max(chosen - 1, 0));
    else return;
    event.preventDefault();
  });

  root.replaceChildren(h("div", {class: "search"},
    h("label", {class: "search-box"}, icon("M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14M16 16l5 5", 18), input),
    filters, count, list));
  drawFilters();
  ask();
  input.select();
  return () => {
    asked = -1;
    clearTimeout(timer);
  };
}

/** The text without the marks a reader need not see: [[ ]] and the page in [[page|name]], **, ` and #. */
const bare = text => text.replace(/\[\[(?:[^\]|]*\|)?|\]\]|\*\*|`|(?<!\S)#{1,6} /g, "");

const marked = snippet => snippet.split(START).flatMap((part, i) => {
  if (!i) return part;
  const [match, rest] = part.split(END);
  return [h("mark", null, match), rest];
});

/** A title comes without marks: mark the words of the query in it, those of the query as it was matched. */
function titleMarks(query) {
  const words = query.split(/[\s"()*]+/).filter(word => word && word !== "OR" && !word.startsWith("-"))
    .sort((a, b) => b.length - a.length).map(RegExp.escape);
  const found = words.length && new RegExp(`(${words.join("|")})`, "gi");
  return title => found ? title.split(found).map((part, i) => i % 2 ? h("mark", null, part) : part) : title;
}

export default {title: "검색", mount};
