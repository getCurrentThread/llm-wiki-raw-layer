// The left panel's tree of one vault: by type (지식) or by folder (파일). One of its rows is in the tab order; the arrow
// keys move between rows as in any tree.
import {h, icon, known, TYPES, typeIcon} from "./dom.js";

const CHEVRON = "M9 6l6 6-6 6";
const FOLDER = "M3 6h6l2 2h10v11H3z";
const FILE = TYPES.other[1];
const names = new Intl.Collator("ko", {numeric: true});
const byTitle = (a, b) => names.compare(a.title, b.title);
// What is made by the day is looked for by its day, the newest first.
const ORDER = {schedule: (a, b) => names.compare(b.path, a.path), worklog: (a, b) => names.compare(b.path, a.path),
               query: (a, b) => names.compare(b.updated, a.updated) || byTitle(a, b)};

/** mode: "types" or "files"; rows: those of /api/tree; opened: a Set of the ids of open groups, kept up to date here;
 *  open(key): a page was chosen. Returns {node, select(key)}: select marks the page's row and opens what holds it. */
export function makeTree(mode, rows, opened, open) {
  const node = h("div", {class: "tree", role: "tree", "aria-label": mode === "types" ? "유형별 페이지" : "폴더별 페이지"});
  const parents = new Map(), items = new Map();         // page key -> the groups that hold it, outermost first; its row
  let marked;

  function group(id, label, count, level, fill) {
    const inside = h("div", {role: "group"});
    const row = h("div", {class: "row group", role: "treeitem", tabindex: "-1", "aria-level": level, "data-group": id},
                  icon(CHEVRON, 14), ...label, h("span", {class: "count"}, count));
    let filled = false;
    const toggle = on => {
      row.setAttribute("aria-expanded", on);
      inside.hidden = !on;
      if (on) opened.add(id);
      else opened.delete(id);
      if (on && !filled) {                              // a closed group costs no nodes
        filled = true;
        inside.append(...fill());
      }
    };
    row.toggle = toggle;
    toggle(opened.has(id));
    return [row, inside];
  }

  function item(page, label, level) {
    const row = h("div", {class: "row page", role: "treeitem", tabindex: "-1", "aria-level": level,
                          "data-key": page.key, title: page.title}, label);
    items.set(page.key, row);
    return row;
  }

  function types() {
    const of = Object.groupBy(rows, page => known(page.type));
    return Object.entries(TYPES).filter(([type]) => of[type]).map(([type, [name]]) => {
      for (const page of of[type]) parents.set(page.key, [type]);
      const fill = () => of[type].sort(ORDER[type] ?? byTitle)
        .map(page => item(page, h("span", {class: "name"}, page.title), 2));
      return group(type, [typeIcon(type), h("span", {class: "name"}, name)], of[type].length, 1, fill);
    });
  }

  function files() {
    const root = {folders: new Map(), pages: [], count: 0};
    for (const page of rows) {
      const parts = page.path.split("/"), chain = [];
      let at = root;
      for (let i = 0; i < parts.length - 1; i++) {
        if (!at.folders.has(parts[i])) at.folders.set(parts[i], {folders: new Map(), pages: [], count: 0});
        at = at.folders.get(parts[i]);
        at.count++;
        chain.push(parts.slice(0, i + 1).join("/") + "/");
      }
      at.pages.push([parts.at(-1).replace(/\.md$/i, ""), page]);
      parents.set(page.key, chain);
    }
    const list = (folder, prefix, level) => [
      ...[...folder.folders].sort(([a], [b]) => names.compare(a, b)).map(([name, inner]) =>
        group(`${prefix}${name}/`, [icon(FOLDER), h("span", {class: "name"}, name)], inner.count, level,
              () => list(inner, `${prefix}${name}/`, level + 1))),
      ...folder.pages.sort(([a], [b]) => names.compare(a, b)).map(([name, page]) =>
        item(page, [icon(FILE, 14), h("span", {class: "name"}, name)], level))].flat();
    return list(root, "", 1);
  }

  function choose(row) {
    focus(row);
    if (row.toggle) row.toggle(row.getAttribute("aria-expanded") !== "true");
    else open(row.dataset.key);
  }

  function focus(row) {
    node.querySelector("[tabindex='0']")?.setAttribute("tabindex", "-1");
    row.tabIndex = 0;
    row.focus({preventScroll: true});
    row.scrollIntoView({block: "nearest"});
  }

  node.addEventListener("click", event => {
    const row = event.target.closest(".row");
    if (row) choose(row);
  });
  node.addEventListener("keydown", event => {
    const row = event.target.closest(".row");
    if (!row || event.ctrlKey || event.altKey || event.metaKey) return;
    const shown = [...node.querySelectorAll(".row")].filter(r => r.checkVisibility()), at = shown.indexOf(row);
    const isOpen = row.getAttribute("aria-expanded") === "true", level = Number(row.ariaLevel);
    if (event.key === "Enter" || event.key === " ") choose(row);
    else if (event.key === "ArrowDown") shown[at + 1] && focus(shown[at + 1]);
    else if (event.key === "ArrowUp") shown[at - 1] && focus(shown[at - 1]);
    else if (event.key === "Home") focus(shown[0]);
    else if (event.key === "End") focus(shown.at(-1));
    else if (event.key === "ArrowRight" && isOpen) shown[at + 1] && focus(shown[at + 1]);
    else if (event.key === "ArrowRight" && row.toggle) row.toggle(true);
    else if (event.key === "ArrowLeft" && isOpen) row.toggle(false);
    else if (event.key === "ArrowLeft") {
      const parent = shown.slice(0, at).findLast(r => Number(r.ariaLevel) < level);
      if (parent) focus(parent);
    } else return;
    event.preventDefault();
  });

  node.append(...(mode === "types" ? types() : files()).flat());
  node.querySelector(".row")?.setAttribute("tabindex", "0");

  return {node, select(key) {
    marked?.classList.remove("active");
    marked?.removeAttribute("aria-current");
    for (const id of parents.get(key) ?? []) node.querySelector(`[data-group="${CSS.escape(id)}"]`).toggle(true);
    marked = items.get(key);
    if (!marked) return;
    marked.classList.add("active");
    marked.setAttribute("aria-current", "page");
    marked.scrollIntoView({block: "nearest"});
  }};
}
