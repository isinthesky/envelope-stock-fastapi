# -*- coding: utf-8 -*-
"""Risk/SafetyGuard DTOs

실주문 엔진이 실제로 입력을 채우는 한도만 둔다(2026-11-10 정리).
일·주·월 손실, 연속 손실, 쿨다운, 자체 최대 보유 수, 투자 비중·사이징 한도는 엔진이 입력을
채우지 않아 한 번도 발동하지 않았으므로 제거했다. 최대 보유 수와 종목당 비중의 정본은
전략 config(`position.max_position_count`, `position.allocation_ratio`)다.
"""

from pydantic import Field

from src.application.common.dto import BaseDTO


class RiskLimitConfigDTO(BaseDTO):
    """신규 매수 차단 한도 DTO"""

    max_daily_trades: int = Field(
        default=3,
        description=(
            "엔진 실행 1회당 신규 매수 접수 상한. SafetyGuard는 실행마다 새로 만들어지므로 "
            "정규 스케줄(평일 1회)에서는 일 상한과 같고, 같은 날 수동 재실행은 다시 0부터 센다"
        ),
        ge=1,
        le=10,
    )
    market_crash_threshold: float = Field(
        default=-0.02, description="시장 급락 임계 (벤치 당일 수익률 -2%)", ge=-0.1, le=0.0
    )


class SafetyGuardConfigDTO(BaseDTO):
    """안전장치 설정 DTO"""

    risk_limits: RiskLimitConfigDTO = Field(default_factory=RiskLimitConfigDTO)

    enable_trade_count_guard: bool = Field(default=True, description="신규 매수 횟수 가드")
    enable_market_crash_guard: bool = Field(default=True, description="시장 급락 가드")
