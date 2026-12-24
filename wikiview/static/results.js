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

/** Why a search has no answer. */
export const refusal = error =>
  error.body?.error === "query" ? `이 검색어는 읽을 수 없습니다 (${error.message})` : error.message;
