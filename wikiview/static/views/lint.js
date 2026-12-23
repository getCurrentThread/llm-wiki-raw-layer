// The findings of lint_structural for one vault, grouped by type. A row opens its page; nothing here changes one.
import {h, placeLink, typeIcon} from "../dom.js";

/** type of a finding -> [name, what it means, the part of its `detail` that a row shows], what breaks something first. */
const FINDINGS = {
  "broken-link": ["깨진 링크", "링크가 가리키는 페이지가 없습니다. 이름이 비슷한 페이지가 있으면 함께 보여 줍니다.", /^(\[\[.*\]\])/],
  "bad-frontmatter": ["잘못된 머리말", "맨 위에 적는 유형, 제목 같은 속성을 읽을 수 없습니다.", /(.*)/],
  "index-path": ["색인의 틀린 경로", "index.md가 페이지를 실제와 다른 폴더로 적었습니다.", /(\[\[.*\]\])/],
  "missing-source": ["없는 출처", "출처로 적은 파일이나 페이지를 찾을 수 없습니다.", /^source (.*) not found$/],
  "index-duplicate": ["색인 중복", "index.md의 여러 줄이 같은 페이지를 적었습니다.", /list it: (.*)/],
  "orphan": ["고아 페이지", "다른 페이지의 본문에서 여기로 오는 링크가 없습니다. 색인, 로그, 개요의 링크는 세지 않습니다."],
  "no-outlinks": ["나가는 링크 없음", "다른 페이지로 가는 링크가 하나도 없습니다."],
};
const SEVERITY = {warning: "경고", info: "참고"};
const LONG = 30;                                        // a group with more rows starts closed

function mount(root, ctx) {
  let gone = false;
  const load = () => ctx.api.get("/api/lint", {vault: ctx.vault}).then(answer => gone || draw(root, ctx, answer), error => {
    if (!gone) root.replaceChildren(h("div", {class: "empty"}, h("p", {class: "big"}, "점검하지 못했습니다"), h("p", null, error.message)));
  });
  root.replaceChildren(h("div", {class: "empty"}, h("div", {class: "spinner"})));
  load();
  addEventListener("pageschange", load);                // the owner mended a page in another window
  return () => {
    gone = true;
    removeEventListener("pageschange", load);
  };
}

function draw(root, ctx, {pages, findings}) {
  // a stub stands for a page of another vault: no link of this vault leads on from it, and none has to
  const todo = findings.filter(finding => ctx.tree.get(finding.page)?.locked !== "stub");
  const types = new Set([...Object.keys(FINDINGS), ...todo.map(finding => finding.type)]);
  const groups = [...types].map(type => group(ctx, type, todo.filter(finding => finding.type === type))).filter(Boolean);
  const none = h("p", {class: "found", role: "status"}, "거르는 말이 든 항목이 없습니다.");
  // drawn again after a page changed, the reader stays where they were
  const old = root.querySelector("input"), typing = old && old === document.activeElement, top = root.scrollTop;
  const opened = new Map([...root.querySelectorAll("details")].map(node => [node.dataset.type, node.open]));
  const input = h("input", {type: "search", placeholder: "제목이나 내용으로 거르기", "aria-label": "점검 항목 거르기", value: old?.value ?? ctx.arg});
  const filter = () => {
    ctx.rename(input.value);                            // back from a page comes to the same rows
    none.hidden = groups.map(show => show.filter(input.value.trim().toLowerCase())).some(Boolean);
  };
  input.addEventListener("input", filter);
  root.replaceChildren(h("div", {class: "lint"},
    h("div", {class: "lint-top"}, h("span", {class: "chip"}, `페이지 ${pages.toLocaleString()}`),
      h("span", {class: "chip"}, `항목 ${todo.length.toLocaleString()}`), todo.length > 0 && input),
    todo.length ? [groups.map(show => show.node), none] : h("p", {class: "big"}, "고칠 것이 없습니다"),
    todo.length < findings.length && h("p", {class: "found"}, `다른 vault의 페이지를 대신하는 자리표시 페이지에서 나온 ${
      (findings.length - todo.length).toLocaleString()}건은 고칠 것이 아니라서 뺐습니다.`)));
  filter();
  for (const node of root.querySelectorAll("details")) node.open = opened.get(node.dataset.type) ?? node.open;
  root.scrollTop = top;
  if (typing) {
    input.focus({preventScroll: true});
    input.setSelectionRange(old.selectionStart, old.selectionEnd);
  }
}

/** The card of one type: {node, filter(word)}, which leaves the rows that hold the word and returns their number. */
function group(ctx, type, findings) {
  if (!findings.length) return null;
  const [name, why, part] = FINDINGS[type] ?? [type, "", /(.*)/];
  const rows = findings.map(finding => row(ctx, finding, part && (part.exec(finding.detail)?.[1] ?? finding.detail)));
  const words = rows.map(node => node.textContent.toLowerCase());
  const count = h("span", {class: "count"});
  const node = h("details", {class: "card", "data-type": type},
    h("summary", null, h("span", {class: `severity ${findings[0].severity}`}, SEVERITY[findings[0].severity]),
      h("strong", null, name), count, h("p", null, why)),
    h("div", {class: "list"}, rows));
  return {node, filter(word) {
    rows.forEach((one, i) => one.hidden = !words[i].includes(word));
    const shown = rows.filter(one => !one.hidden).length;
    node.hidden = !shown;
    node.open = word !== "" || rows.length <= LONG;
    count.textContent = word ? `${rows.length.toLocaleString()}개 가운데 ${shown.toLocaleString()}개` : rows.length.toLocaleString();
    return shown;
  }};
}

function row(ctx, finding, note) {
  const page = ctx.tree.get(finding.page), title = key => ctx.tree.get(key)?.title ?? key;
  const open = key => () => ctx.go("wiki", key);
  return h("div", {class: "finding"},
    placeLink({class: "item", title: finding.page}, open(finding.page), typeIcon(page?.type, 14),
              h("span", {class: "title"}, title(finding.page)), note && h("span", {class: "note"}, note)),
    finding.suggestedTarget && finding.suggestedTarget !== finding.page &&
      h("button", {class: "btn small", title: finding.suggestedTarget, onclick: open(finding.suggestedTarget)},
        `비슷한 페이지: ${title(finding.suggestedTarget)}`));
}

export default {title: "점검", css: "views/lint.css", mount};
