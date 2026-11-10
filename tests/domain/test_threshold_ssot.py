# -*- coding: utf-8 -*-
"""임계값 SSOT 핀 테스트 (P1-B).

규칙값이 여러 곳에 따로 정의돼 조용히 어긋나는 것을 막는다.
값을 바꾸려면 이 테스트를 먼저 고쳐야 하고, 그 시점에 백테스트 재검증이 강제된다.

주의: 환경변수로 튜닝 가능한 값(settings.*, SellScoreSettings.*)은 인스턴스가 아니라
model_fields의 **선언 기본값**을 검사한다. 운영자가 정당하게 튜닝했을 때 CI가
빨간불이 되면 안 되기 때문이다.
"""

from src.application.domain.recommendation.rule_set_validation_service import (
    _UNIVERSE_STOCH_THRESHOLD,
)
from src.application.domain.strategy.dto import (
    GoldenCrossConfigDTO,
    SellPhaseEnum,
    SellStageEnum,
    StochasticConfig,
)
from src.application.domain.strategy.presets import STRATEGY_PRESETS
from src.application.domain.strategy.public_strategy_service import PUBLIC_SCAN_STOCH_THRESHOLD
from src.application.domain.strategy.risk_contract import DEFAULT_PEAK_DRAWDOWN_STOP_RATIO
from src.application.domain.strategy.sell_strategy_service import SellStrategyService
from src.application.domain.strategy.strategy_contract import DEFAULT_GOLDEN_CROSS_PULLBACK
from src.settings.config import Settings
from src.settings.sell_score_settings import DEFAULT_PEAK_RULE_THRESHOLDS, SellScoreSettings
from src.settings.trading_constants import GC_OVERSOLD_THRESHOLD


def test_live_and_scan_share_one_oversold_threshold() -> None:
    """눌림 기준은 실주문·스캔·알림·공개 스캔이 같은 상수 하나를 쓴다(2026-11-10 통일).

    그 전에는 실주문 25.0 / 스캔·알림 30.0으로 달라, 알림에 뜬 종목이 실주문 조건이 아닐 수 있었다.
    이 값을 바꾸면 실주문 진입 판정이 바뀌므로 백테스트 재검증 후에만 이 테스트를 고친다.
    """
    assert GC_OVERSOLD_THRESHOLD == 25.0

    # 실주문
    assert StochasticConfig().oversold_threshold == GC_OVERSOLD_THRESHOLD
    assert GoldenCrossConfigDTO().stochastic_config.oversold_threshold == GC_OVERSOLD_THRESHOLD
    # 스캔·추천·백테스트 기준 파라미터, 공개 스캔, 매수 알림, rule-set 검증 유니버스
    assert DEFAULT_GOLDEN_CROSS_PULLBACK.oversold_threshold == GC_OVERSOLD_THRESHOLD
    assert PUBLIC_SCAN_STOCH_THRESHOLD == GC_OVERSOLD_THRESHOLD
    assert (
        Settings.model_fields["buy_notification_stoch_threshold"].default == GC_OVERSOLD_THRESHOLD
    )
    assert _UNIVERSE_STOCH_THRESHOLD == GC_OVERSOLD_THRESHOLD


def test_scan_service_and_api_defaults_use_the_shared_threshold() -> None:
    """서비스·API 기본 인자에 리터럴이 다시 생기지 않도록 고정한다."""
    import inspect

    from src.application.domain.recommendation.recommendation_scan_service import (
        RecommendationScanService,
    )
    from src.application.domain.strategy.buy_strategy_service import BuyStrategyService
    from src.application.domain.strategy.recommendation_service import RecommendationService
    from src.application.domain.strategy.strategy_service import StrategyService
    from src.application.interface.api import recommendation_router, strategy_router

    service_defaults = [
        inspect.signature(func).parameters["stoch_threshold"].default
        for func in (
            BuyStrategyService.scan_golden_cross_candidates,
            BuyStrategyService.scan_symbols,
            RecommendationService.recommend,
            StrategyService.scan_golden_cross_candidates,
            StrategyService.get_golden_cross_recommendations,
            RecommendationScanService.scan_candidates,
        )
    ]
    assert service_defaults == [GC_OVERSOLD_THRESHOLD] * len(service_defaults)

    api_defaults = []
    for module in (strategy_router, recommendation_router):
        for route in module.router.routes:
            param = inspect.signature(route.endpoint).parameters.get("stoch_threshold")
            if param is not None:
                api_defaults.append(param.default.default)
    assert len(api_defaults) == 5
    assert api_defaults == [GC_OVERSOLD_THRESHOLD] * 5


def test_gc_standard_preset_uses_live_stoch_default() -> None:
    """gc_standard는 DTO 기본값을 그대로 쓰므로 25.0이어야 한다."""
    preset = STRATEGY_PRESETS["gc_standard"]
    assert preset.config.stochastic_config.oversold_threshold == 25.0


def test_gc_aggressive_preset_overrides_the_shared_threshold() -> None:
    """프리셋이 명시한 값은 그 전략에 한해 공통 기본값을 이긴다."""
    preset = STRATEGY_PRESETS["gc_aggressive"]
    assert preset.config.stochastic_config.oversold_threshold == 30.0


def test_peak_gate_ratio_and_score_tier_ratio_are_distinct_concepts() -> None:
    """peak 규칙 게이트(0.15)와 매도 점수 티어 경계(0.20)는 다른 개념이다."""
    gate = DEFAULT_PEAK_RULE_THRESHOLDS.personal_strong_gate_ratio
    tier = SellScoreSettings.model_fields["personal_buy_ratio_high"].default

    assert gate == 0.15
    assert tier == 0.20
    assert gate != tier  # 통합 시도 감지
    # personal_extreme_ratio(0.20)와 값이 같은 것도 우연이며, 개념은 또 다르다.
    assert DEFAULT_PEAK_RULE_THRESHOLDS.personal_extreme_ratio == 0.20


def test_peak_drawdown_stop_ratio_renders_as_15_percent() -> None:
    """사유 문구가 상수에서 렌더링되며 기존 문자열과 동일함을 보장한다."""
    assert DEFAULT_PEAK_DRAWDOWN_STOP_RATIO == 0.15
    assert f"{DEFAULT_PEAK_DRAWDOWN_STOP_RATIO:.0%}" == "15%"


def test_stop_loss_reason_strings_use_the_constant() -> None:
    """실제 사유 문구에 '15%'가 그대로 들어가는지 확인(문자열 회귀 방지)."""
    service = SellStrategyService(session=None)
    stage, reasons = service._determine_sell_stage(
        sell_phase=SellPhaseEnum.NONE,
        is_death_cross=False,
        is_gc_active=True,
        stoch_k=50.0,
        rsi=50.0,
        ma_gap_ratio=5.0,
        adx=None,
        plus_di=None,
        minus_di=None,
        is_volume_sell_signal=False,
        profit_ratio=-0.2,
        is_stop_loss_triggered=True,
    )

    assert stage is SellStageEnum.EXIT_ALL
    assert any("최고가 대비 15% 하락" in reason for reason in reasons)


def test_portfolio_cash_plan_stop_loss_reason_keeps_15_percent_wording() -> None:
    """지표 부족 폴백 사유도 상수 렌더링 후 문구가 동일해야 한다."""
    assert (
        f"최고가 대비 {DEFAULT_PEAK_DRAWDOWN_STOP_RATIO:.0%} 손절 우선 (지표 데이터 부족)"
        == "최고가 대비 15% 손절 우선 (지표 데이터 부족)"
    )


def test_sell_stage_thresholds_recalibrated_after_denominator_fix() -> None:
    """2026-11-06 분위수 재보정값을 고정한다(근거: sell_score_settings.py 주석)."""
    from src.settings.sell_score_settings import SellScoreSettings

    fields = SellScoreSettings.model_fields
    assert fields["reduce_1_threshold"].default == 28.0
    assert fields["reduce_2_threshold"].default == 49.0
    assert fields["exit_all_threshold"].default == 70.0
