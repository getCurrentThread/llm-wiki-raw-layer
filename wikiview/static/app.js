// The shell: which vault and view the address names, the icon rail, the left and right panels, and what a view is given
// (the ctx of make()). A view is views/<name>.js, loaded when it is first opened.
import * as api from "./api.js";
import {h, has, icon} from "./dom.js";
import {makeTree} from "./tree.js";

const VIEWS = {
  wiki: ["위키", "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6"],
  sources: ["출처", "M3 6h6l2 2h10v3M3 6v13h15l3-8H6l-3 8"],
  search: ["검색", "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14M16 16l5 5"],
  graph: ["그래프", "M9.5 3h5v5h-5zM3 16h5v5H3zM16 16h5v5h-5zM12 8v4M5.5 16v-4h13v4"],
  lint: ["점검", "M8 4H5v17h14V4h-3M8 3h8v4H8zM8.5 14l2.5 2.5 4.5-5"],
  progress: ["진행", "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18M12 7v5l3.5 2"],
};
const ICONS = {
  back: "M15 5l-7 7 7 7", forward: "M9 5l7 7-7 7", left: "M4 4h16v16H4zM9 4v16M15 10l-2 2 2 2", panel: "M4 4h16v16H4zM15 4v16",
  sun: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5M17.5 6.5 19 5",
  moon: "M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5",
};

/** What stays from visit to visit: sizes, the theme and which groups are open. No name of a page or folder. */
const kept = {theme: null, tab: "types", left: 220, right: 400, leftOpen: true, rightOpen: true,
              groups: ["overview", "entity", "concept"], ...JSON.parse(localStorage.getItem("wikiview") ?? "{}")};
const keep = change => localStorage.setItem("wikiview", JSON.stringify(Object.assign(kept, change)));

const opened = {types: new Set(kept.groups), files: new Set()};
const at = {n: null, vault: null, view: null, arg: ""}; // what is on the screen; n: its place in the tab's history
let here = history.state?.n ?? 0;                       // the place the address is at
let vaults = [], tree = new Map(), version = null, side = null, title = "", dirty = false;
let unmount = null, latest = 0;                         // latest: the newest call of show(); an older one gives up

// ---------- the frame

const view = h("div", {class: "view", tabindex: "-1"});
const heading = h("span", {class: "where"});
const bar = h("div", {class: "leave-bar", role: "alertdialog", "aria-label": "저장하지 않은 글", hidden: true},
              h("span", null, "저장하지 않은 글이 있습니다."),
              h("button", {class: "btn btn-primary", onclick: stay}, "계속 편집"),
              h("button", {class: "btn", onclick: leave}, "버리고 이동"));
const toasts = h("div", {class: "toasts", role: "status"});
const badge = h("span", {class: "badge", hidden: true});
const rail = h("nav", {class: "rail", "aria-label": "화면"}, h("span", {class: "logo"}),
               Object.entries(VIEWS).map(([name, [label, path]]) =>
                 h("button", {class: "rail-btn", title: name === "search" ? `${label} (Ctrl+K)` : label, "aria-label": label,
                              "data-view": name, onclick: () => name === "search" ? openSearch() : go(name, "")},
                   icon(path, 20), name === "lint" && badge)),
               h("span", {class: "space"}), h("button", {class: "rail-btn theme", onclick: toggleTheme}));
const vaultSelect = h("select", {class: "vault", "aria-label": "vault", onchange: () => {
  const name = vaultSelect.value;
  vaultSelect.value = at.vault;                         // it moves when the vault does: a dirty page may stay
  go(at.view, "", name);
}});
const busy = h("span", {class: "chip busy", title: "ingest가 이 vault에 쓰고 있습니다", hidden: true}, "수집 중");
const tabs = h("div", {class: "tabs", role: "tablist"}, [["types", "지식"], ["files", "파일"]].map(([tab, label]) =>
  h("button", {role: "tab", "data-tab": tab, onclick: () => {
    keep({tab});
    drawTree();
  }}, label)));
const treeBox = h("div", {class: "tree-box"});
const left = h("aside", {class: "left", "aria-label": "페이지 목록"},
               h("div", {class: "left-top"}, tabs, h("button", {class: "icon-btn", title: "목록 접기", "aria-label": "목록 접기",
                                                                onclick: () => fold("leftOpen", false)}, icon(ICONS.left))),
               h("div", {class: "vault-line"}, vaultSelect, busy), treeBox,
               h("button", {class: "icon-btn unfold", title: "목록 펼치기", "aria-label": "목록 펼치기",
                            onclick: () => fold("leftOpen", true)}, icon(ICONS.left)));
const right = h("aside", {class: "right", "aria-label": "정보"});
const panelButton = h("button", {class: "icon-btn", title: "정보 패널", "aria-label": "정보 패널",
                                 onclick: () => fold("rightOpen", !isOpen("rightOpen"))}, icon(ICONS.panel));
const center = h("main", {class: "center"},
                 h("header", {class: "top"},
                   h("button", {class: "icon-btn", title: "뒤로 (Alt+←)", "aria-label": "뒤로", onclick: () => history.back()}, icon(ICONS.back)),
                   h("button", {class: "icon-btn", title: "앞으로 (Alt+→)", "aria-label": "앞으로", onclick: () => history.forward()}, icon(ICONS.forward)),
                   heading, panelButton),
                 bar, view);
const narrow = matchMedia("(max-width: 900px)");
const over = {leftOpen: false, rightOpen: false};       // in a narrow window a panel lies over the page, until the next one
const isOpen = which => narrow.matches ? over[which] : kept[which];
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
  left.style.width = isOpen("leftOpen") ? `${kept.left}px` : "";
  right.style.width = `${kept.right}px`;
  left.classList.toggle("folded", !isOpen("leftOpen"));
  leftHandle.hidden = narrow.matches || !kept.leftOpen;
  right.hidden = !isOpen("rightOpen") || !right.firstChild;
  rightHandle.hidden = narrow.matches || right.hidden;
  panelButton.hidden = !right.firstChild;
  panelButton.setAttribute("aria-pressed", isOpen("rightOpen"));
  leftHandle.ariaValueNow = kept.left;
  leftHandle.ariaValueMax = 400;
  rightHandle.ariaValueNow = kept.right;
  rightHandle.ariaValueMax = Math.round(innerWidth / 2);
}

function fold(which, on) {
  if (narrow.matches) Object.assign(over, {leftOpen: false, rightOpen: false, [which]: on});
  else keep({[which]: on});
  sizes();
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
  document.title = `${dirty ? "● " : ""}${title} · ${at.vault}`;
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
  return {vault: vaults.some(v => v.name === vault) ? vault : at.vault ?? vaults[0].name,
          view: Object.hasOwn(VIEWS, name) ? name : "wiki", arg: arg.join("/")};
}

function go(name, arg, vault) {
  location.hash = address(vault ?? at.vault, name, arg);
}

function openSearch() {
  if (at.view === "search") view.querySelector("input")?.select();
  else go("search", "");
}

/** Each entry of the tab's history carries its place in it, so an unsaved page can be gone back to from either side. */
function arrived() {
  if (location.hash.startsWith("#t=")) return location.reload();      // the address of a new start, in this tab
  if (history.state?.n == null) history.replaceState({n: here + 1}, "");
  here = history.state.n;
  if (here === at.n) {                                  // back before the other view was there
    latest++;
    bar.hidden = true;
  } else if (dirty) bar.hidden = false;
  else show();
}

function stay() {
  bar.hidden = true;
  if (here !== at.n) history.go(at.n - here);
}

function leave() {
  setDirty(false);
  show();
}

function setDirty(on) {
  dirty = on;
  bar.hidden = true;
  drawTitle();
}

function setPanel(node) {
  right.replaceChildren(...node ? [node] : []);
  sizes();
}

async function show() {
  const call = ++latest, to = named();
  try {
    if (to.vault !== at.vault || version === null) {
      if (!await ready(to.vault, call)) return;
      const got = await api.get("/api/tree", {vault: to.vault});
      if (call !== latest) return;
      Object.assign(at, {vault: to.vault, n: null});    // the tree is no longer that of what is on the screen
      take(got);
      countWarnings(to.vault);
    }
    if (to.view === "wiki" && !to.arg) {                // the vault's front page
      to.arg = ["overview", "index", tree.keys().next().value].find(key => tree.has(key)) ?? "";
      history.replaceState(history.state, "", address(to.vault, "wiki", to.arg));
    }
    const module = await load(to.view);
    if (call !== latest) return;
    unmount?.();
    unmount = null;
    if (to.view !== at.view) setPanel(null);            // within a view the old panel stays until the new one is there
    Object.assign(at, to, {n: here});
    for (const button of rail.querySelectorAll("[data-view]"))
      button.ariaCurrent = button.dataset.view === to.view ? "page" : null;
    side.select(to.view === "wiki" ? to.arg : null);
    title = module?.title ?? VIEWS[to.view][0];
    setDirty(false);
    if (narrow.matches) fold("leftOpen", false);
    view.replaceChildren();
    view.scrollTop = 0;
    view.dataset.view = to.view;
    if (document.activeElement === document.body) view.focus({preventScroll: true});    // so the keys scroll it
    if (!module) return message("아직 없는 화면입니다");
    unmount = module.mount(view, make(to)) ?? null;
  } catch (error) {
    if (call === latest) failed(error);
  }
}

/** What a view gets. tree: Map of page key -> row of /api/tree. refresh(): read the tree again, after a page was made or
 *  renamed. title and arg may change while a view stays: rename(arg) puts it in the address without a new entry. */
function make({vault, view: name, arg}) {
  return {vault, arg, api, go, get tree() { return tree; }, get theme() { return theme(); }, setPanel, toast, setDirty, refresh,
          setTitle(text) {
            title = text;
            drawTitle();
          },
          rename(next) {
            at.arg = next;
            history.replaceState(history.state, "", address(vault, name, next));
          }};
}

const styled = new Set();

async function load(name) {
  if (!has(`views/${name}.js`)) return null;
  const module = (await import(`./views/${name}.js`)).default;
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
    ({vaults} = await api.get("/api/vaults"));
    if (call !== latest) return false;
    drawVaults(name);
    if (vaults.find(v => v.name === name)?.ready) return true;
    if (!told) message(`${name}을 읽는 중입니다`, "컴퓨터를 켠 뒤 처음 열 때는 10초쯤 걸립니다.", h("div", {class: "spinner"}));
    await new Promise(done => setTimeout(done, 300));
  }
}

function drawVaults(name) {
  vaultSelect.replaceChildren(...vaults.map(v => h("option", {value: v.name}, v.name)));
  vaultSelect.value = name;
  busy.hidden = !vaults.find(v => v.name === name)?.ingesting;
}

function take(got) {
  if (got.version === version) return;
  version = got.version;
  tree = new Map(got.pages.map(page => [page.key, page]));
  drawTree();
}

/** Read the tree and the state of the vaults again: the owner or an ingest may have changed pages. */
async function refresh() {
  const {vault} = at;
  ({vaults} = await api.get("/api/vaults"));
  drawVaults(vault);
  const got = await api.get("/api/tree", {vault});
  if (vault === at.vault) take(got);
}

/** The number on the rail's 점검: what the lint calls a warning. */
async function countWarnings(vault) {
  badge.hidden = true;
  if (!has("views/lint.js")) return;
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
  if (error.status === 0) message("서버가 답하지 않습니다", "manage.py view가 실행 중인지 확인합니다.", retry);
  else if (error.status === 403) message("이 주소로는 열 수 없습니다", "manage.py view를 실행한 창에 표시된 주소로 엽니다.");
  else message("화면을 열지 못했습니다", error.message, retry);
}

// ---------- start

addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.code === "KeyK") {
    event.preventDefault();
    openSearch();
  }
});
addEventListener("hashchange", arrived);
addEventListener("beforeunload", event => dirty && event.preventDefault());
addEventListener("resize", sizes);
addEventListener("focus", () => version && refresh().catch(() => {}));  // a server that ended is told by the next click
addEventListener("pagehide", () => keep({groups: [...opened.types]}));
system.addEventListener("change", drawTheme);

document.body.replaceChildren(rail, left, leftHandle, center, rightHandle, right, toasts);
drawTheme();
sizes();
api.takeToken();
try {
  ({vaults} = await api.get("/api/vaults"));
  arrived();
} catch (error) {
  failed(error);
}
