"""Module 05 configuration: the defaults below, overridden by config/ai_engine.yaml. Unknown keys are rejected."""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from aurum.config import PROJECT_ROOT, TIMEFRAME_SECONDS

CONFIG_PATH = PROJECT_ROOT / "config" / "ai_engine.yaml"

DEFAULTS: dict[str, Any] = {
    "entry_timeframes": ["H1", "M15"],
    "htf_timeframes": ["D1", "H4"],
    "templates": {
        "order_block_continuation": {"enabled": True, "require_alignment": True, "expiry_candles": 12,
                                     "max_break_age_candles": 40},
        "fair_value_gap_retracement": {"enabled": True, "require_alignment": True, "expiry_candles": 10, "max_break_age_candles": 40,
                                       "max_distance_atr": 1.0},
        "premium_discount_ote": {"enabled": True, "require_alignment": True, "expiry_candles": 10, "max_break_age_candles": 40},
        "bos_continuation": {"enabled": True, "require_alignment": True, "expiry_candles": 8, "max_break_age_candles": 12,
                             "retest_zone_atr": 0.25, "stop_atr": 1.0},
        "choch_reversal": {"enabled": True, "require_alignment": False, "expiry_candles": 8, "max_choch_age_candles": 16},
        "session_breakout": {"enabled": True, "require_alignment": False, "expiry_candles": 8, "timeframes": ["M15"],
                             "sessions": ["london", "new_york"], "max_break_age_candles": 12, "retest_zone_atr": 0.25, "stop_atr": 1.0},
        "liquidity_sweep_reversal": {"enabled": True, "require_alignment": False, "expiry_candles": 8,
                                     "max_sweep_age_candles": 16},
        "range_edge_rejection": {"enabled": True, "require_alignment": False, "expiry_candles": 12, "min_zone_score": 60.0,
                                 "max_distance_atr": 0.5, "expanding_regimes": ["HIGH", "VERY_HIGH"]},
    },
    "levels": {"stop_buffer_atr": 0.15, "min_stop_atr": 0.0, "max_stop_atr": 4.0, "target_level_types": ["previous_day_high", "previous_day_low",
                                                                                    "previous_week_high", "previous_week_low"]},
    "sizing": {"default_risk_pct": 0.5},
    # Which candidates become signals (aurum/decision/selection.py), the same in live runs and the backtest.
    "selection": {
        "dedupe": True,                  # one signal per idea: same direction and overlapping entry zones
        "overlap_atr": 0.5,              # zones closer than this many ATR count as overlapping
        "counter_trend_templates": ["choch_reversal", "liquidity_sweep_reversal", "range_edge_rejection"],
        "counter_trend_min_grades": ["A", "B"],   # a reversal against every higher timeframe needs one of these
    },
    "regime": {"timeframe": "H1", "confirm_timeframe": "H4", "breakout_max_age_candles": 5, "reversal_max_age_candles": 8, "expansion_regimes": ["HIGH", "VERY_HIGH"],
               "contraction_regimes": ["LOW", "VERY_LOW"]},
    "bias": {"timeframes": ["D1", "H4", "H1", "M15", "M5"], "weights": {"D1": 5.0, "H4": 4.0, "H1": 3.0, "M15": 2.0, "M5": 1.0},
             "min_agreement": 0.6, "min_known_share": 0.5},
    "decision": {"min_grades": ["A", "B"], "strong_grade": "A", "insufficient_after_missing": 2,
                 "ignored_warnings": ["account_risk"]},
    "gates": {
        "min_rr": 2.0,
        "stale_candle_multiple": 3.0,
        "max_invalid_candles": 0,
        "quality_lookback_candles": 100,
        "rollover_buffer_minutes": 15,
        "weekly_close_buffer_minutes": 60,
        "session_filters": {},                # {template: {symbol: [blocked session names]}}
        "max_spread_multiple": 3.0,
        "min_stop_spread_multiple": 6.0,      # stops under 6 spreads lost 52R of 62R in the Nov-Dec 2026 replay
        "blocked_volatility_regimes": ["VERY_HIGH"],
        "correlation_groups": [["EURUSD", "GBPUSD"]],
        "account_stale_minutes": 120,
        "unknown_event_confidence_cap": 60.0,
        "cot_oppose_warns": True,
        # Top-down check: every timeframe from the highest down to the idea's own must point the idea's way.
        "timeframe_agreement": {"enabled": True, "timeframes": ["D1", "H4", "H1", "M15"]},
        # Expected value of the idea's kind from earlier outcomes. "record" only notes would-block; "off" skips it.
        "expected_value": {"mode": "record", "min_samples": 5},
    },
    "score": {
        "weights": {"setup_quality": 30.0, "htf_alignment": 20.0, "session_fit": 15.0, "liquidity_context": 15.0,
                    "cot_agreement": 10.0, "learning": 10.0},
        "data_quality_deduction": 5.0,
        "grades": {"A": 75.0, "B": 60.0, "C": 45.0, "D": 25.0},
        "min_outcomes_for_calibration": 100,
    },
    "ai_review": {"prompt_version": "1", "unavailable_confidence_cap": 70.0, "min_grade": "C", "max_retries": 0},
    "outcomes": {"max_hold_candles": 96, "candle_timeframe": "M5", "charge_spread": True},
    "backtest": {"step_timeframe": "H1", "slippage_r": 0.05, "commission_r": 0.0, "split_date": None, "small_sample": 30,
                 "account_start": 10000.0},
}


# Each template belongs to one family, and its parameters must match what the family means:
# * continuation: trades with the higher timeframes after a recent displacement BOS, so it requires alignment and has its
#   own ``max_break_age_candles``.
# * reversal: trades a turn, so it does not require alignment and is a counter-trend template in ``selection``.
# * breakout: the session breakout follows the break out of the Asian range; it neither requires alignment nor counts
#   as counter-trend.
FAMILIES: dict[str, tuple[str, ...]] = {
    "continuation": ("order_block_continuation", "fair_value_gap_retracement", "premium_discount_ote", "bos_continuation"),
    "reversal": ("choch_reversal", "liquidity_sweep_reversal", "range_edge_rejection"),
    "breakout": ("session_breakout",),
}
FAMILY_OF: dict[str, str] = {t: f for f, names in FAMILIES.items() for t in names}
FAMILY_RULES: dict[str, dict[str, Any]] = {
    "continuation": {"require_alignment": True, "counter_trend": False, "keys": ("max_break_age_candles",)},
    "reversal": {"require_alignment": False, "counter_trend": True, "keys": ()},
    "breakout": {"require_alignment": False, "counter_trend": False, "keys": ("max_break_age_candles", "sessions")},
}


class DecisionConfigError(ValueError):
    pass


def family_problems(data: dict[str, Any]) -> list[str]:
    """Where a template's parameters do not match its family (empty when everything is aligned)."""
    problems: list[str] = []
    if set(FAMILY_OF) != set(data["templates"]):
        problems.append(f"templates and families differ: {sorted(set(FAMILY_OF) ^ set(data['templates']))}")
    counter = set(data["selection"]["counter_trend_templates"])
    for name, t in data["templates"].items():
        family = FAMILY_OF.get(name)
        if family is None:
            continue
        rules = FAMILY_RULES[family]
        if t["require_alignment"] != rules["require_alignment"]:
            problems.append(f"templates.{name}.require_alignment must be {str(rules['require_alignment']).lower()} for a {family} template")
        if (name in counter) != rules["counter_trend"]:
            problems.append(f"selection.counter_trend_templates must {'include' if rules['counter_trend'] else 'not include'} "
                            f"{name} ({family})")
        problems += [f"templates.{name}.{k} is missing; every {family} template sets its own" for k in rules["keys"] if k not in t]
    problems += [f"selection.counter_trend_templates names an unknown template: {n}" for n in sorted(counter - set(FAMILY_OF))]
    return problems


def _merge(base: dict[str, Any], over: dict[str, Any], path: str = "") -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in over.items():
        where = f"{path}{key}"
        if key not in base:
            raise DecisionConfigError(f"Unknown key in decision config: {where}")
        # Free-form maps (session_filters) are empty in the defaults and taken as given.
        if isinstance(base[key], dict) and base[key]:
            if not isinstance(value, dict):
                raise DecisionConfigError(f"{where} must be a mapping")
            out[key] = _merge(base[key], value, f"{where}.")
        else:
            out[key] = copy.deepcopy(value)
    return out


@dataclass(frozen=True)
class DecisionConfig:
    data: dict[str, Any]
    fingerprint: str

    def __getattr__(self, name: str) -> Any:
        try:
            return self.data[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def template(self, name: str) -> dict[str, Any]:
        return self.data["templates"][name]


def build_config(overrides: dict[str, Any] | None = None) -> DecisionConfig:
    data = _merge(DEFAULTS, overrides or {})
    if not 0 <= data["levels"]["min_stop_atr"] < data["levels"]["max_stop_atr"]:
        raise DecisionConfigError("levels.min_stop_atr must be at least 0 and below levels.max_stop_atr")
    if data["gates"]["min_rr"] <= 0:
        raise DecisionConfigError("gates.min_rr must be positive")
    if data["gates"]["expected_value"]["mode"] not in ("record", "off"):
        raise DecisionConfigError("gates.expected_value.mode must be record or off (blocking needs the owner's decision)")
    agreement = data["gates"]["timeframe_agreement"]
    if not agreement["timeframes"] or not set(agreement["timeframes"]) <= set(TIMEFRAME_SECONDS):
        raise DecisionConfigError("gates.timeframe_agreement.timeframes must list known timeframes")
    if sum(data["score"]["weights"].values()) != 100.0:
        raise DecisionConfigError("score.weights must add up to 100")
    problems = family_problems(data)
    if problems:
        raise DecisionConfigError("Template parameters do not match their family: " + "; ".join(problems))
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]
    return DecisionConfig(data, fingerprint)


def with_overrides(cfg: DecisionConfig, overrides: dict[str, Any] | None) -> DecisionConfig:
    """``cfg`` with ``overrides`` on top, validated like a config file."""
    return build_config(_merge(cfg.data, overrides)) if overrides else cfg


def load_decision_config(path: Path | None = None) -> DecisionConfig:
    p = path or CONFIG_PATH
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None
    return build_config(raw or {})
