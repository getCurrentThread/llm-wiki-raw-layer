// The raw sources: on the left a tree of them, on the right the days of one source and the text of one day.
import {h, icon, typeIcon} from "../dom.js";

const LIST_AGE = 60_000;                // ms a list is good for: only a `collect` makes sources
const HASH = / \([0-9a-f]{8}\)$/;       // what `collect` puts behind a label, to tell two rooms of one name apart
const STAMP = /^- (\d\d:\d\d) ?/;       // how it begins a message; the other lines of one stand two spaces in
const BACK = "M15 5l-7 7 7 7", ON = "M9 5l7 7-7 7";

// The app mounts the view anew for every address, and each day has one. So the tree lives here, with what is unfolded,
// filtered and scrolled, and so does the control that led to the address: it gets the focus back.
let tree = null, pressed = "";

function mount(root, ctx) {
  const [name, day] = ctx.arg.split("|");
  const here = {gone: false, control: pressed}, pane = h("section", {class: "src-pane", "aria-label": "출처의 글"});
  pressed = "";
  if (tree?.vault !== ctx.vault) tree = makeTree(ctx.vault);
  root.append(h("div", {class: "src"}, h("div", {class: "src-columns"}, tree.node, pane)));
  tree.show(ctx, name, here.control === "file");
  if (name) open(pane, ctx, name, day, here);
  else pane.append(h("p", {class: "empty"}, "왼쪽에서 출처를 고르면 날짜별로 글을 보여 줍니다."));
  tree.refresh(here).catch(error => here.gone || ctx.toast(error.message));
  return () => {
    here.gone = true;
    tree.leave();
  };
}

function go(ctx, control, name, day) {
  pressed = control;
  ctx.go("sources", day ? `${name}|${day}` : name);
}

/** Of the rows in a box one is in the tab order; the arrow keys go to the others, as in the tree of pages. A row is
 *  made with tabindex -1; stop() gives the open one, or else the first, its place in the order. */
function rove(box) {
  box.addEventListener("focusin", ({target}) => {
    for (const row of box.querySelectorAll("[tabindex='0']")) row.tabIndex = -1;
    target.tabIndex = 0;
  });
  box.addEventListener("keydown", event => {
    const row = event.target, fold = row.closest("details"), head = row === fold?.firstChild;
    const shown = [...box.querySelectorAll(".row")].filter(other => other.checkVisibility()), at = shown.indexOf(row);
    let to;
    if (event.key === "ArrowDown") to = shown[at + 1];
    else if (event.key === "ArrowUp") to = shown[at - 1];
    else if (event.key === (fold?.open ? "ArrowLeft" : "ArrowRight") && head) row.click();
    else if (event.key === "ArrowLeft" && fold) to = (head ? fold.parentNode.closest("details") : fold)?.firstChild;
    else return;
    event.preventDefault();
    to?.focus();
  });
}
const stop = box => (box.querySelector(".active") ?? box.querySelector(".row"))?.setAttribute("tabindex", "0");

const size = bytes => bytes < 1e6 ? `${Math.ceil(bytes / 1e3)}KB` : `${(bytes / 1e6).toFixed(1)}MB`;

// ---------- the tree: app > container > file

function makeTree(vault) {
  const filter = h("input", {type: "search", placeholder: "출처 찾기", "aria-label": "출처 찾기",
                             oninput: () => rows && draw()});
  const total = h("span", {class: "count"});
  const list = h("div", {class: "src-list"}, h("p", {class: "empty"}, "목록을 읽는 중입니다."));
  const node = h("aside", {class: "src-tree", "aria-label": "출처 목록"},
                 h("div", {class: "src-find"}, filter, total), list);
  const turned = new Set();             // the groups the reader folded or unfolded
  let ctx, rows = null, readAt = 0, current = "", top = 0;

  const label = row => row.file.replace(/\.\w+$/, "").replace(HASH, "");
  const file = (row, text, note) => h("button", {
    class: row.name === current ? "row src-file active" : "row src-file", tabindex: -1,
    "aria-current": row.name === current && "true",
    title: `${row.name}\n${row.days ? `${row.days}일, ` : ""}${size(row.size)}, 인용한 페이지 ${row.pages}개`,
    onclick: () => go(ctx, "file", row.name),
  }, h("span", {class: "name"}, text), h("span", {class: "count"}, note));
  const plain = row => file(row, label(row), row.days ? `${row.days}일` : "");

  /** A group of files, its rows made when it is first unfolded. */
  function group(key, text, files, open, make) {
    const inside = h("div", {class: "src-inside"});
    const fill = () => fold.open && !inside.firstChild && inside.append(...make());
    const fold = h("details", {
      open: filter.value.trim() !== "" || turned.has(key) === !open || files.some(row => row.name === current),
      ontoggle: fill,
    }, h("summary", {class: "row group", title: key, tabindex: -1, onclick: () => {     // it turns right after this
      if (fold.open === open) turned.add(key);
      else turned.delete(key);
    }}, icon(ON, 14), h("span", {class: "name"}, text), h("span", {class: "count"}, files.length)), inside);
    fill();
    return fold;
  }

  // A folder of one file is shown as that file: dev-brain has more than a thousand, a session each.
  const container = ([name, files]) => files.length === 1 ? file(files[0], name.replace(HASH, ""), label(files[0]))
    : group(`${files[0].app}/${name}`, name.replace(HASH, ""), files, false, () => files.map(plain));
  const app = ([name, files]) => group(name, name || "기타", files, true, () => {
    const inside = Map.groupBy(files.filter(row => row.container), row => row.container);
    return [...[...inside].sort(([a], [b]) => a.localeCompare(b, "ko")).map(container),
            ...files.filter(row => !row.container).map(plain)];
  });

  function draw() {
    const words = filter.value.normalize().toLowerCase().split(/\s+/).filter(Boolean);
    const found = rows.filter(row => words.every(word => row.name.normalize().toLowerCase().includes(word)));
    total.textContent = words.length ? `${found.length} / ${rows.length}` : rows.length;
    list.replaceChildren(...[...Map.groupBy(found, row => row.app)].map(app));
    if (!found.length) list.append(h("p", {class: "empty"}, words.length ? "찾는 출처가 없습니다." : "출처가 없습니다."));
    stop(list);
  }
  rove(list);
  const reveal = () => list.querySelector(".active")?.scrollIntoView({block: "nearest"});

  return {
    vault, node,
    /** The tree is on the screen again, and `name` the open source. */
    show(newCtx, name, focus) {
      ctx = newCtx;
      if (name !== current) {
        current = name;
        if (rows) draw();
      }
      list.scrollTop = top;
      reveal();
      if (focus) list.querySelector(".active")?.focus({preventScroll: true});
    },
    leave() {
      top = list.scrollTop;
    },
    /** Fetch the list when it is old, and again while the server gets on with the files it had no time to read. One
     *  that another program holds stays unread. */
    async refresh(here) {
      let left = Infinity;
      while (!here.gone && Date.now() - readAt > LIST_AGE) {
        const {sources} = await ctx.api.get("/api/sources", {vault}), before = left;
        left = sources.filter(row => row.days === null).length;
        const first = !rows, done = !left || left >= before, was = list.scrollTop;
        if (done) readAt = Date.now();
        if (!first && (!done || JSON.stringify(sources) === JSON.stringify(rows))) continue;   // a draw drops the focus
        rows = sources;
        draw();
        list.scrollTop = was;
        if (first) reveal();
      }
    },
  };
}

// ---------- one source

const written = (day, options) => new Date(`${day}T00:00`).toLocaleDateString("ko-KR", options);
const BEFORE = "날짜 앞의 글";           // the part "" of a source that has days too

async function open(pane, ctx, name, day, here) {
  const get = more => ctx.api.get("/api/source", {vault: ctx.vault, name, ...more});
  let source;
  try {
    source = await get({day});
  } catch (error) {
    if (!here.gone) pane.append(refusal(ctx, name, day, error));
    return;
  }
  if (here.gone) return;
  ctx.setTitle(source.title);
  const {days, pages} = source, at = days.findIndex(row => row.day === source.day);
  const step = (control, row, label, path) => h("button", {
    class: "icon-btn", "data-control": control, title: label, "aria-label": label, disabled: !row,
    onclick: () => go(ctx, control, name, row.day)}, icon(path));
  const text = h("div", {class: "src-text"});
  write(text, source.lines);
  rest(text, get, source, ctx);
  pane.append(
    h("div", {class: "src-cited"}, h("span", null, pages.length ? "인용한 페이지" : "인용한 페이지가 없습니다."),
      pages.map(page => h("button", {class: "chip", onclick: () => ctx.go("wiki", page.key)},
                          typeIcon(page.type, 13), page.title))),
    days.length === 1 && !days[0].day ? h("div", {class: "src-day", tabindex: "0"}, text) : h("div", {class: "src-days"},
      h("nav", {"aria-label": "날짜"}, days.map(row => h("button", {
        class: row === days[at] ? "row active" : "row", "aria-current": row === days[at] && "date", tabindex: -1,
        onclick: () => go(ctx, "day", name, row.day),
      }, row.day || BEFORE, row.day && h("small", null, written(row.day, {weekday: "short"})),
         h("span", {class: "count"}, `${row.lines.toLocaleString()}줄`)))),
      h("div", {class: "src-day", tabindex: "0"},
        h("header", null, step("prev", days[at - 1], "이전 날짜", BACK), step("next", days[at + 1], "다음 날짜", ON),
          h("h2", null, source.day ? written(source.day, {dateStyle: "full"}) : BEFORE)), text)));
  const list = pane.querySelector("nav"), marked = list?.querySelector(".active");
  if (list) {
    rove(list);
    stop(list);
    marked.scrollIntoView({block: "nearest"});
  }
  if (["day", "prev", "next"].includes(here.control))
    (pane.querySelector(`[data-control=${here.control}]:enabled`) ?? marked).focus();
}

/** The button after the text that fetches the lines which did not fit the answer. */
function rest(text, get, {day, days, next}, ctx) {
  if (next === null) return;
  const left = days.find(row => row.day === day).lines - next;
  const button = h("button", {class: "btn", onclick: async () => {
    button.disabled = true;
    let more;
    try {
      more = await get({day, from: next});
    } catch (error) {
      button.disabled = false;
      return ctx.toast(reason(error));
    }
    button.remove();
    write(text, more.lines);
    rest(text, get, more, ctx);
    (text.querySelector(".btn") ?? text.parentNode).focus({preventScroll: true});
  }}, `이어서 보기 (${left.toLocaleString()}줄 남음)`);
  text.append(button);
}

/** Append the lines of a day to `text` as messages, the time of each apart from its words. A line without a time goes
 *  on with the message before it, also one of an earlier answer; the first of all begins a text without a time. */
function write(text, lines) {
  let message = text.lastChild, words = message ? [""] : [];
  const flush = () => message?.lastChild.append(words.join("\n"));
  for (const line of lines) {
    const stamp = STAMP.exec(line);
    if (stamp || !message) {
      flush();
      message = h("div", {class: "message"}, stamp && h("time", null, stamp[1]), h("p"));
      words = [stamp ? line.slice(stamp[0].length) : line];
      text.append(message);
    } else words.push(message.childNodes.length > 1 ? line.replace(/^ {2}/, "") : line);
  }
  flush();
}

const REASONS = {source: "이 이름의 출처가 없습니다.",
                 busy: "다른 프로그램이 이 파일을 쓰고 있어 읽지 못했습니다. 잠시 뒤에 다시 여십시오."};
const reason = error => REASONS[error.body.error] ?? error.message;

function refusal(ctx, name, day, error) {
  if (error.body.error !== "day") return h("p", {class: "empty"}, reason(error));
  return h("div", {class: "empty"}, h("p", null, `이 출처에는 ${day}의 글이 없습니다.`),
           h("button", {class: "btn", onclick: () => ctx.go("sources", name)}, "첫 날짜 보기"));
}

export default {title: "출처", css: "views/sources.css", mount};
