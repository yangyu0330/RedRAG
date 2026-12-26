"""Import the owner's independent policy grid. Never infer it from target ACL decisions."""

from __future__ import annotations

import csv
from io import StringIO

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError
from redrag.sdk.suite_contract import ACCESS
from redrag.sdk.suite_inventory import require

_HEADER = ["account", "group", "permission"]


def editing(case):
    """Reject a stale approval when either the published proposal or a previously approved rule changed."""
    return digest([case["proposal"], case["plan"]])


def blank(offer, groups):
    out = StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(_HEADER)
    for actor in offer["actors"]:
        for group in sorted(groups):
            # Both aliases were validated by the signed inventory and case validators.
            writer.writerow([actor["alias"], group, ""])
    return out.getvalue()


def read(offer, groups, text):
    """Accept a complete CSV or a pasted spreadsheet selection. No guessed/default cells."""
    require(isinstance(text, str) and 0 < len(text) <= 48000, "invalid_grid")
    rows = {actor["alias"]: {} for actor in offer["actors"]}
    text = text.removeprefix("\ufeff")
    delim = "\t" if text.startswith("account\t") else ","
    reader = csv.reader(StringIO(text, newline=""), delimiter=delim, strict=True)
    try:
        require(next(reader, None) == _HEADER, "invalid_grid")
        for line in reader:
            require(len(line) == 3, "invalid_grid")
            alias, group, permission = line
            require(
                alias in rows and group in groups and group not in rows[alias] and permission in ACCESS,
                "invalid_grid",
            )
            rows[alias][group] = permission
    except csv.Error:
        raise LocalError("invalid_grid") from None
    require(all(set(items) == set(groups) for items in rows.values()), "invalid_grid")
    return rows
