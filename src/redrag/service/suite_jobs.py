"""Schedules only enqueue a single bounded request. The site never calls the customer's app."""

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError
from redrag.sdk.suite_inventory import require
from redrag.service.admission import require_admission
from redrag.service.store import StoreError
from redrag.service.suite_store import current_case, enqueue
from redrag.service.suite_team import INTERVALS, alert


def schedule(db, ref, name, approval, minutes):
    require(minutes in INTERVALS)
    case = current_case(db, ref, name)
    require(case["plan"] and digest(case["plan"]) == approval, "case_changed")
    db.execute(
        """
        UPDATE redrag.suite_cases SET schedule_minutes=%s, next_due=clock_timestamp()+%s*interval '1 minute'
        WHERE project_id=%s AND device_id=%s AND name=%s
    """,
        (minutes or None, minutes or None, *ref, name),
    )
    if not minutes:
        db.execute(
            """
            UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
            WHERE project_id=%s AND device_id=%s AND name=%s AND status='queued' AND trigger='schedule'
        """,
            (*ref, name),
        )


def tick(store):
    with store._connect() as db:
        due = db.execute("""
            SELECT c.project_id,c.device_id,c.name FROM redrag.suite_cases c
            JOIN redrag.guided_devices d USING(project_id,device_id)
            WHERE c.next_due<=clock_timestamp() AND d.state='active'
            ORDER BY c.next_due LIMIT 64
        """).fetchall()
    for row in due:
        ref = row["project_id"], row["device_id"]
        with store._connect() as db:
            require_admission(db)
            if not db.execute(
                "SELECT 1 FROM redrag.web_projects WHERE project_id=%s FOR UPDATE SKIP LOCKED", (ref[0],)
            ).fetchone():
                continue
            case = db.execute(
                """
                UPDATE redrag.suite_cases SET next_due=clock_timestamp()+schedule_minutes*interval '1 minute'
                WHERE project_id=%s AND device_id=%s AND name=%s AND next_due<=clock_timestamp()
                  AND EXISTS(SELECT 1 FROM redrag.guided_devices
                  WHERE project_id=%s AND device_id=%s AND state='active')
                RETURNING name,plan
            """,
                (*ref, row["name"], *ref),
            ).fetchone()
            if not case or not case["plan"]:
                continue
            try:
                enqueue(db, ref, case["name"], digest(case["plan"]), trigger="schedule")
            except LocalError as exc:
                if str(exc) != "suite_locked":
                    raise
                alert(db, ref[0], "skipped")


def cancel(db, project, run):
    if not db.execute(
        """
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE project_id=%s AND run_id=%s AND status='queued' RETURNING 1
    """,
        (project, run),
    ).fetchone():
        raise StoreError("suite_locked")
