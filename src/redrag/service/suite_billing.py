"""One-time 30-day team passes. Only a trusted operator can reconcile a real transfer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from psycopg import errors
from starlette.concurrency import run_in_threadpool

from redrag.sdk.suite_inventory import require
from redrag.service import suite_team as team
from redrag.service.guided_setup_views import when
from redrag.service.store import StoreError, _new_id
from redrag.service.web_forms import read_form
from redrag.service.web_runs import show, table
from redrag.service.web_suite_views import action, root, view

LABELS = {
    "pending": "확인 대기",
    "paid": "확인 완료",
    "void": "취소",
    "refunded": "환불 확인",
    "expired": "기한 만료",
}


@dataclass(frozen=True)
class Merchant:
    mode: str = "sandbox"
    amount: int = 10000
    instruction: str = "실제 송금 없이 주문과 환불을 시험합니다. 검사 한도는 바뀌지 않습니다."


def merchant(path=Path("/run/redrag/transfer.json")):
    if not path.is_file():
        return Merchant()
    try:
        raw = json.loads(path.read_text("utf8"))
        if (
            set(raw) == {"mode", "amount", "instruction"}
            and raw["mode"] == "transfer"
            and type(raw["amount"]) is int
            and 1 <= raw["amount"] <= 10**8
            and type(raw["instruction"]) is str
            and 1 <= len(raw["instruction"].strip()) <= 500
        ):
            return Merchant(**raw)
    except (ValueError, OSError, TypeError):
        pass
    raise StoreError("invalid_configuration")


def _expire(db, project):
    db.execute(
        """
        UPDATE redrag.suite_orders SET status='expired' WHERE project_id=%s AND status='pending'
        AND expires<=clock_timestamp()
    """,
        (project,),
    )


def order(db, project, config):
    _expire(db, project)
    if db.execute(
        """
        SELECT 1 FROM redrag.suite_orders WHERE project_id=%s AND mode=%s AND (status='pending'
            OR (status='paid' AND active_until>clock_timestamp()))
    """,
        (project, config.mode),
    ).fetchone():
        raise StoreError("billing_pending")
    key = _new_id()
    db.execute(
        """
        INSERT INTO redrag.suite_orders(order_id,project_id,amount,mode,status)
        VALUES(%s,%s,%s,%s,'pending')
    """,
        (key, project, config.amount, config.mode),
    )
    return key


def reconcile(db, project, order_id, amount, reference, *, mode, refund=False):
    """An idempotent full-payment or full-refund receipt. The caller holds the project lock."""
    _expire(db, project)
    row = db.execute(
        """
        SELECT * FROM redrag.suite_orders WHERE project_id=%s AND order_id=%s AND mode=%s FOR UPDATE
    """,
        (project, order_id, mode),
    ).fetchone()
    if (
        not row
        or type(amount) is not int
        or row["amount"] != amount
        or not isinstance(reference, str)
        or not 8 <= len(reference.strip()) <= 160
    ):
        raise StoreError("billing_conflict")
    proof = sha256((mode + "/" + reference.strip()).encode()).digest()
    kind, already = ("refunded", "refund_ref") if refund else ("paid", "provider_ref")
    if row["status"] == kind and row[already] == proof:
        return kind
    if row["status"] != ("paid" if refund else "pending"):
        raise StoreError("billing_conflict")
    field = "plan_until" if mode == "transfer" else "sandbox_until"
    # A receipt may be used for one order and one direction only. Serialize across projects
    # before checking both columns, including refunds on an earlier order.
    db.execute("SELECT pg_advisory_xact_lock(%s)", (int.from_bytes(proof[:8], signed=True),))
    if db.execute(
        "SELECT 1 FROM redrag.suite_orders WHERE provider_ref=%s OR refund_ref=%s", (proof, proof)
    ).fetchone():
        raise StoreError("billing_conflict")
    try:
        if refund:
            if row["provider_ref"] == proof:
                raise StoreError("billing_conflict")
            db.execute(
                """
                UPDATE redrag.suite_orders SET status='refunded',refunded_at=clock_timestamp(),refund_ref=%s
                WHERE order_id=%s
            """,
                (proof, order_id),
            )
            db.execute(
                f"""
                UPDATE redrag.suite_config SET {field}=NULL WHERE project_id=%s AND {field}=%s
            """,
                (project, row["active_until"]),
            )
        else:
            paid = db.execute(
                """
                UPDATE redrag.suite_orders SET status='paid',paid_at=clock_timestamp(),
                    active_until=clock_timestamp()+interval '30 days',provider_ref=%s
                WHERE order_id=%s AND expires>clock_timestamp() RETURNING active_until
            """,
                (proof, order_id),
            ).fetchone()
            if not paid:
                raise StoreError("billing_conflict")
            db.execute(
                f"""
                INSERT INTO redrag.suite_config(project_id,{field}) VALUES(%s,%s)
                ON CONFLICT(project_id) DO UPDATE SET {field}=excluded.{field}
            """,
                (project, paid["active_until"]),
            )
    except errors.UniqueViolation:
        raise StoreError("billing_conflict") from None
    team.alert(db, project, "billing")
    return kind


def install(app, store, require_user):
    route = "/projects/{project}/suite/billing"

    @app.get(route)
    def billing(project: str, user: str = Depends(require_user)):
        cfg = merchant()
        with team.access(store, user, project, "owner") as (db, _):
            rows = db.execute(
                """
                SELECT *,expires<=clock_timestamp() AS expired FROM redrag.suite_orders
                WHERE project_id=%s ORDER BY created_at DESC LIMIT 30
            """,
                (project,),
            ).fetchall()
            usage = team.usage(db, project)
        url = root(project) + "/billing"
        demo = cfg.mode == "sandbox"
        controls = []
        for row in rows:
            sandbox = row["mode"] == "sandbox"
            key = row["order_id"]
            label = "expired" if row["status"] == "pending" and row["expired"] else row["status"]
            buttons = ""
            if label == "pending":
                buttons += action(url, "주문 취소", order=key, intent="void")
            if demo and sandbox and label in ("pending", "paid"):
                buttons += action(
                    url,
                    "시험 입금 확인" if label == "pending" else "시험 환불 확인",
                    order=key,
                    intent="simulate" if label == "pending" else "simulate-refund",
                )
            controls.append(
                [
                    f"{when(row['created_at'])} · {'시험' if sandbox else '입금'}<br><code>{key}</code>",
                    f"{row['amount']:,}원",
                    LABELS[label],
                    when(row["active_until"] if label == "paid" else row["expires"]),
                    buttons,
                ]
            )
        history = (
            table(["주문 번호", "금액", "상태", "만료", "처리"], controls)
            if controls
            else "<p>아직 주문이 없습니다.</p>"
        )
        body = f"""<section class="panel"><h2>{"시험 결제" if demo else "계좌이체 주문"}</h2>
           <p>이 프로젝트는 매월 확장 검사 {usage["limit"]:,}건을 사용할 수 있습니다. 기본은 월 200건,
           팀은 30일 동안 월 2,000건입니다. 자동 갱신하지 않습니다. 모델 이용료는 별도입니다.</p>
           <p>{show(cfg.instruction)}</p>
           <p>주문 금액 {cfg.amount:,}원 · 확인 기한 24시간 · 환불은 사용량과 지원에서 요청하세요.</p>
           {action(url, "시험 주문 만들기" if demo else "팀 이용권 주문", intent="create", order="", mode=cfg.mode, amount=cfg.amount)}
           </section><section class="panel"><h2>결제 내역</h2>{history}</section>"""
        return view(user, project, "요금제와 결제", body, "usage")

    def update(user, project, data):
        cfg = merchant()
        key, intent = data["order"], data["intent"]
        with team.access(store, user, project, "owner") as (db, _):
            if intent == "create":
                require(data.get("mode") == cfg.mode and data.get("amount") == str(cfg.amount))
                order(db, project, cfg)
            elif intent == "void":
                if not db.execute(
                    """
                    UPDATE redrag.suite_orders SET status='void' WHERE order_id=%s AND project_id=%s
                    AND status='pending' AND expires>clock_timestamp() RETURNING 1
                """,
                    (key, project),
                ).fetchone():
                    raise StoreError("billing_conflict")
            elif cfg.mode == "sandbox" and intent in {"simulate", "simulate-refund"}:
                reconcile(
                    db,
                    project,
                    key,
                    cfg.amount,
                    "trial-" + intent + "-" + key,
                    mode="sandbox",
                    refund=intent == "simulate-refund",
                )
            else:
                raise StoreError("not_found")
        return RedirectResponse(root(project) + "/billing", status_code=303)

    @app.post(route)
    async def billing_action(request: Request, project: str, user: str = Depends(require_user)):
        form = await read_form(request, {"intent", "order"}, optional={"mode", "amount"})
        return await run_in_threadpool(update, user, project, form)
