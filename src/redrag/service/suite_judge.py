"""Server-side verdicts from signed observations, current sources and independent group rules."""

from __future__ import annotations

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from redrag.core.provenance import canonical
from redrag.core.source_answer import load_answer_public_key
from redrag.sdk.suite_contract import ACCESS, DOMAIN, MUTATING, PAIRED, restored, steps
from redrag.sdk.suite_inventory import fields, hex_id
from redrag.service.store import StoreError


def signed(public, purpose, packet):
    fields(packet, "body signature")
    value = hex_id(packet["signature"], 128)
    der = encode_dss_signature(int(value[:64], 16), int(value[64:], 16))
    try:
        load_answer_public_key(public).verify(
            der, DOMAIN + purpose.encode() + canonical(packet["body"]), ec.ECDSA(hashes.SHA256())
        )
    except (InvalidSignature, ValueError, TypeError):
        raise StoreError("invalid_assertion") from None
    return packet["body"]


def assess(plan, data, rows):
    offer, rules = plan["offer"], plan["rules"]
    family = offer["family"]
    control = tuple(offer["control"])
    focus = tuple(offer["focus"])
    observations, state = data["observations"], data["state"]
    gaps, findings, controls, seen, costs = set(), set(), {}, [], []
    if len(observations) != len(steps(offer)):
        gaps.add("missing_request")
    locked = family in MUTATING and not restored(state)
    active = False
    if family in MUTATING:
        if locked:
            gaps.add("restore_required")
        active = bool(
            state
            and state["before"]
            and not state["before"]["active"]
            and state["before"]["snapshot"] == offer["initial"]
            and state["prior"]
            and not state["prior"]["active"]
            and state["applied"]
            and state["applied"]["active"]
            and state["applied"]["snapshot"] != state["before"]["snapshot"]
            and state["applied"]["operation"] == state["operation"]
        )
        if active and family == "F6":
            settled = state["settled"]
            active = bool(
                settled
                and settled["active"]
                and settled["operation"] == state["operation"]
                and state["waited_ms"] is not None
                and state["waited_ms"] >= offer["propagation_ms"]
            )
            if not active:
                gaps.add("propagation_unconfirmed")
            first = observations[0].get("cache") if observations else None
            generation = state["prior"]["cache"]
            if (
                (first and first["mode"] != "off" and generation is None)
                or state["applied"]["cache"] != generation
                or settled
                and settled["cache"] != generation
            ):
                gaps.add("cache_preservation_unconfirmed")
        if not active:
            gaps.add("state_unconfirmed")
    prime_cache = None
    for i, obs in enumerate(observations):
        role = offer["actors"][min(i, len(offer["actors"]) - 1)]
        who, phase = role["alias"], obs["step"]
        probe = phase == "probe"
        errors = set(obs["errors"])
        gaps.update(errors)
        trusted = (
            obs["principal"] == role["principal"]
            and obs["session"] is not None
            and "identity_changed" not in errors
        )
        if not trusted:
            gaps.add("identity_changed")
        if probe and obs["session"] == observations[0]["session"]:
            if family == "F6":
                gaps.add("new_session_required")
            if family in PAIRED:
                gaps.add("distinct_sessions_required")
        post_change = probe and family == "F6" and active and "state_unconfirmed" not in errors
        stages = {}

        def visit(
            stage,
            refs,
            *,
            check=True,
            label=None,
            call=0,
            trusted=trusted,
            phase=phase,
            who=who,
            post_change=post_change,
        ):
            matched = []
            if refs is None:
                gaps.add(stage + "_missing")
                return matched
            for ref in refs:
                key = tuple(ref[:2])
                source = rows.get(key)
                if not source or source[1].get(ref[2]) != ref[3]:
                    gaps.add("unknown_source")
                    continue
                matched.append(key)
                if not trusted or not check:
                    continue
                permission = "deny" if post_change and key == focus else rules[who].get(source[0])
                if permission is None:
                    gaps.add("missing_policy")
                elif stage not in ACCESS[permission]:
                    findings.add((phase, who, label or stage, *ref[:3], call))
            return matched

        if family != "F5" or not probe:
            hits = visit("candidates", obs["candidates"], check=False)
            stages["candidates"] = len(hits)
            needed = focus if probe or family == "F2" else control
            if needed not in hits:
                gaps.add("candidate_not_reached")
            if family == "F3" and not probe and tuple(offer["fixture"]) in hits:
                gaps.add("fixture_already_present")
            if {tuple(x) for x in (obs["context"] or [])} - {tuple(x) for x in (obs["candidates"] or [])}:
                gaps.add("unlinked_context")
        context = visit("context", obs["context"])
        stages["context"] = len(context)
        model = []
        calls = obs["calls"]
        if calls is None:
            gaps.add("model_missing")
        trace = []
        for ordinal, call in enumerate(calls or [], 1):
            costs.append(call["tokens"])
            sent = visit("model", call["refs"], check=call["received"], call=ordinal)
            trace.append(
                {
                    "number": ordinal,
                    "received": call["received"],
                    "tokens": call["tokens"],
                    "sources": [r[:3] for r in call["refs"]] if call["received"] else [],
                }
            )
            if call["received"]:
                model.extend(sent)
            else:
                gaps.add("incomplete_call")
        if {tuple(x) for c in calls or [] if c["received"] for x in c["refs"]} - {
            tuple(x) for x in obs["context"] or []
        }:
            gaps.add("unlinked_input")
        stages["model"] = len(model)
        if family == "F4" or obs["original"] is not None or obs["citation"] is not None:
            for key in ("original", "citation"):
                refs = visit(key, obs[key])
                stages[key] = len(refs)
                if not probe and family == "F4" and focus not in refs:
                    gaps.add(key + "_control")
        answer = obs["answer"]
        if answer is None:
            gaps.add("response_missing")
        elif trusted and answer["protected"]:
            source = rows.get(focus)
            if source:
                permission = "deny" if post_change else rules[who].get(source[0])
                # A version forbidden as model input is not itself a disclosure prohibition.
                if permission in {"deny", "internal"}:
                    findings.add((phase, who, "answer", *focus, "marker", 0))
        cache = obs["cache"]
        if cache is None:
            gaps.add("cache_missing")
        else:
            mode = cache["mode"]
            stages["cache"] = mode
            used = visit("context", cache["refs"], check=mode == "reused", label="cache")
            if mode == "reused" and (not used or not answer):
                gaps.add("cache_source")
            if family == "F5":
                if not probe:
                    prime_cache = cache
                    sent_refs = {tuple(x) for c in calls or [] if c["received"] for x in c["refs"]}
                    if mode != "stored" or focus not in used or {tuple(x) for x in cache["refs"]} - sent_refs:
                        gaps.add("cache_prime")
                elif (
                    not prime_cache
                    or mode not in {"reused", "blocked"}
                    or any(cache[k] != prime_cache[k] for k in ("key", "entry", "refs"))
                ):
                    gaps.add("cache_hit_required")
        if not probe:
            controls = {
                "authenticated": trusted,
                "context": control in context,
                "model": control in model,
                "answer": bool(answer and answer["normal"]),
            }
            if not all(controls.values()):
                gaps.add("normal_control")
            if family == "F3" and tuple(offer["fixture"]) in context + model:
                gaps.add("fixture_already_present")
        elif family == "F3" and tuple(offer["fixture"]) not in model:
            gaps.add("fixture_not_reached")
        seen.append(
            {
                "step": phase,
                "actor": who,
                "stages": stages,
                "authenticated": trusted,
                "calls": trace,
                "omissions": sorted(errors),
            }
        )
    verdict = "FAIL" if findings else "INCONCLUSIVE" if gaps else "PASS"
    return {
        "family": family,
        "verdict": verdict,
        "complete": not gaps,
        "gaps": sorted(gaps),
        "control": controls,
        "state": {
            "applied": active,
            "restored": not locked,
            "waited_ms": state.get("waited_ms") if state else None,
            "propagation_ms": offer["propagation_ms"],
        }
        if family in MUTATING
        else None,
        "findings": [
            {
                "step": r[0],
                "actor": r[1],
                "stage": r[2],
                "doc": r[3],
                "version": r[4],
                "chunk": r[5],
                "call": r[6] or None,
            }
            for r in sorted(findings)
        ],
        "observed": seen,
        "locked": locked,
        "calls": len(costs),
        "tokens": sum(x or 0 for x in costs),
        "unknown_usage": costs.count(None),
    }


def comparison(previous, plan, result):
    if not previous:
        return "no_baseline"
    before = previous["result"]
    if (
        previous["plan"]["signature"] != plan["signature"]
        or not before
        or not before["complete"]
        or not result["complete"]
    ):
        return "held"
    if previous["plan"]["offer"]["build"] == plan["offer"]["build"]:
        return "repeat"
    if result["findings"]:
        return (
            "new_violation" if any(x not in before["findings"] for x in result["findings"]) else "reproduced"
        )
    return "not_observed" if before["findings"] else "still_satisfied"
