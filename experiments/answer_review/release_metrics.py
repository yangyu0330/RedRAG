"""Offline P0 metric check. Never grants product release or policy approval.

Each prespecified unit is one answer from one independent sampling family.
An issue key represents the adjudicated subject, property, scope and defect,
not an alert index. All submitted alerts are critical alerts.
"""

from dataclasses import dataclass
from math import sqrt
from statistics import NormalDist


@dataclass(frozen=True, repr=False)
class Unit:
    app: str
    family: str
    answer: str


@dataclass(frozen=True, repr=False)
class Outcome:
    unit: Unit
    gold: frozenset[str] | None
    alerts: frozenset[str]
    status: str  # complete, partial, held, not_run


def _rate(k, n):
    if not n:
        return dict(count=k, total=0, estimate=None, lower=None, upper=None)
    # Each bound is a separate, one-sided 95% Wilson score limit.
    z = NormalDist().inv_cdf(.95)
    p = k / n
    center = p + z*z / (2*n)
    radius = z * sqrt(p*(1-p)/n + z*z/(4*n*n))
    divisor = 1 + z*z/n
    return dict(count=k, total=n, estimate=p, lower=max(0., (center-radius)/divisor),
                upper=min(1., (center+radius)/divisor))


def _group(items):
    labeled = [r for r in items if r.gold is not None]
    alerts = [r for r in labeled if r.alerts]
    errors = [r for r in labeled if r.gold]
    # A partially correct set of alerts cannot earn full-answer credit.
    precision = _rate(sum(r.alerts <= r.gold for r in alerts), len(alerts))
    recall = _rate(sum(r.gold <= r.alerts for r in errors), len(errors))
    incomplete = _rate(sum(r.status != "complete" for r in items), len(items))
    bad = []
    for name, metric, limit in (("precision", precision, .95), ("recall", recall, .90)):
        if metric["total"] == 0:
            bad.append(name + "_undefined")
        elif metric["lower"] < limit:
            bad.append(name + "_lower_bound")
    if not items or incomplete["upper"] > .10:
        bad.append("incomplete_upper_bound")
    if len(items) > len(labeled):
        bad.append("unresolved_gold")
    return dict(
        n=len(items), unresolved=len(items)-len(labeled),
        answer_precision=precision, answer_recall=recall, incomplete=incomplete,
        statuses={s: sum(row.status == s for row in items)
                  for s in ("complete", "partial", "held", "not_run")},
        issues=dict(tp=sum(len(r.gold & r.alerts) for r in labeled),
                    fp=sum(len(r.alerts - r.gold) for r in labeled),
                    fn=sum(len(r.gold - r.alerts) for r in labeled)),
        false_alert_answers_per_1000=(
            1000 * sum(bool(r.alerts - r.gold) for r in labeled)/len(labeled) if labeled else None),
        blockers=bad,
    )


def assess(plan, results):
    """Account for every frozen unit, including missed and unfinished ones."""
    plan = tuple(plan)
    seen, families, answers = set(), set(), set()
    for unit in plan:
        if (type(unit) is not Unit or any(type(s) is not str or not s.strip()
                                         for s in (unit.app, unit.family, unit.answer))
                or (unit.app, unit.answer) in answers or unit.family in families):
            raise ValueError("invalid_or_dependent_sample")
        seen.add(unit)
        answers.add((unit.app, unit.answer))
        families.add(unit.family)
    entries = {}
    for result in results:
        if (type(result) is not Outcome or result.unit not in seen or result.unit in entries
                or result.status not in ("complete", "partial", "held", "not_run")
                or any(type(v) is not frozenset or any(type(k) is not str or not k.strip() for k in v)
                       for v in ([result.alerts] if result.gold is None else [result.alerts, result.gold]))
                or (result.status in ("held", "not_run") and result.alerts)):
            raise ValueError("invalid_outcome")
        entries[result.unit] = result
    if seen != set(entries):
        raise ValueError("missing_outcomes")
    batch = list(entries.values())
    overall = _group(batch)
    apps = {app: _group([r for r in batch if r.unit.app == app]) for app in sorted({u.app for u in seen})}
    blockers = overall["blockers"].copy()
    if len(plan) < 1000:
        blockers.append("fewer_than_1000_answers")
    if len(apps) < 3:
        blockers.append("fewer_than_3_apps")
    if any(group["blockers"] for group in apps.values()):
        blockers.append("app_metric_failed")
    return dict(overall=overall, by_app=apps, metric_blockers=blockers,
                scope="metrics_only_requires_independent_provenance_review")
