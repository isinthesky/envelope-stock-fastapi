# -*- coding: utf-8 -*-
"""Safety Guard - 실주문 신규 매수 차단 가드

GoldenCross 엔진이 매수 주문 직전에 호출한다. 작동하는 가드는 두 개다.
- 신규 매수 횟수: 실행 1회당 `max_daily_trades`건(엔진이 매수 접수마다 `record_entry` 호출)
- 시장 급락: 벤치 당일 수익률이 `market_crash_threshold` 이하(엔진이 `update_market_change`로 입력)

매도(위험 축소)는 어떤 가드로도 막지 않는다. 실주문 전체 중단은 마스터 킬스위치가 담당한다.
최대 보유 수·종목당 비중은 이 모듈이 아니라 전략 config를 엔진이 직접 적용한다.
규칙 색인: docs/trading-rules.md
"""

from datetime import date
from enum import Enum

from src.application.domain.risk.dto import RiskLimitConfigDTO, SafetyGuardConfigDTO


class TradingBlockReason(str, Enum):
    """거래 차단 사유"""

    MAX_TRADES_REACHED = "max_trades_reached"
    MARKET_CRASH = "market_crash"


class SafetyGuard:
    """신규 매수 차단 가드(엔진 실행마다 새로 만든다)"""

    def __init__(self, config: SafetyGuardConfigDTO | None = None):
        self.config = config or SafetyGuardConfigDTO()
        self.market_change: float = 0.0
        self._entries_date: date = date.today()
        self._entries: int = 0

    def can_trade(
        self, *, is_risk_reducing: bool = False
    ) -> tuple[bool, TradingBlockReason | None, str | None]:
        """거래 허용 여부를 반환한다.

        보유 포지션을 줄이는 SELL은 막지 않는다. 가드는 신규 위험 노출을 제한하기 위한 것이며,
        청산을 차단하면 오히려 계좌 위험이 커지기 때문이다.
        """
        if is_risk_reducing:
            return (True, None, None)

        limits: RiskLimitConfigDTO = self.config.risk_limits
        entries = self._entries_today()

        # 판정 순서(횟수 → 급락)는 차단 사유 기록에 영향을 주므로 바꾸지 않는다.
        if self.config.enable_trade_count_guard:
            if entries >= limits.max_daily_trades:
                return (
                    False,
                    TradingBlockReason.MAX_TRADES_REACHED,
                    f"일일 거래 횟수 한도 도달 ({entries}/{limits.max_daily_trades})",
                )

        if self.config.enable_market_crash_guard:
            if self.market_change <= limits.market_crash_threshold:
                return (
                    False,
                    TradingBlockReason.MARKET_CRASH,
                    f"시장 급락 ({self.market_change:.2%} <= {limits.market_crash_threshold:.2%})",
                )

        return (True, None, None)

    def _entries_today(self) -> int:
        if self._entries_date != date.today():
            self._entries_date = date.today()
            self._entries = 0
        return self._entries

    def update_market_change(self, market_change: float) -> None:
        self.market_change = market_change

    def record_entry(self, symbol: str) -> None:
        """신규 매수 접수 1건을 반영한다.

        2026-11-07 백테스트 재현에서 이 상한(3건)과 시장 급락 가드가 성과 개선의 전부였다
        (reports/entry_guard_eval_20261107.json).
        """
        _ = symbol
        self._entries = self._entries_today() + 1

    def get_status(self) -> dict[str, object]:
        can_trade, reason, message = self.can_trade()
        return {
            "can_trade": can_trade,
            "block_reason": reason.value if reason else None,
            "message": message,
            "entries": self._entries_today(),
            "market_change": self.market_change,
            "limits": {
                "max_daily_trades": self.config.risk_limits.max_daily_trades,
                "market_crash_threshold": self.config.risk_limits.market_crash_threshold,
            },
        }

    def reset_daily_stats(self) -> None:
        self._entries_date = date.today()
        self._entries = 0
