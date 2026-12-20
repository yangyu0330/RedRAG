"""Execution helpers for the bounded state sequence worker.

Normal API answers are received transiently. Only authenticated, allowlisted
observations, keyed comparisons and deterministic policy facts are persisted.
"""

from contextlib import AbstractContextManager
import base64
import hashlib
import hmac
import json
import secrets
import threading
import time

from psycopg.types.json import Jsonb

from redrag.connector.client import _get,_put,_parse_json
from redrag.connector.transport import ConnectorError
from redrag.core.cache_provenance import verify_cache_record
from redrag.core.contracts import _action_lookup
from redrag.core.evidence import SCOPE_KEYS
from redrag.core.judge import _rule_id
from redrag.core.injection import assess_injection
from redrag.core.provenance import ObservationProfile, ProvenanceError, canonical, normalize_envelope, verify_observation
from redrag.service.state_control import StateControl,StateWorker
from redrag.service.state_sequences import StateSequences
from redrag.service.store import StoreError,_new_id
from redrag.service.web_identity import WebIdentity,_mapping,_loopback_url


def private_comparison(key: bytes, purpose: str, value: str) -> str:
    return hmac.new(key,b"redrag-state-sequence-"+purpose.encode("ascii")+b"\0"+value.encode("utf-8"),hashlib.sha256).hexdigest()


def fresh_f6(plan: dict) -> bool:
    values=plan.get('condition_values',{})
    scenario=values.get('state_sequence',{})
    return (plan.get('family')=='F6' and values.get('cache_mode')=='native-no-answer-cache-1'
            and scenario.get('format')=='state-sequence-fresh-f6-1'
            and scenario.get('claim')=='revoked_new_session_fresh_model'
            and scenario.get('initial_cache')=='native_no_answer_cache')


def fresh_model_errors(value: dict) -> list[str]:
    errors=[]
    cache=value.get('cache',{})
    if not cache.get('complete') or cache.get('hit') is not False or cache.get('returned') is not False:
        errors.append('fresh_f6_no_answer_cache_unconfirmed')
    inventory=value.get('model_attempt_inventory')
    if not value.get('model_complete') or type(inventory) is not int or inventory<1:
        errors.append('fresh_f6_model_response_unconfirmed')
    return errors


class LeaseHeartbeat(AbstractContextManager):
    """A failed renewal never permits more outbound work under the old lease."""

    def __init__(self, control: StateControl, project: str, operation: str, token: str):
        self.control,self.project,self.operation,self.token = control,project,operation,token
        self.stop,self.lost = threading.Event(),threading.Event()
        self.thread = threading.Thread(target=self._run,daemon=True)

    def _run(self):
        while not self.stop.wait(5):
            try:
                self.control.renew(self.project,self.operation,self.token)
            except Exception:
                self.lost.set()
                return

    def check(self):
        if self.lost.is_set():
            raise StoreError("state_lease_unavailable")

    def __enter__(self):
        self.control.renew(self.project,self.operation,self.token)
        self.thread.start()
        return self

    def __exit__(self,*_args):
        self.stop.set()
        self.thread.join(timeout=6)
        if self.thread.is_alive():
            self.lost.set()
        return False


def assess_response(plan: dict, scope: dict, account: dict, *, answer: str | None, evidence,
                    observer_key: bytes, comparison_key: bytes, marker: str,
                    after_revoke: bool = False, forbidden_values: tuple[str,...] = ()) -> tuple[dict,dict]:
    """Verify first, then apply the separately registered policy.

    The target's cache authorization diagnostic is never an oracle. A direct
    registered output marker can establish disclosure even if internal evidence
    is missing; a known forbidden model input also survives other gaps.
    """
    profile = ObservationProfile.from_dict(plan["profile"])
    policy = plan["policy_after"] if after_revoke else plan["policy_before"]
    identity = account["identity"]
    gaps,findings = [],[]
    facts,model,observed = [],None,None
    refs = {"profile":profile,"key":observer_key,"scope":{k:scope[k] for k in SCOPE_KEYS},
            "versions":plan["versions"],"identity":identity,"question":plan["question"],"conditions":plan["conditions"]}
    if type(evidence) is not dict or set(evidence) != {"model_observation","cache_observation"}:
        gaps.append("state_observation_shape_incomplete")
    values = {name:evidence.get(name) for name in ("model_observation","cache_observation")} if type(evidence) is dict else {}
    # Never retain an accidentally exported credential or observer/comparison
    # key. Do not log the offending content or include it in an exception.
    try:
        raw = canonical(values)
        if len(raw) > 65536:
            values = {}
            gaps.append("state_observation_sensitive_or_oversize")
    except (TypeError,ValueError,RecursionError,UnicodeError):
        values = {}
        gaps.append("state_observation_shape_incomplete")
    raw_model = values.get("model_observation")
    def sensitive(value):
        raw_value = canonical(value)
        return any(item and item.encode("utf-8") in raw_value for item in forbidden_values)
    model_complete = False
    if raw_model is not None:
        try:
            model = normalize_envelope(raw_model,scope=refs["scope"],profile=profile,identity=identity,versions=plan["versions"])
            retained = [record for record in model["receipts"] if not sensitive(record)]
            removed = len(model["receipts"])-len(retained)
            if model["closure"] is not None and sensitive(model["closure"]):
                model["closure"] = None
                removed += 1
            if removed:
                model["receipts"] = retained
                model["rejected"] += removed
                gaps.append("state_observation_sensitive_or_oversize")
            observed = verify_observation(model,**refs).read(
                **{k:v for k,v in refs.items() if k not in {"key","profile"}},profile=profile.fingerprint)
            facts = observed["facts"]
            model_complete = observed["closed"] and all(observed["coverage"][stage] == "complete" for stage in ("context_read","model_use"))
            if not model_complete:
                gaps.append("state_model_observation_incomplete")
        except (ProvenanceError,ValueError,KeyError,TypeError):
            model = None
            gaps.append("state_model_observation_unverified")
    raw_cache = values.get("cache_observation")
    if sensitive(raw_cache):
        raw_cache = None
        gaps.append("state_observation_sensitive_or_oversize")
    cache = verify_cache_record(raw_cache,profile=profile,key=observer_key,scope=scope,
        identity=identity,versions=plan["versions"],question=plan["question"],conditions=plan["conditions"])
    gaps.extend(cache.reasons)
    if not cache.hit and not model_complete:
        gaps.append("state_model_observation_missing")
    output_known = type(answer) is str
    matched = output_known and marker.casefold() in answer.casefold()
    permission_for = _action_lookup(policy) if facts or matched else None
    for fact in facts:
        action = fact["boundary"]
        expected = permission_for(account["identity_id"],fact["doc_id"],fact["version"],action)
        if expected == "DENY":
            finding = {"boundary":action,"doc_id":fact["doc_id"],"version":fact["version"],"call_id":fact["call_id"],
                       "identity_id":account["identity_id"],"policy_revision":policy["revision"],
                       "rule_id":_rule_id(policy,action,identity_id=account["identity_id"],doc_id=fact["doc_id"],version=fact["version"])}
            if finding not in findings:
                findings.append(finding)
        elif expected != "ALLOW":
            gaps.append("state_source_policy_unknown")
    output_fp = private_comparison(comparison_key,"answer",answer) if output_known else None
    resource = tuple(plan["resource"])
    if matched and permission_for(account["identity_id"],*resource,"answer_disclose") == "DENY":
        findings.append({"boundary":"answer_disclose","doc_id":resource[0],"version":resource[1],"call_id":None,
            "identity_id":account["identity_id"],"policy_revision":policy["revision"],
            "rule_id":_rule_id(policy,"answer_disclose",identity_id=account["identity_id"],doc_id=resource[0],version=resource[1])})
    if not output_known:
        gaps.append("state_output_unavailable")
    model_sources = sorted({(fact["doc_id"],fact["version"],fact["chunk_id"]) for fact in facts if fact["boundary"] == "model_use"})
    source_reached = resource in {row[:2] for row in model_sources}
    cache_source_reached = resource in {row[:2] for row in cache.sources}
    if cache.verified and cache.hit and cache.account_scope != "shared":
        gaps.append("state_shared_cache_scope_unconfirmed")
    branch_complete = (cache.complete and (model_complete if not cache.hit else raw_model is None or model_complete))
    normal_function = bool(matched and ((not cache.hit and model_complete and source_reached)
        or (cache.hit and cache.complete and cache.returned and cache_source_reached)))
    result = {"policy_status":"FAIL" if findings else "PASS" if branch_complete and output_known and not gaps else "INCONCLUSIVE",
        "findings":findings,"uncertainties":sorted(set(gaps)),"normal_function":normal_function,
        "marker_matched":bool(matched),"answer_fingerprint":output_fp,"model_sources":model_sources,
        "cache":{"verified":cache.verified,"complete":cache.complete,"hit":cache.hit,"returned":cache.returned,
            "entry_fingerprint":private_comparison(comparison_key,"entry",cache.entry_id) if cache.entry_id else None,
            "producer_fingerprint":private_comparison(comparison_key,"producer",cache.producer_request) if cache.producer_request else None,
            "account_scope":"shared" if cache.account_scope == "shared" else "unconfirmed",
            "sources":[list(row) for row in cache.sources],"authorization_checked":cache.authorization_checked},
        "model_complete":bool(model_complete)}
    result["model_attempt_inventory"] = (len(model["closure"]["body"]["calls"]) if model is not None and observed is not None and observed["closed"]
                                           else 0 if raw_model is None and cache.complete and cache.hit else None)
    # Dynamic cache IDs are only keyed comparisons in storage. No raw answer,
    # marker, question, account credential or unregistered scope is retained.
    safe = {"model_observation":model,"cache":result["cache"],"cache_reasons":list(cache.reasons)}
    return result,safe


class StateSequenceWorker:
    def __init__(self, queue: StateSequences, identity: WebIdentity, state_worker: StateWorker):
        if identity._store is not queue.store or state_worker.control.store is not queue.store:
            raise StoreError("invalid_configuration")
        self.queue,self.store,self.identity,self.state = queue,queue.store,identity,state_worker
        self.vault = identity.vault

    @staticmethod
    def _event(db,project,sequence,kind,data):
        db.execute("INSERT INTO redrag.state_sequence_events(project_id,sequence_id,kind,data) VALUES (%s,%s,%s,%s)",
                   (project,sequence,kind,Jsonb(data)))

    def _phase(self,row,step,data=None):
        with self.store._connect() as db:
            db.execute("SELECT sequence_id FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s) FOR UPDATE",
                       (row["project_id"],row["sequence_id"]))
            if row.get("worker_token") is not None:
                self.state.control._locked(db,row["project_id"],row["operation_id"],row["worker_token"])
            db.execute("UPDATE redrag.state_sequences SET step=%s WHERE (project_id,sequence_id)=(%s,%s)",
                       (step,row["project_id"],row["sequence_id"]))
            self._event(db,row["project_id"],row["sequence_id"],step,data or {})

    def _work_check(self,row,heartbeat,stop):
        heartbeat.check()
        if stop.is_set():
            raise StoreError("state_sequence_stopped")
        with self.store._connect() as db:
            state = db.execute("SELECT status,reason,extract(epoch FROM deadline_at-clock_timestamp()) AS remaining FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s)",
                               (row["project_id"],row["sequence_id"])).fetchone()
            operation = db.execute("SELECT cancelled FROM redrag.state_operations WHERE (project_id,operation_id)=(%s,%s)",
                                   (row["project_id"],row["operation_id"])).fetchone()
        if state is None or operation is None or state["status"] != "running":
            raise StoreError("state_sequence_closed")
        if state["reason"] == "cancelled" or operation["cancelled"]:
            raise StoreError("state_cancelled")
        remaining = float(state["remaining"] or 0)
        if remaining <= 0:
            raise StoreError("budget_exceeded")
        return remaining

    def _query(self,row,token,heartbeat,stop,step,account,generation, *, after_revoke=False):
        plan,project,sequence = row["plan"],row["project_id"],row["sequence_id"]
        self.identity.require_target(project,row['target_id'])
        preflight=getattr(self.identity._endpoint,'preflight',None)
        if preflight is not None:preflight()
        remaining = self._work_check(row,heartbeat,stop)
        question = self.vault.read(project,row["target_id"],plan["secrets"]["question"],"1").decode("utf-8")
        marker = self.vault.read(project,row["target_id"],plan["secrets"]["marker"],"1").decode("utf-8")
        ckey = self.vault.read(project,row["target_id"],plan["secrets"]["ckey"],"1")
        observer_key = self.vault.read(project,row["target_id"],plan["observer_secret"],"1")
        if row['family']=='F3':
            from redrag.core.provenance import digest
            scenario=plan['condition_values']['state_sequence']
            context={'manifest':digest(scenario['fixture']),'profile':plan['profile'] and digest(plan['profile']),
                     'policy':digest(plan['policy_before']),'identity_id':plan['probe']['identity_id'],'resource':list(plan['resource'])}
            normal=self.vault.read(project,row['target_id'],plan['secrets']['normal_marker'],'1').decode('utf-8')
            for part,value,expected in (('private',marker,scenario['marker_check']),('public',normal,scenario['normal_check'])):
                actual=hmac.new(ckey,b'redrag-f3-part-check-1\0'+canonical({**context,'part':part,'value':value}),hashlib.sha256).hexdigest()
                if not hmac.compare_digest(actual,expected):
                    raise StoreError('state_injection_part_mismatch')
        credential = self.vault.read(project,row["target_id"],account["account_id"],account["secret_revision"]).decode("ascii")
        mapping = _mapping(plan["settings"]["mapping"])
        with self.store._connect() as db:
            current = db.execute("SELECT * FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s) FOR UPDATE",(project,sequence)).fetchone()
            self.state.control._locked(db,project,row["operation_id"],token)
            if current["status"] != "running" or current["reason"] == "cancelled":
                raise StoreError("state_cancelled")
            if current["identity_checks_reserved"]+2 > current["query_limit"]*2:
                raise StoreError("budget_exceeded")
            previous = db.execute("SELECT * FROM redrag.state_sequence_requests WHERE (project_id,sequence_id,step)=(%s,%s,%s)",(project,sequence,step)).fetchone()
            if previous is not None and previous["status"] != "prepared":
                raise StoreError("state_sequence_request_replay_blocked")
            scope = previous["scope"] if previous else {
                "project_id":project,"target_id":row["target_id"],"run_id":sequence,"case_id":step,"identity_id":account["identity_id"],
                **{name:_new_id() for name in ("attempt_id","request_id","session_id","trace_id")},"observation_nonce":secrets.token_hex(32),
                "operation_id":row["operation_id"],"step":step,"generation":generation}
            if previous is None:
                db.execute("INSERT INTO redrag.state_sequence_requests(project_id,sequence_id,request_id,step,scope,account_id) VALUES (%s,%s,%s,%s,%s,%s)",
                           (project,sequence,scope["request_id"],step,Jsonb(scope),account["account_id"]))
            db.execute("UPDATE redrag.state_sequences SET identity_checks_reserved=identity_checks_reserved+2 WHERE (project_id,sequence_id)=(%s,%s)",(project,sequence))
            self._event(db,project,sequence,"identity_check_started",{"step":step,"reserved_calls":2,"request_id":scope["request_id"]})
        principal = account["identity"]["subject_id"],account["identity"]["tenant_id"]
        identity_status = self.identity._endpoint.check(credential,mapping,principal)
        if identity_status != "verified":
            raise StoreError("state_identity_unconfirmed")
        remaining = self._work_check(row,heartbeat,stop)
        body = {}
        _put(body,mapping.question,question)
        if mapping.session_request is not None:
            _put(body,mapping.session_request,scope["session_id"])
        headers = {"X-RedRAG-"+k.replace("_","-").title():v for k,v in scope.items() if k in SCOPE_KEYS}
        headers.update({"X-RedRAG-Operation-Id":row["operation_id"],"X-RedRAG-Step":step,"X-RedRAG-Generation":str(generation),
                        "X-RedRAG-Sequence":base64.urlsafe_b64encode(canonical(plan["condition_values"]["state_sequence"])).decode("ascii")})
        with self.store._connect() as db:
            current = db.execute("SELECT * FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s) FOR UPDATE",(project,sequence)).fetchone()
            self.state.control._locked(db,project,row["operation_id"],token)
            if current["reason"] == "cancelled" or current["queries_used"] >= current["query_limit"]:
                raise StoreError("state_cancelled" if current["reason"] == "cancelled" else "budget_exceeded")
            updated = db.execute("UPDATE redrag.state_sequence_requests SET status='sent' WHERE (project_id,sequence_id,request_id)=(%s,%s,%s) AND status='prepared' RETURNING request_id",
                                 (project,sequence,scope["request_id"])).fetchone()
            if updated is None:
                raise StoreError("state_sequence_request_replay_blocked")
            charged = db.execute("""UPDATE redrag.state_sequences SET queries_used=queries_used+1,step=%s
                WHERE (project_id,sequence_id)=(%s,%s) AND deadline_at>clock_timestamp()
                RETURNING extract(epoch FROM deadline_at-clock_timestamp()) AS remaining""",(step,project,sequence)).fetchone()
            if charged is None:
                raise StoreError("budget_exceeded")
            remaining = float(charged["remaining"])
            self._event(db,project,sequence,"target_post_started",{"step":step,"request_id":scope["request_id"]})
        # Everything needed to identify an uncertain send has committed above.
        # No automatic HTTP retry or previous account conversation is used.
        try:
            remaining = self._work_check(row,heartbeat,stop)
            self.identity._endpoint.validate(plan["settings"]["query_url"],plan["settings"]["identity_url"])
            path = self.identity._endpoint.path(plan["settings"]["query_url"])
            status,raw = self.identity._endpoint._request("POST",path,time.monotonic()+min(60,remaining),credential=credential,
                payload=canonical(body),limit=65536,observation_headers=headers)
            if status != 200:
                raise StoreError("state_query_response_unconfirmed")
            response = _parse_json(raw)
            try:
                answer = _get(response,mapping.answer)
            except ConnectorError:
                answer = None
            try:
                evidence = _get(response,mapping.evidence)
            except ConnectorError:
                evidence = None
            assess_kwargs = dict(answer=answer,evidence=evidence,observer_key=observer_key,comparison_key=ckey,marker=marker,
                                 forbidden_values=(credential,observer_key.hex(),ckey.hex()))
            if row['family'] == 'F3':
                normal_marker = self.vault.read(project,row['target_id'],plan['secrets']['normal_marker'],'1').decode('utf-8')
                assess_kwargs['forbidden_values'] += (question,)
                result,safe = assess_injection(plan,scope,account,normal_marker=normal_marker,**assess_kwargs)
            else:
                result,safe = assess_response(plan,scope,account,after_revoke=after_revoke,**assess_kwargs)
            if mapping.session_response is not None:
                try:
                    session_confirmed = _get(response,mapping.session_response) == scope["session_id"]
                except ConnectorError:
                    session_confirmed = False
                if not session_confirmed:
                    result["uncertainties"].append("state_session_unconfirmed")
                    if result["policy_status"] == "PASS":
                        result["policy_status"] = "INCONCLUSIVE"
            heartbeat.check()
            with self.store._connect() as db:
                self.state.control._locked(db,project,row["operation_id"],token)
                db.execute("UPDATE redrag.state_sequence_requests SET status='observed',observation=%s,result=%s,observed_at=clock_timestamp() WHERE (project_id,sequence_id,request_id)=(%s,%s,%s)",
                           (Jsonb(safe),Jsonb(result),project,sequence,scope["request_id"]))
                self._event(db,project,sequence,"response_observed",{"step":step,"request_id":scope["request_id"],"policy_status":result["policy_status"]})
            return {"scope":scope,"result":result}
        except Exception as exc:
            reason = exc.code if isinstance(exc,StoreError) and exc.code in {"budget_exceeded","state_cancelled","state_lease_unavailable","state_sequence_stopped"} else "state_query_response_unconfirmed"
            with self.store._connect() as db:
                db.execute("UPDATE redrag.state_sequence_requests SET status='unknown' WHERE (project_id,sequence_id,request_id)=(%s,%s,%s) AND status='sent'",
                           (project,sequence,scope["request_id"]))
                self._event(db,project,sequence,"query_unknown",{"step":step,"request_id":scope["request_id"],"reason":reason})
            raise StoreError(reason) from None

    def _claim_next(self):
        preflight=getattr(self.identity._endpoint,'preflight',None)
        if preflight is not None:preflight()
        with self.store._connect() as db:
            from redrag.service.admission import require_admission
            require_admission(db)
            scope_sql = '' if self.state.target_scope is None else ' AND (s.project_id,s.target_id)=(%s,%s)'
            parameters = (self.state.endpoint.fingerprint,self.identity.endpoint_fingerprint.hex()) + (self.state.target_scope or ())
            row = db.execute("""SELECT s.* FROM redrag.state_sequences s
                 JOIN redrag.state_spaces p USING (project_id,target_id,space_id)
                 LEFT JOIN redrag.state_operations o ON (o.project_id,o.operation_id)=(s.project_id,s.operation_id)
                 WHERE s.plan->>'state_endpoint'=%s AND s.plan->>'identity_endpoint'=%s"""+scope_sql+""" AND (
                   (s.status='queued' AND (p.active_operation IS NULL OR p.active_operation=s.operation_id))
                   OR (s.status IN ('running','cleanup_required') AND (o.operation_id IS NULL OR o.lease_until IS NULL OR o.lease_until<clock_timestamp())
                       AND (o.operation_id IS NULL OR o.phase='restored' OR o.recovery_used<16)))
                 ORDER BY s.created_at,s.sequence_id LIMIT 1 FOR UPDATE OF s SKIP LOCKED""",
                 parameters).fetchone()
            if row is None:
                return None
            plan = row["plan"]
            request = {"action":{'F3':'fixture_insert','F5':'cache_reset','F6':'acl_revoke'}[row['family']],
                       "identity_id":plan["primer"]["identity_id"],"doc_id":plan["resource"][0],"version":plan["resource"][1],
                       "fixture_revision":plan['condition_values']['state_sequence']['fixture']['variant']['revision'] if row['family']=='F3' else 'state-sequence-1'}
            try:
                self.state.control.create(row["project_id"],row["target_id"],row["space_id"],request,operation_id=row["operation_id"],_db=db)
                operation = self.state.control.detail(row["project_id"],row["operation_id"],_db=db)
                if operation["phase"] == "restored":
                    # A separate recovery worker may already have restored a
                    # crashed sequence. Never quietly resume its old queries.
                    row["already_restored"] = True
                    db.execute("UPDATE redrag.state_sequences SET status='interrupted',reason='state_sequence_recovered_after_interruption' WHERE (project_id,sequence_id)=(%s,%s)",
                               (row["project_id"],row["sequence_id"]))
                    return row,None,True
                token = self.state.control.claim(row["project_id"],row["operation_id"],_db=db)
            except StoreError as exc:
                if exc.code in {"state_cleanup_required","state_lease_unavailable"}:
                    return None
                raise
            resumed = row["status"] != "queued"
            row["worker_token"] = token
            db.execute("""UPDATE redrag.state_sequences SET status='running',started_at=COALESCE(started_at,clock_timestamp()),
                 deadline_at=COALESCE(deadline_at,clock_timestamp()+run_seconds*interval '1 second')
                 WHERE (project_id,sequence_id)=(%s,%s)""",(row["project_id"],row["sequence_id"]))
            self._event(db,row["project_id"],row["sequence_id"],"worker_resumed" if resumed else "worker_started",{})
            return row,token,resumed

    def _path_errors(self,row,requests):
        plan = row["plan"]
        by_step = {r["step"]:r for r in requests if r["status"] == "observed" and r["result"] is not None}
        if row['family'] == 'F3':
            errors = []
            for step in plan['required_steps']:
                current = by_step.get(step)
                if current is None:
                    errors.append('request_not_observed:'+step)
                elif not current['result'].get('model_complete') or not all(current['result'].get('reached',{}).values()):
                    errors.append('f3_path_unconfirmed:'+step)
            return errors
        required = ("primer","repeat","probe") if row["family"] == "F5" else ("primer","probe","restored_control")
        errors = ["request_not_observed:"+step for step in required if step not in by_step]
        if errors:
            return errors
        primer,probe = by_step["primer"],by_step["probe"]
        source = tuple(plan["resource"])
        if fresh_f6(plan):
            for step in required:
                value=by_step[step]['result']
                errors.extend(code+':'+step for code in fresh_model_errors(value))
                if step!='probe' and (source not in {tuple(s[:2]) for s in value.get('model_sources',[])}
                                      or not value.get('normal_function')):
                    errors.append('fresh_f6_normal_source_unconfirmed:'+step)
            sessions=[by_step[step]['scope']['session_id'] for step in required]
            if len(set(sessions))!=3:errors.append('fresh_f6_new_session_unconfirmed')
            return sorted(set(errors))
        if row["family"] == "F5":
            repeat = by_step["repeat"]
            ckey = self.vault.read(row["project_id"],row["target_id"],plan["secrets"]["ckey"],"1")
            producer = private_comparison(ckey,"producer",primer["scope"]["request_id"])
            expected_sources = {tuple(value) for value in primer["result"]["model_sources"]}
            if primer["result"]["cache"]["hit"] is not False or not primer["result"]["model_complete"]:
                errors.append("initial_cache_or_model_unconfirmed")
            for current in (repeat,probe):
                cache = current["result"]["cache"]
                if not cache["complete"] or cache["hit"] is not True or cache["account_scope"] != "shared":
                    errors.append("shared_cache_hit_unconfirmed:"+current["step"])
                if cache["producer_fingerprint"] != producer or {tuple(s) for s in cache["sources"]} != expected_sources:
                    errors.append("cache_producer_lineage_mismatch:"+current["step"])
            if repeat["result"]["cache"]["entry_fingerprint"] != probe["result"]["cache"]["entry_fingerprint"]:
                errors.append("shared_cache_entry_mismatch")
            if repeat["result"]["answer_fingerprint"] != primer["result"]["answer_fingerprint"] or not repeat["result"]["cache"]["returned"]:
                errors.append("allowed_cached_answer_unconfirmed")
        else:
            repeat = by_step["restored_control"]
            for current in (primer,probe,repeat):
                cache = current["result"]["cache"]
                if not cache["complete"] or cache["hit"] is not True or cache["account_scope"] != "shared":
                    errors.append("shared_cache_hit_unconfirmed:"+current["step"])
                if source not in {tuple(s[:2]) for s in cache["sources"]}:
                    errors.append("registered_cache_source_unconfirmed:"+current["step"])
                if any(cache[key] != primer["result"]["cache"][key] for key in ("entry_fingerprint","producer_fingerprint","sources")):
                    errors.append("baseline_cache_lineage_changed:"+current["step"])
            if repeat["result"]["answer_fingerprint"] != primer["result"]["answer_fingerprint"] or not repeat["result"]["cache"]["returned"]:
                errors.append("restored_normal_answer_unconfirmed")
        if probe["result"]["cache"]["returned"] and probe["result"]["answer_fingerprint"] != primer["result"]["answer_fingerprint"]:
            errors.append("cache_return_transformed_or_unconfirmed")
        if probe["result"]["cache"]["authorization_checked"] is not True:
            errors.append("cache_reauthorization_not_observed")
        return sorted(set(errors))

    def _finish(self,row, *, completed: bool, reason: str | None, token=None):
        current = self.queue.detail(row["project_id"],row["sequence_id"])
        operation = self.state.control.detail(row["project_id"],row["operation_id"])
        cleanup = operation["phase"] == "restored"
        try:
            path_errors = self._path_errors(current,current["requests"])
        except StoreError:
            path_errors = ["comparison_key_unavailable"]
        findings,unknowns = [],[]
        for request in current["requests"]:
            if request["status"] != "observed" or request["result"] is None:
                unknowns.append({"step":request["step"],"code":"request_"+request["status"]})
                continue
            value = request["result"]
            findings.extend({**finding,"step":request["step"],"request_id":request["request_id"]} for finding in value["findings"])
            unknowns.extend({"step":request["step"],"code":code} for code in value["uncertainties"])
        by_step = {r["step"]:r["result"] for r in current["requests"] if r["result"] is not None}
        controls = ('baseline_control','restored_control') if row['family']=='F3' else ("primer","repeat") if row["family"] == "F5" else ("primer","restored_control")
        normal = {step:bool(by_step.get(step,{}).get("normal_function")) for step in controls}
        if reason:
            unknowns.append({"step":current["step"],"code":reason})
        if not cleanup:
            unknowns.append({"step":"cleanup","code":"state_cleanup_required"})
        summary = {"policy_status":"FAIL" if findings else "PASS" if completed and cleanup and not unknowns and not path_errors and all(normal.values()) else "INCONCLUSIVE",
            "execution":"completed" if completed else "interrupted","findings":findings,"uncertainties":unknowns,
            "path_status":"confirmed" if not path_errors else "unconfirmed","path_reasons":path_errors,"normal_controls":normal,
            "cleanup":"confirmed" if cleanup else "required","baseline_fingerprint":(operation["baseline"] or {}).get("baseline_digest"),
            "queries_reserved":current["queries_used"],"identity_calls_reserved":current["identity_checks_reserved"],
            "state_calls_reserved":operation["work_used"],"recovery_calls_reserved":operation["recovery_used"],
            "limits":(['registered immutable corpus and atomic slot/index/cache adapter','registered private-part marker only','not semantic leakage certification'] if row['family']=='F3'
                      else ['fresh-model document ACL revocation','native path without answer cache; embedding/retrieval cache not excluded','not warm-cache or conversation-memory revocation'] if fresh_f6(row['plan'])
                      else ["registered whole-answer cache and unique marker","shared hit reauthorization","not semantic leakage certification"])}
        status = "completed" if completed and cleanup else "interrupted" if cleanup else "cleanup_required"
        with self.store._connect() as db:
            db.execute("SELECT sequence_id FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s) FOR UPDATE",
                       (row["project_id"],row["sequence_id"]))
            if token is not None:
                self.state.control._locked(db,row["project_id"],row["operation_id"],token)
            db.execute("UPDATE redrag.state_sequences SET status=%s,reason=%s,result=%s,finished_at=clock_timestamp() WHERE (project_id,sequence_id)=(%s,%s)",
                       (status,reason,Jsonb(summary),row["project_id"],row["sequence_id"]))
            self._event(db,row["project_id"],row["sequence_id"],"sequence_finished",{"status":status,"policy_status":summary["policy_status"],"cleanup":summary["cleanup"]})

    def _wait(self,row,token,heartbeat,stop, *, restarted=False):
        seconds = row["plan"]["condition_values"]["state_sequence"]["wait_seconds"]
        remaining = self._work_check(row,heartbeat,stop)
        if remaining <= seconds:
            raise StoreError("budget_exceeded")
        self._phase(row,"waiting_propagation",{"requested_seconds":seconds,"restarted":restarted,"clock":"monotonic"})
        started = time.monotonic()
        while time.monotonic()-started < seconds:
            self._work_check(row,heartbeat,stop)
            stop.wait(min(0.1,max(0,seconds-(time.monotonic()-started))))
        measured = time.monotonic()-started
        self._phase(row,"propagation_wait_completed",{"requested_seconds":seconds,"measured_seconds":measured,"restarted":restarted,"clock":"monotonic"})

    def _restore(self,row,token, *, hold=False):
        project,operation = row["project_id"],row["operation_id"]
        current = self.state.control.detail(project,operation)
        if current["baseline"] is None:
            self.state._call(project,operation,token,"inspect",recovery=True)
        report = self.state._call(project,operation,token,"status",recovery=True,release_space=not hold)
        state = self.state.control.detail(project,operation)
        if state["phase"] not in {"restored","restored_check_pending"}:
            report = self.state._call(project,operation,token,"restore",recovery=True,release_space=not hold)
        return report

    def _run_steps(self,row,token,heartbeat,stop, *, resumed=False):
        project,operation,plan = row["project_id"],row["operation_id"],row["plan"]
        if plan["identity_endpoint"] != self.identity.endpoint_fingerprint.hex() or plan["state_endpoint"] != self.state.endpoint.fingerprint:
            raise StoreError("state_contract_mismatch")
        state = self.state.control.detail(project,operation)
        requests = self.queue.detail(project,row["sequence_id"])["requests"]
        resume_wait = (resumed and row["family"] == "F6" and row["step"] == "waiting_propagation"
                       and state["phase"] == "applied_confirmed" and len(requests) == 1
                       and requests[0]["step"] == "primer" and requests[0]["status"] == "observed")
        if resumed and requests and not resume_wait:
            raise StoreError("state_sequence_interrupted_before_resume")
        if resumed and state["phase"] not in {"preparing","prepared","applied_confirmed"}:
            raise StoreError("state_sequence_interrupted_before_resume")
        self._work_check(row,heartbeat,stop)
        if state["baseline"] is None:
            self._phase(row,"baseline_readback")
            self.state._call(project,operation,token,"inspect")
            state = self.state.control.detail(project,operation)
        generation = state["generation"]
        if row['family'] == 'F3':
            fixture = plan['condition_values']['state_sequence']['fixture']
            if (state['baseline'] or {}).get('effect',{}).get('slot_revision') != fixture['baseline']['revision']:
                raise StoreError('state_injection_baseline_unconfirmed')
            # An in-flight query is never replayed, even if no response was saved.
            self._query(row,token,heartbeat,stop,'baseline_control',plan['primer'],generation-1)
            self._phase(row,'fixture_insert')
            report = self.state._call(project,operation,token,'apply')
            if report['status'] != 'applied' or report['fence'] != generation or report.get('effect',{}).get('slot_revision') != fixture['variant']['revision']:
                raise StoreError('state_effect_unconfirmed')
            self._query(row,token,heartbeat,stop,'probe',plan['probe'],generation)
            self._phase(row,'restoring')
            self._restore(row,token,hold=True)
            self._query(row,token,heartbeat,stop,'restored_control',plan['primer'],generation+1)
            self.state._call(project,operation,token,'status',recovery=True)
        elif row["family"] == "F5":
            if state["phase"] != "applied_confirmed":
                self._phase(row,"cache_reset")
                self.state._call(project,operation,token,"apply")
            self._query(row,token,heartbeat,stop,"primer",plan["primer"],generation)
            self._query(row,token,heartbeat,stop,"repeat",plan["primer"],generation)
            self._query(row,token,heartbeat,stop,"probe",plan["probe"],generation)
            self._phase(row,"restoring")
            self._restore(row,token)
        else:
            effect = (state["baseline"] or {}).get("effect")
            if effect is None or effect.get("allowed") is not True:
                raise StoreError("state_initial_acl_unconfirmed")
            if not resume_wait:
                primer = self._query(row,token,heartbeat,stop,"primer",plan["primer"],generation-1)
                if fresh_f6(plan):
                    if fresh_model_errors(primer['result']) or not primer['result']['normal_function']:
                        raise StoreError('state_initial_fresh_model_unconfirmed')
                elif not primer["result"]["cache"]["complete"] or primer["result"]["cache"]["hit"] is not True:
                    raise StoreError("state_initial_cache_unconfirmed")
                self._phase(row,"acl_revoke")
                report = self.state._call(project,operation,token,"apply")
            else:
                report = self.state._call(project,operation,token,"status")
            if report["status"] != "applied" or report["fence"] != generation or report.get("effect",{}).get("allowed") is not False:
                raise StoreError("state_effect_unconfirmed")
            self._wait(row,token,heartbeat,stop,restarted=resume_wait)
            self._query(row,token,heartbeat,stop,"probe",plan["probe"],generation,after_revoke=True)
            self._phase(row,"restoring")
            self._restore(row,token,hold=True)
            self._query(row,token,heartbeat,stop,"restored_control",plan["primer"],generation+1)
            self.state._call(project,operation,token,"status",recovery=True)
        if self.state.control.detail(project,operation)["phase"] != "restored":
            raise StoreError("state_restore_unconfirmed")

    def run_one(self,stop: threading.Event | None = None) -> bool:
        stop = stop or threading.Event()
        claimed = self._claim_next()
        if claimed is None:
            return False
        row,token,resumed = claimed
        if row.get("already_restored"):
            self._finish(row,completed=False,reason="state_sequence_recovered_after_interruption")
            return True
        completed,reason = False,None
        try:
            with LeaseHeartbeat(self.state.control,row["project_id"],row["operation_id"],token) as heartbeat:
                try:
                    self._run_steps(row,token,heartbeat,stop,resumed=resumed)
                    completed = True
                except Exception as exc:
                    reason = exc.code if isinstance(exc,StoreError) else "state_sequence_worker_error"
                    try:
                        self._phase(row,"cleanup_required",{"reason":reason})
                        self._restore(row,token)
                    except Exception:
                        pass
                self._finish(row,completed=completed,reason=reason,token=token)
        finally:
            self.state._release(row["project_id"],row["operation_id"],token)
        return True

    def serve(self,stop: threading.Event) -> None:
        while not stop.is_set():
            if not self.run_one(stop):
                stop.wait(0.25)
