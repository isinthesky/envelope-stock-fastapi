# -*- coding: utf-8 -*-
"""추적 포지션 청산 판정(live_exit)이 실주문 규칙·입력과 같은지 고정한다.

핵심은 `test_replay_matches_engine_window_reference`다: 엔진이 매일 하는 일(조회 창으로 지표 계산 →
FSM 1스텝 → 최고가·트레일링 갱신)을 그대로 돌린 참조 루프의 모든 매수에 대해, 그 매수를 진입으로
넣은 재생이 같은 날짜·같은 사유로 청산을 내야 한다.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from src.adapters.database.models.strategy_symbol_state import SymbolState
from src.application.common.indicators import TechnicalIndicators
from src.application.domain.strategy import live_exit
from src.application.domain.strategy.dto import (
    GoldenCrossConfigDTO,
    GoldenCrossRiskConfig,
)
from src.application.domain.strategy.live_exit import (
    evaluate_tracked_position,
    evaluate_with_stored_state,
)
from src.application.domain.strategy.state_machine import (
    GoldenCrossStateMachine,
    IndicatorSnapshot,
    Signal,
)

KST = timezone(timedelta(hours=9))


def _config(**risk) -> GoldenCrossConfigDTO:
    """작은 기간 설정: 조회 창 200달력일, 최소 30봉, 창 상한 80봉.

    이 파일은 재생·미평가 보고 동작을 검증하므로 규칙 5개가 모두 켜진 이전 청산 규칙을 쓴다.
    기본 청산 규칙(손절+데드크로스)은 tests/domain/test_exit_peak_stop_only.py 가 고정한다.
    """
    return GoldenCrossConfigDTO(
        ma_config={"short_period": 5, "long_period": 20},
        stochastic_config={"k_period": 5, "d_period": 2},
        risk_config=GoldenCrossRiskConfig.legacy_exit_rules(**risk),
        lookback_days=200,
    )


def _candles(closes: list[float], start: date = date(2024, 1, 1)) -> pd.DataFrame:
    days = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame(
        {
            "timestamp": [datetime(d.year, d.month, d.day, tzinfo=timezone.utc) for d in days],
            "open": closes,
            "high": [c * 1.01 for c in closes],
            "low": [c * 0.99 for c in closes],
            "close": closes,
            "volume": [1000] * len(closes),
        }
    )


def _after(df: pd.DataFrame, days: int = 1) -> datetime:
    last = pd.Timestamp(df["timestamp"].iloc[-1]).to_pydatetime()
    return (last + timedelta(days=days)).replace(hour=12, tzinfo=KST)


def _day(df: pd.DataFrame, idx: int) -> date:
    return pd.Timestamp(df["timestamp"].iloc[idx]).date()


RISING = [100.0 + i for i in range(60)]  # 꾸준한 상승(단기 MA > 장기 MA)


# ==================== 판정 함수 단일화 ====================


def test_evaluate_exit_is_the_in_position_branch_of_process() -> None:
    sm = GoldenCrossStateMachine(GoldenCrossConfigDTO())
    snap = IndicatorSnapshot(
        timestamp=datetime(2024, 3, 4),
        close=Decimal("121"),
        ma_short=Decimal("110"),
        ma_long=Decimal("100"),
        stoch_k=60.0,
        stoch_d=55.0,
    )
    kwargs = dict(
        entry_price=Decimal("100"),
        entry_date=datetime(2024, 2, 1),
        highest_price=Decimal("118"),
        trailing_stop_activated=True,
    )
    assert sm.evaluate_exit(snap, **kwargs) == sm.process(
        current=snap, prev=snap, current_state=SymbolState.IN_POSITION, **kwargs
    )


# ==================== 엔진 조회 창 참조 루프와의 패리티 ====================


def _engine_reference(df: pd.DataFrame, config: GoldenCrossConfigDTO):
    """엔진이 매 거래일 1회 실행된다고 보고 그대로 재현한다(매수·매도 전체 FSM)."""
    sm = GoldenCrossStateMachine(config)
    fetch_days = max(config.lookback_days, int((config.ma_config.long_period + 20) * 1.6))
    min_candles = config.ma_config.long_period + 10
    days = [pd.Timestamp(t).date() for t in df["timestamp"]]
    state: dict | None = None
    trades: list[dict] = []
    for i, day in enumerate(days):
        mask = [(d >= day - timedelta(days=fetch_days)) and (d <= day) for d in days]
        win = df[mask].tail(min_candles + 50).reset_index(drop=True)
        in_pos = state is not None and state["state"] == SymbolState.IN_POSITION.value
        if len(win) < min_candles:
            if in_pos:
                close = Decimal(str(win["close"].iloc[-1]))
                tr = sm.process_price_stop(
                    current_price=close,
                    entry_price=state["entry_price"],
                    highest_price=state["highest"],
                )
                if tr is not None:
                    trades[-1].update(sell_day=day, reason=tr.reason)
                    state = None
                else:
                    state["highest"] = max(
                        v for v in (close, state["entry_price"], state["highest"]) if v is not None
                    )
            continue
        prepared = TechnicalIndicators.prepare_golden_cross_indicators(
            win,
            short_ma_period=config.ma_config.short_period,
            long_ma_period=config.ma_config.long_period,
            stoch_k_period=config.stochastic_config.k_period,
            stoch_d_period=config.stochastic_config.d_period,
        )
        cur = live_exit._snapshot(prepared.iloc[-1])
        prev = live_exit._snapshot(prepared.iloc[-2])
        if state is None:
            state = {
                "state": sm.get_initial_state(cur).value,
                "entry_price": None,
                "entry_date": None,
                "highest": None,
                "trailing": False,
                "gc_date": None,
                "pullback_date": None,
            }
        tr = sm.process(
            current=cur,
            prev=prev,
            current_state=SymbolState(state["state"]),
            gc_date=state["gc_date"],
            pullback_date=state["pullback_date"],
            entry_price=state["entry_price"],
            entry_date=state["entry_date"],
            highest_price=state["highest"],
            trailing_stop_activated=state["trailing"],
        )
        if state["state"] == SymbolState.IN_POSITION.value:
            if state["highest"] is None or cur.close > state["highest"]:
                state["highest"] = cur.close
            if state["entry_price"]:
                pnl = float((cur.close - state["entry_price"]) / state["entry_price"])
                if pnl >= config.risk_config.trailing_stop_activation:
                    state["trailing"] = True
        if tr.signal == Signal.BUY:
            trades.append(
                {"buy_day": day, "buy_price": cur.close, "sell_day": None, "reason": None}
            )
            state.update(
                state=tr.new_state.value,
                entry_price=cur.close,
                entry_date=cur.timestamp,
                highest=None,
                trailing=False,
                gc_date=None,
                pullback_date=None,
            )
        elif tr.signal == Signal.SELL:
            trades[-1].update(sell_day=day, reason=tr.reason)
            state.update(
                state=SymbolState.WAITING_FOR_GC.value,
                entry_price=None,
                entry_date=None,
                highest=None,
                trailing=False,
                gc_date=None,
                pullback_date=None,
            )
        else:
            state.update(
                state=tr.new_state.value, gc_date=tr.gc_date, pullback_date=tr.pullback_date
            )
    return trades


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_replay_matches_engine_window_reference(seed: int) -> None:
    rng = np.random.default_rng(seed)
    # 추세 구간이 번갈아 나오는 가격 경로(매수·매도가 여러 번 나오게)
    drift = np.repeat(rng.choice([-0.004, 0.006, 0.001], size=30), 30)
    closes = (100 * np.exp(np.cumsum(drift + rng.normal(0, 0.012, drift.size)))).round(0).tolist()
    df = _candles(closes, start=date(2021, 1, 4))
    config = _config()
    trades = _engine_reference(df, config)
    assert len(trades) >= 3, "참조 루프가 매수를 충분히 만들어야 패리티가 의미 있다"

    now = _after(df)
    for trade in trades:
        result = evaluate_tracked_position(
            config,
            df,
            entry_price=trade["buy_price"],
            entry_date=trade["buy_day"],
            now=now,
        )
        assert result.mode == "replay"
        assert result.triggered is (trade["sell_day"] is not None), trade
        assert result.trigger_date == trade["sell_day"], trade
        assert result.reason == trade["reason"], trade


# ==================== 규칙별 발동 ====================


def test_take_profit_triggers_on_first_bar_reaching_the_ratio() -> None:
    df = _candles(RISING + [200.0])
    result = evaluate_tracked_position(
        _config(), df, entry_price=159.0, entry_date=_day(df, 59), now=_after(df)
    )
    assert (result.triggered, result.reason) == (True, "take_profit")
    assert result.trigger_date == _day(df, 60)
    assert result.status == "evaluated"


def test_stop_loss_is_peak_drawdown_and_wins_over_dead_cross() -> None:
    df = _candles(RISING + [130.0])  # 159 → 130: 최고가(진입가) 대비 -18%
    result = evaluate_tracked_position(
        _config(), df, entry_price=159.0, entry_date=_day(df, 59), now=_after(df)
    )
    assert (result.triggered, result.reason) == (True, "stop_loss")


def test_equal_moving_averages_count_as_dead_cross() -> None:
    df = _candles([100.0] * 60)  # 단기 MA == 장기 MA → `not short > long`
    result = evaluate_tracked_position(
        _config(), df, entry_price=100.0, entry_date=_day(df, 40), now=_after(df)
    )
    assert (result.triggered, result.reason) == (True, "dead_cross")
    assert result.trigger_date == _day(df, 41)


def test_trailing_stop_uses_replayed_peak_and_activation() -> None:
    closes = RISING + [163.0, 172.0, 185.0, 171.0]  # 진입 159 → +16% 활성 → 고점 185 대비 -7.6%
    df = _candles(closes)
    result = evaluate_tracked_position(
        _config(use_take_profit=False),
        df,
        entry_price=159.0,
        entry_date=_day(df, 59),
        now=_after(df),
    )
    assert (result.triggered, result.reason) == (True, "trailing_stop")
    assert result.trigger_date == _day(df, 63)


def test_trailing_stop_does_not_fire_without_activation() -> None:
    closes = RISING + [163.0, 172.0, 176.0, 163.0]  # 최고 수익 +10.7% → 미활성, 고점 대비 -7.4%
    df = _candles(closes)
    result = evaluate_tracked_position(
        _config(use_take_profit=False),
        df,
        entry_price=159.0,
        entry_date=_day(df, 59),
        now=_after(df),
    )
    assert result.triggered is False
    assert result.status == "evaluated"
    assert result.unevaluated == ()


def test_max_hold_counts_calendar_days_from_entry_date() -> None:
    closes = [100.0 + i * 0.5 for i in range(120)]  # 완만한 상승: 익절·트레일링 없이 보유
    df = _candles(closes)
    entry_idx = 60
    result = evaluate_tracked_position(
        _config(max_hold_days=20),
        df,
        entry_price=closes[entry_idx],
        entry_date=_day(df, entry_idx),
        now=_after(df),
    )
    assert (result.triggered, result.reason) == (True, "max_hold")
    assert (result.trigger_date - _day(df, entry_idx)).days >= 20
    earlier = [
        d for d in (pd.Timestamp(t).date() for t in df["timestamp"]) if d > _day(df, entry_idx)
    ]
    first_due = next(d for d in earlier if (d - _day(df, entry_idx)).days >= 20)
    assert result.trigger_date == first_due


def test_entry_day_itself_is_not_evaluated() -> None:
    df = _candles([100.0] * 60)  # 매일 데드크로스 조건
    result = evaluate_tracked_position(
        _config(), df, entry_price=100.0, entry_date=_day(df, 59), now=_after(df)
    )
    assert result.triggered is False
    assert result.note == "진입 이후 확정 일봉 없음"


# ==================== 가격 전용 경로(봉 부족) ====================


def test_short_history_evaluates_price_stop_only() -> None:
    closes = [100.0 + i for i in range(20)] + [100.0, 100.0, 100.0]  # 23봉 < 최소 30봉
    df = _candles(closes)
    # 진입 119 → 100: 고점 대비 -16% → 가격 손절은 봉이 부족해도 평가된다
    stopped = evaluate_tracked_position(
        _config(), df, entry_price=119.0, entry_date=_day(df, 19), now=_after(df)
    )
    assert (stopped.triggered, stopped.reason) == (True, "stop_loss")
    # 진입 101 → 100: 손절 아님. 단기<장기 MA여도 데드크로스는 평가되지 않는다(엔진 가격 전용 경로)
    held = evaluate_tracked_position(
        _config(), df, entry_price=101.0, entry_date=_day(df, 19), now=_after(df)
    )
    assert held.triggered is False


def test_price_only_bars_do_not_activate_trailing() -> None:
    """봉 부족 구간에서 +16%를 찍어도 트레일링은 켜지지 않는다(엔진은 최고가만 올린다)."""
    config = _config(use_take_profit=False)
    df = live_exit.confirmed_candles(
        _candles([100.0 + i for i in range(20)] + [140.0]), datetime(2024, 6, 3, tzinfo=KST)
    )
    pos = live_exit._Position(Decimal("119"), datetime(2024, 1, 26))

    reason, price_only = live_exit._step(GoldenCrossStateMachine(config), config, df, 20, pos)

    assert (reason, price_only) == (None, True)
    assert pos.highest == Decimal("140.0")
    assert pos.trailing is False


# ==================== 봉 선택·신선도 ====================


def test_provisional_today_bar_is_excluded() -> None:
    df = _candles(RISING + [200.0])
    last_day = _day(df, 60)
    intraday = datetime(last_day.year, last_day.month, last_day.day, 10, 0, tzinfo=KST)
    result = evaluate_tracked_position(
        _config(), df, entry_price=159.0, entry_date=_day(df, 58), now=intraday
    )
    assert result.bar_date == _day(df, 59)  # 당일 잠정 봉(200)은 쓰지 않는다
    assert result.triggered is False

    after_close = intraday.replace(hour=15, minute=31)
    confirmed = evaluate_tracked_position(
        _config(), df, entry_price=159.0, entry_date=_day(df, 58), now=after_close
    )
    assert confirmed.bar_date == last_day
    assert confirmed.reason == "take_profit"


def test_old_last_bar_is_reported_as_stale() -> None:
    df = _candles(RISING + [161.0])
    result = evaluate_tracked_position(
        _config(), df, entry_price=159.0, entry_date=_day(df, 59), now=_after(df, days=10)
    )
    assert result.status == "stale"


def test_missing_candles_or_history_is_unavailable() -> None:
    now = datetime(2024, 6, 3, 12, tzinfo=KST)
    empty = evaluate_tracked_position(
        _config(), None, entry_price=100.0, entry_date=date(2024, 5, 1), now=now
    )
    assert empty.status == "unavailable"

    df = _candles(RISING)
    too_old = evaluate_tracked_position(
        _config(), df, entry_price=100.0, entry_date=date(2023, 6, 1), now=_after(df)
    )
    assert too_old.status == "unavailable"
    assert "이력 부족" in too_old.note


# ==================== 진입 정보가 부족할 때 ====================


def test_entry_price_only_reports_rules_that_need_history() -> None:
    df = _candles(RISING + [161.0])
    result = evaluate_tracked_position(
        _config(), df, entry_price=159.0, entry_date=None, now=_after(df)
    )
    assert result.mode == "latest_only"
    assert result.status == "partial"
    assert result.unevaluated == ("stop_loss(진입 후 고점 이력 없음)", "trailing_stop", "max_hold")


def test_entry_date_only_still_evaluates_max_hold_and_dead_cross() -> None:
    closes = [100.0 + i * 0.5 for i in range(120)]
    df = _candles(closes)
    result = evaluate_tracked_position(
        _config(max_hold_days=20), df, entry_price=None, entry_date=_day(df, 60), now=_after(df)
    )
    assert (result.triggered, result.reason) == (True, "max_hold")

    fresh = evaluate_tracked_position(
        _config(), df, entry_price=None, entry_date=_day(df, 115), now=_after(df)
    )
    assert fresh.status == "partial"
    assert fresh.unevaluated == ("stop_loss", "take_profit", "trailing_stop")


def test_no_entry_info_evaluates_dead_cross_only() -> None:
    flat = _candles([100.0] * 60)
    dead = evaluate_tracked_position(
        _config(), flat, entry_price=None, entry_date=None, now=_after(flat)
    )
    assert (dead.triggered, dead.reason) == (True, "dead_cross")

    rising = _candles(RISING)
    held = evaluate_tracked_position(
        _config(), rising, entry_price=None, entry_date=None, now=_after(rising)
    )
    assert held.status == "partial"
    assert held.unevaluated == ("stop_loss", "take_profit", "trailing_stop", "max_hold")


def test_disabled_rules_are_not_reported_as_unevaluated() -> None:
    df = _candles(RISING)
    result = evaluate_tracked_position(
        _config(use_stop_loss=False, use_take_profit=False, use_trailing_stop=False),
        df,
        entry_price=None,
        entry_date=None,
        now=_after(df),
    )
    assert result.unevaluated == ("max_hold",)


# ==================== 전략 저장 상태 경로 ====================


def test_stored_state_accepts_timezone_aware_entry_date() -> None:
    df = _candles(RISING + [163.0, 172.0, 185.0, 171.0])
    result = evaluate_with_stored_state(
        _config(use_take_profit=False),
        df,
        in_position=True,
        entry_price=Decimal("159"),
        entry_date=datetime(2024, 3, 22, tzinfo=timezone.utc),
        highest_price=Decimal("185"),
        trailing_stop_activated=True,
        now=_after(df),
        config_source="strategy:1",
    )
    assert (result.triggered, result.reason) == (True, "trailing_stop")
    assert (result.mode, result.config_source) == ("stored_state", "strategy:1")


def test_stored_state_respects_the_persisted_flag() -> None:
    """최고가만 보고 트레일링을 켜지 않는다: 저장 플래그가 False면 HOLD."""
    df = _candles(RISING + [163.0, 172.0, 176.0, 163.0])
    result = evaluate_with_stored_state(
        _config(use_take_profit=False),
        df,
        in_position=True,
        entry_price=Decimal("159"),
        entry_date=datetime(2024, 3, 22),
        highest_price=Decimal("176"),
        trailing_stop_activated=False,
        now=_after(df),
        config_source="strategy:1",
    )
    assert result.triggered is False


def test_stored_state_requires_a_held_position_and_a_bar_after_entry() -> None:
    df = _candles([100.0] * 60)
    common = dict(
        entry_price=Decimal("100"),
        highest_price=Decimal("100"),
        trailing_stop_activated=False,
        now=_after(df),
        config_source="strategy:1",
    )
    not_held = evaluate_with_stored_state(
        _config(), df, in_position=False, entry_date=datetime(2024, 1, 2), **common
    )
    assert not_held.status == "unavailable"

    entry_today = pd.Timestamp(df["timestamp"].iloc[-1]).to_pydatetime()
    same_day = evaluate_with_stored_state(
        _config(), df, in_position=True, entry_date=entry_today, **common
    )
    assert same_day.triggered is False  # 진입 이전·당일 봉의 데드크로스를 청산으로 내지 않는다
