// The shell: which vault and view the address names, the icon rail, the left and right panels, and what a view is given
// (the ctx of make()). A view is views/<name>.js, loaded when it is first opened.
import * as api from "./api.js";
import {h, icon} from "./dom.js";
import {makeTree} from "./tree.js";

const VIEWS = {
  wiki: ["위키", "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6"],
  sources: ["출처", "M3 6h6l2 2h10v3M3 6v13h15l3-8H6l-3 8"],
  search: ["검색", "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14M16 16l5 5"],
  messages: ["메시지", "M4 5h16v11H11l-5 4v-4H4zM8 9h8M8 12h5"],
  graph: ["그래프", "M9.5 3h5v5h-5zM3 16h5v5H3zM16 16h5v5h-5zM12 8v4M5.5 16v-4h13v4"],
  lint: ["점검", "M8 4H5v17h14V4h-3M8 3h8v4H8zM8.5 14l2.5 2.5 4.5-5"],
  progress: ["진행", "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18M12 7v5l3.5 2"],
  setup: ["설정", "M4 7h8M18 7h2M4 17h2M12 17h8M15 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6M9 20a3 3 0 1 0 0-6 3 3 0 0 0 0 6"],
};
/** The views that need no vault. The others are disabled on a PC that has none yet, and it starts on "setup". */
const FREE = ["messages", "setup"];
const ICONS = {
  back: "M15 5l-7 7 7 7", forward: "M9 5l7 7-7 7",
  left: "M4 4h16v16H4zM9 4v16M15 10l-2 2 2 2", right: "M4 4h16v16H4zM15 4v16M9 10l2 2-2 2",
  sun: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5"
    + "M17.5 6.5 19 5",
  moon: "M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5",
};

/** What stays from visit to visit: sizes, the theme and what is open. No name of a page or folder. */
const kept = {theme: null, tab: "types", left: 220, right: 400, open: {left: true, right: true},
              groups: ["overview", "entity", "concept"], ...JSON.parse(localStorage.getItem("wikiview") ?? "{}")};
const keep = change => localStorage.setItem("wikiview", JSON.stringify(Object.assign(kept, change)));

const opened = {types: new Set(kept.groups), files: new Set()};
const at = {n: null, vault: null, view: null, arg: ""}; // what is on the screen; n: its place in the tab's history
let last = Number(sessionStorage.getItem("last"));      // the newest place there is
let here = history.state?.n ?? last;                    // the place the address is at
let vaults = [], tree = new Map(), version = null, side = null, title = "", dirty = false;
let unmount = null, latest = 0;                         // latest: the newest call of show(); an older one gives up

// ---------- the frame

const tool = (label, path, onclick, key = "") =>
  h("button", {class: "icon-btn", title: label + key, "aria-label": label, onclick}, icon(path));
const view = h("div", {class: "view", tabindex: "-1"});
const heading = h("strong");
const back = tool("뒤로", ICONS.back, () => history.back(), " (Alt+←)");
const forward = tool("앞으로", ICONS.forward, () => history.forward(), " (Alt+→)");
const bar = h("div", {class: "leave-bar", role: "alertdialog", "aria-label": "편집 중인 글", hidden: true},
              h("span"), h("button", {class: "btn", onclick: stay}, "계속 편집"), h("button", {class: "btn", onclick: leave}));
const toasts = h("div", {class: "toasts", role: "status"});
const badge = h("span", {class: "badge", hidden: true}), alarm = h("span", {class: "badge alarm", hidden: true}, "!");
const rail = h("nav", {class: "rail", "aria-label": "화면"}, h("span", {class: "logo"}),
               Object.entries(VIEWS).map(([name, [label, path]]) =>
                 h("button", {class: "rail-btn", "data-view": name, "aria-label": label,
                              title: name === "search" ? `${label} (Ctrl+K)` : label,
                              onclick: () => name === "search" ? openSearch() : go(name, "")},
                   icon(path, 20), {lint: badge, progress: alarm}[name])),
               h("span", {class: "space"}), h("button", {class: "rail-btn theme", onclick: toggleTheme}));
const vaultSelect = h("select", {class: "vault", "aria-label": "vault", onchange: () => {
  const name = vaultSelect.value;
  vaultSelect.value = at.vault;                         // it moves when the vault does: a dirty page may stay
  go(at.view, "", name);
}});
const busy = h("span", {class: "chip busy", title: "이 위키에 새 내용을 쓰고 있습니다", hidden: true}, "위키 정리 중");
const tabs = h("div", {class: "tabs", role: "tablist"}, [["types", "지식"], ["files", "파일"]].map(([tab, label]) =>
  h("button", {role: "tab", "data-tab": tab, onclick: () => {
    keep({tab});
    drawTree();
  }}, label)));
const treeBox = h("div", {class: "tree-box"});
const folds = {left: tool("목록 접기", ICONS.left, () => fold("left", false)),
               right: tool("정보 접기", ICONS.right, () => fold("right", false))};
const unfolds = {left: tool("목록 펼치기", ICONS.left, () => fold("left", true)),
                 right: tool("정보 펼치기", ICONS.right, () => fold("right", true))};
const left = h("aside", {class: "left", "aria-label": "페이지 목록"},
               h("div", {class: "head"}, tabs, folds.left),
               h("div", {class: "vault-line"}, vaultSelect, busy), treeBox, unfolds.left);
const panelTitle = h("span"), panel = h("div", {class: "panel"});
const right = h("aside", {class: "right", "aria-label": "정보"},
                h("div", {class: "head"}, panelTitle, folds.right), panel);
const center = h("main", {class: "center"},
                 h("header", {class: "head"}, back, forward, heading, unfolds.right), bar, view);

/** A window with no room for the panel beside the text: there it is folded, and lies over the page once it is open. */
const narrow = {left: matchMedia("(max-width: 800px)"), right: matchMedia("(max-width: 1200px)")};
let over = {};                                          // the panel that was opened for this page only
const isOpen = side => over[side] ?? (kept.open[side] && !narrow[side].matches);
const leftHandle = handle("left", 150, () => 400, 1), rightHandle = handle("right", 250, () => innerWidth / 2, -1);

/** The line between two panels: dragged, or moved with the arrow keys. */
function handle(side, min, max, sign) {
  const size = px => {
    keep({[side]: Math.round(Math.min(max(), Math.max(min, px)))});
    sizes();
  };
  const node = h("div", {class: "handle", role: "separator", tabindex: "0", "aria-orientation": "vertical",
                         "aria-label": side === "left" ? "목록 너비" : "정보 너비", "aria-valuemin": min});
  node.addEventListener("pointerdown", event => {
    const from = event.clientX, was = kept[side];
    node.setPointerCapture(event.pointerId);
    const move = e => size(was + sign * (e.clientX - from));
    node.addEventListener("pointermove", move);
    node.addEventListener("lostpointercapture", () => node.removeEventListener("pointermove", move), {once: true});
    event.preventDefault();
  });
  node.addEventListener("keydown", event => {
    const step = {ArrowLeft: -16, ArrowRight: 16}[event.key];
    if (step) size(kept[side] + sign * step);
  });
  return node;
}

function sizes() {
  const open = {left: isOpen("left"), right: isOpen("right") && panel.hasChildNodes()};
  left.classList.toggle("folded", !open.left);
  left.classList.toggle("floating", open.left && narrow.left.matches);
  left.style.width = open.left ? `${kept.left}px` : "";
  right.hidden = !open.right;
  right.classList.toggle("floating", narrow.right.matches);
  right.style.width = `${kept.right}px`;
  unfolds.right.hidden = open.right || !panel.hasChildNodes();
  leftHandle.hidden = narrow.left.matches || !open.left || left.hidden;
  rightHandle.hidden = narrow.right.matches || !open.right;
  leftHandle.ariaValueNow = kept.left;
  leftHandle.ariaValueMax = 400;
  rightHandle.ariaValueNow = kept.right;
  rightHandle.ariaValueMax = Math.round(innerWidth / 2);
}

function fold(side, open) {
  if (narrow[side].matches) over = open ? {[side]: true} : {};
  else {
    delete over[side];
    keep({open: {...kept.open, [side]: open}});
  }
  sizes();
  (open ? folds : unfolds)[side].focus();               // the button that was pressed is gone
}

const system = matchMedia("(prefers-color-scheme: dark)");
const theme = () => kept.theme ?? (system.matches ? "dark" : "light");

function toggleTheme() {
  const next = theme() === "dark" ? "light" : "dark";
  keep({theme: next === (system.matches ? "dark" : "light") ? null : next});    // back to the system's: follow it again
  drawTheme();
}

/** A view that paints its own pixels listens to "themechange" on window. */
function drawTheme() {
  const button = rail.querySelector(".theme"), label = theme() === "dark" ? "밝은 화면" : "어두운 화면";
  document.documentElement.dataset.theme = theme();
  button.title = button.ariaLabel = label;
  button.replaceChildren(icon(ICONS[theme() === "dark" ? "sun" : "moon"], 20));
  window.dispatchEvent(new Event("themechange"));
}

function drawTree() {
  for (const tab of tabs.children) tab.ariaSelected = tab.dataset.tab === kept.tab;
  side = makeTree(kept.tab, [...tree.values()], opened[kept.tab], key => go("wiki", key));
  treeBox.replaceChildren(side.node);
  if (at.view === "wiki") side.select(at.arg);
}

function drawTitle() {
  heading.textContent = title;
  document.title = `${dirty ? "● " : ""}${title}${at.vault ? ` · ${at.vault}` : ""}`;
}

function toast(text) {
  const node = h("div", {class: "toast"}, text);
  toasts.append(node);
  setTimeout(() => node.remove(), 4000);
}

/** A whole screen of one message, in place of a view. */
function message(text, more, ...rest) {
  unmount?.();
  unmount = at.n = null;                                // no entry of the history shows this
  setPanel(null);
  view.replaceChildren(h("div", {class: "empty"}, h("p", {class: "big"}, text), more && h("p", null, more), ...rest));
}

// ---------- the address: #/<vault>/<view>/<argument>

const address = (vault, name, arg) => `#/${encodeURIComponent(vault)}/${name}/${encodeURIComponent(arg ?? "")}`;

function named() {
  const [vault, name, ...arg] = location.hash.slice(2).split("/").map(part => {
    try {
      return decodeURIComponent(part);
    } catch {
      return "";
    }
  });
  return {vault: vaults.some(v => v.name === vault) ? vault : at.vault ?? vaults[0]?.name ?? "",
          view: Object.hasOwn(VIEWS, name) && usable(name) ? name : vaults.length ? "wiki" : "setup",
          arg: arg.join("/")};
}

const usable = name => vaults.length > 0 || FREE.includes(name);

function go(name, arg, vault) {
  location.hash = address(vault ?? at.vault, name, arg);
}

function openSearch() {
  if (at.view === "search") view.querySelector("input")?.select();
  else if (usable("search")) go("search", "");
}

/** Each entry of the tab's history carries its place in it, so an unsaved page can be gone back to from either side. */
function arrived() {
  if (api.hasKey()) return location.reload();           // the address of a new start, in this tab
  if (history.state?.n == null) {                       // a new entry: those that were ahead are gone
    if (at.n > here) at.n = null;                      // the editor may have been in one of them
    last = here + 1;
    sessionStorage.setItem("last", last);
    history.replaceState({n: last}, "");
  }
  here = history.state.n;
  back.disabled = here === 1;
  forward.disabled = here === last;
  if (at.vault && named().vault === at.vault) drawVaults(at.vault); // a switch that was left before the vault was read
  if (here === at.n) {                                  // back before the other view was there
    latest++;
    bar.hidden = true;
  } else if (dirty) bar.hidden = false;
  else show();
}

function stay() {
  bar.hidden = true;
  if (at.n === null) {                                 // Back, then a new link replaced the editor's entry
    at.n = here;
    history.replaceState(history.state, "", address(at.vault, at.view, at.arg));
  } else if (here !== at.n) history.go(at.n - here);
  view.querySelector("textarea").focus();
}

function leave() {
  setDirty(false);
  message("여는 중입니다");                              // no more typing after the explicit discard
  show();
}

/** The bar stays when a save or Ctrl+Z leaves nothing unsaved: the editor closes by a click only, as its Ctrl+Z may still
 *  bring a text back. */
function setDirty(on) {
  const [text, stays, leaves] = bar.children;
  dirty = on;
  if (on && here !== at.n && bar.hidden) {             // typing while a slow switch is still loading
    latest++;
    drawVaults(at.vault);
    bar.hidden = false;
  }
  text.textContent = on ? "저장하지 않은 글이 있습니다." : "모두 저장했습니다.";
  leaves.textContent = on ? "버리고 이동" : "이동";
  stays.classList.toggle("btn-primary", on);
  leaves.classList.toggle("btn-primary", !on);
  drawTitle();
}

/** The editor is gone: open the place that waits behind the bar. */
function closed() {
  if (!bar.hidden) leave();
}

/** The right panel, headed by the node's aria-label. It opens for what the reader asked to see there; `beside`, what
 *  only goes with the page, leaves a folded panel folded. */
function setPanel(node, beside = false) {
  panel.replaceChildren(...node ? [node] : []);
  panel.scrollTop = 0;
  panelTitle.textContent = node?.ariaLabel ?? "정보";
  if (node && !beside) over = {right: true};
  sizes();
}

async function show() {
  const call = ++latest, to = named();
  bar.hidden = true;
  try {
    const module = await load(to.view);
    if (call !== latest) return;
    if (to.vault && (to.vault !== at.vault || version === null)) {
      if (!await ready(to.vault, call)) return;
      const got = await api.get("/api/tree", {vault: to.vault});
      if (call !== latest) return;
      Object.assign(at, {vault: to.vault, n: null});    // the tree is no longer that of what is on the screen
      drawVaults(to.vault);
      badge.hidden = true;
      take(got);
    }
    if (to.view === "wiki" && !to.arg) {                // the vault's front page
      to.arg = ["overview", "index", tree.keys().next().value].find(key => tree.has(key)) ?? "";
      history.replaceState(history.state, "", address(to.vault, "wiki", to.arg));
    }
    unmount?.();
    unmount = null;
    over = {};
    if (to.view !== at.view) setPanel(null);            // within a view the old panel stays until the new one is there
    Object.assign(at, to, {n: here});
    for (const button of rail.querySelectorAll("[data-view]"))
      button.ariaCurrent = button.dataset.view === to.view ? "page" : null;
    side?.select(to.view === "wiki" ? to.arg : null);
    title = module.title;
    setDirty(false);
    sizes();
    view.replaceChildren();
    view.scrollTop = 0;
    view.dataset.view = to.view;
    if (document.activeElement === document.body) view.focus({preventScroll: true});    // so the keys scroll it
    unmount = module.mount(view, make(to)) ?? null;
  } catch (error) {
    if (call === latest) failed(error);
  }
}

/** What a view gets. tree: Map of page key -> row of /api/tree. refresh(): read the tree again, after a page was made
 *  or renamed; when pages did change, by whomever, window gets "pageschange". title and arg may change while a view
 *  stays: rename(arg) puts it in the address without a new entry. On a PC without a vault, where only the views of FREE
 *  open, vault is "" and the tree empty. */
function make({vault, view: name, arg}) {
  return {vault, arg, api, go, setPanel, toast, setDirty, closed, refresh,
          get tree() { return tree; },
          setTitle(text) {
            title = text;
            drawTitle();
          },
          rename(next) {
            if (here !== at.n) return;                  // a delayed search on the page being left
            at.arg = next;
            history.replaceState(history.state, "", address(vault, name, next));
          }};
}

const styled = new Set();

async function load(name) {
  const {default: module} = await import(`./views/${name}.js`).catch(async error => {
    await api.get("/api/vaults");                       // a server that ended is told as that
    throw error;
  });
  if (module.css && !styled.has(module.css)) {
    styled.add(module.css);
    await new Promise(done => document.head.append(
      h("link", {rel: "stylesheet", href: `/static/${module.css}`, onload: done, onerror: done})));
  }
  return module;
}

/** Wait until the server has read the vault. False when another address was opened meanwhile. */
async function ready(name, call) {
  for (let told = false; ; told = true) {
    await readVaults();
    if (call !== latest) return false;
    drawVaults(name);
    if (vaults.find(v => v.name === name)?.ready) return true;
    if (!told) message(`${name}을 읽는 중입니다`, "컴퓨터를 켠 뒤 처음 열 때는 10초쯤 걸립니다.", h("div", {class: "spinner"}));
    await new Promise(done => setTimeout(done, 300));
  }
}

/** Whoever reads that an ingest has started or ended tells the others by an ingestchange. */
async function readVaults() {
  const got = await api.get("/api/vaults"), before = ingests();
  ({vaults} = got);
  if (ingests() !== before) window.dispatchEvent(new Event("ingestchange"));
  if (got.open) go(got.open, "", at.vault ?? vaults[0]?.name);      // from the menu of the app's icon
}

const ingests = () => JSON.stringify(vaults.map(v => v.ingest));

function drawVaults(name) {
  vaultSelect.replaceChildren(...vaults.map(v => h("option", {value: v.name}, v.name)));
  vaultSelect.value = name;
  busy.hidden = vaults.find(v => v.name === name)?.ingest !== "running";
  const lost = vaults.filter(v => v.ingest === "failed").map(v => v.name), button = alarm.parentNode;
  alarm.hidden = !lost.length;
  button.title = button.ariaLabel = VIEWS.progress[0] + (lost.length ? ` (실패한 위키 정리: ${lost.join(", ")})` : "");
}

function take(got) {
  version = got.version;
  tree = new Map(got.pages.map(page => [page.key, page]));
  drawTree();
  countWarnings(at.vault);
}

/** Read the tree and the state of the vaults again: the owner or an ingest may have changed pages. */
async function refresh() {
  const {vault} = at;
  await readVaults();
  if (vault !== at.vault) return;
  drawVaults(vault);
  const got = await api.get("/api/tree", {vault});
  if (vault !== at.vault || got.version === version) return;
  take(got);
  window.dispatchEvent(new Event("pageschange"));
}

/** The number on the rail's 점검: what the lint calls a warning. */
async function countWarnings(vault) {
  try {
    const {findings} = await api.get("/api/lint", {vault});
    const count = findings.filter(finding => finding.severity === "warning").length;
    if (vault !== at.vault) return;
    badge.hidden = !count;
    badge.textContent = count > 99 ? "99+" : count;
  } catch { /* the lint view tells what is wrong */ }
}

function failed(error) {
  const retry = h("button", {class: "btn btn-primary", onclick: () => location.reload()}, "다시 시도");
  if (error.status === 0) message("서버가 답하지 않습니다", api.reopen(), retry);
  else if (error.status === 403) message("이 주소로는 열 수 없습니다", api.reopen());
  else message("화면을 열지 못했습니다", error.message, retry);
}

// ---------- start

addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.code === "KeyK") {
    event.preventDefault();
    openSearch();
  }
});
addEventListener("popstate", arrived);                  // hashchange is silent between two places of one address
addEventListener("beforeunload", event => dirty && event.preventDefault());
addEventListener("resize", sizes);
addEventListener("focus", () => version && refresh().catch(() => {}));  // a server that ended is told by the next click
addEventListener("ingestchange", () => version && refresh().catch(() => {}));
setInterval(() => version && !document.hidden && readVaults().catch(() => {}), 10_000);     // the scheduled ingest
addEventListener("pagehide", () => keep({groups: [...opened.types]}));
system.addEventListener("change", drawTheme);

document.body.replaceChildren(rail, left, leftHandle, center, rightHandle, right, toasts);
drawTheme();
sizes();
try {
  if (api.hasKey()) await api.takeKey();
  await readVaults();
  left.hidden = !vaults.length;
  for (const button of rail.querySelectorAll("[data-view]")) {
    button.disabled = !usable(button.dataset.view);
    if (button.disabled) button.title += " (위키가 있어야 열립니다)";
  }
  arrived();
} catch (error) {
  failed(error);
}
