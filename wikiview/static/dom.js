// DOM nodes without HTML: every text given here, a page's or a message's, ends as a text node or an attribute's value.

/** h("button", {class: "btn", onclick: f, disabled: true}, "저장", node, [more]). A null or false prop or child is left
 *  out, true sets an empty attribute, `align` aligns the text. Any other style is set on the node's .style: the page's
 *  CSP refuses a style attribute. */
export function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props ?? {})) {
    if (typeof value === "function") node.addEventListener(name.slice(2), value);
    else if (name === "align") node.style.textAlign = value ?? "";
    else if (value != null && value !== false) node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter(child => child != null && child !== false));
  return node;
}

/** An icon of 24 x 24 from the data of one path, drawn in the colour of the text around it. */
export function icon(path, size = 16) {
  const make = name => document.createElementNS("http://www.w3.org/2000/svg", name);
  const svg = make("svg"), line = make("path");
  for (const [name, value] of Object.entries({class: "icon", viewBox: "0 0 24 24", width: size, height: size,
                                              "aria-hidden": "true"})) svg.setAttribute(name, value);
  line.setAttribute("d", path);
  svg.append(line);
  return svg;
}

/** The types of pages in the order of the tree: [name, icon]. Their colours are --type-<type> in style.css. */
export const TYPES = {
  overview: ["개요", "M4 4h16v16H4zM4 9h16M10 9v11"],
  entity: ["엔티티", "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7M2.5 20v-1a6 6 0 0 1 13 0v1M16 4.3a3.5 3.5 0 0 1 0 6.4"
    + "M18.5 14a6 6 0 0 1 3 5v1"],
  concept: ["개념", "M9 18h6M10 21h4M8.5 14.5a6 6 0 1 1 7 0c-.6.5-.9 1.2-.9 2H9.4c0-.8-.3-1.5-.9-2"],
  source: ["출처", "M12 6v14M12 6C10 4.5 7 4 3 4v14c4 0 7 .5 9 2 2-1.5 5-2 9-2V4c-4 0-7 .5-9 2"],
  synthesis: ["종합", "M12 3 3 8l9 5 9-5zM3 12.5l9 5 9-5M3 17l9 5 9-5"],
  comparison: ["비교", "M12 3v18M6 7 3 14a3 3 0 0 0 6 0zM18 7l-3 7a3 3 0 0 0 6 0zM5 7h14M8 21h8"],
  query: ["질의", "M12 21a9 9 0 1 0-8-5l-1 5 5-1a9 9 0 0 0 4 1M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .8-1 1.5"
    + "M12 16.5v.01"],
  schedule: ["일정", "M4 5h16v16H4zM4 10h16M8 3v4M16 3v4"],
  worklog: ["작업기록", "M4 4h16v16H4zM8 9l3 3-3 3M13 15h4"],
  digest: ["월간요약", "M5 3h14v18H5zM9 8h6M9 12h6M9 16h3"],
  other: ["기타", "M6 3h8l4 4v14H6zM14 3v4h4"],
};
/** `type` when it is one of TYPES, else "other": a page may name any. */
export const known = type => Object.hasOwn(TYPES, type) ? type : "other";
export const typeName = type => TYPES[known(type)][0];
export const typeIcon = (type, size) =>
  h("span", {class: `type-icon type-${known(type)}`}, icon(TYPES[known(type)][1], size));

/** Whether the viewer has this file below static/: the views and the editor are parts of their own. */
export const has = file => document.documentElement.dataset.files.split(" ").includes(`/static/${file}`);

/** A link that is a place in the viewer, not an address: a click or Enter calls `open`. */
export function placeLink(props, open, ...children) {
  return h("a", {role: "link", tabindex: "0", ...props, onclick: open,
                 onkeydown: event => event.key === "Enter" && open(event)}, ...children);
}
