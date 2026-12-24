// What the two searches, over the pages and over the messages, show alike.
import {h, icon} from "./dom.js";

const [START, END] = ["\ue010", "\ue011"];              // around a match in a text (find.MARK)

export const searchBox = input =>
  h("label", {class: "search-box"}, icon("M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14M16 16l5 5", 18), input);

/** A text of the server as text nodes and <mark>s. */
export const marked = text => text.split(START).flatMap((part, i) => {
  if (!i) return part;
  const [match, rest] = part.split(END);
  return [h("mark", null, match), rest];
});

const number = n => n.toLocaleString("ko");
export const counted = (total, shown) =>
  total > shown ? `${number(total)}개 가운데 ${number(shown)}개` : `${number(total)}개`;

const REFUSED = [                                       // what the query language says (rawlayer/search/fts.py)
  [/unbalanced quote/, "큰따옴표(\")의 짝이 맞지 않습니다."],
  [/start with an excluded/, "찾을 낱말을 앞에 적고, 뺄 낱말(-낱말)은 뒤에 적으세요."],
  [/^bad query: OR /, "OR 옆에는 뺄 낱말(-낱말)을 둘 수 없습니다. 뺄 낱말은 맨 뒤에 적으세요."],
  [/column filter/, "콜론(:)이 든 낱말은 큰따옴표로 감싸세요. 예: \"RE:회의\""],
  [/at most \d+ characters/, "검색어가 너무 깁니다. 낱말을 줄이세요."],
];

/** Why a search has no answer. */
export const refusal = error => error.body?.error !== "query" ? error.message
  : REFUSED.find(([said]) => said.test(error.message))?.[1] ?? `이 검색어는 읽을 수 없습니다 (${error.message})`;
