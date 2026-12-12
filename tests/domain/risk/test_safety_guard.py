# -*- coding: utf-8 -*-
"""Safety Guard 유닛 테스트

SafetyGuard는 실주문 엔진이 실제로 입력을 채우는 두 가드만 가진다(2026-11-10 정리):
신규 매수 횟수(`record_entry`)와 시장 급락(`update_market_change`).
"""

from datetime import date, timedelta

import pytest

from src.application.domain.risk import dto as risk_dto
from src.application.domain.risk.dto import RiskLimitConfigDTO, SafetyGuardConfigDTO
from src.application.domain.risk.safety_guard import SafetyGuard, TradingBlockReason


class TestSafetyGuard:
    """SafetyGuard 테스트"""

    @pytest.fixture
    def safety_guard(self):
        return SafetyGuard(
            SafetyGuardConfigDTO(
                risk_limits=RiskLimitConfigDTO(max_daily_trades=3, market_crash_threshold=-0.02)
            )
        )

    def test_can_trade_initial(self, safety_guard):
        """초기 상태 - 거래 가능"""
        can_trade, reason, message = safety_guard.can_trade()

        assert can_trade is True
        assert reason is None
        assert message is None

    def test_default_limits_are_three_entries_and_two_percent_crash(self):
        limits = SafetyGuard().config.risk_limits

        assert limits.max_daily_trades == 3
        assert limits.market_crash_threshold == -0.02

    def test_max_daily_trades_block(self, safety_guard):
        """신규 매수 3건 접수 뒤에는 추가 매수를 막는다."""
        for i in range(2):
            safety_guard.record_entry(f"TEST{i:02d}")
        assert safety_guard.can_trade()[0] is True

        safety_guard.record_entry("TEST02")
        can_trade, reason, message = safety_guard.can_trade()

        assert can_trade is False
        assert reason == TradingBlockReason.MAX_TRADES_REACHED
        assert "3/3" in message

    def test_market_crash_block(self, safety_guard):
        """시장 급락 차단"""
        safety_guard.update_market_change(-0.025)  # -2.5%

        can_trade, reason, message = safety_guard.can_trade()

        assert can_trade is False
        assert reason == TradingBlockReason.MARKET_CRASH

    def test_market_crash_threshold_is_inclusive(self, safety_guard):
        safety_guard.update_market_change(-0.02)
        assert safety_guard.can_trade()[0] is False

        safety_guard.update_market_change(-0.0199)
        assert safety_guard.can_trade()[0] is True

    def test_trade_count_reason_wins_when_both_guards_apply(self, safety_guard):
        """판정 순서(횟수 → 급락)는 차단 사유 기록에 영향을 주므로 고정한다."""
        safety_guard.update_market_change(-0.05)
        for i in range(3):
            safety_guard.record_entry(f"TEST{i:02d}")

        assert safety_guard.can_trade()[1] == TradingBlockReason.MAX_TRADES_REACHED

    def test_risk_reducing_sell_bypasses_every_guard(self, safety_guard):
        """가드는 포지션 청산을 막아 위험을 키우면 안 된다."""
        safety_guard.update_market_change(-0.05)
        for i in range(3):
            safety_guard.record_entry(f"TEST{i:02d}")

        can_trade, reason, message = safety_guard.can_trade(is_risk_reducing=True)

        assert can_trade is True
        assert reason is None
        assert message is None

    def test_disabled_guards_do_not_block(self):
        guard = SafetyGuard(
            SafetyGuardConfigDTO(enable_trade_count_guard=False, enable_market_crash_guard=False)
        )
        guard.update_market_change(-0.05)
        for i in range(5):
            guard.record_entry(f"TEST{i:02d}")

        assert guard.can_trade()[0] is True

    def test_entries_reset_when_the_date_changes(self, safety_guard):
        for i in range(3):
            safety_guard.record_entry(f"TEST{i:02d}")
        safety_guard._entries_date = date.today() - timedelta(days=1)

        assert safety_guard.can_trade()[0] is True

    def test_reset_daily_stats(self, safety_guard):
        for i in range(3):
            safety_guard.record_entry(f"TEST{i:02d}")

        safety_guard.reset_daily_stats()

        assert safety_guard.can_trade()[0] is True

    def test_get_status(self, safety_guard):
        """상태 조회"""
        safety_guard.record_entry("TEST01")
        status = safety_guard.get_status()

        assert status["can_trade"] is True
        assert status["entries"] == 1
        assert status["limits"] == {"max_daily_trades": 3, "market_crash_threshold": -0.02}

    def test_removed_limits_stay_removed(self):
        """발동한 적 없는 한도(손실·연속 손실·쿨다운·자체 보유 수·비중)를 되살리지 않는다.

        최대 보유 수·종목당 비중의 정본은 전략 config(position.*)다. 여기에 다시 추가하면
        같은 규칙이 두 곳에 생긴다(docs/trading-rules.md §8).
        """
        assert not hasattr(risk_dto, "PositionSizingConfigDTO")
        assert set(RiskLimitConfigDTO.model_fields) == {
            "max_daily_trades",
            "market_crash_threshold",
        }
        assert {reason.value for reason in TradingBlockReason} == {
            "max_trades_reached",
            "market_crash",
        }
