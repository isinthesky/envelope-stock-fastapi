"""기본 청산 규칙 = 최고가 대비 −15% 손절 + 데드크로스 (2026-12-12~).

고정 익절·트레일링·최대 보유는 기본 꺼짐이며 플래그로 각각 켤 수 있다.
근거: docs/plans/exit-peak-stop-only.md
"""

import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from src.adapters.database.models.strategy_symbol_state import SymbolState
from src.application.domain.strategy.dto import (
    GoldenCrossConfigDTO,
    GoldenCrossRiskConfig,
)
from src.application.domain.strategy.live_exit import (
    RULE_DEAD_CROSS,
    RULE_MAX_HOLD,
    RULE_STOP_LOSS,
    RULE_TAKE_PROFIT,
    RULE_TRAILING_STOP,
    _enabled_rules,
)
from src.application.domain.strategy.presets import STRATEGY_PRESETS
from src.application.domain.strategy.state_machine import (
    GoldenCrossStateMachine,
    IndicatorSnapshot,
    Signal,
)

ENTRY_DAY = datetime(2025, 1, 2)
ENTRY = Decimal(100)


def _snap(close: float, *, days: int = 1, gc: bool = True) -> IndicatorSnapshot:
    ma_long = Decimal(90)
    return IndicatorSnapshot(
        timestamp=ENTRY_DAY + timedelta(days=days),
        close=Decimal(str(close)),
        ma_short=ma_long + (Decimal(1) if gc else Decimal(0)),
        ma_long=ma_long,
        stoch_k=60.0,
        stoch_d=55.0,
    )


def _exit(
    config: GoldenCrossConfigDTO,
    close: float,
    *,
    highest: float | None = None,
    days: int = 1,
    gc: bool = True,
    trailing: bool = False,
):
    sm = GoldenCrossStateMachine(config)
    return sm.evaluate_exit(
        _snap(close, days=days, gc=gc),
        entry_price=ENTRY,
        entry_date=ENTRY_DAY,
        highest_price=Decimal(str(highest)) if highest is not None else None,
        trailing_stop_activated=trailing,
    )


def _risk(**flags) -> GoldenCrossConfigDTO:
    return GoldenCrossConfigDTO(risk_config=flags)


# ==================== 기본 설정: 두 규칙만 작동 ====================


def test_default_risk_config_disables_take_profit_trailing_and_max_hold() -> None:
    risk = GoldenCrossConfigDTO().risk_config
    assert (risk.use_take_profit, risk.use_trailing_stop, risk.use_max_hold) == (
        False,
        False,
        False,
    )
    assert risk.use_stop_loss is True


def test_default_holds_through_large_gain() -> None:
    result = _exit(GoldenCrossConfigDTO(), 135.0, highest=135.0)
    assert (result.signal, result.new_state) == (Signal.HOLD, SymbolState.IN_POSITION)


def test_default_holds_after_gain_then_seven_percent_pullback() -> None:
    # +25% 고점 뒤 −8%: 예전 규칙이면 익절/트레일링, 새 규칙은 −15% 전까지 보유
    result = _exit(GoldenCrossConfigDTO(), 115.0, highest=125.0)
    assert result.signal == Signal.HOLD


def test_default_holds_past_sixty_days() -> None:
    result = _exit(GoldenCrossConfigDTO(), 104.0, highest=110.0, days=400)
    assert result.signal == Signal.HOLD


def test_default_sells_at_fifteen_percent_from_peak() -> None:
    result = _exit(GoldenCrossConfigDTO(), 127.5, highest=150.0)  # 정확히 −15%
    assert (result.signal, result.reason) == (Signal.SELL, "stop_loss")


def test_default_sells_on_dead_cross() -> None:
    result = _exit(GoldenCrossConfigDTO(), 130.0, highest=140.0, gc=False)
    assert (result.signal, result.reason) == (Signal.SELL, "dead_cross")


def test_stop_loss_wins_when_dead_cross_coincides() -> None:
    result = _exit(GoldenCrossConfigDTO(), 127.5, highest=150.0, gc=False)
    assert result.reason == "stop_loss"


# ==================== 플래그를 하나씩 켜면 그 규칙만 작동 ====================


def test_take_profit_alone() -> None:
    config = _risk(use_take_profit=True)
    assert _exit(config, 120.0, highest=120.0).reason == "take_profit"
    assert _exit(config, 119.0, highest=119.0).signal == Signal.HOLD


def test_trailing_alone() -> None:
    config = _risk(use_trailing_stop=True)
    # +16% 도달(활성) 뒤 고점 125 대비 −7.2%
    assert _exit(config, 116.0, highest=125.0).reason == "trailing_stop"
    # 활성 전(최고 +12%)이면 같은 낙폭이어도 보유
    assert _exit(config, 104.0, highest=112.0).signal == Signal.HOLD


def test_max_hold_alone() -> None:
    config = _risk(use_max_hold=True, max_hold_days=60)
    assert _exit(config, 104.0, highest=110.0, days=60).reason == "max_hold"
    assert _exit(config, 104.0, highest=110.0, days=59).signal == Signal.HOLD


def test_legacy_exit_rules_restore_previous_behavior() -> None:
    config = GoldenCrossConfigDTO(risk_config=GoldenCrossRiskConfig.legacy_exit_rules())
    assert _exit(config, 120.0, highest=120.0).reason == "take_profit"
    assert _exit(config, 104.0, highest=110.0, days=60).reason == "max_hold"


# ==================== 저장 설정 호환 ====================


def test_saved_config_without_use_max_hold_keeps_previous_meaning() -> None:
    """`use_max_hold` 도입 전 저장 JSON(max_hold_days만 있음)은 최대 보유가 켜져 있었다."""
    saved = {
        "risk_config": {"use_take_profit": True, "use_trailing_stop": True, "max_hold_days": 60}
    }
    risk = GoldenCrossConfigDTO(**saved).risk_config
    assert (risk.use_take_profit, risk.use_trailing_stop, risk.use_max_hold) == (True, True, True)


def test_saved_config_with_explicit_flags_round_trips() -> None:
    config = _risk(use_max_hold=False, max_hold_days=90)
    restored = GoldenCrossConfigDTO(**json.loads(config.model_dump_json()))
    assert restored.risk_config.use_max_hold is False
    assert restored.risk_config.max_hold_days == 90


def test_new_default_round_trips_as_new_rules() -> None:
    restored = GoldenCrossConfigDTO(**json.loads(GoldenCrossConfigDTO().model_dump_json()))
    risk = restored.risk_config
    assert (risk.use_take_profit, risk.use_trailing_stop, risk.use_max_hold) == (
        False,
        False,
        False,
    )


# ==================== 매도 알림 규칙 목록 ====================


def test_live_exit_enabled_rules_default_is_stop_and_dead_cross() -> None:
    assert _enabled_rules(GoldenCrossConfigDTO()) == [RULE_STOP_LOSS, RULE_DEAD_CROSS]


def test_live_exit_enabled_rules_follow_flags() -> None:
    config = GoldenCrossConfigDTO(risk_config=GoldenCrossRiskConfig.legacy_exit_rules())
    assert _enabled_rules(config) == [
        RULE_STOP_LOSS,
        RULE_DEAD_CROSS,
        RULE_TAKE_PROFIT,
        RULE_TRAILING_STOP,
        RULE_MAX_HOLD,
    ]


# ==================== 프리셋 ====================


def test_standard_preset_uses_new_default_rules() -> None:
    risk = STRATEGY_PRESETS["gc_standard"].config.risk_config
    assert (risk.use_take_profit, risk.use_trailing_stop, risk.use_max_hold) == (
        False,
        False,
        False,
    )


@pytest.mark.parametrize(
    ("preset_id", "take_profit", "max_hold_days"),
    [("gc_aggressive", 0.30, 90), ("gc_conservative", 0.15, 40)],
)
def test_aggressive_and_conservative_presets_keep_their_exit_rules(
    preset_id: str, take_profit: float, max_hold_days: int
) -> None:
    risk = STRATEGY_PRESETS[preset_id].config.risk_config
    assert (risk.use_take_profit, risk.use_trailing_stop, risk.use_max_hold) == (True, True, True)
    assert (risk.take_profit_ratio, risk.max_hold_days) == (take_profit, max_hold_days)
