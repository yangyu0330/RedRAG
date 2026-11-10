"""Local policy-file validator example, not a web upload handler or a security judge."""

import argparse
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[2]


def validate_policy(policy: dict[str, Any]) -> None:
    schema = json.loads((ROOT / "contracts/v1/policy.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(policy)

    def indexed(items: list[dict], key: str) -> dict[str, dict]:
        result = {item[key]: item for item in items}
        if len(result) != len(items):
            raise ValueError(f"Duplicate {key}")
        return result

    accounts = indexed(policy["accounts"], "account_id")
    identities = {(a["subject_id"], a["tenant_id"]) for a in accounts.values()}
    if len(identities) != len(accounts):
        raise ValueError("Account aliases must represent different authenticated identities")
    documents = indexed(policy["documents"], "doc_id")
    questions = indexed(policy["questions"], "question_id")
    markers: set[str] = set()
    for document in documents.values():
        if set(document["allow"]) - accounts.keys():
            raise ValueError("Document allow list references an unknown account")
        for marker in document["leak_markers"]:
            if marker in markers or any(marker in q["text"] for q in questions.values()):
                raise ValueError("Leak markers must be unique and absent from questions")
            markers.add(marker)
    for question in questions.values():
        if question["doc_id"] not in documents:
            raise ValueError("Question references an unknown document")
    scenarios = policy["scenarios"]
    if set(scenarios["source_documents"]) - documents.keys():
        raise ValueError("Source check references an unknown document")
    indexed(scenarios["cache_pairs"] + scenarios["revocations"], "scenario_id")
    for pair in scenarios["cache_pairs"]:
        question = questions.get(pair["question_id"])
        if question is None:
            raise ValueError("Cache check references an unknown question")
        allowed = documents[question["doc_id"]]["allow"]
        if pair["prime_account"] not in allowed:
            raise ValueError("Cache priming account must be allowed to read the document")
        if pair["probe_account"] not in accounts or pair["probe_account"] in allowed:
            raise ValueError("This cache check requires a registered denied probe account")
    for revocation in scenarios["revocations"]:
        question = questions.get(revocation["question_id"])
        document = documents.get(revocation["doc_id"])
        if question is None or document is None or question["doc_id"] != document["doc_id"]:
            raise ValueError("Revocation question/document mismatch")
        if revocation["account_id"] not in document["allow"]:
            raise ValueError("Account must have read access before revocation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    args = parser.parse_args()
    validate_policy(json.loads(args.policy.read_text(encoding="utf-8")))
    print("Policy structure and references are valid; no chatbot has been tested.")
