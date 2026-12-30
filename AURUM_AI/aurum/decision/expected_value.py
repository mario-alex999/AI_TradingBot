"""Expected value of a kind of idea, from how earlier ideas of the same kind turned out.

An idea's *kind* is its entry timeframe and market condition (for example M15 in a TRENDING market). For each kind, the
labelled outcomes of earlier ideas that were triggered give:

* ``mean_r`` - the average result in R (the expected value per trade). Outcomes labelled since 30 Dec 2026 include the
  spread (``outcomes.charge_spread``); older ones do not, so the early history reads slightly better than it was.
* ``mean_r_low`` / ``mean_r_high`` - a 95% range for that average (normal approximation, mean +/- 1.96 standard errors).
* ``win_rate`` with ``win_low`` / ``win_high`` - the Wilson 95% range, which stays honest on small samples.

The ``expected_value`` gate only records this (``gates.expected_value.mode: record``): it always passes and says whether
the rule *would* have blocked the idea, so the rule can be judged on live ideas before it is allowed to block anything.
In the replay of 30 Dec 2026 (kinds learned from ideas before 17 Dec, checked on 81 later ones) the ideas it would have
kept made +0.29R each and the ones it would have blocked lost 0.27R each, with only about 6 ideas per kind to learn from.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

Z95 = 1.96


def wilson(wins: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval for a win rate, as fractions. None without trades."""
    if n <= 0:
        return None
    p = wins / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def kind_of(timeframe: str | None, market_condition: str | None) -> str:
    return f"{timeframe or '?'}/{market_condition or 'UNKNOWN'}"


def summarize(results: list[float], wins: int) -> dict[str, Any]:
    n = len(results)
    mean = sum(results) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in results) / (n - 1)) if n > 1 else None
    half = Z95 * sd / math.sqrt(n) if sd is not None else None
    rng = wilson(wins, n)
    return {"n": n, "wins": wins, "mean_r": round(mean, 3),
            "mean_r_low": round(mean - half, 3) if half is not None else None,
            "mean_r_high": round(mean + half, 3) if half is not None else None,
            "win_rate": round(wins / n * 100, 1), "win_low": round(rng[0] * 100, 1), "win_high": round(rng[1] * 100, 1)}


def kind_stats(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``rows``: triggered, finished ideas with ``timeframe``, ``market_condition``, ``r_multiple`` and ``result``."""
    groups: dict[str, tuple[list[float], int]] = {}
    for r in rows:
        if r.get("r_multiple") is None:
            continue
        key = kind_of(r.get("timeframe"), r.get("market_condition"))
        results, wins = groups.get(key, ([], 0))
        results.append(float(r["r_multiple"]))
        groups[key] = (results, wins + (1 if r.get("result") == "tp" else 0))
    return {k: summarize(v, w) for k, (v, w) in groups.items()}
