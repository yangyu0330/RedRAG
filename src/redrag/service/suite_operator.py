"""Console-only support and payment reconciliation. No privileged HTTP endpoint."""

from __future__ import annotations

import argparse
from getpass import getpass
from pathlib import Path

from redrag.service.deployment import load_runtime
from redrag.service.store import StoreError
from redrag.service.suite_billing import merchant, reconcile
from redrag.service.suite_team import alert


def answer(db, ticket, message):
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= 640:
        raise StoreError("invalid_answer")
    row = db.execute(
        """
        UPDATE redrag.suite_tickets SET reply=%s,status='answered',updated_at=clock_timestamp()
        WHERE ticket_id=%s AND status='open' RETURNING project_id
    """,
        (message.strip(), ticket),
    ).fetchone()
    if not row:
        raise StoreError("ticket_unavailable")
    alert(db, row["project_id"], "answered")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("/run/redrag/runtime.json"))
    parser.add_argument("action", choices=("tickets", "answer", "orders", "paid", "refunded"))
    parser.add_argument("id", nargs="?")
    args = parser.parse_args()
    runtime = load_runtime(args.config)
    if runtime.closed() or runtime.quarantine_file.exists():
        raise StoreError("closed")
    with runtime.store._connect() as db:
        if args.action == "tickets":
            for r in db.execute("""
                SELECT ticket_id,topic,code,created_at FROM redrag.suite_tickets
                WHERE status='open' ORDER BY created_at LIMIT 100
            """):
                print(*r.values())
        elif args.action == "answer":
            answer(db, args.id, input("Reply (no credentials or customer data): "))
        elif args.action == "orders":
            for r in db.execute("""
                SELECT order_id,amount,status,expires FROM redrag.suite_orders WHERE mode='transfer'
                AND status IN ('pending','paid') ORDER BY created_at DESC LIMIT 100
            """):
                print(*r.values())
        else:
            if merchant().mode != "transfer":
                raise StoreError("transfer_disabled")
            value = int(input("Confirmed full amount in KRW: "))
            ref = getpass("Verified bank transaction reference: ")
            row = db.execute(
                """
                SELECT project_id FROM redrag.web_projects JOIN redrag.suite_orders USING(project_id)
                WHERE order_id=%s FOR UPDATE OF web_projects
            """,
                (args.id,),
            ).fetchone()
            if not row:
                raise StoreError("unknown_order")
            print(
                reconcile(
                    db,
                    row["project_id"],
                    args.id,
                    value,
                    ref,
                    mode="transfer",
                    refund=args.action == "refunded",
                )
            )


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - never echo a bank reference or database error
        raise SystemExit(
            "No confirmation. Check the operation and existing record before retrying."
        ) from None
