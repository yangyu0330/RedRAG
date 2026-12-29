"""Independent policy matrix and deterministic bounded scheduling."""

import csv
from collections import defaultdict, deque
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from .ledger import identifier
from .suite_contract import ACCESS
from .suite_inventory import require


@dataclass(frozen=True, order=True)
class Target:
    family: str
    normal: tuple
    focus: tuple
    accounts: tuple


def matrix(accounts, groups, policy):
    accounts = sorted(identifier(a) for a in accounts)
    require(accounts and len(accounts) == len(set(accounts)), "invalid_accounts")
    if isinstance(policy, (str, Path)):
        with open(policy, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            require(sorted(reader.fieldnames or []) == ["account", "group", "permission"], "invalid_policy")
            policy = list(reader)
    rules = {a: {} for a in accounts}
    for row in policy:
        require(set(row) == {"account", "group", "permission"}, "invalid_policy")
        a, g, v = (row[k] for k in ("account", "group", "permission"))
        require(a in rules and g in groups and g not in rules[a] and v in ACCESS, "invalid_policy")
        rules[a][g] = v
    require(all(set(r) == set(groups) for r in rules.values()), "incomplete_policy")
    return rules


def schedule(docs, rules, versions, limit, per_group, options):
    buckets = defaultdict(dict)
    missing = []
    totals = {"F1": 0, "F2": 0}

    def put(f, n, p, roles):
        count = len(roles[0]) * (len(roles[1]) if f == "F1" else 1)
        totals[f] += count
        if count:
            buckets[f, docs[p]][n, p] = roles

    current = {}
    seen = set()
    for doc, new, old in sorted(versions):
        n, p = (doc, new), (doc, old)
        require(
            n in docs and p in docs and n != p and p not in seen and current.setdefault(doc, new) == new,
            "invalid_versions",
        )
        seen.add(p)
        actors = [a for a, r in rules.items() if r[docs[n]] == "allow" and r[docs[p]] == "read"]
        if not actors:
            missing.append([*p, "no_version_policy"])
        put("F2", n, p, [actors])
    for key, g in sorted(docs.items()):
        allowed = [a for a, r in rules.items() if r[g] == "allow"]
        denied = [a for a, r in rules.items() if r[g] == "deny"]
        if denied and not allowed:
            missing.append([*key, "no_control"])
        if key not in seen and any(r[g] == "read" for r in rules.values()):
            missing.append([*key, "unknown_version"])
        put("F1", key, key, [allowed, denied])
    queues = {f: deque(sorted(k for k in buckets if k[0] == f and options[f])) for f in totals}
    picked = set()
    documents = defaultdict(set)
    actors = defaultdict(set)
    result = []
    while len(result) < limit and any(queues.values()):
        for f, q in queues.items():
            if not q or len(result) >= limit:
                continue
            k = q.popleft()

            def choices(k=k, f=f):
                for pair, roles in buckets[k].items():
                    used = pair in documents[k]
                    if not used and per_group and len(documents[k]) >= per_group:
                        continue
                    # Only the lowest cost unused combination per document can win.
                    fresh = [
                        tuple(a for a in role if (i, a) not in actors[k]) for i, role in enumerate(roles)
                    ]
                    if all(fresh):
                        yield (used, 0, Target(f, *pair, tuple(role[0] for role in fresh)))
                        if not used:
                            return
                        continue
                    for group in product(*roles):
                        t = Target(f, *pair, group)
                        if t not in picked:
                            yield (used, len(set(enumerate(group)) & actors[k]), t)

            best = min(choices(), default=None)
            if best:
                t = best[-1]
                documents[k].add((t.normal, t.focus))
                actors[k].update(enumerate(t.accounts))
                picked.add(t)
                result.append(t)
                q.append(k)
    return (
        result,
        totals,
        missing,
        {
            f"{f}/{g}": {
                "documents": len(pairs),
                "targets": sum(len(r[0]) * (len(r[1]) if f == "F1" else 1) for r in pairs.values()),
                "selected_documents": len(documents[f, g]),
                "selected_targets": sum(t.family == f and docs[t.focus] == g for t in result),
            }
            for (f, g), pairs in sorted(buckets.items())
        },
    )
