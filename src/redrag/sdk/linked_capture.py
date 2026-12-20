"""Normal request instrumentation shared by the paired client and local replay.

An enrolled app authenticates its own user. Only opaque aliases from that
trusted hook, a registered source profile and normalized receipts leave the app.
"""

from __future__ import annotations

import hmac
import re

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from redrag.core import answer_review as wire
from redrag.core.judge import CONDITION_IDS, CONDITION_PARAMETERS, fingerprint_conditions, fingerprint_question
from redrag.core.provenance import canonical, digest
from redrag.core.source_answer import FORMAT, PREVIEW_MARKER, SIGNATURE_DOMAIN
from redrag.core.source_comparison import capture_start
from redrag.sdk.answer_privacy import AnswerPrivacy
from redrag.sdk.answer_review import LinkedReview
from redrag.sdk.catalog import Catalog
from redrag.sdk.ledger import LocalError, fingerprint, identifier
from redrag.sdk.observation import ADAPTER, Observation
from redrag.sdk.readiness import preflight


class Device:
    def __init__(self, project_id: str, secret: bytes, signer: ec.EllipticCurvePrivateKey):
        self.project_id = identifier(project_id)
        self._secret = secret
        self._signer = signer

    @property
    def public(self):
        return self._signer.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint).hex()

    def key(self, name):
        return hmac.digest(self._secret, ("redrag-device-1/" + self.project_id + "/" + name).encode(), "sha256")

    def sign(self, domain, body):
        der = self._signer.sign(domain + canonical(body), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return {"body": body, "signature": f"{r:064x}{s:064x}"}


def _identity(callback):
    value = callback()
    if type(value) is not dict or set(value) != {"subject_id", "tenant_id"}:
        raise LocalError("authenticated_identity_required")
    return {"subject_id": identifier(value["subject_id"]),
            "tenant_id": None if value["tenant_id"] is None else identifier(value["tenant_id"])}


_UNCASED = re.compile(r"[가-힣0-9 .,:_/-]+")


def _contains(text, marker):
    # For these uncased characters a failed literal search proves absence.
    # Matches still need the original Unicode word boundaries.
    if _UNCASED.fullmatch(marker) and marker not in text:
        return False
    return bool(re.search(r"(?<!\w)" + re.escape(marker) + r"(?!\w)", text, re.IGNORECASE))


class Capture:
    def __init__(self, device, *, account, case, authenticated_identity, question, catalog: Catalog,
                 app_version, conditions, read_state, expected_answer: str | None = None, privacy=None, review=None):
        if type(question) is not str or not 1 <= len(question) <= 8000 or type(catalog) is not Catalog:
            raise LocalError("invalid_test")
        self.device = device
        self.catalog = catalog
        self._identity = authenticated_identity
        self._read_state = read_state
        self._question = question
        if not callable(authenticated_identity) or not callable(read_state):
            raise LocalError("trusted_hooks_required")
        # The actual state is read by capture_start once the service assigns the scope.
        gaps = [k for k in preflight(app_version=app_version, conditions=conditions)["missing"]
                if k != "baseline"]
        if gaps:
            raise LocalError("comparison_setup_required: " + ", ".join(gaps))
        profile = catalog._profile(device, ADAPTER)
        control = None
        self._marker = expected_answer
        if expected_answer is not None:
            if (type(expected_answer) is not str or not expected_answer.strip() or len(expected_answer) > 192
                    or _contains(question, expected_answer)):
                raise LocalError("control_marker_invalid")
            key = device.key("answer")
            token = fingerprint(key, "catalog-marker-1", expected_answer)
            ref = list(catalog._control_source(token, lambda text: _contains(text, expected_answer)))
            control = {"resource": ref, "id": fingerprint(key, "expected", [ref, expected_answer])}
        self.sample = dict(
            case=identifier(case), account=identifier(account), identity=_identity(authenticated_identity),
            app=identifier(app_version), conditions=fingerprint_conditions(conditions, device.key("settings")),
            settings={k: fingerprint(device.key("settings"), "field/" + k, conditions[k])
                      for k in (*CONDITION_IDS, *CONDITION_PARAMETERS)},
            profile=profile.to_dict(), question=fingerprint_question(question, device.key("question")), control=control,
        )
        self._privacy = privacy
        if privacy is not None:
            if type(privacy) is not AnswerPrivacy:
                raise LocalError("invalid_answer_privacy")
            self.sample["privacy"] = privacy._spec(device, catalog)
        self._review = review
        if review is not None:
            if type(review) is not LinkedReview:
                raise LocalError("invalid_answer_review")
            self.sample["review"], _ = review._bind(device, catalog, self.sample)

    def open(self, scope, revision):
        sample = self.sample
        if (scope["project_id"] != self.device.project_id or scope["identity_id"] != sample["account"]
                or _identity(self._identity) != sample["identity"]):
            raise LocalError("identity_changed")
        self.start = capture_start(scope, self.device.key("observation"), self._read_state)
        self.item = dict(scope=scope, identity=sample["identity"], question=sample["question"],
                         conditions=sample["conditions"], profile=digest(sample["profile"]),
                         dataset=sample["profile"]["snapshot_digest"], app=sample["app"])
        self.trace = Observation(self.device, self.item, self._question, self.catalog, revision,
                                 privacy=self._privacy, review=self._review is not None,
                                 answer_check=(lambda text: _contains(text, self._marker)) if self._marker else None)
        return self.trace

    def finish(self, completed, plan_fingerprint):
        try:
            return self._finish(completed, plan_fingerprint)
        finally:
            self.trace._generation = self.trace._final = self.trace._retrieved = None

    def _finish(self, completed, plan_fingerprint):
        evidence = self.trace._finish(completed)
        if evidence is None or _identity(self._identity) != self.item["identity"]:
            raise LocalError("identity_changed")
        scope = self.item["scope"]
        start = self.start.bind(self.device.key("observation"), evidence)
        answer = None
        if self._marker and plan_fingerprint and self.trace._matched is not None:
            body = {"format": FORMAT, "scope": scope, "plan_fingerprint": plan_fingerprint,
                    "observation_digest": digest(evidence), "matched": self.trace._matched,
                    "marker_absent_from_question": not _contains(self._question, self._marker),
                    "marker_unique_verified": True}
            answer = self.device.sign(SIGNATURE_DOMAIN, body)
        elif (scope["case_id"] == "preview" and plan_fingerprint is None and self._marker
              and completed and self.trace._answer_received):
            # The request assertion binds this hint to the sample, scope and observation.
            # No approved plan exists yet, so never create a normal-answer proof here.
            answer = {"format": PREVIEW_MARKER, "matched": self.trace._matched}
        transport = self.item["provider"]
        # The paired signing key attests the principal from the real request hook.
        # The service independently binds it to the previously approved principal.
        bindings = {}
        extra = {}
        if self._privacy is not None:
            extra["privacy"] = self.trace._annotations
            bindings["privacy"] = digest(extra["privacy"])
        domain = b"redrag-linked-request-1\0"
        if self._review is not None:
            domain = wire.DOMAIN
            extra["review"] = self._review._finish(
                self.device, self.sample, self.catalog, evidence, self._question, self.trace, completed,
                lambda: _identity(self._identity) == self.item["identity"])
            if _identity(self._identity) != self.item["identity"]:
                raise LocalError("identity_changed")
            bindings.update(review=digest(extra["review"]), plan=plan_fingerprint)
        assertion = self.device.sign(domain, {
            "scope": digest(scope), "sample": digest(self.sample), "observation": digest(evidence),
            "transport": digest(transport) if transport else None, "start": digest(start),
            "answer": digest(answer), "answer_received": self.trace._answer_received, **bindings,
        })
        return {"observation": evidence, "start_proof": start, "assertion": assertion, "answer_proof": answer, **extra}
