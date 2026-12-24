// The panel on top of the progress view: what an ingest would do now and what that is expected to cost, and its start,
// once the owner has confirmed both. The server makes the plan again before it starts anything.
import {h} from "../dom.js";
import {clock, count, dollars, result} from "./runs.js";

const USUAL = {"second-brain": 150, "dev-brain": 50};   // calls: the most that the scheduled task of each makes
const BASIS = {                                         // of per_call, how its numbers came about
  vault: n => `이 위키에서 이 엔진과 모델로 한 최근 호출 ${n}번의 평균으로 계산했습니다.`,
  other: n => `이 위키에서는 이 엔진과 모델로 한 호출이 아직 없어, 다른 위키의 최근 호출 ${n}번의 평균으로 계산했습니다.`,
  trial: () => "이 엔진과 모델로 한 호출이 아직 없어, 짧은 소스 3개를 한 번 정리해 본 값으로 어림했습니다. 실제와 크게 다를 수 "
    + "있습니다.",
  model: () => "이 엔진과 모델로 한 호출이 아직 없어, 다른 모델로 짧은 소스 3개를 한 번 정리해 본 값에 이 모델의 API 가격을 적용해 "
    + "어림했습니다. 실제와 크게 다를 수 있습니다.",
  codex: () => "이 엔진과 모델로 한 호출이 아직 없어, Codex로 한 번 시험할 때 쓴 토큰 약 29만 개(대부분 값이 싼 캐시 토큰)에 "
    + "이 모델의 API 가격을 적용해 어림했습니다. 실제와 크게 다를 수 있습니다.",
  unknown: () => "이 엔진과 모델로 한 호출이 아직 없고 이 모델의 가격도 몰라 비용을 어림할 수 없습니다. 시간은 다른 모델로 한 번 시험한 "
    + "값으로 어림했습니다.",
};

/** {node, look}. look() reads and draws what is so now and says whether a run goes; `begun` is called after a start. */
export function makePanel(ctx, begun) {
  let answer, shown, typed = null, asking = false, note = "", asked = 0;
  const node = h("section", {class: "card start", "aria-label": "위키 정리"}, h("p", null, "정리할 소스를 확인하는 중입니다."));

  async function look() {
    const call = ++asked;
    let got;
    try {
      got = await ctx.api.get("/api/ingest", {vault: ctx.vault});
    } catch (error) {
      got = {refused: {text: error.message}};
    }
    if (call === asked && JSON.stringify(got) !== shown) {      // else what is typed or being confirmed stays
      answer = got;
      shown = JSON.stringify(got);
      asking = false;
      draw();
      note = "";
    }
    return Boolean(got.by);
  }

  function draw() {
    const {by, plan, refused, started} = answer;
    node.replaceChildren(h("div", null, h("h2", null, "위키 정리"),
      note && h("p", {class: "bad", role: "alert"}, note), !by && started && ended(started.run),
      by ? blocked(by === "screen" ? going(started) : ELSEWHERE) : refused ? blocked(refused.text)
        : plan.calls ? offer(plan, answer.per_call) : blocked("새로 정리할 소스가 없습니다.")));
  }

  /** The plan with the number of calls to choose. What is expected follows the number. */
  function offer(plan, each) {
    const chosen = () => field.valueAsNumber;
    const fits = () => Number.isInteger(chosen()) && chosen() >= 1 && chosen() <= plan.calls;
    const cost = h("span"), time = h("span");
    const go = h("button", {class: "btn btn-primary", onclick: () => ask(true)}, "정리 시작");
    const field = h("input", {type: "number", min: 1, max: plan.calls,
                              value: Math.min(typed ?? USUAL[ctx.vault], plan.calls),
                              "aria-label": "이번 실행의 호출 수", disabled: asking, oninput: () => {
                                typed = fits() ? chosen() : null;
                                expect();
                              }});
    const expect = () => {
      go.disabled = !fits();
      cost.textContent = fits() ? price(plan, each, chosen()) : `1에서 ${count(plan.calls)}까지 적습니다`;
      time.textContent = fits() ? duration(each, chosen()) : "";
    };
    expect();
    const facts = {"엔진": `${plan.label} (${plan.model})`, "글을 받는 회사": `${plan.company} (${plan.country})`,
                   "기다리는 소스": [plan.files && `${count(plan.files)}개`, plan.parts && `긴 소스 ${count(plan.parts)}조각`]
                     .filter(Boolean).join(", "),
                   "이번 실행의 호출": [field, ` / ${count(plan.calls)}번`], "예상 비용": cost, "예상 시간": time};
    return [h("dl", null, Object.entries(facts).map(([name, value]) =>
        h("div", null, h("dt", null, name), h("dd", null, value)))),
      h("p", null, plan.billed ? `쓴 만큼 ${plan.company} API 계정에 청구됩니다. 실행 한 번에 ${
        dollars(plan.cap_usd)}에 닿으면 호출이 남아도 멈춥니다. `
        : "로그인한 요금제의 사용량을 씁니다. 금액은 청구되는 돈이 아니라, 같은 일을 API로 했을 때의 비용입니다. ",
        BASIS[each.basis](count(each.calls))),
      asking ? confirm(plan, chosen(), cost.textContent, time.textContent) : go];
  }

  function confirm({engine, model, label, company, country, cap_usd}, calls, cost, time) {
    const yes = h("button", {class: "btn btn-primary", onclick: async () => {
      yes.disabled = no.disabled = true;
      try {
        await ctx.api.post("/api/ingest", {vault: ctx.vault, engine, model, calls, cap_usd});
        typed = null;
      } catch (error) {
        note = error.message;
      }
      shown = null;                                     // draw whatever the answer is
      begun();
    }}, "시작"), no = h("button", {class: "btn", onclick: () => ask(false)}, "취소");
    return h("div", {class: "confirm", role: "group", "aria-label": "정리 확인", tabindex: "-1"},
      h("p", null, h("strong", null, `${label} (${model}), 호출 ${count(calls)}번, 비용 ${cost}, 시간 ${time}.`),
        ` 소스의 글을 ${company}(${country})에 보냅니다. 시작할까요?`), yes, no);
  }

  /** To and from the line that asks once more. The focus is on no button then: a second Enter starts nothing. */
  function ask(on) {
    asking = on;
    draw();
    node.querySelector(on ? ".confirm" : ".btn-primary").focus();
  }

  return {node, look};
}

const blocked = why => [h("p", {role: "status"}, why),
  h("button", {class: "btn btn-primary", disabled: true}, "정리 시작")];

const ELSEWHERE = "예약 작업이나 다른 곳에서 시작한 위키 정리가 실행 중입니다. 끝나면 여기서 시작할 수 있습니다.";
const going = ({calls, run}) => `여기서 시작한 위키 정리가 실행 중입니다. 호출 ${count(calls)}번 가운데 ${
  count(run?.calls ?? 0)}번이 끝났습니다. 창을 닫아도 계속 실행됩니다.`;

const ended = run => h("p", {class: run.failed ? "bad" : "well", role: "status"},
  `여기서 시작한 위키 정리 (${clock(run.time)}): ${result(run)}${run.calls ? `, 끝낸 소스 ${count(run.done)}개` : ""}.`);

const word = each => each.calls ? "약" : "어림값";       // without a call to go by, it is a guess

function price({billed, cap_usd}, each, calls) {
  if (each.usd == null) return "모름";
  const all = each.usd * calls, text = all < .01 ? "$0.01 미만" : `${word(each)} ${dollars(all)}`;
  return `${text} ${!billed ? "(청구되지 않음)" : `(${dollars(cap_usd)}${all > cap_usd ? "에서 멈춤" : " 한도"})`}`;
}

function duration(each, calls) {
  const minutes = Math.round(each.seconds * calls / 60), hours = Math.floor(minutes / 60);
  return minutes < 1 ? "1분 이내" : `${word(each)} ${hours ? `${hours}시간 ` : ""}${minutes % 60}분`;
}
