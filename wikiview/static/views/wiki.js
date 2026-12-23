// A page of the wiki to read, and in the right panel what it is, what it stands on and what is around it.
import {h, has, icon, placeLink, typeIcon, typeName, known} from "../dom.js";
import {parse, toDom} from "../markdown.js";

const PENCIL = "M4 20l1-5L16 4l4 4L9 19zM14 6l4 4";
const PLUS = "M12 5v14M5 12h14";
const MANY = 50;                                        // links of one section before 더 보기
const LOCKED = {schedule: "일정 페이지는 스크립트가 다시 쓰므로 여기서 고칠 수 없습니다.",
                stub: "다른 vault로 옮긴 페이지의 자리표시라 고칠 수 없습니다.",
                log: "색인과 기록은 자동으로 쓰므로 여기서 고칠 수 없습니다."};
const editor = has("editor.js") ? import("../editor.js") : Promise.resolve(null);
const scrolled = new Map();                             // place in the tab's history -> how far its page was read
let wanted = null;                                      // {key, heading} of a link to a heading, until its page is there

function mount(root, ctx) {
  const place = history.state.n;
  let gone = false;
  const open = (key, heading = "", vault = ctx.vault) => {
    if (heading) wanted = {key, heading};
    if (heading && key === ctx.arg && vault === ctx.vault) toHeading(root);
    else ctx.go("wiki", key, vault);
  };

  function read(page) {
    ctx.setTitle(page.title);
    const blocks = parse(page.text), names = Object.values(page.days).flat();
    if (blocks[0]?.type === "heading" && blocks[0].children.map(c => c.text ?? "").join("") === page.title) blocks.shift();
    const create = title => editor.then(e => e?.create(ctx, {title}));
    const body = h("div", {class: "prose"}, toDom(blocks, {
      targets: page.targets, days: page.days, openPage: open, openDay: (day, from) => openDay(ctx, page.days[day], day, from),
      missing: create}));
    const actions = h("div", {class: "actions"});
    const article = h("article", {class: "sheet"},
      h("header", null, h("h1", null, page.title), actions,
        h("div", {class: "facts"}, h("span", {class: "chip"}, typeIcon(page.type, 13), typeName(page.type)),
          page.updated && h("span", null, `${page.updated} 수정`), page.tags.map(tag => h("span", {class: "tag"}, `#${tag}`)))),
      page.locked && h("p", {class: "locked"}, LOCKED[page.locked]),
      blocks.length ? body : h("p", {class: "empty"}, "본문이 없습니다."));
    root.replaceChildren(article);
    ctx.setPanel(panel(page, ctx, open, create));
    editor.then(e => {
      if (!e || gone) return;
      actions.append(...[
        !page.locked && h("button", {class: "btn", onclick: () => {
          e.edit(root, ctx, page, after => {
            if (gone) return;
            if (after) ctx.refresh();                   // the tree shows its title
            read(after ?? page);
          });
        }}, icon(PENCIL, 14), "편집"),
        h("button", {class: "btn", onclick: () => e.create(ctx, {})}, icon(PLUS, 14), "새 페이지")].filter(Boolean));
    });
  }

  ctx.setTitle(ctx.tree.get(ctx.arg)?.title ?? "위키");
  ctx.api.get("/api/page", {vault: ctx.vault, key: ctx.arg}).then(page => {
    if (gone) return;
    if (!ctx.tree.has(page.key)) ctx.refresh();         // made since the tree was read
    read(page);
    if (wanted?.key === page.key) toHeading(root);
    else root.scrollTop = scrolled.get(place) ?? 0;
    wanted = null;
  }).catch(error => {
    if (gone) return;
    ctx.setPanel(null);
    root.replaceChildren(h("div", {class: "empty"},
      h("p", {class: "big"}, error.status === 404 ? "없는 페이지입니다" : "페이지를 열지 못했습니다"),
      h("p", null, error.status === 404 ? ctx.arg : error.message)));
  });
  return () => {
    gone = true;
    scrolled.set(place, root.scrollTop);
  };
}

function toHeading(root) {
  const same = text => text.replace(/\s+/g, " ").trim().toLowerCase();
  const found = [...root.querySelectorAll(".prose :is(h1, h2, h3, h4, h5, h6)")]
    .find(node => same(node.textContent) === same(wanted.heading));
  found?.scrollIntoView({block: "start"});
}

/** Open the day in the one source that has it, or let the reader choose among several. */
function openDay(ctx, names, day, from) {
  const go = name => ctx.go("sources", `${name}|${day}`);
  if (names.length === 1) return go(names[0]);
  const menu = h("div", {class: "menu", popover: "auto", role: "menu", ontoggle: event => event.newState === "closed" && menu.remove()},
                 names.map(name => h("button", {role: "menuitem", onclick: () => {
                   menu.remove();
                   go(name);
                 }}, sourceName(name))));
  const {left, bottom} = from.getBoundingClientRect();
  document.body.append(menu);
  menu.style.left = `${left}px`;
  menu.style.top = `${bottom + 4}px`;
  menu.showPopover();
  menu.firstChild.focus();
}

/** A source's name without the parts that tell a reader nothing: ".md" and the id of a room. */
const sourceName = name => name.replace(/\.md$/i, "").replace(/ \([0-9a-f]{8}\)/g, "").split("/").join(" › ");

// ---------- the right panel

function panel(page, ctx, open, create) {
  const link = (ref, ...more) => placeLink({class: "item", title: ref.title}, () => open(ref.key, "", ref.vault),
                                           typeIcon(ref.type, 14), h("span", {class: "name"}, ref.title), ...more);
  const sources = page.sources.map(source => {
    const name = h("span", {class: "name"}, sourceName(source.name));
    if (source.kind === "raw") return placeLink({class: "item", title: source.name}, () => ctx.go("sources", source.name),
                                                typeIcon("source", 14), name);
    return source.kind === "page" ? link({...ctx.tree.get(source.key), key: source.key})
      : h("div", {class: "item lost", title: source.name}, typeIcon("other", 14), name, h("span", {class: "chip"}, "파일 없음"));
  });
  const lost = page.broken.map(target => {
    const row = h("div", {class: "item lost"}, h("span", {class: "name"}, target));
    editor.then(e => e && row.append(h("button", {class: "btn small", onclick: () => create(target.split("/").at(-1))}, "만들기")));
    return row;
  });
  return h("div", {class: "info"},
    section("정보", null, [h("dl", null, [
      ["유형", h("span", {class: "typed"}, typeIcon(page.type, 14), typeName(page.type), known(page.type) !== page.type && ` (${page.type})`)],
      ["만든 날", page.created], ["고친 날", page.updated], ["파일", page.path]]
      .filter(([, value]) => value).map(([name, value]) => [h("dt", null, name), h("dd", null, value)]))]),
    section("출처", page.sources.length, sources),
    section("관련 페이지", page.related.length, page.related.map(ref => ref.missing
      ? h("div", {class: "item lost"}, typeIcon("other", 14), h("span", {class: "name"}, ref.missing), h("span", {class: "chip"}, "없음")) : link(ref))),
    section("이 페이지를 가리키는 페이지", page.inbound.length, page.inbound.map(ref => link(ref, h("span", {class: "snippet"}, ref.snippet)))),
    section("나가는 링크", page.outbound.length, page.outbound.map(ref => link(ref))),
    section("없는 페이지로 가는 링크", page.broken.length, lost));
}

/** A part of the panel that folds; nothing when it is empty. */
function section(title, count, rows) {
  if (!rows.length) return null;
  const list = h("div", {class: "list"}, rows.slice(0, MANY));
  if (rows.length > MANY) list.append(h("button", {class: "btn small", onclick: event => event.currentTarget.replaceWith(...rows.slice(MANY))},
                                        `${rows.length - MANY}개 더 보기`));
  return h("details", {open: true}, h("summary", null, title, count != null && h("span", {class: "count"}, count)), list);
}

export default {name: "wiki", title: "위키", mount};
