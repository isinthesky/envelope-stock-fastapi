# -*- coding: utf-8 -*-
"""
Strategy Domain DTO - 전략 관련 데이터 전송 객체
"""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from src.application.common.dto import BaseDTO
from src.application.domain.strategy.risk_contract import DEFAULT_PEAK_DRAWDOWN_STOP_RATIO
from src.settings.config import settings
from src.settings.trading_constants import GC_OVERSOLD_THRESHOLD

# ==================== Strategy Type Enum ====================


# ==================== Request DTOs ====================


class PositionConfig(BaseDTO):
    """포지션 관리 설정"""

    allocation_ratio: float = Field(
        default=0.1, description="자산 배분 비율 (0.1 = 10%)", ge=0.01, le=1.0
    )
    max_position_count: int = Field(default=5, description="최대 포지션 수", ge=1, le=20)


class RiskManagementConfig(BaseDTO):
    """리스크 관리 설정"""

    use_stop_loss: bool = Field(default=False, description="손절 사용 여부")
    stop_loss_ratio: float | None = Field(
        default=-DEFAULT_PEAK_DRAWDOWN_STOP_RATIO,
        description="보유 중 최고가 대비 손절 비율 (기본 -15%)",
        ge=-0.2,
        le=0.0,
    )
    use_take_profit: bool = Field(default=False, description="익절 사용 여부")
    take_profit_ratio: float | None = Field(
        default=None, description="익절 비율 (예: 0.05 = +5%)", ge=0.0, le=1.0
    )
    use_trailing_stop: bool = Field(default=False, description="Trailing Stop 사용 여부")
    trailing_stop_ratio: float | None = Field(
        default=None, description="Trailing Stop 비율", ge=0.01, le=0.2
    )
    use_reverse_signal_exit: bool = Field(default=True, description="반대 시그널 발생 시 청산")
    # ATR 기반 동적 손절/트레일링
    use_atr_stop_loss: bool = Field(default=False, description="ATR 기반 손절 사용 여부")
    atr_stop_loss_multiplier: float = Field(
        default=2.0, description="ATR 손절 배수 (예: 2.0 = 진입가 - 2*ATR에서 손절)", ge=0.5, le=5.0
    )
    use_atr_trailing_stop: bool = Field(
        default=False, description="ATR 기반 트레일링 스톱 사용 여부"
    )
    atr_trailing_multiplier: float = Field(
        default=2.0,
        description="ATR 트레일링 배수 (예: 2.0 = 최고가 - 2*ATR에서 청산)",
        ge=0.5,
        le=5.0,
    )
    atr_period: int = Field(default=14, description="ATR 계산 기간", ge=5, le=50)

    model_config = ConfigDict(validate_assignment=True)

    @field_validator("stop_loss_ratio", mode="before")
    @classmethod
    def normalize_peak_stop_ratio(cls, value: float | None) -> float:
        _ = value
        return -DEFAULT_PEAK_DRAWDOWN_STOP_RATIO


class BaseStrategyConfig(BaseDTO):
    """기본 전략 설정"""


class StrategyConfigDTO(BaseStrategyConfig):
    """백테스트 엔진 공용 전략 설정 (포지션/리스크 관리 + 실행 주기).

    레거시 볼린저+엔벨로프 전략 필드는 제거됨. golden_cross 백테스트의 포지션/리스크
    설정 및 비-golden_cross 전략의 fallback 설정으로 사용된다.
    """

    strategy_type: str = Field(default="golden_cross", description="전략 유형")
    position: PositionConfig = Field(default_factory=PositionConfig)
    risk_management: RiskManagementConfig = Field(default_factory=RiskManagementConfig)
    check_interval: int = Field(default=60, description="체크 주기 (초)", ge=10, le=3600)


# ==================== Golden Cross Strategy DTOs ====================


class GoldenCrossMAConfig(BaseDTO):
    """골든크로스 이동평균 설정.

    기본값은 운영 스캔 설정(settings.gc_short/long_ma_period)을 따른다 —
    매수 스캔과 실행 엔진이 동일한 크로스오버를 판정하도록 정합. 명시적으로
    ma_config를 넘기면(백테스트/영속 config) 그 값이 우선한다.
    범위는 settings와 동일(short ge=3, long ge=20).
    """

    short_period: int = Field(
        default_factory=lambda: settings.gc_short_ma_period,
        description="단기 MA 기간 (기본=settings.gc_short_ma_period)",
        ge=3,
        le=120,
    )
    long_period: int = Field(
        default_factory=lambda: settings.gc_long_ma_period,
        description="장기 MA 기간 (기본=settings.gc_long_ma_period)",
        ge=20,
        le=400,
    )


class StochasticConfig(BaseDTO):
    """Stochastic 설정 (실주문 state_machine 경로가 읽는 설정).

    ``oversold_threshold`` 기본값은 ``settings.trading_constants.GC_OVERSOLD_THRESHOLD``이며
    스캔·추천·알림 기본값과 같은 상수다. 프리셋이 stochastic_config를 지정하지 않으면 이 값이
    GoldenCrossStateMachine → golden_cross_engine(실계좌 주문)에 그대로 반영되므로,
    상수를 바꾸면 실주문 진입 판정이 바뀐다(백테스트 재검증 후에만 변경).
    (프리셋이 명시하면 그 값이 이긴다. 예: presets.gc_aggressive = 30.0)

    핀 테스트: tests/domain/test_threshold_ssot.py
    """

    k_period: int = Field(default=14, description="%K 기간", ge=5, le=30)
    d_period: int = Field(default=3, description="%D 기간", ge=2, le=10)
    oversold_threshold: float = Field(
        default=GC_OVERSOLD_THRESHOLD,
        description="눌림(과매도) 기준. 실주문·스캔·알림 공통 기본값",
        ge=10,
        le=40,
    )
    recovery_threshold: float = Field(default=20.0, description="회복 기준", ge=10, le=40)
    strong_recovery_threshold: float = Field(
        default=30.0, description="강한 회복 기준", ge=20, le=50
    )

    # OPTIMAL_BUY 조건용 (보수적 완화)
    deep_oversold_threshold: float = Field(
        default=30.0,
        description="깊은 과매도 기준 (OPTIMAL_BUY용, 기존 25에서 완화)",
        ge=15,
        le=40,
    )
    require_momentum_turn: bool = Field(
        default=False,
        description="K>D 조건 필수 여부 (False면 조건 무시)",
    )


class DynamicSellThresholdConfig(BaseDTO):
    """수익률 기반 동적 매도 임계값 설정"""

    # 고수익 구간 (수익률 >= 20%)
    high_profit_threshold: float = Field(default=0.20, description="고수익 기준")
    high_profit_stoch: float = Field(default=60.0, description="고수익 시 Stoch 임계값")
    high_profit_rsi: float = Field(default=65.0, description="고수익 시 RSI 임계값")

    # 중수익 구간 (수익률 10~20%)
    mid_profit_threshold: float = Field(default=0.10, description="중수익 기준")
    mid_profit_stoch: float = Field(default=65.0, description="중수익 시 Stoch 임계값")
    mid_profit_rsi: float = Field(default=68.0, description="중수익 시 RSI 임계값")

    # 기본 구간 (수익률 0~10%)
    default_stoch: float = Field(default=70.0, description="기본 Stoch 임계값")
    default_rsi: float = Field(default=70.0, description="기본 RSI 임계값")

    # 손실 구간 (수익률 < 0%)
    loss_stoch: float = Field(default=75.0, description="손실 시 Stoch 임계값")
    loss_rsi: float = Field(default=75.0, description="손실 시 RSI 임계값")


class GoldenCrossRiskConfig(BaseDTO):
    """골든크로스 리스크 관리 설정

    기본 청산 규칙(2026-12-12~): 보유 중 최고가 대비 −15% 손절 + 데드크로스 두 가지뿐이다.
    고정 익절·트레일링·최대 보유는 기본 꺼짐이며 플래그로 켤 수 있다(값 필드는 켰을 때만 쓴다).
    근거: docs/plans/exit-peak-stop-only.md. 이전 규칙은 ``legacy_exit_rules()``.
    """

    # 손절/익절
    use_stop_loss: bool = Field(default=True, description="손절 사용 여부")
    stop_loss_ratio: float = Field(
        default=-DEFAULT_PEAK_DRAWDOWN_STOP_RATIO,
        description=(
            "보유 중 최고가 대비 손절 비율. 조정 가능한 설정이 아니다: 어떤 값을 넣어도 "
            "risk_contract.DEFAULT_PEAK_DRAWDOWN_STOP_RATIO(-0.15)로 고정되며(호환용 필드), "
            "실주문 판정도 그 상수를 직접 쓴다."
        ),
        ge=-0.20,
        le=0.0,
    )
    use_take_profit: bool = Field(default=False, description="고정 익절 사용 여부(기본 꺼짐)")
    take_profit_ratio: float = Field(default=0.20, description="익절 비율", ge=0.05, le=0.50)

    # 트레일링 스탑
    use_trailing_stop: bool = Field(default=False, description="트레일링 스탑 사용(기본 꺼짐)")
    trailing_stop_activation: float = Field(
        default=0.15, description="활성화 수익률", ge=0.05, le=0.30
    )
    trailing_stop_distance: float = Field(
        default=0.07, description="트레일링 거리", ge=0.03, le=0.15
    )
    use_atr_stop_loss: bool = Field(default=False, description="현재 ATR 기반 진입가 손절 사용")
    atr_stop_loss_multiplier: float = Field(default=2.0, ge=0.5, le=5.0)
    use_atr_trailing_stop: bool = Field(default=False, description="ATR 고점 추적 손절 사용")
    atr_trailing_multiplier: float = Field(default=2.0, ge=0.5, le=5.0)

    # 보유 기간
    use_max_hold: bool = Field(
        default=False,
        description=(
            "최대 보유 기간 청산 사용(기본 꺼짐). 이 키가 없는 저장 설정은 이전 의미(켜짐)로 읽는다"
        ),
    )
    max_hold_days: int = Field(default=60, description="최대 보유 기간 (일)", ge=10, le=180)

    # 동적 매도 임계값 설정
    dynamic_sell: DynamicSellThresholdConfig = Field(
        default_factory=DynamicSellThresholdConfig,
        description="수익률 기반 동적 매도 임계값",
    )

    model_config = ConfigDict(validate_assignment=True)

    @model_validator(mode="before")
    @classmethod
    def legacy_max_hold_on_by_default(cls, data: object) -> object:
        """`use_max_hold` 도입 전 저장 설정(키 없음)은 최대 보유가 항상 켜져 있었다.

        `max_hold_days`는 있고 `use_max_hold`가 없는 입력은 이전 의미 그대로 켜진 것으로 읽는다.
        (`use_take_profit`/`use_trailing_stop`은 저장 설정에 명시돼 있어 별도 처리가 필요 없다.)
        """
        if isinstance(data, dict) and "max_hold_days" in data and "use_max_hold" not in data:
            return {**data, "use_max_hold": True}
        return data

    @field_validator("stop_loss_ratio", mode="before")
    @classmethod
    def normalize_peak_stop_ratio(cls, value: float) -> float:
        _ = value
        return -DEFAULT_PEAK_DRAWDOWN_STOP_RATIO

    @classmethod
    def legacy_exit_rules(cls, **overrides: object) -> "GoldenCrossRiskConfig":
        """2026-12-12 이전 기본 청산 규칙(익절 +20%, 트레일링 +15%/7%, 최대 보유 60일).

        연구 스크립트의 과거 기준선 재현과 호환성 테스트에 쓴다.
        """
        base: dict[str, object] = {
            "use_take_profit": True,
            "use_trailing_stop": True,
            "use_max_hold": True,
        }
        return cls.model_validate({**base, **overrides})


class MAGapConfig(BaseDTO):
    """MA 갭 설정 (OPTIMAL_BUY 조건).

    실주문 상태 머신(GoldenCrossStateMachine)이 이 값을 읽어 진입 이격 범위로 쓴다.
    기본 0~8%는 strategy_contract.GoldenCrossScanContext 기본값과 같아야 한다
    (핀 테스트: tests/domain/test_threshold_ssot.py).
    """

    min_gap_ratio: float = Field(
        default=0.0,
        description="최소 MA 갭 비율 (%)",
        ge=-5.0,
        le=10.0,
    )
    max_gap_ratio: float = Field(
        default=8.0,
        description="최대 MA 갭 비율 (%)",
        ge=5.0,
        le=20.0,
    )


class StockScreenerConfigDTO(BaseDTO):
    """종목 스크리너 설정"""

    # 시가총액 필터
    min_market_cap: int = Field(
        default=100_000_000_000,
        description="최소 시가총액 (원)",
        ge=10_000_000_000,
    )
    max_market_cap: int = Field(
        default=30_000_000_000_000,
        description="최대 시가총액 (원)",
        le=100_000_000_000_000,
    )

    # 거래량 필터
    min_avg_volume: int = Field(
        default=100_000,
        description="최소 평균 거래량 (주)",
        ge=10_000,
    )

    # 가격대 필터
    min_price: int = Field(default=1_000, description="최소 주가 (원)", ge=100)
    max_price: int = Field(default=500_000, description="최대 주가 (원)", le=10_000_000)

    # 제외 섹터
    excluded_sectors: list[str] = Field(default_factory=list, description="제외 섹터 목록")

    # 최대 종목 수
    max_stocks: int = Field(default=500, description="최대 종목 수", ge=10, le=500)


class GoldenCrossConfigDTO(BaseStrategyConfig):
    """골든크로스 전략 전체 설정"""

    strategy_type: Literal["golden_cross"] = Field(default="golden_cross", description="전략 유형")

    # 이동평균 설정
    ma_config: GoldenCrossMAConfig = Field(default_factory=GoldenCrossMAConfig)

    # Stochastic 설정
    stochastic_config: StochasticConfig = Field(default_factory=StochasticConfig)

    # 리스크 관리 설정
    risk_config: GoldenCrossRiskConfig = Field(default_factory=GoldenCrossRiskConfig)

    # 종목 스크리너 설정
    screener_config: StockScreenerConfigDTO = Field(default_factory=StockScreenerConfigDTO)

    # MA 갭 설정 (OPTIMAL_BUY 조건)
    ma_gap_config: MAGapConfig = Field(default_factory=MAGapConfig)

    # 포지션 설정
    position: PositionConfig = Field(default_factory=PositionConfig)

    # OHLCV 데이터 기간 (MA 계산을 위해 최소 long_period + 50 필요)
    lookback_days: int = Field(default=250, description="데이터 조회 기간 (일)", ge=200, le=500)


class StrategyPresetDTO(BaseDTO):
    """전략 프리셋 응답 DTO (config는 유저에게 노출하지 않음)"""

    preset_id: str = Field(description="프리셋 ID")
    name: str = Field(description="프리셋명")
    description: str = Field(description="프리셋 설명")
    strategy_type: str = Field(description="전략 유형")
    tags: list[str] = Field(default_factory=list, description="태그 목록")
    risk_level: str = Field(default="medium", description="위험도 (low/medium/high)")


class StrategyPresetListDTO(BaseDTO):
    """전략 프리셋 목록 응답 DTO"""

    presets: list[StrategyPresetDTO] = Field(description="프리셋 목록")
    total_count: int = Field(description="전체 프리셋 수")


class PresetActivateRequestDTO(BaseDTO):
    """프리셋 활성화 요청 DTO"""

    symbols: list[str] | None = Field(
        default=None, description="대상 종목 리스트 (미지정 시 유니버스 전체)"
    )
    name_override: str | None = Field(default=None, description="전략명 오버라이드", max_length=100)


class StrategyCreateRequestDTO(BaseDTO):
    """전략 생성 요청 DTO"""

    name: str = Field(description="전략명", min_length=1, max_length=100)
    description: str | None = Field(default=None, description="전략 설명")
    strategy_type: str = Field(
        default="golden_cross",
        description="전략 유형 (현재 golden_cross만 구현됨)",
        pattern="^golden_cross$",
    )
    account_no: str | None = Field(default=None, description="계좌번호")
    symbols: list[str] = Field(description="대상 종목 리스트", min_length=1)

    # 통합 설정 필드 (다형성 지원)
    config: StrategyConfigDTO | None = Field(
        default=None, description="전략 설정 (유형에 따라 자동 매핑)"
    )

    # 하위 호환성 유지 (Deprecated)
    golden_cross_config: GoldenCrossConfigDTO | None = Field(
        default=None, description="골든크로스 전략 설정 (Deprecated: config 사용 권장)"
    )

    @field_validator("symbols")
    @classmethod
    def validate_symbols(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("At least one symbol is required")
        # 종목 코드 중복 제거
        return list(set(s.strip() for s in v if s.strip()))


class StrategyUpdateRequestDTO(BaseDTO):
    """전략 수정 요청 DTO"""

    name: str | None = Field(default=None, description="전략명", min_length=1, max_length=100)
    description: str | None = Field(default=None, description="전략 설명")
    symbols: list[str] | None = Field(default=None, description="대상 종목 리스트")

    # 통합 설정 필드
    config: StrategyConfigDTO | None = Field(
        default=None, description="전략 설정 (유형에 따라 자동 매핑)"
    )

    # 하위 호환성 유지
    golden_cross_config: GoldenCrossConfigDTO | None = Field(
        default=None, description="골든크로스 전략 설정 (Deprecated)"
    )
    status: str | None = Field(
        default=None, description="전략 상태", pattern="^(active|paused|stopped|completed)$"
    )


# ==================== Response DTOs ====================


class StrategyDetailResponseDTO(BaseDTO):
    """전략 상세 정보 응답 DTO"""

    id: int = Field(description="전략 ID")
    name: str = Field(description="전략명")
    description: str | None = Field(description="전략 설명")
    strategy_type: str = Field(description="전략 유형")
    account_no: str = Field(description="계좌번호")
    symbols: list[str] = Field(description="대상 종목 리스트")
    status: str = Field(description="전략 상태")

    # 통합 설정 필드
    config: StrategyConfigDTO | None = Field(default=None, description="전략 설정")

    # 하위 호환성 유지
    golden_cross_config: GoldenCrossConfigDTO | None = Field(
        default=None, description="골든크로스 전략 설정 (Deprecated)"
    )

    total_executions: int = Field(description="총 실행 횟수")
    successful_executions: int = Field(description="성공 실행 횟수")
    failed_executions: int = Field(description="실패 실행 횟수")
    success_rate: float = Field(description="성공률 (%)")
    last_executed_at: datetime | None = Field(description="마지막 실행 시각")
    started_at: datetime | None = Field(description="시작 시각")
    stopped_at: datetime | None = Field(description="중지 시각")
    created_at: datetime = Field(description="생성 시각")
    updated_at: datetime = Field(description="수정 시각")


class StrategyListResponseDTO(BaseDTO):
    """전략 목록 응답 DTO"""

    strategies: list[StrategyDetailResponseDTO] = Field(description="전략 목록")
    total_count: int = Field(description="전체 전략 수")


# ==================== Symbol State DTOs ====================


class SymbolStateDTO(BaseDTO):
    """종목별 상태 DTO"""

    strategy_id: int = Field(description="전략 ID")
    symbol: str = Field(description="종목코드")
    state: str = Field(description="현재 상태")

    gc_date: datetime | None = Field(default=None, description="골든크로스 발생일")
    pullback_date: datetime | None = Field(default=None, description="풀백 발생일")
    entry_date: datetime | None = Field(default=None, description="진입일")
    entry_price: Decimal | None = Field(default=None, description="진입가")
    quantity: int | None = Field(default=None, description="보유 수량")

    last_ma_short: Decimal | None = Field(default=None, description="최근 단기 MA")
    last_ma_long: Decimal | None = Field(default=None, description="최근 장기 MA")
    last_stoch_k: Decimal | None = Field(default=None, description="최근 Stochastic K")
    last_stoch_d: Decimal | None = Field(default=None, description="최근 Stochastic D")
    last_close: Decimal | None = Field(default=None, description="최근 종가")

    unrealized_pnl_ratio: float | None = Field(default=None, description="미실현 수익률")
    days_since_entry: int | None = Field(default=None, description="진입 후 경과일")

    last_checked_at: datetime | None = Field(default=None, description="마지막 체크 시각")
    created_at: datetime | None = Field(default=None, description="생성 시각")
    updated_at: datetime | None = Field(default=None, description="수정 시각")


class SymbolStateListDTO(BaseDTO):
    """종목 상태 목록 DTO"""

    states: list[SymbolStateDTO] = Field(description="종목 상태 목록")
    total_count: int = Field(description="전체 종목 수")
    state_counts: dict[str, int] = Field(description="상태별 종목 수")


# ==================== Signal DTOs ====================


class StrategySignalDTO(BaseDTO):
    """전략 시그널 DTO"""

    id: int = Field(description="시그널 ID")
    strategy_id: int = Field(description="전략 ID")
    symbol: str = Field(description="종목코드")
    signal_type: str = Field(description="시그널 유형 (buy/sell)")
    signal_status: str = Field(description="시그널 상태")
    signal_price: Decimal = Field(description="시그널 발생 가격")
    target_quantity: int | None = Field(default=None, description="목표 수량")

    executed_price: Decimal | None = Field(default=None, description="체결 가격")
    executed_quantity: int | None = Field(default=None, description="체결 수량")
    exit_reason: str | None = Field(default=None, description="청산 사유")
    realized_pnl: Decimal | None = Field(default=None, description="실현 손익")
    realized_pnl_ratio: Decimal | None = Field(default=None, description="실현 수익률")

    ma_short: Decimal | None = Field(default=None, description="단기 MA")
    ma_long: Decimal | None = Field(default=None, description="장기 MA")
    stoch_k: Decimal | None = Field(default=None, description="Stochastic K")
    stoch_d: Decimal | None = Field(default=None, description="Stochastic D")

    prev_state: str | None = Field(default=None, description="이전 상태")
    new_state: str | None = Field(default=None, description="새 상태")
    note: str | None = Field(default=None, description="비고")

    signal_at: datetime = Field(description="시그널 발생 시각")
    executed_at: datetime | None = Field(default=None, description="체결 시각")
    created_at: datetime | None = Field(default=None, description="생성 시각")


class SignalListDTO(BaseDTO):
    """시그널 목록 DTO"""

    signals: list[StrategySignalDTO] = Field(description="시그널 목록")
    total_count: int = Field(description="전체 시그널 수")


class SignalStatisticsDTO(BaseDTO):
    """시그널 통계 DTO"""

    total_signals: int = Field(description="전체 시그널 수")
    buy_signals: int = Field(description="매수 시그널 수")
    sell_signals: int = Field(description="매도 시그널 수")
    executed_signals: int = Field(description="체결 시그널 수")
    profitable_trades: int = Field(description="수익 거래 수")
    total_pnl: float = Field(description="총 실현 손익")
    win_rate: float = Field(description="승률 (%)")


# ==================== Stock Universe DTOs ====================


class StockUniverseItemDTO(BaseDTO):
    """종목 유니버스 항목 DTO"""

    symbol: str = Field(description="종목코드")
    name: str = Field(description="종목명")
    market: str = Field(description="시장 구분")
    sector: str | None = Field(default=None, description="섹터")
    market_cap: Decimal | None = Field(default=None, description="시가총액")
    avg_volume_20d: Decimal | None = Field(default=None, description="20일 평균 거래량")
    current_price: Decimal | None = Field(default=None, description="현재가")
    is_eligible: bool = Field(description="스크리닝 통과 여부")
    screening_score: Decimal | None = Field(default=None, description="스크리닝 점수")


class StockUniverseListDTO(BaseDTO):
    """종목 유니버스 목록 DTO"""

    stocks: list[StockUniverseItemDTO] = Field(description="종목 목록")
    total_count: int = Field(description="전체 종목 수")
    eligible_count: int = Field(description="스크리닝 통과 종목 수")


class UniverseRefreshResultDTO(BaseDTO):
    """유니버스 갱신 결과 DTO (운영 안정성/관측성 목적)

    NOTE:
    - refresh_universe는 대량 작업이라 부분 실패가 발생할 수 있음
    - 응답 스키마를 DTO로 고정하되, 하위 호환을 위해 extra 키는 허용
    """

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
        use_enum_values=True,
        extra="allow",
    )

    success: bool = Field(default=True, description="갱신 작업 성공 여부")
    message: str | None = Field(default=None, description="추가 메시지")
    timed_out: bool = Field(default=False, description="전체 타임아웃 발생 여부")

    target: int = Field(default=0, description="갱신 대상 종목 수")
    updated: int = Field(default=0, description="기본 필드 갱신 성공 수")
    screened: int = Field(default=0, description="스크리닝 통과 수")

    seeded: int = Field(default=0, description="seed로 추가된 종목 수")
    universe_size_before: int = Field(default=0, description="갱신 전 유니버스 크기")
    universe_size_after: int = Field(default=0, description="갱신 후 유니버스 크기")

    concurrency: int = Field(default=0, description="동시 처리 수")

    # 에러/경고 집계
    error_count: int = Field(default=0, description="오류 개수")
    errors_truncated: bool = Field(default=False, description="errors 리스트 잘림 여부")
    errors: list[str] = Field(default_factory=list, description="오류 메시지(일부) 목록")

    warning_counts: dict[str, int] = Field(
        default_factory=dict, description="카테고리별 경고/실패 카운트"
    )

    refreshed_at: str = Field(default="", description="갱신 완료 시각(isoformat)")


# ==================== Golden Cross Scan DTOs ====================


class GoldenCrossScanItemDTO(BaseDTO):
    """골든크로스 스캔 결과 항목 DTO"""

    symbol: str = Field(description="종목코드")
    name: str = Field(description="종목명")
    market: str = Field(description="시장 구분")
    current_price: Decimal = Field(gt=0, description="현재가")

    # 업종(섹터) 정보
    sector_name: str | None = Field(default=None, description="섹터명")
    industry_code: str | None = Field(default=None, description="네이버 업종 코드 (industryCode)")
    industry_name: str | None = Field(default=None, description="업종명 (industry_code 매핑 결과)")

    # 이동평균 (실시간 스캔용: config MA 단기/장기)
    ma_short: Decimal = Field(description="단기 MA (55일)")
    ma_long: Decimal = Field(description="장기 MA (165일)")
    ma_gap_ratio: float = Field(description="MA 갭 비율 ((단기MA-장기MA)/장기MA*100)")

    # Stochastic
    stoch_k: float = Field(description="Stochastic %K", ge=0.0, le=100.0)
    stoch_d: float = Field(description="Stochastic %D", ge=0.0, le=100.0)

    # 상태
    is_gc_active: bool = Field(description="골든크로스 활성 여부 (단기 MA > 장기 MA)")
    gc_state: str = Field(
        description="골든크로스 상태 (NOT_GC, GC_ACTIVE, WAITING_FOR_PULLBACK, BUY_INTEREST, READY_TO_BUY, OPTIMAL_BUY, FEAR_BUY)"
    )

    # 추가 정보
    market_cap: Decimal | None = Field(default=None, description="시가총액")
    screening_score: Decimal | None = Field(default=None, description="스크리닝 점수")

    # 재무 필터 (2차 필터) - DART API에서 조회
    financial_filter_status: str | None = Field(
        default=None, description="재무 필터 상태 (PASS, FAIL, TURNAROUND, PENDING, ERROR)"
    )
    revenue_yoy: float | None = Field(default=None, description="매출 YoY 증가율 (%)")
    operating_margin: float | None = Field(default=None, description="영업이익률 (%)")
    is_consecutive_profit: bool | None = Field(default=None, description="2년 연속 흑자 여부")
    is_turnaround: bool | None = Field(default=None, description="적자→흑자 전환 여부")

    # 추천 설명
    recommendation_score: float | None = Field(default=None, description="추천 정렬 점수")
    recommendation_reasons: list[str] = Field(default_factory=list, description="추천 사유")
    filter_reasons: list[str] = Field(default_factory=list, description="추천 제외/주의 사유")


class GoldenCrossScanListDTO(BaseDTO):
    """골든크로스 스캔 결과 목록 DTO"""

    stocks: list[GoldenCrossScanItemDTO] = Field(description="스캔 결과 목록")
    total_scanned: int = Field(description="스캔한 전체 종목 수")
    gc_active_count: int = Field(description="골든크로스 활성 종목 수")
    pullback_waiting_count: int = Field(description="눌림목 대기 종목 수")
    buy_interest_count: int = Field(default=0, description="매수 관심 종목 수")
    ready_to_buy_count: int = Field(description="매수 준비 종목 수")
    optimal_buy_count: int = Field(default=0, description="매수 적기 종목 수")
    scan_time: datetime = Field(description="스캔 시각")
    errors: list[str] = Field(default_factory=list, description="오류 메시지")

    # 재무 필터 통계
    financial_pass_count: int = Field(default=0, description="재무 필터 통과 종목 수")
    financial_fail_count: int = Field(
        default=0, description="재무 필터 미통과 종목 수 (조건 불충족)"
    )
    financial_error_count: int = Field(
        default=0, description="재무 필터 오류 종목 수 (조회 실패/데이터 없음)"
    )
    turnaround_count: int = Field(default=0, description="턴어라운드(적자→흑자) 종목 수")
    financial_pending_count: int = Field(default=0, description="재무 필터 미조회 종목 수")


# ==================== Golden Cross Recommendation DTOs ====================


class IndustrySummaryDTO(BaseDTO):
    """업종 집계 DTO"""

    industry_code: str = Field(description="업종 코드")
    industry_name: str | None = Field(default=None, description="업종명")
    count: int = Field(description="해당 업종 종목 수")


class GoldenCrossRecommendationDTO(BaseDTO):
    """골든크로스 Top 추천 + Top 업종 요약"""

    top_stocks: list[GoldenCrossScanItemDTO] = Field(description="Top 종목 (기본 10)")
    top_industries: list[IndustrySummaryDTO] = Field(description="Top 업종 (기본 3)")

    buy_candidate_count: int = Field(description="매수 후보 종목 수")
    scan_time: datetime = Field(description="기준 스캔 시각")
    errors: list[str] = Field(default_factory=list, description="스캔 경고/오류 메시지")
    candidate_state_counts: dict[str, int] = Field(
        default_factory=dict, description="추천 대상 상태별 후보 수"
    )
    selected_state_counts: dict[str, int] = Field(
        default_factory=dict, description="Top 종목 상태별 수"
    )
    financial_status_counts: dict[str, int] = Field(
        default_factory=dict, description="재무 필터 상태별 수"
    )
    excluded_count: int = Field(default=0, description="추천 제외 종목 수")
    selection_criteria: list[str] = Field(default_factory=list, description="추천 선정 기준")


# ==================== Execute Request/Response DTOs ====================


class StrategyExecuteRequestDTO(BaseDTO):
    """전략 실행 요청 DTO"""

    dry_run: bool = Field(default=True, description="Dry Run 모드 (주문 생성 안함)")
    force: bool = Field(default=False, description="강제 실행 (락 무시)")


class StrategyExecuteResultDTO(BaseDTO):
    """전략 실행 결과 DTO"""

    strategy_id: int = Field(description="전략 ID")
    executed_at: datetime = Field(description="실행 시각")
    dry_run: bool = Field(description="Dry Run 여부")

    symbols_checked: int = Field(description="체크한 종목 수")
    buy_signals: int = Field(description="매수 시그널 수")
    sell_signals: int = Field(description="매도 시그널 수")
    orders_created: int = Field(description="생성된 주문 수")

    signals: list[StrategySignalDTO] = Field(description="발생한 시그널 목록")
    errors: list[str] = Field(default_factory=list, description="오류 메시지")


# ==================== Sell Signal Analysis DTOs ====================


class SellPhaseEnum(str, Enum):
    """매도 Phase 단계"""

    NONE = "NONE"  # 매도 조건 없음
    PHASE_1 = "PHASE_1"  # 수익 보호 (GC 유지 + 과열)
    PHASE_2 = "PHASE_2"  # 매도 준비 (MA 갭 축소 + 과열)
    PHASE_3 = "PHASE_3"  # 매도 고려 (데드크로스 + 과열)
    PHASE_4 = "PHASE_4"  # 매도 권장 (데드크로스 + 강한 과열)
    PHASE_5 = "PHASE_5"  # 강력 매도 (데드크로스 + 극단적 과열)


class SellStageEnum(str, Enum):
    """비중축소 단계 (기존 Phase와 별도 관리)

    기존 SellPhaseEnum은 알림/이모지/DB에서 사용 중이므로 유지.
    SellStageEnum은 비중축소 비율 결정에만 사용.
    """

    HOLD = "HOLD"  # 보유 유지 (0%)
    REDUCE_1 = "REDUCE_1"  # 1차 축소 (매도 분석 20~30% / 현금계획 기본 25%)
    REDUCE_2 = "REDUCE_2"  # 2차 축소 (매도 분석 30~40% / 현금계획 기본 50%)
    EXIT_ALL = "EXIT_ALL"  # 전량 청산 (100%)


# 비중축소 단계별 매도 비율 (min, max) — 종목 단위 매도 분석(final_ratio_*, 알림, replay)용.
SELL_STAGE_RATIOS: dict[SellStageEnum, tuple[float, float]] = {
    SellStageEnum.HOLD: (0.0, 0.0),
    SellStageEnum.REDUCE_1: (0.20, 0.30),  # 20~30%
    SellStageEnum.REDUCE_2: (0.30, 0.40),  # 30~40%
    SellStageEnum.EXIT_ALL: (1.0, 1.0),  # 100%
}

# 포트폴리오 현금계획(PortfolioCashPlanner) 단계별 **기본** 권장 매도 비중 — 플래너 단일 소스.
# 현금계획은 포트폴리오 현금 확보가 목적이라 종목 단위 SELL_STAGE_RATIOS보다 공격적이며
# (REDUCE_2 = 50%), 수익률/ETF/긴급도에 따라 플래너가 추가로 상향한다.
# 플래너의 하드코딩 맵과 DTO 주석(30~40%)이 따로 놀던 불일치를 이 상수로 고정한다.
CASH_PLAN_BASE_SELL_RATIOS: dict[str, float] = {
    "INSUFFICIENT_DATA": 0.0,
    SellStageEnum.HOLD.value: 0.0,
    SellStageEnum.REDUCE_1.value: 0.25,
    SellStageEnum.REDUCE_2.value: 0.50,
    SellStageEnum.EXIT_ALL.value: 1.0,
}


def format_ratio_range(ratio_min: float, ratio_max: float) -> str:
    """(0.3, 0.4) → "30~40%", (1.0, 1.0) → "100%"."""
    lo, hi = round(ratio_min * 100), round(ratio_max * 100)
    return f"{lo}%" if lo == hi else f"{lo}~{hi}%"


# Phase → Stage 매핑 (하위호환)
PHASE_TO_STAGE_MAP: dict[SellPhaseEnum, SellStageEnum] = {
    SellPhaseEnum.NONE: SellStageEnum.HOLD,
    SellPhaseEnum.PHASE_1: SellStageEnum.HOLD,  # 수익 보호 → 아직 매도 안 함
    SellPhaseEnum.PHASE_2: SellStageEnum.REDUCE_1,  # 매도 준비 → 1차 축소
    SellPhaseEnum.PHASE_3: SellStageEnum.REDUCE_1,  # 매도 고려 → 1차 축소
    SellPhaseEnum.PHASE_4: SellStageEnum.REDUCE_2,  # 매도 권장 → 2차 축소
    SellPhaseEnum.PHASE_5: SellStageEnum.EXIT_ALL,  # 강력 매도 → 전량 청산
}


SELL_PHASE_INFO: dict[str, dict[str, str]] = {
    "INSUFFICIENT_DATA": {"name": "데이터 부족", "action": "분석 보류 및 데이터 점검"},
    "NONE": {"name": "보유 유지", "action": "현 상태 유지"},
    "PHASE_1": {"name": "수익 보호", "action": "부분 익절 고려 (50%)"},
    "PHASE_2": {"name": "매도 준비", "action": "트레일링 스탑 활성화 권장"},
    "PHASE_3": {"name": "매도 고려", "action": "매도 타이밍 모색"},
    "PHASE_4": {"name": "매도 권장", "action": "즉시 매도 권장"},
    "PHASE_5": {"name": "강력 매도", "action": "최우선 매도"},
}


SELL_STAGE_INFO: dict[str, dict[str, str]] = {
    "INSUFFICIENT_DATA": {"name": "데이터 부족", "action": "분석 보류", "ratio": "-"},
    # ratio/action 문구는 SELL_STAGE_RATIOS에서 생성한다(숫자-문구 drift 방지).
    "HOLD": {
        "name": "보유 유지",
        "action": "현 상태 유지",
        "ratio": format_ratio_range(*SELL_STAGE_RATIOS[SellStageEnum.HOLD]),
    },
    "REDUCE_1": {
        "name": "1차 비중 축소",
        "action": f"{format_ratio_range(*SELL_STAGE_RATIOS[SellStageEnum.REDUCE_1])} 매도 고려",
        "ratio": format_ratio_range(*SELL_STAGE_RATIOS[SellStageEnum.REDUCE_1]),
    },
    "REDUCE_2": {
        "name": "2차 비중 축소",
        "action": f"{format_ratio_range(*SELL_STAGE_RATIOS[SellStageEnum.REDUCE_2])} 매도 권장",
        "ratio": format_ratio_range(*SELL_STAGE_RATIOS[SellStageEnum.REDUCE_2]),
    },
    "EXIT_ALL": {
        "name": "전량 청산",
        "action": "즉시 전량 매도",
        "ratio": format_ratio_range(*SELL_STAGE_RATIOS[SellStageEnum.EXIT_ALL]),
    },
}


class SellScoreResultDTO(BaseDTO):
    """매도 점수 결과"""

    total_score: float = Field(description="점수 합계 (감점 포함)")
    normalized_score: float = Field(description="정규화 점수 (0~100)")
    available_max: float = Field(description="가용 최대 점수")
    score_breakdown: dict[str, float] = Field(description="점수 구성 상세")
    score_reasons: list[str] = Field(default_factory=list, description="점수 산출 근거")
    recommended_stage: SellStageEnum = Field(description="점수 기반 권장 Stage")


LIVE_EXIT_REASON_NAMES: dict[str, str] = {
    "stop_loss": "손절 (보유 중 최고가 대비 15% 하락)",
    "dead_cross": "데드크로스 (단기 MA ≤ 장기 MA)",
    "take_profit": "익절 (진입가 대비 목표 수익)",
    "trailing_stop": "트레일링 스탑 (고점 대비 하락)",
    "max_hold": "최대 보유 기간 초과",
}
LIVE_EXIT_STATUS_NAMES: dict[str, str] = {
    "evaluated": "평가 완료",
    "partial": "일부 규칙 미평가",
    "stale": "오래된 봉 기준",
    "unavailable": "평가 불가",
}


class LiveExitDTO(BaseDTO):
    """실주문 청산 규칙(GoldenCrossStateMachine)으로 판정한 결과.

    기존 `sell_stage`(점수·단계)는 참고 분석이고, 이 결과가 실주문과 같은 규칙의 판정이다.
    `triggered`는 "재생 중 청산 조건이 처음 충족된 적이 있다"는 뜻이며 주문·체결을 뜻하지 않는다.
    """

    status: str = Field(
        default="unavailable", description="evaluated / partial / stale / unavailable"
    )
    status_name: str = Field(default="평가 불가", description="상태 표시 이름")
    triggered: bool = Field(default=False, description="실주문 청산 조건 충족 여부")
    reason: str | None = Field(default=None, description="청산 사유 코드")
    reason_name: str | None = Field(default=None, description="청산 사유 표시 이름")
    trigger_date: date | None = Field(default=None, description="조건이 처음 충족된 확정 봉 날짜")
    bar_date: date | None = Field(default=None, description="판정에 쓴 마지막 확정 봉 날짜")
    bar_close: Decimal | None = Field(default=None, description="판정에 쓴 마지막 확정 봉 종가")
    unevaluated: list[str] = Field(default_factory=list, description="평가하지 못한 규칙")
    config_source: str | None = Field(default=None, description="설정 출처 (default/strategy:<id>)")
    mode: str | None = Field(default=None, description="replay / latest_only / stored_state")
    note: str | None = Field(default=None, description="부가 설명")
    evaluated_at: datetime | None = Field(default=None, description="판정 시각")


class SellSignalAnalysisDTO(BaseDTO):
    """매도 시그널 분석 결과 DTO"""

    symbol: str = Field(description="종목코드")
    name: str | None = Field(default=None, description="종목명")
    current_price: Decimal = Field(description="현재가")
    analyzed_at: datetime = Field(description="분석 시각")
    analysis_status: str = Field(default="READY", description="분석 상태 (READY/INSUFFICIENT_DATA)")

    # 이동평균 지표
    ma_short: Decimal = Field(description="단기 MA (55일)")
    ma_long: Decimal = Field(description="장기 MA (165일)")
    ma_gap_ratio: float = Field(description="MA 갭 비율 (%)")
    is_death_cross: bool = Field(description="데드크로스 여부 (단기 MA < 장기 MA)")
    is_gc_active: bool = Field(
        default=False, description="골든크로스 활성 여부 (단기 MA > 장기 MA)"
    )

    # Stochastic 지표
    stoch_k: float = Field(description="Stochastic %K")
    stoch_d: float = Field(description="Stochastic %D")
    is_stoch_overbought: bool = Field(description="Stochastic 과매수 (K > 70)")
    is_stoch_dead_cross: bool = Field(
        default=False, description="Stochastic 데드크로스 여부 (K < D)"
    )
    stoch_cross_type: str | None = Field(default=None, description="Stochastic 크로스 유형")
    prev_stoch_k: float | None = Field(
        default=None, description="이전 Stochastic %K", ge=0.0, le=100.0
    )
    prev_stoch_d: float | None = Field(
        default=None, description="이전 Stochastic %D", ge=0.0, le=100.0
    )

    # RSI 지표
    rsi: float = Field(description="RSI (14일)", ge=0.0, le=100.0)
    is_rsi_overbought: bool = Field(description="RSI 과매수 (RSI > 70)")

    # 52주 신고가 관련
    is_52week_high: bool = Field(default=False, description="52주 신고가 여부")
    high_52week: Decimal | None = Field(default=None, description="52주 고가")
    high_52week_ratio: float | None = Field(
        default=None, description="현재가/52주고가 비율", ge=0.0
    )
    high_52week_data_note: str | None = Field(
        default=None,
        description="52주 신고가 데이터 기준 (raw | adjusted | insufficient_data)",
    )

    # 매도 시그널 (Phase 기반)
    sell_phase: str = Field(default="NONE", description="매도 Phase (NONE~PHASE_5)")
    sell_phase_name: str = Field(default="보유 유지", description="Phase 이름")
    sell_phase_action: str = Field(default="현 상태 유지", description="Phase 권장 행동")
    sell_reasons: list[str] = Field(default_factory=list, description="매도 근거")

    # 수익률 관련 (entry_price 제공 시)
    entry_price: Decimal | None = Field(default=None, description="진입가")
    profit_ratio: float | None = Field(default=None, description="현재 수익률")
    dynamic_stoch_threshold: float | None = Field(default=None, description="적용된 Stoch 임계값")
    dynamic_rsi_threshold: float | None = Field(default=None, description="적용된 RSI 임계값")

    # 손절/익절 상태
    is_stop_loss_triggered: bool = Field(default=False, description="손절 라인 도달 여부")
    is_take_profit_triggered: bool = Field(default=False, description="익절 목표 도달 여부")

    # 트레일링 스탑 관련
    highest_price: Decimal | None = Field(default=None, description="포지션 최고가")
    drawdown_from_high: float | None = Field(default=None, description="고점 대비 하락률")
    trailing_stop_activated: bool = Field(default=False, description="트레일링 스탑 활성화 여부")

    # === 비중축소 관련 신규 필드 ===
    sell_stage: str = Field(
        default="HOLD",
        description="비중축소 단계 (HOLD, REDUCE_1, REDUCE_2, EXIT_ALL)",
        pattern="^(HOLD|REDUCE_1|REDUCE_2|EXIT_ALL)$",
    )
    sell_stage_name: str = Field(default="보유 유지", description="비중축소 단계 이름")
    sell_ratio_min: float = Field(
        default=0.0, description="최소 매도 비율 (0.0~1.0)", ge=0.0, le=1.0
    )
    sell_ratio_max: float = Field(
        default=0.0, description="최대 매도 비율 (0.0~1.0)", ge=0.0, le=1.0
    )
    sell_quantity_suggested: int | None = Field(default=None, description="권장 매도 수량")
    holding_quantity: int | None = Field(default=None, description="현재 보유 수량")
    sold_ratio: float = Field(default=0.0, description="기 매도 비율 (상태 추적용)")
    sell_stage_reasons: list[str] = Field(default_factory=list, description="비중축소 판단 근거")
    sell_score_result: SellScoreResultDTO | None = Field(
        default=None, description="점수 기반 매도 평가 결과"
    )
    score_based_stage: str | None = Field(default=None, description="점수 기반 권장 Stage")
    final_stage: SellStageEnum = Field(default=SellStageEnum.HOLD, description="최종 매도 단계")
    live_exit: LiveExitDTO | None = Field(
        default=None,
        description="실주문 청산 규칙 판정 결과(위 단계·점수는 참고 분석)",
    )
    final_ratio_min: float = Field(
        default=0.0, description="최종 최소 매도 비율 (0.0~1.0)", ge=0.0, le=1.0
    )
    final_ratio_max: float = Field(
        default=0.0, description="최종 최대 매도 비율 (0.0~1.0)", ge=0.0, le=1.0
    )
    merge_strategy: str = Field(default="conservative", description="Stage 병합 전략")

    # === 거래량 관련 신규 필드 ===
    current_volume: int | None = Field(default=None, description="현재 거래량")
    prev_volume: int | None = Field(default=None, description="전일 거래량")
    volume_ma_20: float | None = Field(default=None, description="거래량 20일 평균")
    volume_ratio: float | None = Field(default=None, description="거래량 비율 (현재/평균)", ge=0.0)
    is_volume_spike: bool = Field(default=False, description="거래량 급증 여부 (>= 1.3x)")
    price_drop_ratio: float | None = Field(default=None, description="가격 하락률")
    is_volume_sell_signal: bool = Field(default=False, description="거래량+하락 매도 신호")
    volume_sell_reasons: list[str] = Field(
        default_factory=list, description="거래량 매도 신호 근거"
    )
    is_volume_peak: bool = Field(default=False, description="거래량 피크 신호 여부")
    volume_signal_type: str | None = Field(
        default=None, description="거래량 신호 유형 (sell/peak/none)"
    )
    volume_peak_reasons: list[str] = Field(
        default_factory=list, description="거래량 피크 신호 근거"
    )

    # === ADX 관련 신규 필드 ===
    adx: float | None = Field(
        default=None, description="ADX 값 (0~100, 추세 강도)", ge=0.0, le=100.0
    )
    plus_di: float | None = Field(
        default=None, description="+DI 값 (상승 방향 강도)", ge=0.0, le=100.0
    )
    minus_di: float | None = Field(
        default=None, description="-DI 값 (하락 방향 강도)", ge=0.0, le=100.0
    )
    is_strong_uptrend: bool = Field(
        default=False, description="강한 상승 추세 여부 (ADX>25 & +DI>-DI)"
    )
    is_strong_downtrend: bool = Field(
        default=False, description="강한 하락 추세 여부 (ADX>25 & -DI>+DI)"
    )
    overbought_sell_blocked: bool = Field(
        default=False, description="과매수 매도 차단 여부 (강한 상승 추세)"
    )

    # === 개인 수급 관련 신규 필드 ===
    personal_net_buy_latest: int | None = Field(
        default=None, description="최근 일자 개인 순매수 수량"
    )
    personal_net_buy_3d: int | None = Field(default=None, description="최근 3일 개인 순매수 합계")
    personal_net_buy_5d: int | None = Field(default=None, description="최근 5일 개인 순매수 합계")
    personal_buy_days_5d: int | None = Field(
        default=None, description="최근 5일 중 개인 순매수 일수"
    )
    personal_buy_ratio_5d_to_volume: float | None = Field(
        default=None, description="최근 5일 개인 순매수 합계 / 최근 거래량"
    )
    is_personal_buying_overheated: bool = Field(default=False, description="개인 수급 과열 여부")

    # === 시장 신용 과열 관련 신규 필드 ===
    market_credit_label: str | None = Field(default=None, description="시장 신용 데이터 기준 시장")
    market_credit_balance_million: int | None = Field(
        default=None, description="최신 시장 신용잔고 (백만 단위)"
    )
    market_credit_change_ratio: float | None = Field(
        default=None, description="시장 신용잔고 일간 증감률"
    )
    market_credit_recent_high_ratio: float | None = Field(
        default=None, description="최근 5일 고점 대비 현재 비율"
    )
    is_market_credit_overheated: bool = Field(default=False, description="시장 신용 과열 여부")

    # 추가 정보
    candle_count: int = Field(default=0, description="분석에 사용된 캔들 수")


# ==================== Analysis History DTOs ====================


class AnalysisHistoryDTO(BaseDTO):
    """분석 이력 DTO"""

    id: int = Field(description="ID")
    analysis_type: str = Field(description="분석 유형 (buy/sell)")
    symbol: str = Field(description="종목코드")
    name: str | None = Field(default=None, description="종목명")
    current_price: Decimal = Field(description="현재가")
    analysis_status: str = Field(default="READY", description="분석 상태 (READY/INSUFFICIENT_DATA)")

    # 공통 지표
    ma_short: Decimal | None = Field(default=None, description="단기 MA (55일)")
    ma_long: Decimal | None = Field(default=None, description="장기 MA (165일)")
    ma_gap_ratio: float | None = Field(default=None, description="MA 갭 비율 (%)")
    stoch_k: float | None = Field(default=None, description="Stochastic K")
    stoch_d: float | None = Field(default=None, description="Stochastic D")

    # 매수 분석용 (골든크로스)
    gc_state: str | None = Field(default=None, description="골든크로스 상태")
    is_gc_active: bool | None = Field(default=None, description="골든크로스 활성 여부")

    # 매도 분석용
    rsi: float | None = Field(default=None, description="RSI (14일)")
    is_death_cross: bool | None = Field(default=None, description="데드크로스 여부")
    is_stoch_overbought: bool | None = Field(default=None, description="Stochastic 과매수 여부")
    is_rsi_overbought: bool | None = Field(default=None, description="RSI 과매수 여부")
    sell_phase: str | None = Field(default=None, description="매도 Phase (NONE~PHASE_5)")
    sell_phase_name: str | None = Field(default=None, description="Phase 이름")
    sell_phase_action: str | None = Field(default=None, description="Phase 권장 행동")
    sell_reasons: list[str] | None = Field(default=None, description="매도 근거")

    # 비중축소 분석용 (신규)
    sell_stage: str | None = Field(
        default=None, description="비중축소 단계 (HOLD, REDUCE_1, REDUCE_2, EXIT_ALL)"
    )
    sell_stage_name: str | None = Field(default=None, description="비중축소 단계 이름")
    sell_ratio_min: float | None = Field(default=None, description="최소 매도 비율")
    sell_ratio_max: float | None = Field(default=None, description="최대 매도 비율")

    # 거래량 분석용 (신규)
    volume_ratio: float | None = Field(default=None, description="거래량 비율 (현재/평균)")
    is_volume_spike: bool | None = Field(default=None, description="거래량 급증 여부")
    is_volume_sell_signal: bool | None = Field(default=None, description="거래량+하락 매도 신호")

    # ADX 분석용 (신규)
    adx: float | None = Field(default=None, description="ADX 값")
    plus_di: float | None = Field(default=None, description="+DI 값")
    minus_di: float | None = Field(default=None, description="-DI 값")
    is_strong_uptrend: bool | None = Field(default=None, description="강한 상승 추세 여부")
    overbought_sell_blocked: bool | None = Field(default=None, description="과매수 매도 차단 여부")

    # 과열 보조지표 (신규)
    is_personal_buying_overheated: bool | None = Field(
        default=None, description="개인 수급 과열 여부"
    )
    market_credit_label: str | None = Field(default=None, description="시장 신용 기준 시장")
    is_market_credit_overheated: bool | None = Field(
        default=None, description="시장 신용 과열 여부"
    )

    # 메타데이터
    analyzed_at: datetime = Field(description="분석 시각")
    entry_price: Decimal | None = Field(default=None, gt=0, description="진입가 (수익률 계산용)")
    entry_date: date | None = Field(default=None, description="진입 거래일")
    highest_price: Decimal | None = Field(
        default=None, gt=0, description="보유 중 최고가 (참고 분석 전용)"
    )
    live_exit: LiveExitDTO = Field(
        default_factory=LiveExitDTO, description="실주문 청산 규칙 판정 결과"
    )
    note: str | None = Field(default=None, description="사용자 메모")
    is_active: bool = Field(description="활성 추적 여부")
    candle_count: int | None = Field(default=None, description="분석에 사용된 캔들 수")
    created_at: datetime | None = Field(default=None, description="생성 시각")
    updated_at: datetime | None = Field(default=None, description="수정 시각")


class AnalysisHistoryListDTO(BaseDTO):
    """분석 이력 목록 DTO"""

    items: list[AnalysisHistoryDTO] = Field(description="분석 이력 목록")
    total_count: int = Field(description="전체 개수")


class AnalysisHistoryCreateDTO(BaseDTO):
    """분석 이력 생성 요청 DTO"""

    analysis_type: str = Field(description="분석 유형 (buy/sell)")
    symbol: str = Field(description="종목코드")
    name: str | None = Field(default=None, description="종목명")
    current_price: Decimal = Field(gt=0, description="현재가")

    # 공통 지표
    ma_short: Decimal | None = Field(default=None, description="단기 MA")
    ma_long: Decimal | None = Field(default=None, description="장기 MA")
    ma_gap_ratio: float | None = Field(default=None, description="MA 갭 비율")
    stoch_k: float | None = Field(default=None, description="Stochastic K")
    stoch_d: float | None = Field(default=None, description="Stochastic D")

    # 매수 분석용
    gc_state: str | None = Field(default=None, description="골든크로스 상태")
    is_gc_active: bool | None = Field(default=None, description="골든크로스 활성 여부")

    # 매도 분석용
    rsi: float | None = Field(default=None, description="RSI")
    is_death_cross: bool | None = Field(default=None, description="데드크로스 여부")
    is_stoch_overbought: bool | None = Field(default=None, description="Stochastic 과매수 여부")
    is_rsi_overbought: bool | None = Field(default=None, description="RSI 과매수 여부")
    sell_phase: str | None = Field(default=None, description="매도 Phase (NONE~PHASE_5)")
    sell_reasons: list[str] = Field(default_factory=list, description="매도 근거")

    # 비중축소 분석용 (신규)
    sell_stage: str | None = Field(default=None, description="비중축소 단계")
    sell_ratio_min: float | None = Field(default=None, description="최소 매도 비율")
    sell_ratio_max: float | None = Field(default=None, description="최대 매도 비율")

    # 거래량 분석용 (신규)
    volume_ratio: float | None = Field(default=None, description="거래량 비율")
    is_volume_spike: bool | None = Field(default=None, description="거래량 급증 여부")
    is_volume_sell_signal: bool | None = Field(default=None, description="거래량+하락 매도 신호")

    # ADX 분석용 (신규)
    adx: float | None = Field(default=None, description="ADX 값")
    plus_di: float | None = Field(default=None, description="+DI 값")
    minus_di: float | None = Field(default=None, description="-DI 값")
    is_strong_uptrend: bool | None = Field(default=None, description="강한 상승 추세 여부")
    overbought_sell_blocked: bool | None = Field(default=None, description="과매수 매도 차단 여부")

    # 메타데이터 (analyzed_at은 서버에서 자동 설정)
    entry_price: Decimal | None = Field(default=None, gt=0, description="진입가 (수익률 계산용)")
    entry_date: date | None = Field(default=None, description="진입 거래일")
    highest_price: Decimal | None = Field(default=None, gt=0, description="보유 중 최고가")
    note: str | None = Field(default=None, description="사용자 메모")
    is_active: bool = Field(default=True, description="활성 추적 여부")
    candle_count: int | None = Field(default=None, description="분석에 사용된 캔들 수")


class AnalysisHistoryUpdateDTO(BaseDTO):
    """분석 이력 업데이트 요청 DTO"""

    entry_price: Decimal | None = Field(default=None, gt=0, description="진입가 (수익률 계산용)")
    entry_date: date | None = Field(
        default=None,
        description="진입 거래일. 요청에 null을 명시하면 지운다(미전달이면 유지)",
    )
    highest_price: Decimal | None = Field(default=None, gt=0, description="보유 중 최고가")
    note: str | None = Field(default=None, description="사용자 메모")


class AnalysisHistoryRefreshResultDTO(BaseDTO):
    """분석 이력 갱신 결과 DTO"""

    updated_count: int = Field(description="갱신된 항목 수")
    items: list[AnalysisHistoryDTO] = Field(description="갱신된 분석 이력 목록")
    errors: list[str] = Field(default_factory=list, description="오류 메시지")


class PortfolioCashActionDTO(BaseDTO):
    """포트폴리오 사전 현금화 액션 항목"""

    symbol: str = Field(description="종목코드")
    name: str | None = Field(default=None, description="종목명")
    priority: int = Field(description="우선순위 (1이 가장 높음)")
    action: str = Field(description="권장 행동")
    sell_stage: str = Field(description="매도 단계")
    analysis_status: str = Field(default="READY", description="분석 상태 (READY/INSUFFICIENT_DATA)")
    suggested_sell_ratio: float = Field(description="권장 매도 비중", ge=0.0, le=1.0)
    urgency_score: float = Field(description="긴급도 점수", ge=0.0)
    profit_ratio: float | None = Field(default=None, description="현재 수익률")
    live_exit_triggered: bool = Field(
        default=False,
        description="실주문 청산 규칙 충족 여부(최우선 정렬). 권장 행동·비중은 참고 분석 기준",
    )
    live_exit_reason: str | None = Field(default=None, description="실주문 청산 사유 표시 이름")
    reasons: list[str] = Field(default_factory=list, description="판단 근거")
    note: str | None = Field(default=None, description="보조 메모")


class PortfolioCashPlanDTO(BaseDTO):
    """포트폴리오 사전 현금화 계획 DTO"""

    analyzed_at: datetime = Field(description="계획 산출 시각")
    active_sell_count: int = Field(description="활성 추적 매도 분석 종목 수")
    target_cash_ratio: float = Field(description="목표 현금 비중", ge=0.0, le=1.0)
    current_cash_ratio: float | None = Field(
        default=None, description="현재 현금 비중", ge=0.0, le=1.0
    )
    cash_gap_ratio: float | None = Field(
        default=None, description="목표 대비 부족/초과 현금 비중", ge=-1.0, le=1.0
    )
    market_heat_level: str = Field(description="시장 과열 단계")
    market_risk_score: float = Field(description="포트폴리오 위험 점수", ge=0.0)
    portfolio_action: str = Field(description="포트폴리오 전체 권장 행동")
    summary: list[str] = Field(default_factory=list, description="요약 메시지")
    actions: list[PortfolioCashActionDTO] = Field(
        default_factory=list, description="종목별 권장 액션"
    )
