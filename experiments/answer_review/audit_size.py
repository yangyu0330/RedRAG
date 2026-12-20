"""Plan a finite, one-time audit with zero missed issues in a random sample.

Assume a single binary problem per reply, all alerts adjudicated, a frozen
population and an unweighted simple random sample without replacement from
ALL non-alerts. This is not the release gate and does not cover future traffic.
"""

from math import comb


def missed_upper_95(total, sample, *, misses, unresolved):
    """Invert the hypergeometric probability of observing no misses."""
    if (any(type(x) is not int for x in (total, sample, misses, unresolved))
            or not 0 <= sample <= total or misses != 0 or unresolved != 0):
        raise ValueError("requires_complete_zero_miss_sample")
    denominator = comb(total, sample)
    lo, hi = 0, total - sample
    while lo < hi:
        mid = (lo + hi + 1) // 2
        # Do not reject a candidate number of misses if P(X=0) > 1/20.
        if 20 * comb(total - mid, sample) > denominator:
            lo = mid
        else:
            hi = mid - 1
    return lo


def first_size_90(total, hits):
    """Smallest planned non-alert sample giving 90% recall lower bound if zero misses."""
    if type(total) is not int or total < 0 or type(hits) is not int or hits <= 0:
        raise ValueError("invalid_counts")
    # 9 * misses <= hits is equivalent to hits / (hits + misses) >= .90.
    unacceptable = hits // 9 + 1
    if unacceptable > total:
        return 0
    lo, hi = 0, total
    while lo < hi:
        mid = (lo + hi) // 2
        if 20 * comb(total - unacceptable, mid) <= comb(total, mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


if __name__ == "__main__":
    for n in (100, 300, 1000, first_size_90(9900, 99), 9900):
        unseen = missed_upper_95(9900, n, misses=0, unresolved=0)
        print(n, unseen, f"{99/(99+unseen):.2%}")
