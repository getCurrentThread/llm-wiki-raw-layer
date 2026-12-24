// The server's /api/ routes. The token of this start comes by the address (takeKey) and stays in this tab only.

/** An answer that is no 2xx: .status, and .body, the server's object ({error, ...}). Status 0: no server answered. */
export class ApiError extends Error {
  constructor(status, body) {
    super(body.message ?? body.error);
    this.status = status;
    this.body = body;
  }
}

/** Whether the address holds a key: #t=, the token (manage.py view), or #k=, a ticket the server gives the token for,
 *  once (the app). */
export const hasKey = () => /^#[tk]=/.test(location.hash);

/** Take the key out of the address, so that it is in no bookmark and no copied address. The browser's history keeps the
 *  address as it was opened; its token ends with the server, its ticket was used. */
export async function takeKey() {
  const kind = location.hash[1], key = location.hash.slice(3);
  history.replaceState(null, "", "/");
  sessionStorage.setItem("by", kind === "k" ? "app" : "view");
  sessionStorage.setItem("token", kind === "k" ? (await post("/api/session", {ticket: key})).token : key);
}

/** How to open the viewer again, said for what opened this tab; for both when it came without a key. */
export function reopen() {
  const app = "이 창을 닫고 llm-wiki를 다시 실행합니다.";
  const view = "manage.py view를 실행한 창에 표시된 주소로 엽니다. 창이 없으면 다시 실행합니다.";
  return {app, view}[sessionStorage.getItem("by")] ?? `llm-wiki를 실행하거나, ${view}`;
}

async function call(method, path, body) {
  const headers = {"X-Wiki-Token": sessionStorage.getItem("token") ?? ""};
  if (body) headers["Content-Type"] = "application/json";
  let answer;
  try {
    answer = await fetch(path, {method, headers, body: body && JSON.stringify(body)});
  } catch {
    throw new ApiError(0, {error: "offline", message: "서버가 답하지 않습니다."});
  }
  const data = await answer.json();
  if (data.error === "token") data.message = `서버가 다시 시작되었습니다. ${reopen()}`;
  if (!answer.ok) throw new ApiError(answer.status, data);
  return data;
}

/** api.get("/api/page", {vault, key}); a param that is null or "" is left out. */
export const get = (path, params = {}) => {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value != null && value !== ""));
  return call("GET", `${path}?${query}`);
};
export const put = (path, body) => call("PUT", path, body);
export const post = (path, body) => call("POST", path, body);
