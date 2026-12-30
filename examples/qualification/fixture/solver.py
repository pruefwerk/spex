"""Exact single-lifetime scheduling. Above 12 cases optimize cuts in a fixed order."""

from bisect import bisect_right
from collections.abc import Mapping
from functools import cache


def _ordered(names, needs, jobs, weight, bound, within_limit, minimize_exposure, score):
    """Partition an ordered sequence without enumerating its subsets."""
    n = len(names)
    spans, counts = {}, [0]
    for i, k in enumerate(names):
        counts.append(counts[-1] + jobs[k])
        for endpoint in needs[k]:
            spans.setdefault(endpoint, [i, i])[1] = i
    starts, stops = [[] for _ in names], [[] for _ in names]
    for endpoint, (first, last) in spans.items():
        starts[first].append(endpoint)
        stops[last].append(endpoint)
    opened, closed = [0], [0]
    for a, b in zip(starts, stops):
        opened.append(opened[-1] + weight(a))
        closed.append(closed[-1] + weight(b))

    # Weight of [i,j) is opened[j] - closed[i]. At fixed capacity the
    # longest feasible prefix leaves a suffix no harder than any shorter cut.
    def end(i, cap):
        return bisect_right(opened, cap + closed[i]) - 1

    peak = max(opened[i + 1] - closed[i] for i in range(n))
    high = opened[n] if bound < n else peak
    while peak < high:
        mid, i = (peak + high) // 2, 0
        for _ in range(bound):
            i = end(i, mid)
            if i == n:
                break
        if i == n:
            high = mid
        else:
            peak = mid + 1
    within_limit(peak)

    # Each entry records (suffix waves, suffix exposure, next boundary).
    # A binding wave budget needs a separate layer only for exposure-first.
    layers = bound if minimize_exposure and bound < n else 1
    best, cuts = [None] * n + [(0, 0, n)], []
    for _ in range(layers):
        suffix = best.copy() if layers > 1 else best
        for i in reversed(range(n)):
            last = end(i, peak)
            ends = (n,) if last == n and not minimize_exposure else range(i + 1, last + 1)
            candidates = (
                (
                    1 + suffix[j][0],
                    suffix[j][1] + (opened[j] - closed[i]) * (counts[j] - counts[i]),
                    j,
                )
                for j in ends
                if suffix[j] is not None
            )
            best[i] = min(candidates, key=score, default=None)
        cuts.append([entry[2] if entry else None for entry in best])
    waves, active, i = [], set(), 0
    while i < n:
        j = cuts[-1][i]
        if len(cuts) > 1:
            cuts.pop()
        start = sorted(e for row in starts[i:j] for e in row)
        stop = sorted(e for row in stops[i:j] for e in row)
        active.update(start)
        waves.append(dict(cases=names[i:j], active=sorted(active), start=start, stop=stop))
        active.difference_update(stop)
        i = j
    return dict(peak=peak, waveCount=best[0][0], exposure=best[0][1], waves=waves)


def solve(
    needs,
    jobs,
    *,
    weights=None,
    max_waves=None,
    limit=None,
    priority=(),
    ordered=False,
    minimize_exposure=False,
):
    """Minimize (peak weight, waves, weighted Job exposure), in that order.

    With minimize_exposure=True, minimize exposure before wave count at the
    same optimal peak. Priority scenarios run first within a mixed wave. Each endpoint starts at
    its first wave and stops after its last, even if some waves do not use it.
    With ordered=True or more than 12 cases, fix priority-first lexical order
    and optimize all contiguous partitions of that sequence only.
    """

    def positive(n):
        return type(n) is int and n > 0

    def ids(values):
        return all(isinstance(v, str) and v.strip() for v in values)

    if not isinstance(needs, Mapping) or not needs or not ids(needs):
        raise ValueError("expected named scenarios")
    if (
        not isinstance(jobs, Mapping)
        or jobs.keys() != needs.keys()
        or not all(map(positive, jobs.values()))
    ):
        raise ValueError("expected one positive Job count per scenario")
    if any(
        not isinstance(s, (set, frozenset, list, tuple)) or not s or not ids(s)
        for s in needs.values()
    ):
        raise ValueError("expected nonempty endpoint sets")
    if any(n is not None and not positive(n) for n in (max_waves, limit)):
        raise ValueError("expected positive integer wave and capacity limits")
    if type(ordered) is not bool:
        raise ValueError("expected boolean ordered flag")
    if type(minimize_exposure) is not bool:
        raise ValueError("expected boolean minimize_exposure flag")
    if isinstance(priority, (str, bytes)):
        raise ValueError("expected an iterable of priority cases")
    try:
        urgent = frozenset(priority)
    except TypeError as e:
        raise ValueError("invalid priority cases") from e
    if not urgent <= needs.keys():
        raise ValueError("unknown priority case")
    names = sorted(needs, key=lambda k: (k not in urgent, k))
    endpoints = set().union(*needs.values())
    weights = {} if weights is None else weights
    if (
        not isinstance(weights, Mapping)
        or not weights.keys() <= endpoints
        or not all(map(positive, weights.values()))
    ):
        raise ValueError("expected positive integer weights on known endpoints")

    def weight(active):
        return sum(weights.get(k, 1) for k in active)

    def within_limit(peak):
        if limit is not None and peak > limit:
            raise ValueError(f"capacity {limit} below minimum peak {peak}")

    def score(entry):
        waves, exposure, tie = entry
        return (exposure, waves, tie) if minimize_exposure else entry

    if max_waves == 1:
        peak = weight(endpoints)
        within_limit(peak)
        wave = dict(
            cases=names, active=sorted(endpoints), start=sorted(endpoints), stop=sorted(endpoints)
        )
        return dict(peak=peak, waveCount=1, exposure=peak * sum(jobs.values()), waves=[wave])
    bound = min(max_waves or len(names), len(names))
    if ordered or len(names) > 12:
        return _ordered(names, needs, jobs, weight, bound, within_limit, minimize_exposure, score)

    # Subset indices are bit masks in names order. Identical needs stay separable.
    resources, counts = [frozenset()], [0]
    for k in names:
        required = frozenset(needs[k])
        resources += [s | required for s in resources]
        counts += [n + jobs[k] for n in counts]
    full = len(resources) - 1
    first = (1 << len(urgent)) - 1

    def choices(left):
        # A resource on both sides of the cut must stay up across this wave.
        held = resources[full ^ left] & resources[left]
        batch = left
        while batch:
            rest = left ^ batch
            if not (rest & first and batch & ~first):
                yield batch, rest, weight(held | resources[batch])
            batch = (batch - 1) & left

    @cache
    def min_peak(left, slots):
        if slots <= 1:
            return weight(resources[left])
        return min(
            max(w, min_peak(rest, min(slots - 1, rest.bit_count()))) for _, rest, w in choices(left)
        )

    peak = min_peak(full, bound)
    within_limit(peak)

    @cache
    def schedule(left, slots):
        # A prefix can mask a suffix peak. Fix the global optimum before
        # minimizing the two remaining objectives in the requested order.
        if not left:
            return 0, 0, ()
        if not slots:
            return None
        best = None
        for batch, rest, w in choices(left):
            if w > peak:
                continue
            suffix = schedule(rest, min(slots - 1, rest.bit_count()))
            if suffix is None:
                continue
            n, cost, path = suffix
            candidate = n + 1, cost + w * counts[batch], (batch,) + path
            if best is None or score(candidate) < score(best):
                best = candidate
        return best

    n, exposure, path = schedule(full, bound if minimize_exposure else len(names))
    waves, left = [], full
    for batch in path:
        past = resources[full ^ left]
        active = (past & resources[left]) | resources[batch]
        left ^= batch
        waves.append(
            dict(
                cases=[k for i, k in enumerate(names) if batch & (1 << i)],
                active=sorted(active),
                start=sorted(active - past),
                stop=sorted(active - resources[left]),
            )
        )
    return dict(peak=peak, waveCount=n, exposure=exposure, waves=waves)
