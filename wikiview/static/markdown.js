// The Markdown the vaults write, as a tree (parse) and as DOM nodes (toDom): headings, paragraphs, lists (nested,
// numbered, tasks), tables, quotes, code, rules, bold, italic, links and [[wiki links]]. Anything else, HTML too, is
// text and stays visible as typed. The text is other people's: no input makes a node that runs, or takes long to read
// (every expression here is linear on a line, and DEPTH bounds the nesting).
import {h, placeLink} from "./dom.js";

const DEPTH = 24;
const FRONT = /^---\n[^]*?\n---[ \t]*(?:\n|$)/;
const ITEM = /^([ \t]*)([-*+]|\d{1,3}[.)])(?:[ \t]+|$)/;            // no year: a line may begin with 2026. 11. 3.
const FENCE = /^[ \t]*(`{3,}|~{3,})[ \t]*([^`]*)$/;
const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+|$)/;
const QUOTE = /^ {0,3}> ?/;
const WIKI = /\[\[([^[\]|#]+)(?:#([^[\]|]*))?(?:\|((?:(?!\[\[)[^\]])*))?\]\]/y;       // lint_structural.LINK
const CELL = new RegExp(String.raw`(?:\\[^]|${WIKI.source}|[^|])*(?:\||$)`, "g");
const LABEL = /(?:[^[\]\\]|\\[^]|\[[^[\]]*\])*/.source;
const PLACE = /<[^<>\n]*>|(?:[^\s()\\]|\\[^\s]|\([^\s()]*\))*/.source;
const LINK = new RegExp(String.raw`\[(${LABEL})\]\(\s*(?!\s)(${PLACE})(?:\s+"[^"]*")?\s*\)`, "y");
const URL_ = /https?:\/\/[!-;=?-~]+/y;                                  // ASCII: a particle may follow it
const PLAIN = /[^\\`[!<*_\nh]+/y;
const VAULTS = ["second-brain", "dev-brain"];

/** The blocks of a page's text, its frontmatter left out:
 *  {type: "heading", level, children} | {type: "paragraph" | "comment", children} | {type: "code", lang, text} |
 *  {type: "quote", blocks} | {type: "list", ordered, start, loose, items: [{checked: null | bool, blocks}]} |
 *  {type: "table", align: ["left" | "center" | "right" | null], head: [children], rows: [[children]]} | {type: "rule"}
 *  children: {type: "text" | "code", text} | {type: "strong" | "em", children} | {type: "break"} |
 *  {type: "link", href, children} | {type: "wiki", target, heading, text} | {type: "page", vault, key, children} */
export function parse(text) {
  return blocks(text.replace(/\r\n?/g, "\n").replace(FRONT, "").split("\n"), 0);
}

function blocks(lines, depth) {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if (!line.trim()) i++;
    else if (m = FENCE.exec(line)) i = fence(lines, i, m, out);
    else if (m = HEADING.exec(line)) {
      const title = line.slice(m[0].length).trim().replace(/(^|\s)#+$/, "");
      out.push({type: "heading", level: m[1].length, children: inline(title)});
      i++;
    } else if (isRule(line)) {
      out.push({type: "rule"});
      i++;
    } else if (depth < DEPTH && QUOTE.test(line)) {
      const start = i;
      while (i < lines.length && QUOTE.test(lines[i])) i++;
      out.push({type: "quote", blocks: blocks(lines.slice(start, i).map(l => l.replace(QUOTE, "")), depth + 1)});
    } else if (depth < DEPTH && ITEM.test(line)) i = list(lines, i, out, depth);
    else if (isTable(lines, i)) i = table(lines, i, out);
    else if (line.startsWith("    ")) {
      const start = i;
      while (i < lines.length && (lines[i].startsWith("    ") || !lines[i].trim())) i++;
      out.push({type: "code", lang: "", text: lines.slice(start, i).map(l => l.slice(4)).join("\n").trimEnd()});
    } else if (/^<!--.*-->$/.test(line.trim())) {
      out.push({type: "comment", children: [{type: "text", text: line.trim()}]});
      i++;
    } else {
      const start = i++;
      while (i < lines.length && lines[i].trim() && !interrupts(lines, i)) i++;
      out.push({type: "paragraph", children: inline(lines.slice(start, i).join("\n").trim())});
    }
  }
  return out;
}

/** Whether line i starts another block though the one before it is a paragraph's. */
function interrupts(lines, i) {
  const item = ITEM.exec(lines[i]);
  return FENCE.test(lines[i]) || HEADING.test(lines[i]) || QUOTE.test(lines[i]) || isRule(lines[i]) || isTable(lines, i)
    || Boolean(item && lines[i].length > item[0].length && (/^[-*+]/.test(item[2]) || parseInt(item[2]) === 1));
}

const isRule = line => /^\s*[-*_]/.test(line) && /^(-{3,}|\*{3,}|_{3,})$/.test(line.replace(/[ \t]/g, ""));

function fence(lines, i, [, mark, lang], out) {
  const start = i + 1, indent = width(lines[i]);
  const closes = line => line.trim().length >= mark.length && line.trim().replaceAll(mark[0], "") === "";
  for (i++; i < lines.length && !closes(lines[i]); i++);
  const text = lines.slice(start, i).map(l => dedent(l, indent)).join("\n").trimEnd();
  out.push({type: "code", lang: lang.trim(), text});
  return i + 1;
}

/** The columns of white space a line starts with; a tab goes to the next multiple of four. */
function width(line) {
  let columns = 0;
  for (const c of line) {
    if (c === " ") columns++;
    else if (c === "\t") columns += 4 - columns % 4;
    else break;
  }
  return columns;
}

/** The line without its first `columns` columns of white space, or without all it has. */
function dedent(line, columns) {
  const has = width(line);
  return " ".repeat(Math.max(0, has - columns)) + line.trimStart();
}

/** A list from line i on. Two columns more than the marker make a line part of the item, under "1. " too, where
 *  CommonMark asks for three. */
function list(lines, i, out, depth) {
  const [, , first] = ITEM.exec(lines[i]), base = width(lines[i]), ordered = !/[-*+]/.test(first);
  const node = {type: "list", ordered, start: ordered ? parseInt(first) : 1, loose: false, items: []};
  let gap = false;                                      // an empty line before the item
  for (let m; i < lines.length && (m = ITEM.exec(lines[i])) && width(lines[i]) < base + 2
              && ordered !== /[-*+]/.test(m[2]) && !isRule(lines[i]);) {
    node.loose ||= gap;
    const inner = width(lines[i]) + m[2].length + 1;
    const own = [lines[i].slice(m[0].length)];
    for (i++; i < lines.length;) {
      let next = i;
      while (next < lines.length && !lines[next].trim()) next++;
      if (next < lines.length && width(lines[next]) >= base + 2) {
        if (next > i) node.loose = true;
        while (i < next) own.push(lines[i++]);
        own.push(dedent(lines[i++], inner));
      } else if (next > i || next === lines.length) {
        gap = true;
        i = next;
        break;
      } else if (ITEM.test(lines[i]) || !own.at(-1).trim() || interrupts(lines, i)) break;
      else own.push(lines[i++].trim());                 // the paragraph goes on without its indent
    }
    const task = /^\[([ xX])\][ \t]+/.exec(own[0]);
    if (task) own[0] = own[0].slice(task[0].length);
    node.items.push({checked: task ? task[1] !== " " : null, blocks: blocks(own, depth + 1)});
  }
  out.push(node);
  return i;
}

/** The cells of a table's line. A | in [[page|name]] parts no cells, so a page that forgot its \ keeps its link. */
function cells(line) {
  const row = line.trim().replace(/^\|/, "");
  const out = Array.from(row.matchAll(CELL), ([cell]) => cell);
  if (!out.at(-1).trim()) out.pop();                    // what follows the last |
  return out.map(cell => cell.replace(/\|$/, "").replaceAll("\\|", "|").trim());
}

function isTable(lines, i) {
  const rule = lines[i + 1];
  if (!lines[i].includes("|") || !rule || !/^[\s|:-]+$/.test(rule) || !rule.includes("-")) return false;
  const marks = cells(rule);
  return marks.every(c => /^:?-+:?$/.test(c)) && marks.length === cells(lines[i]).length;
}

function table(lines, i, out) {
  const align = cells(lines[i + 1]).map(c => c.endsWith(":") ? c.startsWith(":") ? "center" : "right"
    : c.startsWith(":") ? "left" : null);
  const row = line => {
    const got = cells(line);
    return align.map((_, k) => inline(got[k] ?? ""));
  };
  const node = {type: "table", align, head: row(lines[i]), rows: []};
  for (i += 2; i < lines.length && lines[i].includes("|") && !interrupts(lines, i); i++) node.rows.push(row(lines[i]));
  out.push(node);
  return i;
}

/** Where a link of the text may lead: a node without its children, or null when it stays text. */
function destination(typed) {
  const href = typed.replace(/^<|>$/g, "").replace(/\\([!-/:-@[-`{-~])/g, "$1");
  if (/^https?:\/\//i.test(href)) return URL.canParse(href) ? {type: "link", href} : null;
  if (!/^obsidian:\/\/open\?/i.test(href)) return null;
  const query = {};
  for (const pair of href.slice(href.indexOf("?") + 1).split("&")) {
    const [name, value = ""] = pair.split("=", 2);
    try {
      query[name] = decodeURIComponent(value);
    } catch {
      return null;
    }
  }
  if (!VAULTS.includes(query.vault) || !query.file?.startsWith("wiki/")) return {type: "link", href};
  return {type: "page", vault: query.vault, key: query.file.slice(5).replace(/\.md$/i, "").toLowerCase()};
}

function inline(s) {
  const out = [], runs = {"*": 0, "_": 0};              // the runs of * and _ in `out` that wait for their end
  const failed = new Set();                             // lengths of ` runs that nothing further on closes
  const lastWikiEnd = s.lastIndexOf("]]");              // no repeated scan from each [[ to a distant ]]
  const text = t => {
    if (out.at(-1)?.type === "text") out.at(-1).text += t;
    else out.push({type: "text", text: t});
  };
  const match = (re, at) => {
    re.lastIndex = at;
    return re.exec(s);
  };
  let i = 0, m, to;
  while (i < s.length) {
    const c = s[i];
    if (m = match(PLAIN, i)) text(m[0]);
    else if (c === "\\" && /[!-/:-@[-`{-~]/.test(s[i + 1] ?? "")) {
      text(s[i + 1]);
      i += 2;
      continue;
    } else if (c === "`") {
      m = match(/`+/y, i);
      const end = failed.has(m[0].length) ? -1 : closing(s, i + m[0].length, m[0].length);
      if (end < 0) {
        failed.add(m[0].length);
        text(m[0]);
      } else {
        const code = s.slice(i + m[0].length, end).replaceAll("\n", " ");
        out.push({type: "code", text: /^ .* $/.test(code) && code.trim() ? code.slice(1, -1) : code});
        i = end;                                        // and the length of the run, below
      }
    } else if (c === "[" && s[i + 1] === "[" && i > lastWikiEnd) {
      m = ["[["];
      text(m[0]);
    } else if (c === "[" && (m = match(WIKI, i))) {
      const [, target, heading = "", alias] = m;
      const name = target.trim().split("/").at(-1) + (heading && ` › ${heading}`);
      out.push({type: "wiki", target, heading, text: alias?.trim() || name});
    } else if (c === "[" && (m = match(LINK, i))) {
      if (to = destination(m[2])) out.push({...to, children: inline(m[1])});
      else text(m[0]);
    } else if (c === "!" && (m = match(LINK, i + 1))) {  // a picture: there are none here
      m = [`!${m[0]}`];
      text(m[0]);
    } else if (c === "<" && (m = match(/<(https?:\/\/[^\s<>]+)>/y, i)) && (to = destination(m[1])))
      out.push({...to, children: [{type: "text", text: m[1]}]});
    else if (c === "h" && !/\w/.test(s[i - 1] ?? "") && (m = match(URL_, i))
             && (m = [m[0].replace(/(?<![.,;:!?'"*_~`\]])[.,;:!?'"*_~`\]]+$/, "").replace(/^([^(]*)\).*$/, "$1")])
             && (to = destination(m[0])))
      out.push({...to, children: [{type: "text", text: m[0]}]});
    else if (c === "*" || c === "_") {
      m = match(c === "*" ? /\*+/y : /_+/y, i);
      delimiter(out, runs, c, m[0].length, s[i - 1] ?? " ", s[i + m[0].length] ?? " ");
    } else if (c === "\n") {
      m = match(/\n[ \t]*/y, i);
      if (out.at(-1)?.type === "text") out.at(-1).text = out.at(-1).text.trimEnd();
      out.push({type: "break"});
    } else {
      m = [c];
      text(c);
    }
    i += m[0].length;
  }
  return settle(out);
}

/** The index of the next run of exactly n backticks from `at` on, or -1. */
function closing(s, at, n) {
  for (let i = s.indexOf("`", at); i >= 0; i = s.indexOf("`", i)) {
    const start = i;
    while (s[i] === "`") i++;
    if (i - start === n) return start;
  }
  return -1;
}

/** A run of n * or _: it closes the last open run of its kind, and opens one with what is left. Unlike CommonMark, a **
 *  between a punctuation mark and a letter closes: Korean writes particles right after it ("**회의록(초안)**을"). */
function delimiter(out, runs, char, n, before, after) {
  const word = c => /[\p{L}\p{N}_]/u.test(c);
  if (/\S/.test(before) && (char === "*" || !word(after))) {
    while (n && runs[char]) {
      const at = out.findLastIndex(node => node.type === char), inside = out.splice(at + 1);
      for (const node of inside) if (node.type in runs) runs[node.type]--;
      const children = settle(inside), depth = 1 + Math.max(0, ...children.map(node => node.depth ?? 0));
      const use = Math.min(2, n, out[at].n);
      n -= use;
      if (!(out[at].n -= use)) {
        out.pop();
        runs[char]--;
      }
      out.push({type: use === 2 ? "strong" : "em", children, depth});
      if (depth === DEPTH) {                            // no deeper: what is still open is text
        out.splice(0, out.length, ...settle(out));
        runs["*"] = runs._ = 0;
      }
    }
  }
  if (n && /\S/.test(after) && (char === "*" || !word(before))) {
    runs[char]++;
    out.push({type: char, n});
  } else if (n) out.push({type: "text", text: char.repeat(n)});
}

/** The nodes with the runs of * and _ that nothing closed as text, and neighbouring texts as one. */
function settle(nodes) {
  const out = [];
  for (let node of nodes) {
    if (node.type === "*" || node.type === "_") node = {type: "text", text: node.type.repeat(node.n)};
    const before = out.at(-1);
    if (node.type === "text" && before?.type === "text")
      out[out.length - 1] = {type: "text", text: before.text + node.text};
    else out.push(node);
  }
  return out;
}

/** The nodes of `blocks`. ctx: {targets: {target as typed: key}, days: {date: [source]}, openPage(key, heading, vault),
 *  openDay(day, element), missing(target)}; heading, vault and missing may be left out. A target not in `targets` leads
 *  nowhere: it is shown so, and a click calls missing. */
export function toDom(blocks, ctx) {
  const {targets = {}, days = {}, openPage, openDay, missing} = ctx, dated = Object.keys(days).length > 0;

  function text(value, linked) {
    if (!dated || linked) return value;
    return value.split(/(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)/).map(part => !Object.hasOwn(days, part) ? part
      : h("button", {class: "day", title: "이 날의 원문 열기", onclick: event => openDay(part, event.currentTarget)}, part));
  }

  function nodes(children, linked = false) {
    return children.map(node => {
      switch (node.type) {
        case "text": return text(node.text, linked);
        case "code": return h("code", null, node.text);
        case "strong": case "em": return h(node.type, null, nodes(node.children, linked));
        case "break": return h("br");
        case "link": return h("a", {class: "outside", href: node.href, target: "_blank", rel: "noopener noreferrer"},
                              nodes(node.children, true));
        case "page": return placeLink({class: "wikilink", title: node.vault}, () => openPage(node.key, "", node.vault),
                                      nodes(node.children, true));
        case "wiki":
          if (Object.hasOwn(targets, node.target))
            return placeLink({class: "wikilink"}, () => openPage(targets[node.target], node.heading), node.text);
          const props = {class: "wikilink missing", title: "아직 없는 페이지"};
          return missing ? placeLink(props, () => missing(node.target), node.text) : h("span", props, node.text);
      }
    });
  }

  function block(node) {
    switch (node.type) {
      case "heading": return h(`h${node.level}`, null, nodes(node.children));
      case "paragraph": return h("p", null, nodes(node.children));
      case "comment": return h("p", {class: "comment"}, nodes(node.children));
      case "rule": return h("hr");
      case "code": return h("pre", {"data-lang": node.lang || null, tabindex: "0"}, h("code", null, node.text));
      case "quote": return h("blockquote", null, node.blocks.map(block));
      case "table": return h("div", {class: "table-scroll", tabindex: "0"}, h("table", {class: "table"},
        h("thead", null, h("tr", null, node.head.map((cell, k) => h("th", {align: node.align[k]}, nodes(cell))))),
        h("tbody", null, node.rows.map(row =>
          h("tr", null, row.map((cell, k) => h("td", {align: node.align[k]}, nodes(cell))))))));
      case "list": return h(node.ordered ? "ol" : "ul", {start: node.ordered && node.start !== 1 ? node.start : null},
        node.items.map(({checked, blocks: own}) => h("li", {class: checked == null ? null : "task"},
          checked != null && h("input", {type: "checkbox", disabled: true, checked}),
          own.map(b => b.type === "paragraph" && !node.loose ? h("span", null, nodes(b.children)) : block(b)))));
    }
  }

  const out = document.createDocumentFragment();
  out.append(...blocks.map(block));
  return out;
}
