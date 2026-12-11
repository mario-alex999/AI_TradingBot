"""Every Module 05 template uses the parameters of its family (continuation, reversal, breakout)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from aurum.decision.candidates import setups
from aurum.decision.config import (DEFAULTS, FAMILIES, FAMILY_OF, DecisionConfigError, build_config, family_problems,
                                   load_decision_config)


def test_every_template_has_exactly_one_family():
    assert sorted(FAMILY_OF) == sorted(setups.TEMPLATES) == sorted(DEFAULTS["templates"])
    assert sum(len(v) for v in FAMILIES.values()) == len(FAMILY_OF)


@pytest.mark.parametrize("cfg", [build_config(), load_decision_config()], ids=["defaults", "ai_engine.yaml"])
def test_shipped_configs_are_aligned(cfg):
    assert family_problems(cfg.data) == []
    assert set(cfg.selection["counter_trend_templates"]) == set(FAMILIES["reversal"])
    for name in FAMILIES["continuation"]:
        assert cfg.template(name)["require_alignment"] is True
        assert "max_break_age_candles" in cfg.template(name)


def test_session_filters_cover_the_whole_continuation_family():
    """A filter written for continuation trades must not leave one continuation template out."""
    filters = load_decision_config().gates["session_filters"]
    continuation = set(FAMILIES["continuation"])
    filtered = {t: rules for t, rules in filters.items() if t in continuation}
    if filtered:
        assert set(filtered) == continuation
        assert len({repr(sorted(r.items())) for r in filtered.values()}) == 1


@pytest.mark.parametrize("overrides, message", [
    ({"templates": {"choch_reversal": {"require_alignment": True}}}, "choch_reversal.require_alignment must be false"),
    ({"templates": {"bos_continuation": {"require_alignment": False}}}, "bos_continuation.require_alignment must be true"),
    ({"selection": {"counter_trend_templates": ["choch_reversal", "liquidity_sweep_reversal"]}}, "must include range_edge_rejection"),
    ({"selection": {"counter_trend_templates": [*FAMILIES["reversal"], "bos_continuation"]}}, "must not include bos_continuation"),
    ({"selection": {"counter_trend_templates": [*FAMILIES["reversal"], "typo_reversal"]}}, "unknown template: typo_reversal"),
])
def test_misaligned_parameters_are_rejected(overrides, message):
    with pytest.raises(DecisionConfigError, match=message):
        build_config(overrides)


@pytest.mark.parametrize("name", ["fair_value_gap_retracement", "premium_discount_ote"])
def test_templates_read_their_own_break_age(monkeypatch, name):
    """FVG and OTE used to read order_block_continuation's break age; changing that one must not move them."""
    seen: list[int] = []
    monkeypatch.setattr(setups, "_recent_displacement_bos", lambda a, bias, max_age: seen.append(max_age))
    cfg = build_config({"templates": {name: {"max_break_age_candles": 7}, "order_block_continuation": {"max_break_age_candles": 99}}})
    ctx = SimpleNamespace(consensus="bullish")
    assert "No recent confirmed bullish BOS" in setups.TEMPLATES[name](ctx, SimpleNamespace(), cfg)
    assert seen == [7]
