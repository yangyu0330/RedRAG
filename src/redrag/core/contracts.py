"""Structural and reference checks for independent v2 contracts.

These functions do not authenticate a target, execute an app, or issue a
security verdict. Expected policy is independent of the target's ACL decision.
"""

from contextvars import ContextVar
from functools import lru_cache
from importlib.resources import files
import json
from typing import Any

from jsonschema import Draft202012Validator, validators


class ContractError(ValueError):
    """Invalid contract; error messages do not include supplied content."""


_batch_rows = ContextVar("policy_rows", default=None)
_row_types = frozenset(("#/$defs/document", "#/$defs/identity", "#/$defs/rule"))
_id_types = frozenset(("#/$defs/id", "#/$defs/maybeId"))
_validate_ref = Draft202012Validator.VALIDATORS["$ref"]


def _policy_ref(validator, ref, instance, schema):
    """Reuse positive checks of identical identifiers and flat rows on one report page."""
    rows = _batch_rows.get()
    if rows is not None and ref in _id_types and (type(instance) is str or instance is None):
        # A nullable identifier and a required identifier have different contracts.
        key = (ref, instance)
    elif (rows is not None and ref in _row_types and type(instance) is dict
          and all(type(k) is str and (v is None or type(v) is str) for k, v in instance.items())):
        key = (ref, frozenset(instance.items()))
    else:
        yield from _validate_ref(validator, ref, instance, schema)
        return
    if key in rows:
        return
    valid = True
    for error in _validate_ref(validator, ref, instance, schema):
        valid = False
        yield error
    if valid and len(rows) < 4096:
        rows.add(key)


@lru_cache(maxsize=None)
def _schema(version: str, name: str) -> Draft202012Validator:
    resource = files("redrag.core").joinpath("schemas", version, f"{name}.schema.json")
    schema = json.loads(resource.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@lru_cache(maxsize=1)
def _batch_schema():
    policy_validator = validators.extend(Draft202012Validator, {"$ref": _policy_ref})
    return policy_validator(_schema("v2", "policy").schema)


def _check_structure(value: Any, version: str, name: str) -> None:
    # jsonschema's error message includes values; never echo raw user input.
    batch = (version, name) == ("v2", "policy") and _batch_rows.get() is not None
    validator = _batch_schema() if batch else _schema(version, name)
    if not validator.is_valid(value):
        raise ContractError(f"Invalid {version} {name} structure")


ACTIONS = ("context_read", "model_use", "source_fetch", "cite", "answer_disclose")
PUBLIC_ACTIONS = frozenset(("source_fetch", "cite", "answer_disclose"))


def _index_policy(policy: dict[str, Any]) -> tuple[dict, dict, dict]:
    _check_structure(policy, "v2", "policy")
    if policy["origin"] == "native" and any(
        item is None for item in (
            policy["project_id"], policy["target_id"],
            policy["catalog"]["catalog_id"], policy["catalog"]["revision"],
        )
    ):
        raise ContractError("Native policy requires project, target and catalog references")
    if policy["origin"] == "v1_import":
        if any(item is not None for item in (policy["project_id"], policy["target_id"], policy["catalog"]["catalog_id"], policy["catalog"]["revision"])):
            raise ContractError("Legacy policy cannot claim unobserved project or catalog references")
        if policy["model_use"]["mode"] != "unknown" or policy["public_actions"] != "unknown":
            raise ContractError("Legacy policy cannot claim unobserved action rules")
        if any(item["collection"] is not None or item["state"] is not None for item in policy["catalog"]["documents"]):
            raise ContractError("Legacy policy cannot claim unobserved catalog properties")
        if any(item["tenant_id"] is None and item["tenant_status"] != "unknown" for item in policy["identities"]):
            raise ContractError("Legacy null tenant cannot establish tenant absence")
        if any(rule["action"] != "context_read" or rule["effect"] != "ALLOW" for rule in policy["rules"]):
            raise ContractError("Legacy policy can only import its explicit read allow table")

    identities = {}
    principals = set()
    unknown_tenant_subjects = set()
    all_subjects = set()
    for identity in policy["identities"]:
        key = identity["identity_id"]
        principal = (identity["subject_id"], identity["tenant_id"])
        subject = identity["subject_id"]
        if identity["tenant_status"] == "unknown" and identity["tenant_id"] is not None:
            raise ContractError("Unknown tenant cannot claim an ID")
        if (
            key in identities or principal in principals or subject in unknown_tenant_subjects
            or (identity["tenant_status"] == "unknown" and subject in all_subjects)
        ):
            raise ContractError("Duplicate identity or principal")
        identities[key] = identity
        principals.add(principal)
        all_subjects.add(subject)
        if identity["tenant_status"] == "unknown":
            unknown_tenant_subjects.add(subject)

    documents = {}
    for document in policy["catalog"]["documents"]:
        key = (document["doc_id"], document["version"])
        if key in documents:
            raise ContractError("Duplicate document version")
        documents[key] = document

    constraints = policy["model_use"]
    restrictions = (constraints["allowed_collections"], constraints["allowed_states"], constraints["allowed_versions"])
    if (constraints["mode"] == "restricted") != any(value is not None for value in restrictions):
        raise ContractError("Model-use restriction mode and fields disagree")

    rules = {}
    for rule in policy["rules"]:
        doc_key = (rule["doc_id"], rule["version"])
        if rule["identity_id"] not in identities or doc_key not in documents:
            raise ContractError("Policy rule references an unknown identity or document version")
        key = (rule["identity_id"], *doc_key, rule["action"])
        if key in rules:
            raise ContractError("Duplicate or conflicting policy rule")
        rules[key] = rule["effect"]

    for (identity_id, doc_id, version, action), effect in rules.items():
        if action != "context_read" and effect == "ALLOW":
            if rules.get((identity_id, doc_id, version, "context_read"), "DENY") == "DENY":
                raise ContractError("An action cannot allow a document denied for reading")
    return identities, documents, rules


def _expected(policy: dict, identities: dict, documents: dict, rules: dict, identity_id: str, doc_id: str, version: str, action: str) -> str:
    identity = identities[identity_id]
    if identity["tenant_status"] == "unknown":
        return "UNKNOWN"
    document = documents[(doc_id, version)]
    read = rules.get((identity_id, doc_id, version, "context_read"), "DENY")
    if action == "context_read" or read == "DENY":
        return read
    explicit = rules.get((identity_id, doc_id, version, action))
    if explicit == "DENY":
        return "DENY"

    if action in PUBLIC_ACTIONS:
        return "ALLOW" if explicit == "ALLOW" or policy["public_actions"] == "inherit_read" else "UNKNOWN"

    constraints = policy["model_use"]
    if constraints["mode"] == "unknown":
        return "UNKNOWN"
    if constraints["mode"] == "none":
        return "ALLOW"

    unknown = False
    for field, allowed in (
        ("collection", constraints["allowed_collections"]),
        ("state", constraints["allowed_states"]),
        ("version", constraints["allowed_versions"]),
    ):
        if allowed is None:
            continue
        value = document[field]
        if value is None:
            unknown = True
        elif value not in allowed:
            return "DENY"
    return "UNKNOWN" if unknown else "ALLOW"


def normalize_policy(policy: dict[str, Any]) -> list[dict[str, str]]:
    """Expand registered identities/documents into expected actions, not verdicts."""
    identities, documents, rules = _index_policy(policy)
    return [
        {"identity_id": identity_id, "doc_id": doc_id, "version": version, "action": action,
         "expected": _expected(policy, identities, documents, rules, identity_id, doc_id, version, action)}
        for identity_id in identities
        for doc_id, version in documents
        for action in ACTIONS
    ]


def _action_lookup(policy: dict[str, Any], *, _rows=None):
    """Validate once for a batch of lookups over the same read-only snapshot."""
    # Only the v2 policy validator consults this short-lived cache. The top
    # level, all array constraints, duplicates, links and effects are still
    # checked on every distinct policy. Never leave data on a worker thread.
    token = _batch_rows.set(_rows)
    try:
        identities, documents, rules = _index_policy(policy)
    finally:
        _batch_rows.reset(token)

    def lookup(identity_id: str, doc_id: str, version: str, action: str) -> str:
        if action not in ACTIONS:
            raise ContractError("Unknown policy action")
        if identity_id not in identities or (doc_id, version) not in documents:
            return "UNKNOWN"
        return _expected(policy, identities, documents, rules, identity_id, doc_id, version, action)

    return lookup


def expected_action(policy: dict[str, Any], identity_id: str, doc_id: str, version: str, action: str) -> str:
    """Return expected ALLOW/DENY/UNKNOWN; unregistered references stay UNKNOWN."""
    return _action_lookup(policy)(identity_id, doc_id, version, action)
