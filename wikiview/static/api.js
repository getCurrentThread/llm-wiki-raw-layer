// The server's /api/ routes. The token of this start comes in the address (#t=...) and stays in this tab only.

/** An answer that is no 2xx: .status, and .body, the server's object ({error, ...}). Status 0: no server answered. */
export class ApiError extends Error {
  constructor(status, body) {
    super(body.message ?? body.error);
    this.status = status;
    this.body = body;
  }
}

/** Take the token out of the address, so that it is in no bookmark and no copied address. The browser's history keeps the
 *  address as it was opened; its token ends with the server. True when there was one. */
export function takeToken() {
  const token = /^#t=([\w-]+)$/.exec(location.hash);
  if (!token) return false;
  sessionStorage.setItem("token", token[1]);
  history.replaceState(null, "", "/");
  return true;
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
  if (data.error === "token")
    data.message = "서버가 다시 시작되었습니다. manage.py view를 실행한 창에 표시된 주소로 엽니다.";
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
