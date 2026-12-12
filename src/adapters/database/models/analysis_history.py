# -*- coding: utf-8 -*-
"""
Analysis History Model - 분석 결과 이력 모델

매수/매도 전략 분석 결과를 저장하고 추적합니다.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.adapters.database.connection import Base
from src.adapters.database.models.base import BaseModel


class AnalysisType(str, Enum):
    """분석 유형"""

    BUY = "buy"  # 매수 분석 (골든크로스)
    SELL = "sell"  # 매도 분석


class AnalysisHistoryModel(Base, BaseModel):
    """
    분석 결과 이력 모델

    매수/매도 전략의 분석 결과를 저장하고 추적합니다.
    """

    __tablename__ = "analysis_history"

    # ==================== Primary Key ====================
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    # ==================== 기본 정보 ====================
    analysis_type: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="분석 유형 (buy/sell)"
    )

    symbol: Mapped[str] = mapped_column(String(20), nullable=False, index=True, comment="종목코드")

    name: Mapped[str | None] = mapped_column(String(100), nullable=True, comment="종목명")

    # ==================== 가격 정보 ====================
    current_price: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False, comment="현재가")

    # ==================== 공통 지표 ====================
    ma_short: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True, comment="단기 MA (40일)"
    )

    ma_long: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True, comment="장기 MA (160일)"
    )

    ma_gap_ratio: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 4), nullable=True, comment="MA 갭 비율 (%)"
    )

    stoch_k: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 4), nullable=True, comment="Stochastic K"
    )

    stoch_d: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 4), nullable=True, comment="Stochastic D"
    )

    # ==================== 매수 분석용 (골든크로스) ====================
    gc_state: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
        comment="골든크로스 상태 (NOT_GC, GC_ACTIVE, WAITING_FOR_PULLBACK, READY_TO_BUY)",
    )

    is_gc_active: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="골든크로스 활성 여부"
    )

    # ==================== 매도 분석용 ====================
    rsi: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True, comment="RSI (14일)")

    is_death_cross: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="데드크로스 여부 (단기 MA < 장기 MA)"
    )

    is_stoch_overbought: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="Stochastic 과매수 여부"
    )

    is_rsi_overbought: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="RSI 과매수 여부"
    )

    sell_phase: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="매도 Phase (NONE, PHASE_1~5)"
    )

    sell_stage: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="최종 매도 Stage"
    )

    sell_ratio_min: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 4), nullable=True, comment="최종 최소 권장 매도 비율"
    )

    sell_ratio_max: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 4), nullable=True, comment="최종 최대 권장 매도 비율"
    )

    sell_reasons: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="매도 근거 (JSON array)"
    )

    # ==================== 메타데이터 ====================
    analyzed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="분석 시각"
    )

    entry_price: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True, comment="진입가 (수익률 계산용)"
    )

    highest_price: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True, comment="보유 중 최고가 (고점 대비 손절 계산용)"
    )

    # ==================== 실주문 청산 판정 (strategy/live_exit.py) ====================
    # 최고가·트레일링 상태는 저장하지 않는다. 진입일부터 확정 봉을 재생해 매번 구한다.
    entry_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="진입 거래일 (실주문 청산 규칙 재생 시작점)"
    )
    live_exit_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="실주문 청산 판정 상태"
    )
    live_exit_triggered: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="실주문 청산 조건 충족 여부"
    )
    live_exit_reason: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="실주문 청산 사유"
    )
    live_exit_trigger_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="청산 조건이 처음 충족된 확정 봉 날짜"
    )
    live_exit_bar_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="판정에 쓴 마지막 확정 봉 날짜"
    )
    live_exit_bar_close: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True, comment="판정에 쓴 마지막 확정 봉 종가"
    )
    live_exit_unevaluated: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="평가하지 못한 규칙 (JSON 배열)"
    )
    live_exit_config_source: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="판정에 쓴 전략 설정 출처"
    )
    live_exit_mode: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="판정 방식 (replay/latest_only/stored_state)"
    )
    live_exit_note: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="판정 부가 설명"
    )
    live_exit_evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="실주문 청산 판정 시각"
    )

    note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="사용자 메모")

    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, comment="활성 추적 여부"
    )

    candle_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="분석에 사용된 캔들 수"
    )

    # ==================== Indexes ====================
    __table_args__ = (
        Index("ix_analysis_history_type_symbol", "analysis_type", "symbol"),
        Index("ix_analysis_history_analyzed_at", "analyzed_at"),
        Index("ix_analysis_history_is_active", "is_active"),
        Index("ix_analysis_history_type_active", "analysis_type", "is_active"),
    )

    # ==================== Properties ====================

    @property
    def is_buy_analysis(self) -> bool:
        """매수 분석 여부"""
        return self.analysis_type == AnalysisType.BUY.value

    @property
    def is_sell_analysis(self) -> bool:
        """매도 분석 여부"""
        return self.analysis_type == AnalysisType.SELL.value
