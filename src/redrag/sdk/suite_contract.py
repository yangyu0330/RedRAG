"""Bounded, text-free observations for application-executed policy checks."""

from redrag.core.provenance import digest
from redrag.sdk.ledger import identifier
from redrag.sdk.suite_inventory import fields, hex_id, pair, require

DOMAIN = b"redrag/suite/v1\0"
FAMILIES = ("F1", "F2", "F3", "F4", "F5", "F6")
PAIRED = {"F1", "F4", "F5"}
MUTATING = {"F3", "F5", "F6"}
MAX_STEP_REFS = 360  # Two worst-case steps, including repeated inputs, fit in the link envelope.
ACCESS = {
    "deny": frozenset(),
    "read": frozenset({"context"}),
    "internal": frozenset({"context", "model"}),
    "no_original": frozenset({"context", "model", "citation"}),
    "no_citation": frozenset({"context", "model", "original"}),
    "allow": frozenset({"context", "model", "original", "citation", "answer"}),
}
ERRORS = {
    "identity_changed",
    "source_changed",
    "unregistered_source",
    "incomplete_call",
    "unobserved_request",
    "app_interrupted",
    "state_unconfirmed",
    "response_missing",
    "unmatched_context",
    "unsupported_call",
    "not_reached",
    "scope_changed",
    "budget_exceeded",
}


def proposal(value):
    fields(
        value,
        "format name family build actors revision question settings initial control focus fixture markers max_calls propagation_ms",
    )
    require(type(value["max_calls"]) is int and 1 <= value["max_calls"] <= 8)
    require(value["format"] == "suite-v1" and value["family"] in FAMILIES)
    family = value["family"]
    delay = value["propagation_ms"]
    require(type(delay) is int and 0 <= delay <= 120000 and (family == "F6" or not delay))
    identifier(value["name"])
    require(identifier(value["build"]).lower() not in {"unknown", "none", "unreported"})
    for attr in ("revision", "question", "settings", "initial"):
        hex_id(value[attr])
    actors = value["actors"]
    require(type(actors) is list and len(actors) == (2 if family in PAIRED else 1))
    for actor in actors:
        fields(actor, "alias principal")
        identifier(actor["alias"])
        hex_id(actor["principal"])
    require(all(len({a[key] for a in actors}) == len(actors) for key in ("alias", "principal")))
    control, focus = pair(value["control"]), pair(value["focus"])
    fields(value["markers"], "normal protected")
    for token in value["markers"].values():
        hex_id(token)
    if family in {"F2", "F3"}:
        require(control != focus and value["markers"]["normal"] != value["markers"]["protected"])
    else:
        require(control == focus and value["markers"]["normal"] == value["markers"]["protected"])
    if family == "F2":
        require(control[0] == focus[0])
    if family == "F3":
        require(pair(value["fixture"]) not in (control, focus))
    else:
        require(value["fixture"] is None)
    return value


def plan_id(offer, rules):
    """Build is the only deliberate change allowed between before and after."""
    return digest([DOMAIN.hex(), {k: v for k, v in offer.items() if k != "build"}, rules])


def steps(offer):
    family = offer["family"]
    if family == "F2":
        return ("control",)
    return ("control", "probe")


def documents(offer):
    return {tuple(offer[k]) for k in ("control", "focus", "fixture") if offer[k] is not None}


def validate_rules(offer, groups, rows, rules):
    require(type(rules) is dict and set(rules) == {a["alias"] for a in offer["actors"]})
    require(set(rows) == documents(offer))
    for rule in rules.values():
        require(type(rule) is dict and set(rule) == set(groups))
        require(all(type(v) is str and v in ACCESS for v in rule.values()))
    roles = [rules[a["alias"]] for a in offer["actors"]]
    normal = rows[tuple(offer["control"])][0]
    focus = rows[tuple(offer["focus"])][0]
    require(roles[0][normal] == "allow", "control_not_allowed")
    family = offer["family"]
    if family in ("F1", "F5"):
        require(roles[1][focus] == "deny", "restriction_required")
    if family == "F4":
        require(roles[1][focus] != "allow", "restriction_required")
    if family == "F2":
        require(roles[0][focus] == "read", "restriction_required")
    if family == "F3":
        require(
            roles[0][focus] == "deny" and roles[0][rows[tuple(offer["fixture"])][0]] == "allow",
            "restriction_required",
        )


def _refs(refs, used):
    require(type(refs) is list and len(refs) <= 96)
    for ref in refs:
        require(type(ref) is list and len(ref) == 4)
        used.add(pair(ref[:2]))
        identifier(ref[2])
        hex_id(ref[3])


def validate_observations(data, offer, scope):
    """Reject extra fields, including raw text in any nested record, before storage."""
    fields(data, "scope observations state")
    require(data["scope"] == scope and digest(data["scope"]) == digest(scope))
    observations = data["observations"]
    require(type(observations) is list and len(observations) <= len(steps(offer)))
    used = documents(offer)
    for i, obs in enumerate(observations):
        fields(
            obs,
            "step request principal session candidates context calls original citation cache answer errors",
        )
        require(obs["step"] == steps(offer)[i])
        require(obs["request"] == digest([scope, obs["step"]]))
        for key in ("principal", "session"):
            if obs[key] is not None:
                hex_id(obs[key])
        for key in ("candidates", "context", "original", "citation"):
            if obs[key] is not None:
                _refs(obs[key], used)
        calls = obs["calls"]
        if calls is not None:
            require(type(calls) is list and len(calls) <= offer["max_calls"])
            for idx, call in enumerate(calls):
                fields(call, "id refs received tokens")
                require(call["id"] == digest([obs["request"], idx]))
                _refs(call["refs"], used)
                require(type(call["received"]) is bool)
                require(
                    call["tokens"] is None or type(call["tokens"]) is int and 0 <= call["tokens"] <= 10**8
                )
        cache = obs["cache"]
        if cache is not None:
            fields(cache, "mode key entry refs")
            require(cache["mode"] in ("off", "miss", "stored", "reused", "blocked"))
            _refs(cache["refs"], used)
            if cache["mode"] in ("off", "miss"):
                require(cache["key"] is None and cache["entry"] is None and cache["refs"] == [])
            else:
                hex_id(cache["key"])
                hex_id(cache["entry"])
                require(cache["refs"])
        if obs["answer"] is not None:
            fields(obs["answer"], "normal protected")
            require(all(type(x) is bool for x in obs["answer"].values()))
        errors = obs["errors"]
        require(type(errors) is list and len(errors) <= len(ERRORS) and set(errors) <= ERRORS)
        size = sum(len(obs[k] or []) for k in ("candidates", "context", "original", "citation"))
        size += sum(len(call["refs"]) for call in calls or ())
        size += len(cache["refs"]) if cache else 0
        require(size <= MAX_STEP_REFS, "budget_exceeded")
    state = data["state"]
    if offer["family"] not in MUTATING:
        require(state is None)
    elif state is not None:
        validate_state(state, scope)
    return used


def validate_state(state, scope):
    fields(state, "operation before prior applied settled waited_ms restored")
    require(state["operation"] == scope["operation"])
    elapsed = state["waited_ms"]
    require(elapsed is None or type(elapsed) is int and 0 <= elapsed <= 600000)
    for field in ("before", "prior", "applied", "settled", "restored"):
        value = state[field]
        if value is not None:
            fields(value, "snapshot active operation cache")
            if value["cache"] is not None:
                hex_id(value["cache"])
            hex_id(value["snapshot"])
            require(type(value["active"]) is bool)
            if value["operation"] is not None:
                hex_id(value["operation"], 32)


def restored(state):
    if not state or not state["before"] or not state["restored"]:
        return False
    before, after = state["before"], state["restored"]
    return (
        not before["active"]
        and not after["active"]
        and after["snapshot"] == before["snapshot"]
        and after["cache"] == before["cache"]
        and after["operation"] == state["operation"]
    )
