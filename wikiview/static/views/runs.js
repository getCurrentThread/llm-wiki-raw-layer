// How a run of an ingest and its numbers read: the ends of runs and calls in words, counts, money and times.

export const OUTCOMES = {                                      // of a call: engine_types.ENDS
  ok: "성공", error: "실패", timeout: "시간 초과", limit: "사용 한도에 걸려 멈춤",
  setup: "프로그램이나 모델을 쓸 수 없어 멈춤", signin: "로그인이 풀려 멈춤", key: "API 키가 거부되어 멈춤",
  billing: "크레딧이 없거나 결제 한도에 걸려 멈춤", overload: "서비스가 붐비거나 오류가 나 멈춤",
  network: "서비스에 연결하지 못해 멈춤", cap: "정해 둔 비용 한도에 닿아 멈춤", costly: "비용 한도 안에 끝내지 못함",
  unsafe: "프로그램이 허용된 도구를 벗어나 멈춤",
  stop: "한도나 로그인 때문에 멈춤"};                       // before a record said which
export const ENDS = {running: "실행 중", error: "오류로 끝남", killed: "중단됨", recovered: "중단됨 (마지막 호출은 되돌림)",
              refused: "시작하지 않음", busy: "다른 위키 정리가 먼저 시작되어 시작하지 않음"};
const REFUSALS = {                                      // the codes of engines.Refused, else an end of OUTCOMES
  settings: "엔진 설정 파일을 읽지 못함", unknown: "모르는 엔진", locked: "아직 고를 수 없는 엔진",
  "not-allowed": "이 위키에 허용하지 않은 엔진", "not-confirmed": "글을 받을 회사를 확인하지 않은 엔진",
  "no-key": "API 키 파일이 없거나 잘못됨", "no-price": "가격을 모르는 모델",
  setup: "프로그램이 설치되어 있지 않음", signin: "요금제 계정으로 로그인되어 있지 않음"};

export const count = n => n.toLocaleString();
export const dollars = n => `$${n.toFixed(2)}`;
/** The cost of calls, `unpriced` of which no engine told the cost of. */
export const spent = (usd, unpriced) => !unpriced ? dollars(usd) : usd ? `${dollars(usd)} 이상` : "비용 모름";
export const clock = time => time.slice(5, 16).replace("T", " ");              // 2026-11-20T03:04:09 -> 11-20 03:04
export const length = seconds => seconds < 60 ? `${seconds}초` : seconds < 3600 ? `${Math.floor(seconds / 60)}분 ${seconds % 60}초`
  : `${Math.floor(seconds / 3600)}시간 ${Math.floor(seconds % 3600 / 60)}분`;

export function result(run) {
  const outcomes = Object.entries(run.outcomes).map(([outcome, n]) => `${OUTCOMES[outcome]} ${count(n)}`);
  const why = run.end === "refused" && (REFUSALS[run.error] ?? OUTCOMES[run.error]);
  const end = ENDS[run.end] && ENDS[run.end] + (why ? `: ${why}` : "") + (run.error && ` (${run.error})`);
  return [end, ...outcomes].filter(Boolean).join(", ") || "호출 없음";
}
