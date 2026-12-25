// Edit mode of the wiki view (edit) and the dialog for a new page (create). What the person typed stays in the text
// field whatever the server answers. Only a button that says so puts another text there, and Ctrl+Z takes that back.
import {h} from "./dom.js";
import {parse, toDom} from "./markdown.js";

const MAX_TITLE = 120;  // characters: edit.py's
const REASONS = {       // `error` or status of an answer -> why nothing was written, before "저장할 수 없습니다"
  busy: "위키 정리가 실행 중이라",
  open: "다른 프로그램이 파일을 쓰고 있어",
  changed: "디스크의 글이 달라져",
  locked: "편집할 수 없는 페이지라",
  404: "디스크에 이 페이지가 없어",
  token: "서버가 다시 시작되어 이 화면에서는",
  offline: "서버가 답하지 않아",
  type: "이 vault의 schema.md에 없는 유형이라",
  title: `글자나 숫자가 없거나, ${MAX_TITLE}자를 넘거나, [[가 있거나, Windows가 쓰는 이름(con, nul)이라`,
};
const NEW = [           // the types a person makes: [type, folder, name, what it is for]
  ["concept", "concepts", "개념", "생각, 방법, 용어"],
  ["entity", "entities", "엔티티", "사람, 조직, 장소, 도구처럼 이름이 있는 것"],
  ["query", "queries", "질의", "질문 하나와 그 답"],
  ["comparison", "comparisons", "비교", "여럿을 나란히 놓고 본 것"],
  ["synthesis", "synthesis", "종합", "여러 페이지를 묶은 정리"],
];
const FRONT = /^---\n[^]*?\n---[ \t]*(?:\n|$)/;                         // markdown.js's
const TITLE = /^\s*(?:# .*\s*)?/;
const CODE = /```[^]*?```|`[^`\n]*`/g;                                  // these two are lint_structural's
const LINK = /\[\[([^[\]|#]+)(?:#[^[\]|]*)?(?:\|(?:(?!\[\[)[^\]])*)?\]\]/g;
const ITEM = /^( *)([-*+]|\d+[.)])(?= |$)/;
const OFFERS = 8;

const style = h("link", {rel: "stylesheet", href: new URL("editor.css", import.meta.url).href});
await new Promise(done => {
  style.onload = style.onerror = done;
  document.head.append(style);
});

/** Put the editor for `page`, an answer of /api/page, into `root`. Ctrl+S saves and stays. When the person leaves,
 *  close is called with the page as last saved, or null when it is as it was. */
export function edit(root, ctx, page, close) {
  const vault = ctx.vault, pages = [...ctx.tree.values()], names = pageNames(pages);
  let sha256 = page.sha256;         // of the file the text in the field was made from
  let saved = [page.text];          // the texts that are as good as on the disk
  let last = null, saving = false, refusal = "", composing = false, told = false, timer = 0;
  let running = Promise.resolve();  // the save under way

  const state = h("span", {class: "editor-state", role: "status"}), note = h("span", {class: "editor-note"});
  const area = h("textarea", {
    class: "editor-text", spellcheck: "false", "aria-label": "Markdown 글", "aria-controls": "editor-offers",
    oninput: () => {
      refresh();
      suggest();
      clearTimeout(timer);
      timer = setTimeout(render, 150);
    },
    onscroll: () => {
      const share = area.scrollTop / Math.max(1, area.scrollHeight - area.clientHeight);
      preview.scrollTop = share * (preview.scrollHeight - preview.clientHeight);
      if (!list.hidden) place(opened()[0]);
    },
    onclick: hide, onblur: hide,
    oncompositionstart: () => { composing = true; }, oncompositionend: () => { composing = false; },
  });
  area.value = page.text;
  const preview = h("article", {class: "editor-preview md prose", "aria-label": "미리보기", tabindex: "0"});
  const list = h("ul", {class: "editor-offers", id: "editor-offers", role: "listbox", "aria-label": "페이지 제목",
                        hidden: true});
  const conflict = h("div", {class: "editor-conflict", hidden: true});
  const panes = h("div", {class: "editor-panes"}, area, preview, list);
  const ask = h("div", {class: "editor-ask", hidden: true}, h("span", null, "저장하지 않은 글이 있습니다."),
    button("저장하고 닫기", async () => {
      await save();
      if (!dirty()) leave();
    }), button("버리고 닫기", done), button("계속 편집", resume));
  const tabs = ["글", "미리보기"].map((name, i) => h("button", {
    class: "btn", "aria-pressed": String(!i), onclick: () => {
      view.classList.toggle("editor-reading", i === 1);
      tabs.forEach((tab, k) => tab.setAttribute("aria-pressed", String(k === i)));
    }}, name));
  const view = h("section", {class: "editor", "aria-label": "편집", onkeydown: key},
    h("div", {class: "editor-bar"}, state, note, h("div", {class: "editor-tabs"}, tabs),
      button("닫기", leave, {title: "Esc"}), button("저장", save, {class: "btn btn-primary", title: "Ctrl+S"})),
    ask, panes, conflict);
  root.replaceChildren(view);
  render();
  refresh();
  area.focus();
  const front = FRONT.exec(page.text)?.[0].length ?? 0, body = front + TITLE.exec(page.text.slice(front))[0].length;
  area.setSelectionRange(body, body);               // the first line below the title
  area.scrollTop = 0;

  function dirty() {
    return !saved.includes(area.value);
  }

  function refresh() {
    const [kind, text] = saving ? ["saving", "저장 중"] : !dirty() ? ["saved", "저장됨"]
      : refusal ? ["refused", refusal] : ["unsaved", "저장 안 됨"];
    state.dataset.kind = kind;
    if (state.textContent !== text) state.textContent = text;           // a screen reader says every change
    if (told !== (saving || dirty())) ctx.setDirty(told = !told);
    if (!ask.hidden && !saving && !dirty()) resume();                   // a save answered the question
  }

  function render() {
    const text = area.value.replace(FRONT, ""), targets = {}, lost = new Set();
    for (const [, target] of text.replace(CODE, "").matchAll(LINK)) {
      const found = find(names, target);
      if (found) targets[target] = found;
      else lost.add(target);
    }
    const openPage = (to, _heading, other) => ctx.go("wiki", to, other);
    preview.replaceChildren(toDom(parse(text), {targets, days: {}, openPage, openDay() {}}));
    note.textContent = lost.size ? `없는 페이지로 가는 링크 ${lost.size}개` : "";
    note.title = [...lost].join("\n");
  }

  // ---------- saving and leaving

  function save() {
    return running = running.then(put);
  }

  async function put() {
    if (!dirty()) return;
    const text = area.value;
    [saving, refusal] = [true, ""];
    refresh();
    try {
      const got = await ctx.api.put("/api/page", {vault, key: page.key, text, sha256});
      if (!view.isConnected) return;
      last = got;
      sha256 = got.sha256;
      saved = [got.text, got.text.replace(/\n$/, ""), text];
      if (area.value === text && !composing) swap(saved[text.endsWith("\n") ? 0 : 1]);  // the day in `updated`
      if (!got.history) ctx.toast("저장했습니다. 이력에는 남기지 못했고, 다음 저장 때 함께 남습니다.");
    } catch (error) {
      if (!view.isConnected) return;
      refusal = why(error, "저장할");
      if (error.body?.error === "changed") differ(error.body);
    } finally {
      saving = false;
      if (view.isConnected) refresh();
    }
  }

  /** Both texts side by side, and which of them is to stay. */
  function differ(disk) {
    const choose = act => () => {
      refusal = "";
      resume();
      act();
    };
    const back = button("계속 편집", resume);
    conflict.replaceChildren(
      h("p", null, "이 페이지를 연 뒤에 다른 곳에서 고쳤습니다. 다른 줄에는 ≠ 표시가 있습니다. 남길 글을 고릅니다."),
      h("div", {class: "editor-choice"},
        button("내 글로 저장", choose(() => {
          sha256 = disk.sha256;
          save();
        }), {class: "btn btn-primary"}),
        button("디스크의 글 불러오기", choose(async () => {
          sha256 = disk.sha256;
          saved = [disk.text];
          swap(disk.text);
          ctx.toast("디스크의 글을 불러왔습니다. Ctrl+Z를 누르면 내 글이 돌아옵니다.");
          last = await ctx.api.get("/api/page", {vault, key: page.key}).catch(() => last);
        })), back),
      h("div", {class: "editor-lines"}, h("table", null,
        h("thead", null, h("tr", null, h("th", {scope: "col"}, "내 글"), h("th", {scope: "col"}, "디스크의 글"))),
        h("tbody", null, compare(area.value, disk.text).map(pair =>
          h("tr", {class: pair[0] !== pair[1] && "differs"},
            pair.map(line => h("td", {class: line == null && "none"}, line))))))));
    [conflict.hidden, panes.hidden, ask.hidden] = [false, true, true];
    conflict.querySelector(".differs")?.scrollIntoView({block: "center"});
    back.focus({preventScroll: true});
  }

  function resume() {
    [conflict.hidden, panes.hidden, ask.hidden] = [true, false, true];
    area.focus();
  }

  async function leave() {
    const waits = saving;
    await running;
    if (!dirty()) return done();
    if (waits && !conflict.hidden) return;                              // refused: the two texts ask already
    ask.hidden = false;
    ask.querySelector("button").focus();
  }

  async function done() {
    await running;                                                      // `last` is the page that it saves
    if (!view.isConnected) return;
    clearTimeout(timer);
    ctx.setDirty(false);
    close(last);
  }

  // ---------- typing

  /** Put `text` in the place of the characters start to end as if typed: Ctrl+Z takes it back. */
  function type(start, end, text) {
    area.focus();
    area.setSelectionRange(start, end);
    document.execCommand(text ? "insertText" : "delete", false, text);
  }

  /** Make the field hold `text`, by typing over the part that differs. The caret and the lines in view stay. */
  function swap(text) {
    const old = area.value, most = Math.min(old.length, text.length), {selectionStart, selectionEnd, scrollTop} = area;
    let start = 0, end = 0;
    while (start < most && old[start] === text[start]) start++;
    while (end < most - start && old[old.length - 1 - end] === text[text.length - 1 - end]) end++;
    if (old === text) return;
    type(start, old.length - end, text.slice(start, text.length - end));
    if (area.value !== text) area.value = text;                         // half of an emoji cannot be typed
    const moved = at => at <= start ? at : Math.max(start, at + text.length - old.length);
    area.setSelectionRange(moved(selectionStart), moved(selectionEnd));
    area.scrollTop = scrollTop;
  }

  function key(event) {
    const ctrl = event.ctrlKey || event.metaKey;
    if (ctrl && !event.altKey && (event.code === "KeyS" || event.key === "s")) save();
    else if (event.isComposing) return;                                 // the key belongs to the syllable
    else if (!list.hidden && offered(event.key)) { /* done there */ }
    else if (event.key === "Escape") {
      if (conflict.hidden && ask.hidden) leave();
      else resume();
    } else if (event.key !== "Tab" || ctrl || event.altKey || event.target !== area || !indent(event.shiftKey)) return;
    event.preventDefault();
    event.stopPropagation();
  }

  /** Move the list items of the selection under the item above them, or back out. False when the first line is none. */
  function indent(back) {
    const text = area.value, {selectionStart, selectionEnd} = area;
    const start = text.lastIndexOf("\n", selectionStart - 1) + 1;
    const end = (text.indexOf("\n", Math.max(selectionStart, selectionEnd - 1)) + 1 || text.length + 1) - 1;
    const lines = text.slice(start, end).split("\n"), own = ITEM.exec(lines[0])?.[1].length;
    if (own == null) return false;
    let to = back ? 0 : own;                        // where nothing stands above
    for (const line of text.slice(0, start).split("\n").reverse()) {
      const [, {length} = "", mark] = ITEM.exec(line) ?? [];
      if (mark && (back ? length < own : length <= own)) {
        to = back ? length : length + mark.length + 1;
        break;
      }
      if (!mark && /^\S/.test(line)) break;         // the list begins below this line
    }
    if (to === own) return true;
    const moved = lines.map(line => to > own ? line && " ".repeat(to - own) + line
      : line.slice(Math.min(own - to, /^ */.exec(line)[0].length)));
    type(start, end, moved.join("\n"));
    const first = moved[0].length - lines[0].length, all = moved.join("\n").length - (end - start);
    area.setSelectionRange(Math.max(start, selectionStart + first), Math.max(start, selectionEnd + all));
    return true;
  }

  // ---------- the pages offered after [[

  let offers = [], chosen = 0, declined = -1;       // declined: where the [[ stands that Esc closed the list of

  /** The [[ the caret stands behind: [its index, what follows it], or null. */
  function opened() {
    const caret = area.selectionStart, line = area.value.slice(area.value.lastIndexOf("\n", caret - 1) + 1, caret);
    const typed = area.selectionEnd === caret && /\[\[([^[\]|#]*)$/.exec(line);
    return typed ? [caret - typed[0].length, typed[1]] : null;
  }

  function suggest() {
    const [at, typed] = opened() ?? [-1, ""];
    if (at !== declined) declined = -1;
    const wanted = plain(typed), rank = row => {
      const words = [plain(row.title), plain(stem(row))];
      return words.some(word => word.startsWith(wanted)) ? 0 : words.some(word => word.includes(wanted)) ? 1 : 2;
    };
    offers = at < 0 || at === declined ? [] : pages.filter(row => row.locked !== "log" && rank(row) < 2)
      .sort((a, b) => rank(a) - rank(b)).slice(0, OFFERS);
    if (!offers.length) return hide();
    list.replaceChildren(...offers.map((row, i) => h("li", {
      role: "option", id: `editor-offer-${i}`, onmousedown: event => {
        event.preventDefault();                     // the caret stays in the text
        choose(row);
      }}, h("span", null, row.title), h("small", null, row.path.replace(/\.md$/i, "")))));
    point(0);
    list.hidden = false;
    place(at);
  }

  function hide() {
    list.hidden = true;
    area.removeAttribute("aria-activedescendant");
  }

  function point(to) {
    chosen = (to + offers.length) % offers.length;
    [...list.children].forEach((item, i) => item.setAttribute("aria-selected", String(i === chosen)));
    area.setAttribute("aria-activedescendant", `editor-offer-${chosen}`);
  }

  /** What a key does to the open list. False when it means something else. */
  function offered(name) {
    if (name === "ArrowDown") point(chosen + 1);
    else if (name === "ArrowUp") point(chosen - 1);
    else if (name === "Enter" || name === "Tab") choose(offers[chosen]);
    else if (name === "Escape") {
      declined = opened()?.[0] ?? -1;
      hide();
    } else {
      if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(name)) hide();
      return false;
    }
    return true;
  }

  function choose(row) {
    if (composing) {                                // the syllable under way becomes text first
      area.blur();
      area.focus();
    }
    const [at, typed] = opened(), end = at + 2 + typed.length;
    const inTable = /^\s*\|/.test(area.value.slice(area.value.lastIndexOf("\n", at) + 1));
    const name = names.get(stem(row).toLowerCase()) === row.key ? stem(row) : row.path.replace(/\.md$/i, "");
    const label = row.title.replace(/[[\]|`]/g, sign => ({"[": "(", "]": ")", "|": "/", "`": "'"})[sign]);
    type(at, area.value.startsWith("]]", end) ? end + 2 : end,
         label === name || inTable ? `[[${name}]]` : `[[${name}|${label}]]`);       // a | would end the table's cell
  }

  /** The list under the [[ at index `at`, or above it when the field ends there. A copy of the field, with the text up
   *  to there, says where that is. */
  function place(at) {
    const mark = h("span", null, "[[");
    const copy = h("div", {class: "editor-text editor-copy"}, area.value.slice(0, at), mark);
    panes.append(copy);
    copy.style.width = `${area.clientWidth}px`;
    const left = mark.offsetLeft, top = mark.offsetTop - area.scrollTop, under = top + mark.offsetHeight;
    copy.remove();
    if (top < 0 || top > area.clientHeight) return hide();
    const fits = under + list.offsetHeight <= area.clientHeight;
    list.style.left = `${Math.max(0, Math.min(left, area.clientWidth - list.offsetWidth))}px`;
    list.style.top = `${fits ? under : Math.max(0, top - list.offsetHeight)}px`;
  }
}

/** Ask for the type and the title of a new page, make it and go to it. */
export function create(ctx, {type = "concept", title = ""} = {}) {
  const [, folder, name] = /^(?:wiki\/)?(\w+)\/(.+)$/.exec(title) ?? [];      // a link to a page that is not there
  const kind = NEW.find(row => row[1] === folder);
  if (kind) [type, title] = [kind[0], name];
  const vault = ctx.vault;
  const field = h("input", {name: "title", required: true, maxlength: MAX_TITLE, autocomplete: "off"});
  const said = h("p", {class: "editor-said", role: "alert"}), hint = h("p", {class: "editor-hint"});
  const make = button("만들기", null, {class: "btn btn-primary", type: "submit"});
  const kinds = NEW.map(([value, , name, use]) => h("label", {class: `btn editor-type-${value}`}, h("input", {
    type: "radio", name: "type", value, checked: value === type, onchange: () => { hint.textContent = use; }}), name));
  const form = h("form", {onsubmit: submit}, h("h2", {id: "editor-new"}, "새 페이지"),
    h("fieldset", null, h("legend", null, "유형"), kinds), hint,
    h("label", {class: "editor-title"}, "제목", field), said,
    h("div", {class: "editor-choice"}, button("취소", () => dialog.close()), make));
  const dialog = h("dialog", {class: "editor-new", "aria-labelledby": "editor-new",
                              onclose: () => dialog.remove()}, form);
  field.value = title;
  hint.textContent = NEW.find(row => row[0] === type)?.[3] ?? "";
  document.body.append(dialog);
  dialog.showModal();
  field.focus();

  async function submit(event) {
    event.preventDefault();
    make.disabled = true;
    said.replaceChildren("만드는 중");
    try {
      const {key} = await ctx.api.post("/api/page", {vault, type: form.elements.type.value, title: field.value});
      dialog.close();
      ctx.go("wiki", key, vault);
    } catch (error) {
      const {key} = error.body ?? {};
      said.replaceChildren(...key ? ["이름이 같은 페이지가 이미 있습니다. ", button(ctx.tree.get(key)?.title ?? key, () => {
        dialog.close();
        ctx.go("wiki", key, vault);
      })] : [why(error, "만들")]);
      field.focus();
    } finally {
      make.disabled = false;
    }
  }
}

function button(name, onclick, props) {
  return h("button", {type: "button", class: "btn", onclick, ...props}, name);
}

function why(error, verb) {
  const {error: name = "offline", message} = error.body ?? {};
  const reason = name === "frontmatter" ? `머리말을 읽을 수 없어 (${message})`
    : REASONS[name] ?? REASONS[error.status] ?? `오류가 나서 (${message ?? name})`;
  return `${reason} ${verb} 수 없습니다`;
}

// ---------- links, by the rules of lint_structural

const base = key => key.split("/").at(-1);
const stem = row => base(row.path).replace(/\.md$/i, "");
const plain = text => text.toLowerCase().replace(/[\s-]/g, "");

/** Map of every key and every bare name to its key; the first page of the tree has a name that two share. */
function pageNames(pages) {
  const names = new Map();
  for (const {key} of pages) for (const name of [key, base(key)]) if (!names.has(name)) names.set(name, key);
  return names;
}

function find(names, target) {
  const key = target.trim().replaceAll("\\", "/").replace(/^wiki\//i, "").replace(/\.md$/i, "").toLowerCase();
  return names.get(key) ?? names.get(base(key));
}

/** The lines of two texts in pairs [mine, theirs], by a longest common subsequence. Lines that differ stand side by
 *  side, against null when one side has fewer. */
function compare(mine, theirs) {
  const [a, b] = [mine, theirs].map(text => text.replace(/\n$/, "").split("\n")), wide = b.length + 1;
  const common = new Uint32Array((a.length + 1) * wide);        // [i, j]: of the lines from i and from j on
  for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--)
    common[i * wide + j] = a[i] === b[j] ? common[(i + 1) * wide + j + 1] + 1
      : Math.max(common[(i + 1) * wide + j], common[i * wide + j + 1]);
  const pairs = [];
  for (let i = 0, j = 0; i < a.length || j < b.length;) {
    const left = [], right = [];
    while (i < a.length && j < b.length && a[i] === b[j]) pairs.push([a[i++], b[j++]]);
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) break;
      if (j === b.length || i < a.length && common[(i + 1) * wide + j] >= common[i * wide + j + 1]) left.push(a[i++]);
      else right.push(b[j++]);
    }
    for (let n = 0; n < Math.max(left.length, right.length); n++) pairs.push([left[n] ?? null, right[n] ?? null]);
  }
  return pairs;
}
