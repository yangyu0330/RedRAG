"""One approved device per project, with fresh scopes for each app request."""

from __future__ import annotations

from contextlib import contextmanager
import hmac
import hashlib
import re
import time

from psycopg import IsolationLevel, errors
from psycopg.types.json import Jsonb

from redrag.core.source_answer import load_answer_public_key
from redrag.sdk.ledger import identifier
from redrag.service import guided_coverage as coverage
from redrag.service import guided_inventory as inventory
from redrag.service import guided_ordinary as ordinary
from redrag.service import guided_questions as questions
from redrag.service.admission import require_admission
from redrag.service.guided_evidence import checked_sample, evaluate_packet, match_sample, new_request
from redrag.service.guided_plan import MAX_RETRIES, NOTES, decisions, expired, freeze, recheck, selection
from redrag.core import answer_review as wire
from redrag.core.answer_privacy import review_counts, valid_history
from redrag.service.guided_results import guided_report, normal_marker_missing, reference_ready
from redrag.service.reports import SourcePolicies
from redrag.service.store import StoreError, _id, _new_id, _token_hash


def _policy_cards(db, projects):
    """Read current approvals and the latest linked result without loading signed evidence."""
    if not projects:
        return {}
    rows = db.execute("""
        SELECT d.project_id, c.total, c.ready, c.changed, r.run_id, r.status, r.name,
               r.verdict, r.family, r.checked_at, r.current_plan, r.comparison, r.recheck
        FROM redrag.guided_devices d
        JOIN LATERAL (
            SELECT count(*) AS total,count(plan) AS ready,max(updated_at) AS changed
            FROM redrag.suite_cases WHERE project_id=d.project_id AND device_id=d.device_id
        ) c ON c.total>0
        LEFT JOIN LATERAL (
            SELECT x.run_id,x.status,x.name,x.result->>'verdict' AS verdict,x.plan#>>'{offer,family}' AS family,
                   x.result->>'comparison' AS comparison,x.prior_id IS NOT NULL AS recheck,
                   greatest(x.created_at,x.started_at,x.finished_at) AS checked_at,
                   EXISTS(SELECT 1 FROM redrag.suite_cases a WHERE a.project_id=d.project_id
                          AND a.device_id=d.device_id AND a.name=x.name AND a.plan=x.plan) AS current_plan
            FROM redrag.suite_runs x WHERE x.project_id=d.project_id AND x.device_id=d.device_id
            AND (x.created_at>clock_timestamp()-interval '30 days' OR x.status IN ('running','blocked'))
            ORDER BY (x.status IN ('blocked','running')) DESC, x.created_at DESC LIMIT 1
        ) r ON true
        WHERE d.state='active' AND d.project_id=ANY(%s)
    """, (projects,)).fetchall()
    return {r["project_id"]:r for r in rows}


def _device_key(project, token):
    if type(token) is not str or not re.fullmatch("[0-9a-f]{64}", token):
        raise StoreError("unauthorized")
    return hmac.digest(bytes.fromhex(token), ("redrag-device-1/" + project + "/observation").encode(), "sha256")


def _token(token):
    if type(token) is not str or not re.fullmatch("[0-9a-f]{64}", token):
        raise StoreError("unauthorized")
    return _token_hash(token)


def _test(db, project, device, name, version=None):
    row = db.execute("""
        SELECT * FROM redrag.guided_tests WHERE (project_id,device_id,test_name)=(%s,%s,%s)
    """, (project, device, name)).fetchone()
    if not row:
        raise StoreError("not_found")
    if version is not None and str(row["version"]) != version:
        raise StoreError("test_changed")
    return row


def _waiting(db, row):
    return db.execute("""
        SELECT * FROM redrag.guided_runs WHERE (project_id,device_id,test_name)=(%s,%s,%s) AND status='waiting'
        AND created_at>clock_timestamp()-interval '30 days'
    """, (row["project_id"], row["device_id"], row["test_name"])).fetchone()


def _get_run(db, project, run_id):
    value = db.execute("""
        SELECT * FROM redrag.guided_runs WHERE project_id=%s AND run_id=%s
        AND created_at > clock_timestamp()-interval '30 days'
    """, (project, _id(run_id))).fetchone()
    if not value:
        raise StoreError("not_found")
    return value


def _active(db, project):
    return db.execute("""
        SELECT device_id,created_at,last_seen FROM redrag.guided_devices WHERE project_id=%s AND state='active'
    """, (project,)).fetchone()


def _store_samples(db, ref, samples):
    db.execute("""
        UPDATE redrag.guided_tests SET version=version+1,samples=%s,updated_at=clock_timestamp()
        WHERE (project_id,device_id,test_name)=(%s,%s,%s)
    """, (Jsonb(samples), *ref))


def _record_run(db, run, *, changes=None):
    db.execute("""
        UPDATE redrag.guided_runs SET attempts=%s,status=%s,changes=%s,updated_at=clock_timestamp()
        WHERE (project_id,run_id)=(%s,%s)
    """, (Jsonb(run["attempts"]), run["status"], Jsonb(changes or []), run["project_id"], run["run_id"]))


def _attempt(frozen, account, past=()):
    policy = frozen["policy"]
    request = new_request(policy["project_id"], policy["target_id"], {"account": account}, frozen["plans"][account])
    return {"request": request, "started": None, "result": None, "past": list(past)}


def _insert_run(db, test, frozen, *, previous=None, note=None):
    require_admission(db)
    run_id = _new_id()
    attempts = {a: _attempt(frozen, a) for a in frozen["accounts"]}
    ref = test["project_id"], test["device_id"], test["test_name"]
    db.execute("""
        DELETE FROM redrag.guided_runs WHERE (project_id,device_id,test_name)=(%s,%s,%s)
        AND created_at<=clock_timestamp()-interval '30 days'
    """, ref)
    db.execute("""
        INSERT INTO redrag.guided_runs(project_id,device_id,test_name,run_id,prior_id,status,frozen,attempts,change_note)
        VALUES (%s,%s,%s,%s,%s,'waiting',%s,%s,%s)
    """, (*ref, run_id, previous, Jsonb(frozen), Jsonb(attempts), note))
    return run_id


def _prior(db, run):
    if run["prior_id"]:
        return db.execute("""
            SELECT * FROM redrag.guided_runs WHERE project_id=%s AND device_id=%s AND run_id=%s
            AND status='completed' AND created_at>clock_timestamp()-interval '30 days'
        """, (run["project_id"], run["device_id"], run["prior_id"])).fetchone()


def _report(run, before):
    policies = SourcePolicies()
    previous = guided_report(before, before["attempts"], policies=policies) if before else None
    return guided_report(run, run["attempts"], previous, policies=policies)


def _prior_key(run):
    return run["project_id"], run["device_id"], run["prior_id"]


def _prior_runs(db, runs):
    # One baseline can serve multiple releases and may be on an older page.
    # Keep exactly the same owner/device, completion and retention checks as _prior.
    keys = {_prior_key(row) for row in runs if row["prior_id"]}
    if not keys:
        return []
    return db.execute("""
        SELECT r.* FROM redrag.guided_runs r
        JOIN unnest(%s::text[], %s::text[], %s::text[]) AS refs(project_id,device_id,run_id)
            USING (project_id,device_id,run_id)
        WHERE r.status='completed' AND r.created_at>clock_timestamp()-interval '30 days'
    """, tuple(map(list, zip(*keys)))).fetchall()


def _summaries(runs, priors):
    # DB rows are detached. No report building under the project write lock
    # and no user data or conclusions cached across requests.
    policies = SourcePolicies()
    previous = {(row["project_id"], row["device_id"], row["run_id"]):
                guided_report(row, row["attempts"], policies=policies) for row in priors}
    return [_summary(row, guided_report(row, row["attempts"], previous.get(_prior_key(row)), policies=policies))
            for row in runs]


def _summary(run, report):
    pending = next((item["started"] for item in run["attempts"].values()
                    if item["started"] and not item["result"]), None)
    return {**{k: run[k] for k in ("run_id", "prior_id", "test_name", "device_id", "status",
                                  "created_at", "updated_at")},
            "family": run["frozen"]["family"], "app": run["frozen"]["app"], "selected": bool(run["selected_at"]),
            "exit": report["gate"]["exit_code"],
            "privacy": review_counts(report),
            "answer_review": wire.counts(report),
            "pending_since": pending if run["status"] == "waiting" else None,
            "normal_failed": normal_marker_missing(report), "reference_ready": reference_ready(report),
            "comparison": (report["comparison"] or {}).get("state", "not_requested")}


def _current(db, project, name, device=None, version=None):
    active = _active(db, project)
    if not active or device is not None and device != active["device_id"]:
        raise StoreError("device_expired")
    test = _test(db, project, active["device_id"], name, version)
    if _waiting(db, test):
        raise StoreError("already_waiting")
    return test


class GuidedStore:
    def __init__(self, store):
        self.store = store

    @contextmanager
    def _project(self, project, *, user=None):
        # Serialize approval, app entry, cancellation, receipt and unlink on
        # one project. Inference itself never holds a database transaction.
        with self.store.web_transaction() as db:
            row = db.execute("""
                SELECT username FROM redrag.web_projects WHERE project_id=%s FOR UPDATE
            """, (_id(project),)).fetchone()
            if not row or (user is not None and row["username"] != user):
                raise StoreError("not_found")
            yield db

    def pair(self, project, token, public):
        token_hash = _token(token)
        if not isinstance(public, str) or not re.fullmatch("[0-9a-f]{66}", public):
            raise StoreError("invalid_device")
        key = bytes.fromhex(public)
        load_answer_public_key(key)
        device = _new_id()
        with self._project(project) as db:
            require_admission(db)
            if _active(db, project):
                raise StoreError("already_connected")
            count = db.execute("""
                SELECT count(*) AS n FROM redrag.guided_devices WHERE project_id=%s AND state='pending'
                AND created_at > clock_timestamp()-interval '5 minutes'
            """, (project,)).fetchone()["n"]
            if count >= 4:
                raise StoreError("pending_limit")
            try:
                db.execute("""
                    INSERT INTO redrag.guided_devices(project_id,device_id,token_hash,public_key,state)
                    VALUES (%s,%s,%s,%s,'pending')
                """, (project, device, token_hash, key))
            except errors.UniqueViolation:
                raise StoreError("invalid_device") from None
        return {"device": device}

    def pair_status(self, project, token):
        with self.store.web_transaction() as db:
            row = db.execute("""
                SELECT state FROM redrag.guided_devices WHERE project_id=%s AND token_hash=%s
                AND (state='active' OR created_at>clock_timestamp()-interval '5 minutes')
            """, (project, _token(token))).fetchone()
            if not row:
                raise StoreError("device_expired")
            return row["state"]

    def approve(self, user, project, device):
        with self._project(project, user=user) as db:
            if _active(db, project):
                raise StoreError("already_connected")
            if not db.execute("""
                UPDATE redrag.guided_devices SET state='active',last_seen=clock_timestamp()
                WHERE project_id=%s AND device_id=%s AND state='pending'
                AND created_at>clock_timestamp()-interval '5 minutes' RETURNING 1
            """, (project, _id(device))).fetchone():
                raise StoreError("device_expired")
            db.execute("DELETE FROM redrag.guided_devices WHERE project_id=%s AND state='pending'", (project,))

    def detach(self, user, project, device, *, delete=False):
        from redrag.service import suite_store
        with self._project(project, user=user) as db:
            ref = (project, _id(device))
            if db.execute("""SELECT 1 FROM redrag.suite_runs WHERE project_id=%s AND device_id=%s
                          AND status IN ('running','blocked')""", ref).fetchone() and delete:
                raise StoreError("state_restore_required")
            suite_store.revoke(db, *ref)
            if delete:
                cmd = "DELETE FROM redrag.guided_devices"
            else:
                cmd = "UPDATE redrag.guided_devices SET state='revoked',token_hash=NULL"
            if not db.execute(cmd + " WHERE project_id=%s AND device_id=%s RETURNING 1", ref).fetchone():
                raise StoreError("not_found")
            if not delete:
                db.execute("DELETE FROM redrag.guided_ordinary WHERE project_id=%s AND device_id=%s", ref)
                db.execute("""
                    UPDATE redrag.guided_runs SET status='cancelled',updated_at=clock_timestamp()
                    WHERE project_id=%s AND device_id=%s AND status='waiting'
                """, ref)

    @contextmanager
    def _device(self, project, token):
        with self._project(project) as db:
            row = db.execute("""
                UPDATE redrag.guided_devices SET last_seen=clock_timestamp()
                WHERE project_id=%s AND token_hash=%s AND state='active' RETURNING device_id,public_key
            """, (project, _token(token))).fetchone()
            if not row:
                raise StoreError("device_expired")
            yield db, row

    def publish_inventory(self, project, token, payload):
        with self._device(project, token) as (db, device):
            require_admission(db)
            try:
                return inventory.publish(db, project, device["device_id"], payload)
            except ValueError:
                raise StoreError("invalid_inventory") from None

    def catalog(self, user, project, *, fields=None):
        with self._project(project, user=user) as db:
            active = _active(db, project)
            if not active:
                raise StoreError("device_expired")
            device = active["device_id"]
            if fields is not None:
                inventory.confirm(db, project, device, fields)
            row = inventory.get_inventory(db, project, device)
            if not row:
                raise StoreError("test_changed")
            return row

    def select_questions(self, user, project, fields):
        with self._project(project, user=user) as db:
            active = _active(db, project)
            if not active:
                raise StoreError("device_expired")
            device = active["device_id"]
            row = inventory.get_inventory(db, project, device)
            questions.choose(db, project, device, row, fields)

    def selected_questions(self, project, token):
        with self._device(project, token) as (db, device):
            return questions.export(inventory.get_inventory(db, project, device["device_id"]))

    def declare_features(self, project, token, declaration):
        with self._device(project, token) as (db, device):
            require_admission(db)
            return coverage.declare(db, project, device["device_id"], declaration)

    def add_prior(self, project, token, summary):
        with self._device(project, token) as (db, device):
            require_admission(db)
            return coverage.add_prior(db, project, device["device_id"], summary)

    def poll(self, project, token, instance, offers, remaining):
        with self._device(project, token) as (db, device):
            require_admission(db)
            return ordinary.poll(db, project, device["device_id"], instance, offers, remaining)

    def offline(self, project, token, instance):
        with self._device(project, token) as (db, device):
            return ordinary.offline(db, project, device["device_id"], instance)

    def interrupted(self, project, token, ticket):
        with self._device(project, token) as (db, device):
            return ordinary.interrupted(db, project, device["device_id"], ticket)

    def ordinary_action(self, user, project, fields):
        with self._project(project, user=user) as db:
            active = _active(db, project)
            if not active:
                raise StoreError("device_expired")
            if "revision" in fields:
                return ordinary.cancel(db, project, active["device_id"], fields["revision"])
            require_admission(db)
            return ordinary.enqueue(db, project, active["device_id"], fields["key"])

    def begin(self, project, token, sample, *, ticket=None):
        checked_sample(project, sample)
        name, actor = sample["case"], sample["account"]
        with self._device(project, token) as (db, device):
            require_admission(db)
            ref = (project, device["device_id"], name)
            db.execute("""
                INSERT INTO redrag.guided_tests(project_id,device_id,test_name) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING
            """, ref)
            test = _test(db, *ref)
            run = _waiting(db, test)
            registration = (ordinary.validate_start(db, project, device["device_id"], ticket, sample, test, run)
                            if ticket is not None else None)
            now = int(time.time())
            if run:
                differences = match_sample(run["frozen"], sample)
                if differences:
                    if actor in run["attempts"]:
                        record = run["attempts"][actor]
                        record["blocked_fields"] = sorted(set(record.get("blocked_fields", [])) | set(differences))
                    _record_run(db, run, changes=differences)
                    return {"blocked": differences}
                attempt = run["attempts"][actor]
                if attempt["result"] or attempt["started"]:
                    raise StoreError("already_started")
                first_missing = next(a for a in run["frozen"]["accounts"] if not run["attempts"][a]["result"])
                if actor != first_missing:
                    _record_run(db, run, changes=["order"])
                    return {"blocked": ["order"]}
                attempt.update(started=now, sample=sample)
                _record_run(db, run)
                ordinary.started(db, registration, attempt["request"])
                return attempt["request"]
            samples = test["samples"]
            if actor not in samples and len(samples) >= 8:
                raise StoreError("account_limit")
            request = new_request(project, device["device_id"], sample)
            samples[actor] = dict(sample=sample, request=request, started=now, result=None)
            _store_samples(db, ref, samples)
            ordinary.started(db, registration, request)
            return request

    def finish(self, project, token, name, account, request_id, packet):
        with self._device(project, token) as (db, device):
            ref = (project, device["device_id"], identifier(name))
            test = _test(db, *ref)
            run = _waiting(db, test)
            records = run["attempts"] if run else test["samples"]
            attempt = records.get(identifier(account))
            if (not attempt or attempt["request"]["scope"]["request_id"] != request_id or attempt["result"]
                    or not attempt["started"] or expired(attempt["started"])):
                raise StoreError("request_closed")
            result = evaluate_packet(attempt["sample"], attempt["request"], packet,
                                     _device_key(project, token), device["public_key"],
                                     run["frozen"] if run else None)
            attempt["result"] = result
            ordinary.completed(db, project, device["device_id"], request_id)
            if run:
                attempt.pop("sample")
                if all(a["result"] is not None for a in records.values()):
                    run["status"] = "completed"
                _record_run(db, run)
            else:
                _store_samples(db, ref, records)
                if result["status"] == "PREVIEW":
                    inventory.discover(db, project, device["device_id"], attempt["sample"])
            return {"status": result["status"], "run": run["run_id"] if run else None,
                    "request": request_id, "gaps": result.get("gaps", [])}

    def configuration(self, user, project, name, family, normal, other):
        with self._project(project, user=user) as db:
            info = selection(_current(db, project, name), family, normal, other)
            row = inventory.get_inventory(db, project, info["device"])
            info["labels"] = inventory.labels_for(row, info["samples"][0])
            info["labels_confirmed"] = bool(info["labels"] and row["confirmed"])
            inventory.suggested_permissions(db, project, info)
            return info

    def configure(self, user, project, name, family, normal, other, values, *, approve):
        with self._project(project, user=user) as db:
            test = _current(db, project, name, values["device"], values["version"])
            info = selection(test, family, normal, other)
            draft = decisions(info, values)
            drafts = test["draft"] or {}
            # Bound the number of distinct configurations when app fixtures change.
            drafts[info["binding"]] = {**draft, "approved": approve, "revision": test["version"]}
            drafts = dict(sorted(drafts.items(), key=lambda pair: pair[1]["revision"])[-12:])
            db.execute("""
                UPDATE redrag.guided_tests SET version=version+1,draft=%s,updated_at=clock_timestamp()
                WHERE (project_id,device_id,test_name)=(%s,%s,%s)
            """, (Jsonb(drafts), project, test["device_id"], name))
            if approve:
                idx = draft["restricted"]
                frozen = freeze(project, test["device_id"], test["version"], family, info["samples"],
                                draft["permissions"], info["pairs"][int(idx)] if idx else None)
                return _insert_run(db, test, frozen)

    def review_answer(self, user, project, run_id, fields):
        with self._project(project, user=user) as db:
            run = _get_run(db, project, run_id)
            attempt = run["attempts"].get(fields["account"])
            if (run["status"] != "completed" or not attempt
                    or fields["request"] != attempt["request"]["scope"]["request_id"]
                    or (attempt.get("result") or {}).get("execution") != "completed"):
                raise StoreError("run_changed")
            history = attempt.get("privacy_history", [])
            rows = attempt["result"].get("privacy", [])
            if fields["revision"] != str(len(history)):
                raise StoreError("review_changed")
            if fields["fact"] not in {str(n + 1) for n in range(len(rows))}:
                raise StoreError("invalid_review")
            event = dict(fact=int(fields["fact"]), decision=fields["decision"], at=int(time.time()))
            if not valid_history([*history, event], rows):
                raise StoreError("invalid_review")
            attempt["privacy_history"] = [*history, event]
            _record_run(db, run, changes=run["changes"])

    def review_claim(self, user, project, run_id, fields):
        with self._project(project, user=user) as db:
            run = _get_run(db, project, run_id)
            attempt = run["attempts"].get(fields["account"])
            if (run["status"] != "completed" or not attempt
                    or fields["request"] != attempt["request"]["scope"]["request_id"]
                    or (attempt.get("result") or {}).get("execution") != "completed"):
                raise StoreError("run_changed")
            history = attempt.get("review_history", [])
            if fields["revision"] != str(len(history)):
                raise StoreError("review_changed")
            if fields["number"] not in {str(i) for i in range(1, 65)}:
                raise StoreError("invalid_review")
            event = dict(axis=fields["axis"], number=int(fields["number"]), decision=fields["decision"],
                         at=int(time.time()))
            if not wire.valid_history([*history, event], attempt["result"].get("review", {})):
                raise StoreError("invalid_review")
            attempt["review_history"] = [*history, event]
            _record_run(db, run, changes=run["changes"])

    def select_reference(self, user, project, run_id):
        with self._project(project, user=user) as db:
            run = _get_run(db, project, run_id)
            _current(db, project, run["test_name"], run["device_id"])
            if run["status"] != "completed":
                raise StoreError("not_completed")
            if not reference_ready(guided_report(run, run["attempts"])):
                raise StoreError("reference_incomplete")
            # Explicitly bookmark this run. Older bookmarks must remain usable,
            # even if another release of the same test is saved later.
            db.execute("""
                UPDATE redrag.guided_runs SET selected_at=clock_timestamp(), updated_at=clock_timestamp()
                WHERE project_id=%s AND run_id=%s
            """, (project, run_id))

    def recheck(self, user, project, run_id, build, note):
        try:
            identifier(build)
        except ValueError:
            raise StoreError("invalid_build") from None
        if note not in NOTES or build.lower() in {"unknown", "unconfigured", "unreported"}:
            raise StoreError("invalid_build")
        with self._project(project, user=user) as db:
            previous = _get_run(db, project, run_id)
            if previous["status"] != "completed":
                raise StoreError("not_completed")
            if not previous["selected_at"]:
                raise StoreError("run_changed")
            test = _current(db, project, previous["test_name"], previous["device_id"])
            same = previous["frozen"]["app"] == build
            if not same and note == "repeat":
                raise StoreError("invalid_build")
            frozen = recheck(previous["frozen"], build)
            db.execute("""
                UPDATE redrag.guided_tests SET version=version+1
                WHERE (project_id,device_id,test_name)=(%s,%s,%s)
            """, (project, test["device_id"], test["test_name"]))
            return _insert_run(db, test, frozen, previous=run_id, note="repeat" if same else note)

    def waiting_action(self, user, project, run_id, *, cancel, expected):
        with self._project(project, user=user) as db:
            run = _get_run(db, project, run_id)
            if run["status"] != "waiting" or run["updated_at"].isoformat() != expected:
                raise StoreError("run_changed")
            ordinary.stop_pending(db, run)
            if cancel:
                run["status"] = "cancelled"
            else:
                changed = False
                for actor, item in run["attempts"].items():
                    if item["result"] or not item["started"]:
                        continue
                    if len(item["past"]) >= MAX_RETRIES:
                        raise StoreError("retry_limit")
                    history = [*item["past"], dict(scope=item["request"]["scope"], started=item["started"])]
                    run["attempts"][actor] = _attempt(run["frozen"], actor, history)
                    run["attempts"][actor]["blocked_fields"] = item.get("blocked_fields", [])
                    changed = True
                if not changed:
                    raise StoreError("run_changed")
            _record_run(db, run)

    def detail(self, user, project, run_id, *, export=False):
        with self._view(user, project, watch=not export) as (db, header):
            run = _get_run(db, project, run_id)
            before = _prior(db, run)
            active = _active(db, project) if not export else None
            current = _waiting(db, run) if not export else None
            runner = (ordinary.snapshot(db, project, active["device_id"])
                      if active and active["device_id"] == run["device_id"] and run["status"] == "waiting" else None)
        available = bool(active and active["device_id"] == run["device_id"])
        return dict(**header, run=run, before=before, report=_report(run, before), active=available, runner=runner,
                    waiting=current["run_id"] if current else None)

    def app_report(self, project, token, run_id):
        with self._device(project, token) as (db, device):
            run = _get_run(db, project, run_id)
            if run["device_id"] != device["device_id"]:
                raise StoreError("not_found")
            before = _prior(db, run)
        return _report(run, before)

    @contextmanager
    def _view(self, user, project, *, watch):
        # Check ownership, read the change token and fetch all displayed rows
        # from one consistent snapshot. Writers still serialize via _project.
        try:
            _id(project)
        except StoreError:
            raise StoreError("not_found") from None
        with self.store.web_transaction() as db:
            db.isolation_level = IsolationLevel.REPEATABLE_READ
            db.read_only = True
            query = f"""
                SELECT p.display_name, o.phase, o.changed_at, {ordinary.STATUS_COLUMNS},
                  (SELECT string_agg(device_id||state,',' ORDER BY device_id) FROM redrag.guided_devices d
                   WHERE d.project_id=p.project_id AND (state='active' OR state='pending'
                      AND created_at>clock_timestamp()-interval '5 minutes')) AS devices,
                  (SELECT max(updated_at) FROM redrag.guided_tests t WHERE t.project_id=p.project_id) AS tests,
                  (SELECT max(updated_at) FROM redrag.guided_inventory i WHERE i.project_id=p.project_id) AS inventory,
                  (SELECT max(updated_at) FROM redrag.guided_features f WHERE f.project_id=p.project_id) AS features,
                  (SELECT max(imported_at) FROM redrag.guided_prior_reports h WHERE h.project_id=p.project_id) AS prior,
                  (SELECT max(updated_at) FROM redrag.guided_runs r WHERE r.project_id=p.project_id) AS runs,
                  (SELECT max(updated_at) FROM redrag.suite_cases c WHERE c.project_id=p.project_id) AS cases,
                  (SELECT max(greatest(created_at,started_at,finished_at))
                   FROM redrag.suite_runs s WHERE s.project_id=p.project_id) AS policies
                FROM redrag.web_projects p
                LEFT JOIN redrag.guided_devices a ON a.project_id=p.project_id AND a.state='active'
                LEFT JOIN redrag.guided_ordinary o ON o.project_id=p.project_id AND o.device_id=a.device_id
                WHERE p.project_id=%s AND p.username=%s
            """ if watch else "SELECT display_name FROM redrag.web_projects WHERE project_id=%s AND username=%s"
            row = db.execute(query, (project, user)).fetchone()
            if not row:
                raise StoreError("not_found")
            header = {"display_name": row["display_name"]}
            if watch:
                status = ordinary.stamp({k: row.pop(k) for k in ("phase", "changed_at", "online", "stale", "expired")})
                header["stamp"] = hashlib.sha256(str((row, status)).encode()).hexdigest()
            yield db, header

    def stamp(self, user, project):
        with self._view(user, project, watch=True) as (_, header):
            return header["stamp"]

    def projects(self, user):
        with self.store.web_transaction() as db:
            db.isolation_level = IsolationLevel.REPEATABLE_READ
            db.read_only = True
            rows = db.execute("""
                SELECT p.project_id AS owned_project, p.display_name, greatest(t.updated_at,r.updated_at,d.created_at) AS changed,
                       t.test_name AS latest_test, d.device_id AS active_device, r.*
                FROM redrag.web_projects p
                LEFT JOIN redrag.guided_devices d ON p.project_id=d.project_id AND d.state='active'
                LEFT JOIN LATERAL (SELECT test_name,updated_at FROM redrag.guided_tests
                    WHERE project_id=p.project_id AND device_id=d.device_id
                    AND updated_at>clock_timestamp()-interval '30 days' ORDER BY updated_at DESC LIMIT 1) t ON true
                LEFT JOIN LATERAL (SELECT * FROM redrag.guided_runs
                    WHERE project_id=p.project_id AND created_at>clock_timestamp()-interval '30 days'
                    ORDER BY (status='waiting') DESC,updated_at DESC,run_id DESC LIMIT 1) r ON true
                WHERE p.username=%s ORDER BY changed DESC NULLS LAST,p.display_name,p.project_id
            """, (user,)).fetchall()
            runs = [r for r in rows if r["run_id"]]
            priors = _prior_runs(db, runs)
            cards = _policy_cards(db,[r["owned_project"] for r in rows])
        summaries = iter(_summaries(runs, priors))
        projects = []
        for row in rows:
            project = dict(project_id=row["owned_project"], display_name=row["display_name"], changed=row["changed"],
                           test_name=row["latest_test"], run_id=row["run_id"], device_id=row["active_device"])
            if row["run_id"]:
                project["summary"] = next(summaries)
            if card := cards.get(project["project_id"]):
                project["suite"] = card
            projects.append(project)
        return projects

    def snapshot(self, user, project, page=0):
        with self._view(user, project, watch=not page) as (db, header):
            runs = db.execute("""
                SELECT * FROM redrag.guided_runs WHERE project_id=%s
                AND created_at>clock_timestamp()-interval '30 days'
                ORDER BY (status='waiting') DESC, created_at DESC, run_id DESC LIMIT 31 OFFSET %s
            """, (project, 30 * page)).fetchall()
            priors = _prior_runs(db, runs[:30])
            setup = {} if page else self._setup(db, project)
        return {**header, **setup, "runs": _summaries(runs[:30], priors), "more": len(runs) > 30}

    @staticmethod
    def _setup(db, project):
        rows = db.execute("""
            SELECT device_id, state, created_at, last_seen FROM redrag.guided_devices
            WHERE project_id=%s AND (state IN ('active','revoked') OR
                 (state='pending' AND created_at>clock_timestamp()-interval '5 minutes'))
            ORDER BY created_at DESC
        """, (project,)).fetchall()
        active = next(({k: r[k] for k in ("device_id", "created_at", "last_seen")}
                       for r in rows if r["state"] == "active"), None)
        device = active["device_id"] if active else None
        devices = [{k: r[k] for k in ("device_id", "state", "created_at")} for r in rows if r["state"] != "active"]
        tests = db.execute("""
            SELECT * FROM redrag.guided_tests WHERE project_id=%s AND device_id=%s
            AND updated_at>clock_timestamp()-interval '30 days' ORDER BY updated_at DESC
        """, (project, device)).fetchall()
        catalog = inventory.get_inventory(db, project, device)
        runner = ordinary.snapshot(db, project, device)
        previews = [record for test in tests for record in test["samples"].values()
                    if (record.get("result") or {}).get("status") == "PREVIEW"]
        latest = max(previews, default=None, key=lambda r: r["started"])
        stale = bool(catalog and latest and not inventory.labels_for(catalog, latest["sample"]))
        scope = coverage.snapshot(db, project, device, latest, catalog)
        accounts = sorted({record["sample"]["account"] for record in previews})
        return {"active": active, "devices": devices, "tests": tests, "catalog": catalog,
                "accounts": accounts, "stale_catalog": stale, "runner": runner, "coverage": scope,
                "suite": _policy_cards(db,[project]).get(project)}

    def purge(self):
        from redrag.service import suite_store
        with self.store._connect() as db:
            suite_store.purge(db)
            db.execute("DELETE FROM redrag.guided_runs WHERE created_at<=clock_timestamp()-interval '30 days'")
            db.execute("DELETE FROM redrag.guided_inventory WHERE updated_at<=clock_timestamp()-interval '30 days'")
            db.execute("DELETE FROM redrag.guided_ordinary WHERE last_poll<=clock_timestamp()-interval '1 day'")
            db.execute("DELETE FROM redrag.guided_features WHERE updated_at<=clock_timestamp()-interval '30 days'")
            db.execute("DELETE FROM redrag.guided_prior_reports WHERE imported_at<=clock_timestamp()-interval '30 days'")
            db.execute("""
                DELETE FROM redrag.guided_tests t WHERE updated_at<=clock_timestamp()-interval '30 days'
                AND NOT EXISTS (SELECT 1 FROM redrag.guided_runs r
                    WHERE (r.project_id,r.device_id,r.test_name)=(t.project_id,t.device_id,t.test_name))
            """)
            db.execute("""
                DELETE FROM redrag.guided_devices d
                WHERE (state='pending' AND created_at<=clock_timestamp()-interval '5 minutes')
                OR (state='revoked' AND NOT EXISTS (SELECT 1 FROM redrag.suite_inventory i
                    WHERE (i.project_id,i.device_id)=(d.project_id,d.device_id))
                    AND NOT EXISTS (SELECT 1 FROM redrag.guided_tests t
                    WHERE (t.project_id,t.device_id)=(d.project_id,d.device_id)))
            """)
