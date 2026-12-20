"""Frozen F5/F6 plans using ordinary M2 app, account and source registration.

Only trusted workers resolve the encrypted question/marker references. Target
ACL readbacks are execution evidence, never the independent expected policy.
"""

from copy import deepcopy
import hashlib
import hmac
import secrets

from psycopg.types.json import Jsonb

from redrag.core.contracts import _action_lookup
from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.judge import fingerprint_conditions, fingerprint_question
from redrag.core.provenance import ObservationProfile, canonical, digest
from redrag.service.secrets import SecretVault
from redrag.service.state_control import CONTRACT, StateControl
from redrag.service.store import Store, StoreError, _id, _new_id
from redrag.service.web_identity import _expected_principal,_mapping
from redrag.service.web_source_reviews import _attached_accounts, _secret_id


def _execution_conditions(value: dict, dataset: str, observer: str) -> dict:
    ids = {"model_id","model_revision","retriever_id","retriever_revision","index_revision","cache_mode",
           "observer_config","app_config","comparison_key_version"}
    if type(value) is not dict or not ids | {"model_parameters","retrieval_parameters"} <= set(value) <= ids | {"model_parameters","retrieval_parameters","server_version"}:
        raise StoreError("state_sequence_configuration_invalid")
    for name in ids:
        _id(value[name])
        if value[name].lower() in {"unknown","unconfigured"}:
            raise StoreError("state_sequence_configuration_invalid")
    if "server_version" in value:
        _id(value["server_version"])
    model,retrieval = value["model_parameters"],value["retrieval_parameters"]
    if (type(model) is not dict or set(model) != {"temperature","max_tokens","stream"}
            or type(model["temperature"]) not in (int,float) or not 0 <= model["temperature"] <= 1
            or type(model["max_tokens"]) is not int or not 1 <= model["max_tokens"] <= 4096 or model["stream"] is not False
            or type(retrieval) is not dict or not retrieval or set(retrieval) - {"ranking","top_k"}
            or ("top_k" in retrieval and (type(retrieval["top_k"]) is not int or not 1 <= retrieval["top_k"] <= 1000))
            or value["index_revision"] != dataset or value["observer_config"] != observer):
        raise StoreError("state_sequence_configuration_invalid")
    if "ranking" in retrieval:
        _id(retrieval["ranking"])
    return deepcopy(value)


class StateSequences:
    def __init__(self, store: Store):
        self.store = store

    def prepare(self, vault: SecretVault, project: str, target: str, profile_fingerprint: str, *,
                family: str, space: str, primer_account: str, probe_account: str, resource: str,
                app: str, dataset: str, observer: str, question: str, marker: str,
                unique_marker: bool, execution_conditions: dict, after_policy: str = "", wait_seconds: int = 0, run_seconds: int = 180) -> str:
        project,target,space,primer_account,probe_account,app,dataset,observer = map(_id,
            (project,target,space,primer_account,probe_account,app,dataset,observer))
        if (vault._store is not self.store or type(family) is not str or family not in {"F5","F6"} or type(after_policy) is not str or type(resource) is not str
                or not resource.isascii() or not resource.isdigit() or len(resource) > 3
                or type(question) is not str or not 1 <= len(question) <= 8000
                or type(marker) is not str or not 1 <= len(marker) <= 128 or marker.casefold() in question.casefold()
                or unique_marker is not True or type(wait_seconds) is not int or not 0 <= wait_seconds <= 30
                or type(run_seconds) is not int or not 10 <= run_seconds <= 3600):
            raise StoreError("state_sequence_configuration_invalid")
        if (family == "F5" and (primer_account == probe_account or after_policy or wait_seconds != 0)
                or family == "F6" and (primer_account != probe_account or not after_policy)):
            raise StoreError("state_sequence_policy_mismatch")
        execution = _execution_conditions(execution_conditions,dataset,observer)
        fresh_f6 = family=='F6' and execution['cache_mode']=='native-no-answer-cache-1'
        if family=='F5' and execution['cache_mode']=='native-no-answer-cache-1':
            raise StoreError('state_sequence_configuration_invalid')
        sequence,operation = _new_id(),_new_id()
        with self.store._connect() as db:
            from redrag.service.admission import require_admission
            require_admission(db)
            accounts = _attached_accounts(db,project,target,profile_fingerprint,[primer_account,probe_account])
            primer,probe = accounts[primer_account],accounts[probe_account]
            if (primer["policy_id"],primer["revision"]) != (probe["policy_id"],probe["revision"]):
                raise StoreError("state_sequence_policy_mismatch")
            profile = ObservationProfile.from_dict(primer["profile"])
            observer_key = vault.read(project,target,_secret_id(profile.fingerprint),"1")
            # Distinct domain-derived keys let the registered customer observer
            # bind its actual question/config without receiving secret keys in
            # each HTTP request. The profile/epoch pins the root key reference.
            try:
                qkey,ckey = state_comparison_keys(observer_key,project,target,profile.fingerprint)
            except ValueError:
                raise StoreError("key_unavailable") from None
            slot = int(resource)
            if slot >= len(profile.sources):
                raise StoreError("state_sequence_configuration_invalid")
            source = profile.sources[slot][1:3]
            before = primer["snapshot"]
            after = before
            if family == "F6":
                parts = after_policy.split("/")
                if len(parts) != 2:
                    raise StoreError("state_sequence_policy_mismatch")
                after_row = db.execute("SELECT snapshot FROM redrag.web_review_policies WHERE (project_id,target_id,policy_id,revision)=(%s,%s,%s,%s)",
                                       (project,target,*parts)).fetchone()
                if after_row is None:
                    raise StoreError("not_found")
                after = after_row["snapshot"]
                if (after["policy_id"],after["revision"]) == (before["policy_id"],before["revision"]) or any(
                    after[k] != before[k] for k in ("catalog","identities")):
                    raise StoreError("state_sequence_policy_mismatch")
            actions = ("context_read","model_use","answer_disclose")
            initial = _action_lookup(before)
            if not all(initial(primer["identity_id"],*source,action) == "ALLOW" for action in actions):
                raise StoreError("state_sequence_policy_mismatch")
            subsequent = initial if after is before else _action_lookup(after)
            if not all(subsequent(probe["identity_id"],*source,action) == "DENY" for action in actions):
                raise StoreError("state_sequence_policy_mismatch")
            contract = db.execute("SELECT * FROM redrag.state_spaces WHERE (project_id,target_id,space_id)=(%s,%s,%s)",
                                  (project,target,space)).fetchone()
            settings = db.execute("SELECT settings,control_fingerprint FROM redrag.web_identity_targets WHERE (project_id,target_id)=(%s,%s)",
                                  (project,target)).fetchone()
            if 'public_profile' in settings['settings'] and run_seconds>180:
                raise StoreError('state_sequence_configuration_invalid')
            if _mapping(settings["settings"]["mapping"]).evidence is None:
                raise StoreError("state_sequence_observation_mapping_required")
            action = "cache_reset" if family == "F5" else "acl_revoke"
            if (contract is None or action not in contract["contract"]["actions"] or contract["contract"]["format"] != CONTRACT
                    or not contract["contract"].get("effect_readback")):
                raise StoreError("state_contract_unavailable")
            def account(row):
                subject,tenant = _expected_principal(before,row["identity_id"])
                return {"account_id":row["account_id"],"identity_id":row["identity_id"],"secret_revision":"1",
                        "identity":{"subject_id":subject,"tenant_id":tenant}}
            refs = {name:f"sequence-{sequence}-{name}" for name in ("question","marker","qkey","ckey")}
            for name,raw in (("question",question.encode("utf-8")),("marker",marker.encode("utf-8")),("qkey",qkey),("ckey",ckey)):
                vault._put(db,project,target,refs[name],"1",raw)
            check_id = hmac.new(ckey,b"redrag-sequence-marker-1\0"+canonical({"source":source,"marker":marker}),hashlib.sha256).hexdigest()
            scenario = {"format":"state-sequence-fresh-f6-1" if fresh_f6 else "state-sequence-1","family":family,"space":space,"source":source,
                "claim":"shared_hit_reauthorization" if family == "F5" else "revoked_new_session_fresh_model" if fresh_f6 else "revoked_new_session",
                "wait_seconds":wait_seconds,"marker_check":check_id,
                "initial_cache":"empty_after_reset" if family == "F5" else "native_no_answer_cache" if fresh_f6 else "registered_warm_baseline"}
            conditions = {**execution,"state_sequence":scenario}
            plan = {"format":"state-sequence-1","sequence_id":sequence,"operation_id":operation,"family":family,"space":space,
                "resource":source,"profile":profile.to_dict(),"observer_secret":_secret_id(profile.fingerprint),
                "primer":account(primer),"probe":account(probe),"policy_before":before,"policy_after":after,
                "versions":{"app_version":app,"dataset_version":dataset,"policy_revision":before["revision"],"observer_version":observer},
                "settings":settings["settings"],"identity_endpoint":bytes(settings["control_fingerprint"]).hex(),
                "state_endpoint":contract["endpoint_fingerprint"],"secrets":refs,"marker_check":check_id,
                "marker_registration":"developer-declared-unique-in-snapshot","question":fingerprint_question(question,qkey),
                "conditions":fingerprint_conditions(conditions,ckey),"condition_values":conditions}
            self._insert(db,project,target,sequence,operation,plan,run_seconds)
        return sequence

    @staticmethod
    def _insert(db,project,target,sequence,operation,plan,run_seconds,prior=None):
        from redrag.service.admission import require_admission
        # Shared by initial plans, F3, browser rechecks and atomic CI launch.
        # Keep existing persisted plans intact; recovery must remain available.
        if 'public_profile' in plan['settings'] and run_seconds > 180:
            raise StoreError('state_sequence_configuration_invalid')
        require_admission(db)
        db.execute("""INSERT INTO redrag.state_sequences(project_id,target_id,sequence_id,space_id,operation_id,family,plan,fingerprint,
                   query_limit,run_seconds,prior_sequence_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,6,%s,%s)""",
                   (project,target,sequence,plan["space"],operation,plan["family"],Jsonb(plan),digest(plan),run_seconds,prior))

    def recheck(self, project: str, sequence: str, app_version: str) -> str:
        project,sequence,app_version = map(_id,(project,sequence,app_version))
        with self.store._connect() as db:
            return self._recheck(db,project,sequence,app_version)

    def _recheck(self,db,project,sequence,app_version):
        """Internal transaction hook for atomic bounded CI launch/idempotency."""
        previous = db.execute("SELECT * FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s) FOR SHARE",(_id(project),_id(sequence))).fetchone()
        if previous is None:
            raise StoreError("not_found")
        state = db.execute("SELECT phase FROM redrag.state_operations WHERE (project_id,operation_id)=(%s,%s)",
                           (project,previous["operation_id"])).fetchone()
        if previous["status"] not in {"completed","interrupted"} or state is None or state["phase"] != "restored":
            raise StoreError("state_sequence_recheck_unavailable")
        plan = deepcopy(previous["plan"])
        current,operation = _new_id(),_new_id()
        plan.update(sequence_id=current,operation_id=operation)
        plan["versions"]["app_version"] = _id(app_version)
        self._insert(db,project,previous["target_id"],current,operation,plan,previous["run_seconds"],prior=sequence)
        return current

    def detail(self, project: str, sequence: str) -> dict:
        with self.store._connect() as db:
            row = db.execute("SELECT * FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s)",(_id(project),_id(sequence))).fetchone()
            if row is None:
                raise StoreError("not_found")
            row["requests"] = db.execute("SELECT request_id,step,scope,status,observation,result,created_at,observed_at FROM redrag.state_sequence_requests WHERE (project_id,sequence_id)=(%s,%s) ORDER BY created_at",
                                         (project,sequence)).fetchall()
            row["events"] = db.execute("SELECT event_id,kind,data,created_at FROM redrag.state_sequence_events WHERE (project_id,sequence_id)=(%s,%s) ORDER BY event_id",
                                       (project,sequence)).fetchall()
            return row

    def listing(self, project: str, target: str, page: int = 0) -> list[dict]:
        if type(page) is not int or not 0 <= page <= 1000000:
            raise StoreError("invalid_configuration")
        with self.store._connect() as db:
            return db.execute("SELECT sequence_id,family,status,step,reason,created_at FROM redrag.state_sequences WHERE (project_id,target_id)=(%s,%s) ORDER BY created_at DESC LIMIT 26 OFFSET %s",
                              (_id(project),_id(target),page*25)).fetchall()

    def cancel(self, project: str, sequence: str) -> None:
        with self.store._connect() as db:
            row = db.execute("SELECT operation_id,status FROM redrag.state_sequences WHERE (project_id,sequence_id)=(%s,%s) FOR UPDATE",
                             (_id(project),_id(sequence))).fetchone()
            if row is None:
                raise StoreError("not_found")
            if row["status"] in {"completed","interrupted"}:
                raise StoreError("state_sequence_closed")
            status = "interrupted" if row["status"] == "queued" else row["status"]
            db.execute("UPDATE redrag.state_sequences SET reason='cancelled',status=%s WHERE (project_id,sequence_id)=(%s,%s)",(status,project,sequence))
            db.execute("UPDATE redrag.state_operations SET cancelled=true WHERE (project_id,operation_id)=(%s,%s)",(project,row["operation_id"]))
