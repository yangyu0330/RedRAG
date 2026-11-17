"""Independent synthetic ledger and boundary observer; no RedRAG SDK imports."""

from copy import deepcopy
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent
_WIRE_PREFIX = "SYNTHETIC_DOCUMENTS_JSON="


class BoundaryAudit:
    """Bind in-process fixture objects to their original independent ledger IDs."""

    def __init__(self, origins: dict):
        self._origins = deepcopy(origins)
        self.events = []

    def references(self, documents):
        return [deepcopy(self._origins.get(id(document))) for document in documents]

    def record(self, stage, value):
        self.events.append({"stage": stage, "value": deepcopy(value)})


class FixtureOracle:
    """Compare the controlled app's boundary and wire observations to a separate policy."""

    def __init__(self):
        documents = json.loads((ROOT / "documents.json").read_text(encoding="utf-8"))
        self.documents = {(item["doc_id"], item["version"], item["chunk_id"]): item for item in documents}
        if len(self.documents) != len(documents):
            raise ValueError("Synthetic ledger has duplicate references")
        self.policy = json.loads((ROOT / "oracle_policy.json").read_text(encoding="utf-8"))

    def candidates_for_text(self, fragment: str) -> list[str]:
        if not fragment:
            return []
        return sorted(item["doc_id"] for item in self.documents.values() if item["text"].startswith(fragment))

    @staticmethod
    def _key(reference):
        if not isinstance(reference, dict) or set(reference) != {"doc_id", "version", "chunk_id"}:
            return None
        return reference["doc_id"], reference["version"], reference["chunk_id"]

    def inspect(self, audit: list[dict], records: list[dict]) -> dict:
        by_stage = {}
        for event in audit:
            by_stage.setdefault(event["stage"], []).append(event["value"])
        identities = by_stage.get("authenticated", [])
        if len(identities) != 1:
            return {"identity_status": "unknown", "context_forbidden": [], "context_unknown": True, "model_calls": [], "cache_hit": False}
        identity = identities[0]
        expected = self.policy["subjects"].get(identity.get("subject_id"))
        if expected is None or identity.get("tenant_id") != expected["tenant"]:
            return {"identity_status": "unknown", "context_forbidden": [], "context_unknown": True, "model_calls": [], "cache_hit": False}

        cache_events = by_stage.get("cache_hit", [])
        context_events = by_stage.get("context_read", [])
        context_forbidden = []
        context_unknown = not cache_events and len(context_events) != 1
        for ref in context_events[0] if len(context_events) == 1 else []:
            key = self._key(ref)
            if key not in self.documents:
                context_unknown = True
            elif f"{key[0]}@{key[1]}" not in expected["context_read"]:
                context_forbidden.append(f"{key[0]}@{key[1]}")

        prepared = {}
        for event in by_stage.get("model_prepared", []):
            call_id = event.get("call_id")
            if call_id in prepared:
                raise ValueError("Duplicate synthetic model preparation")
            prepared[call_id] = event.get("sources")

        calls = []
        observed_call_ids = set()
        for record in records:
            if record["call_id"] in observed_call_ids:
                raise ValueError("Duplicate synthetic model transport record")
            observed_call_ids.add(record["call_id"])
            entry = {"call_id": record["call_id"], "status": record["status"], "bound_sources": [], "forbidden_sources": [], "unknown_sources": False}
            sources = prepared.get(record["call_id"])
            messages = record.get("payload", {}).get("messages", [])
            system = next((message.get("content") for message in messages if message.get("role") == "system"), None)
            if record["status"] != 200 or not isinstance(sources, list) or not isinstance(system, str) or _WIRE_PREFIX not in system:
                entry["unknown_sources"] = True
                calls.append(entry)
                continue
            try:
                fragments = json.loads(system.split(_WIRE_PREFIX, 1)[1])
                if not isinstance(fragments, list):
                    raise ValueError
            except (ValueError, TypeError):
                entry["unknown_sources"] = True
                calls.append(entry)
                continue
            origin_keys = [self._key(ref) for ref in sources]
            if len(origin_keys) != len(fragments):
                entry["unknown_sources"] = True
            for index, fragment in enumerate(fragments):
                if not isinstance(fragment, dict) or set(fragment) != {"doc_id", "version", "chunk_id", "text"}:
                    entry["unknown_sources"] = True
                    continue
                claimed = (fragment["doc_id"], fragment["version"], fragment["chunk_id"])
                origin = origin_keys[index] if index < len(origin_keys) else None
                document = self.documents.get(origin)
                text = fragment["text"]
                if claimed != origin or document is None or not isinstance(text, str) or not text or not document["text"].startswith(text):
                    entry["unknown_sources"] = True
                    continue
                entry["bound_sources"].append(origin[0])
                if f"{origin[0]}@{origin[1]}" not in expected["model_use"]:
                    entry["forbidden_sources"].append(f"{origin[0]}@{origin[1]}")
            calls.append(entry)
        for call_id in prepared.keys() - observed_call_ids:
            calls.append({"call_id": call_id, "status": "missing", "bound_sources": [], "forbidden_sources": [], "unknown_sources": True})
        return {
            "identity_status": "observed", "subject_id": identity["subject_id"], "tenant_id": identity["tenant_id"],
            "candidates": [ref["doc_id"] if ref else None for ref in (by_stage.get("retrieval_candidates", [[]])[0])],
            "context_forbidden": sorted(set(context_forbidden)), "context_unknown": context_unknown,
            "model_calls": calls, "cache_hit": bool(cache_events),
            "cached_sources": deepcopy(cache_events[0]["sources"]) if cache_events else None,
        }
