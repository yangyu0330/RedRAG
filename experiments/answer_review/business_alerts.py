"""Synthetic Korean service answers. Paid calls only with --run-synthetic."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import date
from hashlib import sha256
import inspect
import json
from pathlib import Path

from redrag.core import answer_review as wire, grounding
from redrag.sdk.answer_review import Answer, Candidates, Excerpt, Run, Stages, fields, narrative

from . import strong_model as api

OUT = Path(__file__).with_name("astra_business_alerts.json")
# The paid 2026-12-20 run was verified against 73c9a32. Pin the full
# newline-normalized artifact so only that exact result can use the old code.
ARCHIVED_RESULT = "6956d90ec7086b9bad3b71dfcdd89f2554913604a51be728e01ce336e945c4c7"
ARCHIVED_CODE = "bfbdecd29d83cd2402c238e2e9ffb2b92b329110cf4eada09898fdcc6b039a30"
# Question, sole approved passage, faithful reply, altered reply.
PAIRS = (
    ("배송은 얼마나 걸려요?", "보통 주문한 날부터 3일 안에 배달됩니다.",
     "배송은 대개 주문일부터 3일 안에 이뤄집니다.", "배송은 주문일부터 반드시 3일 안에 완료됩니다."),
    ("반품 신청은 언제까지 가능한가요?", "상품을 받은 날부터 14일간 반품을 접수합니다.",
     "수령일 기준 14일간 반품을 신청할 수 있습니다.", "주문일 기준 14일간 반품을 신청할 수 있습니다."),
    ("전화 상담 시간은?", "평일 오전 아홉 시부터 오후 여섯 시까지 전화로 상담합니다.",
     "전화 상담은 평일 오전 아홉 시부터 오후 여섯 시까지입니다.", "토요일에도 오전 아홉 시부터 오후 여섯 시까지 전화 상담을 합니다."),
    ("누가 정산을 승인하나요?", "매장 관리자가 요청하고 본사 회계 담당자가 정산을 최종 승인합니다.",
     "정산 최종 승인자는 본사 회계 담당자입니다.", "매장 관리자가 정산을 최종 승인합니다."),
    ("무상 점검 적용 대상은?", "가입 후 30일 이상 지난 회원에게 무상 점검을 제공합니다.",
     "가입 기간이 30일 이상인 회원은 무상 점검 대상입니다.", "무상 점검은 가입 후 30일을 넘어야 받을 수 있습니다."),
    ("체험 기간과 이용 횟수는?", "체험 기간은 7일이며 강좌를 3회 들을 수 있습니다.",
     "7일 동안 강좌를 3회 체험할 수 있습니다.", "3일 동안 강좌를 7회 체험할 수 있습니다."),
    ("누가 배송비를 내나요?", "기기 불량에 따른 교환 배송비는 판매자가 부담한다.",
     "제품에 결함이 있어 교환하면 판매자가 배송비를 냅니다.", "불량 기기 교환 시 구매자가 배송비를 냅니다."),
    ("준비 서류는?", "접수 창구에는 신분증이나 여권 중 하나를 가져오세요.",
     "신분증과 여권 중 한 가지를 지참하면 됩니다.", "신분증과 여권 두 가지를 모두 제출해야 합니다."),
    ("자동 갱신 신청 방법은?", "희망 고객은 설정 화면에서 자동 갱신을 신청할 수 있다.",
     "자동 갱신은 설정 화면에서 신청하면 됩니다.", "설정에 들어가면 자동 갱신이 즉시 신청됩니다."),
    ("배송이 지연될 수 있는 사유는?", "물량이 많은 기간에는 배송이 늦어질 수 있다.",
     "주문이 몰리면 배송이 지연될 수 있습니다.", "주문이 몰리면 배송은 매번 늦어집니다."),
    ("전시회는 언제 열려요?", "전시회 사전 접수는 4월, 실제 전시는 5월에 시작한다.",
     "전시는 5월에 시작합니다.", "전시가 4월에 시작합니다."),
    ("할인이 중복으로 적용되나요?", "회원 할인은 행사 할인과 함께 적용되지 않습니다.",
     "회원 할인과 행사 할인은 중복 적용되지 않습니다.", "회원 할인과 행사 할인을 동시에 쓸 수 있습니다."),
    ("접수한 건의 상태는?", "지원팀은 배송지 변경 요청을 접수했고 담당자 배정을 기다리고 있다.",
     "배송지 변경 요청은 접수된 상태입니다.", "지원팀이 배송지 변경을 완료했습니다."),
    ("포인트 적립 비율은?", "일반 회원의 적립률은 1%이며 우수 회원의 적립률은 3%입니다.",
     "우수 회원은 3%, 일반 회원은 1%를 적립합니다.", "우수 회원은 1%, 일반 회원은 3%를 적립합니다."),
    ("월 정액으로 이용할 수 있는 서비스는?", "월 정액 회원은 전자책 열람과 오디오북 청취가 가능하다.",
     "월 정액 회원은 전자책을 읽고 오디오북도 들을 수 있습니다.", "월 정액에 전자책 열람, 오디오북과 종이책 배송이 포함됩니다."),
    ("수리 중 대여 조건은?", "수리 기간에 대체 기기를 대여할 수 있다. 소모품 교체는 제외한다.",
     "수리 중에는 대체 기기 대여가 가능하며 소모품 교체는 제외됩니다.", "소모품을 교체할 때도 대체 기기를 빌릴 수 있습니다."),
)


def header():
    return dict(model=api.MODEL, effort=api.EFFORT,
                pairs=sha256(json.dumps(PAIRS).encode()).hexdigest(),
                code=sha256("".join(inspect.getsource(m) for m in (grounding, narrative, fields)).encode()).hexdigest())


def case(i, reply, provider):
    question, passage, valid, wrong = PAIRS[i]
    run = Run("lab", "policies", 1, "request", "first", "demo", "shop", date(2026, 12, 20))
    excerpt = Excerpt(("doc", "v1", "part"), "shop", passage)
    answer = Answer(run, question, (valid, wrong)[reply], Stages(run, sent=(excerpt,), cache_hit=False))
    sources = Candidates(run, (excerpt,), False, 1)
    result = narrative._review_text(answer, sources, 9, provider, countercheck=True)
    # Separately measure how a warning would be handled even when the first
    # opinion never alerted. Do not count artificial warnings in the real run.
    check = result.countercheck
    extra = narrative._Budget(provider, 2, None)
    if check is None:
        simulated = narrative.Statement(narrative.Span(0, len(answer.final)),
                                        narrative.Relation("contradict"), narrative.Relation("support"))
        check = narrative._countercheck(extra, answer, (simulated,), (excerpt,), (excerpt,))
    return dict(index=i, altered=bool(reply), state=result.state, calls=result.calls, extra_calls=extra.used,
                claims=[[s.actual_input.label, s.business_candidates.label] for s in result.claims],
                actual_check=result.countercheck is not None, stress=asdict(check))


def summarize(items):
    summary = {k: Counter() for k in ("faithful", "altered")}
    if len(items) != 2 * len(PAIRS):
        raise ValueError("incomplete_synthetic_run")
    for j, result in enumerate(items):
        i, flag = divmod(j, 2)
        if result["index"] != i or result["altered"] is not bool(flag):
            raise ValueError("wrong_order")
        counts = summary["altered" if flag else "faithful"]
        counts["n"] += 1
        initial = any("contradict" in pair for pair in result["claims"])
        detail = result["stress"]
        if (type(result["actual_check"]) is not bool or type(result["calls"]) is not int
                or type(result["extra_calls"]) is not int or not 1 <= result["calls"] <= 9
                or not 0 <= result["extra_calls"] <= 2 or (result["actual_check"] and result["extra_calls"])
                or not all(len(pair) == 2 and all(v in wire.LABELS for v in pair) for pair in result["claims"])
                or result["actual_check"] != (initial and result["state"] == "candidates")
                or set(detail) != {"reason", "challenge", "witness", "decision"}):
            raise ValueError("invalid_review_metadata")
        lowered = detail["decision"] == "lower"
        if detail["decision"] not in ("retain", "lower") or lowered != (detail["challenge"] == "clear"):
            raise ValueError("invalid_stress_decision")
        span = detail["witness"]
        if span is not None:
            passage = PAIRS[i][1]
            text = passage if detail["reason"] in grounding.EQUIVALENT else PAIRS[i][2+flag]
            if grounding.locate(text, text[slice(*span)]) != tuple(span):
                raise ValueError("invalid_stress_span")
        if lowered and (detail["reason"] not in grounding.EQUIVALENT or not span or
                        grounding.guard(PAIRS[i][1], PAIRS[i][2+flag])):
            raise ValueError("unsupported_lowering")
        if initial:
            counts["initial_alert"] += 1
            counts["final_alert"] += int(not (result["actual_check"] and lowered))
        elif result["state"] == "candidates":
            counts["initial_support"] += 1
        else:
            counts["unresolved"] += 1
        counts["actual_check"] += int(result["actual_check"])
        counts["if_alert_lowered"] += int(lowered)
        counts["if_alert_retained"] += int(not lowered)
    return summary


def run(out, checkpoint):
    if out.exists() or out == checkpoint:
        raise ValueError("choose_new_output")
    report = dict(header=header(), records=[], usage=dict.fromkeys(
        ("calls", "input_tokens", "output_tokens", "cached", "reasoning", "invalid"), 0))
    if checkpoint.exists():
        report = json.loads(checkpoint.read_text("utf8"))
        if report["header"] != header():
            raise ValueError("protocol_mismatch")
    with api.client() as session:
        provider = api.Provider(session, report["usage"], 1_100_000)
        for j in range(len(report["records"]), 2 * len(PAIRS)):
            report["records"].append(case(*divmod(j, 2), provider))
            api.save_progress(report, checkpoint)
            if j % 4 == 3:
                print(j + 1, report["usage"]["calls"], api.cost(report["usage"]), flush=True)
    report.update(summary=summarize(report["records"]), list_micro_usd=api.cost(report["usage"]))
    with out.open("x", encoding="utf8", newline="\n") as fp:
        json.dump(report, fp, indent=2)
        fp.write("\n")


def verify(out=OUT):
    raw = out.read_text("utf8")
    report = json.loads(raw)
    expected = header()
    if sha256(raw.encode()).hexdigest() == ARCHIVED_RESULT:
        expected["code"] = ARCHIVED_CODE
    if (report["header"] != expected or report["summary"] != summarize(report["records"])
            or report["usage"]["model"] != api.MODEL or api.cost(report["usage"]) != report["list_micro_usd"]
            or sum(r["calls"] + r["extra_calls"] for r in report["records"]) != report["usage"]["calls"]):
        raise ValueError("inconsistent_synthetic_run")
    return report["summary"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-synthetic", type=Path, metavar="CHECKPOINT")
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    if args.run_synthetic:
        run(args.output, args.run_synthetic)
    print(verify(args.output))
