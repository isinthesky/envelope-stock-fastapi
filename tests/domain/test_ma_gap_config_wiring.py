# -*- coding: utf-8 -*-
"""MA 이격 범위(ma_gap_config)가 실주문 상태 머신에 실제로 적용되는지 고정한다.

2026-11-10 이전에는 상태 머신이 ma_gap_config를 읽지 않아 어떤 값을 넣어도 0~8%로 동작했다
(docs/trading-rules.md §8). 이제 설정값을 읽되, 제공 프리셋과 기본값은 기존 동작(0~8%)과 같다.
"""

from datetime import datetime
from decimal import Decimal

import pytest

from src.adapters.database.models.strategy_symbol_state import SymbolState
from src.application.domain.strategy.dto import GoldenCrossConfigDTO, MAGapConfig
from src.application.domain.strategy.presets import STRATEGY_PRESETS
from src.application.domain.strategy.state_machine import (
    GoldenCrossStateMachine,
    IndicatorSnapshot,
    Signal,
)
from src.application.domain.strategy.strategy_contract import (
    DEFAULT_GOLDEN_CROSS_PULLBACK,
    GoldenCrossScanContext,
)


def _ready_transition(config: GoldenCrossConfigDTO, gap_percent: float):
    """READY_TO_BUY에서 K 40(전일 35), 지정 이격으로 평가한다."""
    ma_long = Decimal("100")
    ma_short = ma_long * (Decimal("1") + Decimal(str(gap_percent)) / Decimal("100"))
    current = IndicatorSnapshot(
        timestamp=datetime(2026, 1, 6),
        close=ma_short,
        ma_short=ma_short,
        ma_long=ma_long,
        stoch_k=40.0,
        stoch_d=30.0,
    )
    prev = IndicatorSnapshot(
        timestamp=datetime(2026, 1, 5),
        close=ma_short,
        ma_short=ma_short,
        ma_long=ma_long,
        stoch_k=35.0,
        stoch_d=30.0,
    )
    return GoldenCrossStateMachine(config).process(
        current=current, prev=prev, current_state=SymbolState.READY_TO_BUY
    )


def test_default_gap_range_matches_scan_contract_defaults() -> None:
    """설정 기본값, 스캔 컨텍스트 기본값, 기준 파라미터가 모두 0~8%다."""
    gap = MAGapConfig()
    context = GoldenCrossScanContext(
        is_gc_active=True, stoch_k=40.0, stoch_d=30.0, stoch_threshold=25.0, ma_gap_ratio=1.0
    )
    assert (gap.min_gap_ratio, gap.max_gap_ratio) == (0.0, 8.0)
    assert (context.min_ma_gap, context.max_ma_gap) == (0.0, 8.0)
    assert (DEFAULT_GOLDEN_CROSS_PULLBACK.min_ma_gap, DEFAULT_GOLDEN_CROSS_PULLBACK.max_ma_gap) == (
        0.0,
        8.0,
    )


@pytest.mark.parametrize("preset_id", sorted(STRATEGY_PRESETS))
def test_every_preset_keeps_the_effective_gap_range(preset_id: str) -> None:
    """제공 프리셋은 연결 이전의 실제 동작(0~8%)을 그대로 유지한다."""
    gap = STRATEGY_PRESETS[preset_id].config.ma_gap_config
    assert (gap.min_gap_ratio, gap.max_gap_ratio) == (0.0, 8.0)


@pytest.mark.parametrize(
    ("gap_percent", "expected"),
    [(0.5, Signal.BUY), (8.0, Signal.BUY), (8.5, Signal.HOLD), (10.0, Signal.HOLD)],
)
def test_default_config_buys_only_inside_zero_to_eight_percent(
    gap_percent: float, expected: Signal
) -> None:
    assert _ready_transition(GoldenCrossConfigDTO(), gap_percent).signal is expected


def test_state_machine_honors_a_wider_configured_gap() -> None:
    """설정을 넓히면 그만큼 진입 범위가 넓어진다(설정이 실제로 읽힌다)."""
    wide = GoldenCrossConfigDTO(ma_gap_config=MAGapConfig(max_gap_ratio=12.0))
    assert _ready_transition(wide, 10.0).signal is Signal.BUY
    assert _ready_transition(wide, 12.5).signal is Signal.HOLD


def test_state_machine_honors_a_narrower_configured_gap() -> None:
    narrow = GoldenCrossConfigDTO(ma_gap_config=MAGapConfig(max_gap_ratio=5.0))
    assert _ready_transition(narrow, 6.0).signal is Signal.HOLD
    assert _ready_transition(narrow, 5.0).signal is Signal.BUY


def test_stop_loss_ratio_is_a_fixed_compatibility_field() -> None:
    """손절 비율은 설정으로 바꿀 수 없다: 어떤 값을 넣어도 -0.15로 정규화된다."""
    config = GoldenCrossConfigDTO(risk_config={"stop_loss_ratio": -0.07})
    assert config.risk_config.stop_loss_ratio == -0.15
    for preset in STRATEGY_PRESETS.values():
        assert preset.config.risk_config.stop_loss_ratio == -0.15
