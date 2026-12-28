import math


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def match_ticks(
    reference: list[float],
    observed: list[float],
    tolerance: float,
) -> list[tuple[int, int]]:
    """Find unique paired indices inside a closed window, never a nearest guess."""
    if not isinstance(reference, list) or not isinstance(observed, list):
        raise ValueError("reference and observed must be lists")
    if not reference or not observed:
        raise ValueError("reference and observed must be non-empty")
    if not _finite_number(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be finite and non-negative")

    for ticks in (reference, observed):
        if any(not _finite_number(tick) for tick in ticks):
            raise ValueError("ticks must be finite int/float values")
        if any(b <= a for a, b in zip(ticks, ticks[1:])):
            raise ValueError("ticks must be strictly increasing")

    first, last = observed[0], observed[-1]
    n = len(observed)
    left = right = 0
    pairs: list[tuple[int, int]] = []

    for ref_i, ref in enumerate(reference):
        if first - ref > tolerance:
            continue
        if ref - last > tolerance:
            break

        # Advance a monotone window to find every observed tick within tolerance.
        while left < n and ref - observed[left] > tolerance:
            left += 1
        if right < left:
            right = left
        while right < n and observed[right] - ref <= tolerance:
            right += 1

        if right - left != 1:
            raise ValueError("reference tick must have exactly one observed match")
        if pairs and left == pairs[-1][1]:
            raise ValueError("observed tick cannot be reused")
        pairs.append((ref_i, left))

    if not pairs:
        raise ValueError("reference and observed share no tick")
    return pairs
