# -*- coding: utf-8 -*-
"""Live Exit - 추적 포지션에 실주문 청산 규칙을 적용하는 순수 로직

매도 알림·추적 목록이 실주문(`GoldenCrossStateMachine`)과 **같은 청산 규칙**으로 판정하도록
하는 모듈이다. 판정 로직은 여기 없다 — `GoldenCrossStateMachine.evaluate_exit` /
`process_price_stop`을 호출만 한다. 이 모듈이 맡는 것은 "실주문 엔진이 그 규칙에 넣는 입력을
추적 포지션에 대해 똑같이 만드는 일"이다.

엔진 입력 재현(근거: `golden_cross_engine._process_symbol`, `ohlcv_data_loader`):
- 조회 창: 평가일 기준 `max(lookback_days, (long+20)*1.6)` 달력일, 그 안의 최근
  `min_candles + 50`봉(로더 캐시 경로의 반환 상한). `min_candles = long + 10`.
- 창의 봉 수가 `min_candles` 미만이면 가격 손절만 평가(엔진의 가격 전용 경로).
- 지표는 **그 창만으로** 계산한다(전체 이력으로 계산하면 이동평균의 부동소수 오차가 달라
  MA 동률 경계에서 판정이 갈릴 수 있다).
- 판정은 갱신 전의 최고가·트레일링 플래그로 하고, 그 뒤에 갱신한다.

추적 포지션은 최고가·트레일링 플래그를 저장하지 않는다. 진입일 다음 확정 봉부터 매일 위 순서로
재생해 구한다(= 현재 설정과 현재 확보한 확정 봉으로 매일 평가했다고 가정한 재생).

DB/FastAPI/KIS 의존 없음. 규칙 색인: docs/trading-rules.md
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pandas as pd

from src.application.common.indicators import TechnicalIndicators
from src.application.common.trading_calendar import is_provisional_daily_bar
from src.application.domain.strategy.dto import GoldenCrossConfigDTO
from src.application.domain.strategy.state_machine import (
    GoldenCrossStateMachine,
    IndicatorSnapshot,
    Signal,
)

# 로더 캐시 경로가 돌려주는 봉 수 상한(min_candles + 50)과 같은 값.
LIVE_WINDOW_EXTRA_BARS = 50
# 마지막 확정 봉이 이보다 오래되면 정상 판정으로 취급하지 않는다(market_regime.MAX_BENCH_AGE와 동일).
MAX_BAR_AGE = timedelta(days=7)

STATUS_EVALUATED = "evaluated"
STATUS_PARTIAL = "partial"
STATUS_STALE = "stale"
STATUS_UNAVAILABLE = "unavailable"

MODE_REPLAY = "replay"
MODE_LATEST_ONLY = "latest_only"
MODE_STORED_STATE = "stored_state"

CONFIG_SOURCE_DEFAULT = "default"

RULE_STOP_LOSS = "stop_loss"
RULE_DEAD_CROSS = "dead_cross"
RULE_TAKE_PROFIT = "take_profit"
RULE_TRAILING_STOP = "trailing_stop"
RULE_MAX_HOLD = "max_hold"


@dataclass(frozen=True, slots=True)
class LiveExitResult:
    """실주문 청산 규칙 판정 결과."""

    status: str
    triggered: bool = False
    reason: str | None = None
    trigger_date: date | None = None  # 재생 중 처음 청산 조건이 충족된 확정 봉 날짜
    bar_date: date | None = None  # 판정에 쓴 마지막 확정 봉 날짜
    bar_close: Decimal | None = None
    unevaluated: tuple[str, ...] = ()
    config_source: str = CONFIG_SOURCE_DEFAULT
    mode: str = MODE_REPLAY
    note: str | None = None


def unavailable(note: str, *, config_source: str = CONFIG_SOURCE_DEFAULT) -> LiveExitResult:
    return LiveExitResult(status=STATUS_UNAVAILABLE, config_source=config_source, note=note)


# ==================== 봉 전처리 ====================


def _to_utc_naive(value: Any) -> datetime:
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts.to_pydatetime()


def normalize_day(value: Any) -> date:
    """날짜/시각 입력을 거래일(date)로 정규화한다. aware 값은 UTC 기준 날짜(일봉 라벨 관례)."""
    if isinstance(value, datetime):
        return _to_utc_naive(value).date()
    if isinstance(value, date):
        return value
    return _to_utc_naive(value).date()


def confirmed_candles(candles: pd.DataFrame | None, now: datetime) -> pd.DataFrame:
    """정렬·중복 제거 후 확정 봉만 남긴다. timestamp는 UTC naive, `day` 컬럼을 추가한다.

    로더는 캐시가 낡으면 API에서 받은 당일(잠정) 봉을 메모리로 섞어 돌려줄 수 있으므로,
    마지막 봉이 당일이고 아직 확정 전이면 지표 계산 전에 제거한다. 미래 날짜 봉도 제거한다.
    """
    if candles is None or len(candles) == 0:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "day"])
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    df = candles.copy()
    df["timestamp"] = [_to_utc_naive(ts) for ts in df["timestamp"]]
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last")
    df["day"] = [ts.date() for ts in df["timestamp"]]
    today_kst = now.astimezone(timezone(timedelta(hours=9))).date()
    keep = [
        day <= today_kst and not is_provisional_daily_bar(ts, now)
        for ts, day in zip(df["timestamp"], df["day"])
    ]
    return df[keep].reset_index(drop=True)


def _engine_window(config: GoldenCrossConfigDTO) -> tuple[int, int]:
    long_period = config.ma_config.long_period
    fetch_days = max(config.lookback_days, int((long_period + 20) * 1.6))
    return fetch_days, long_period + 10


def _window(df: pd.DataFrame, idx: int, config: GoldenCrossConfigDTO) -> pd.DataFrame:
    """평가 봉(idx)을 마지막으로 하는 엔진 조회 창."""
    fetch_days, min_candles = _engine_window(config)
    day = df["day"].iloc[idx]
    start = day - timedelta(days=fetch_days)
    days = df["day"].iloc[: idx + 1]
    win = df.iloc[: idx + 1][(days >= start).to_numpy()]
    return win.tail(min_candles + LIVE_WINDOW_EXTRA_BARS).reset_index(drop=True)


def _snapshot(row: pd.Series) -> IndicatorSnapshot:
    """엔진 `_create_snapshot`과 같은 변환(NaN→0/50 규칙). timestamp는 UTC naive."""
    return IndicatorSnapshot(
        timestamp=_to_utc_naive(row["timestamp"]),
        close=Decimal(str(row["close"])),
        ma_short=Decimal(str(row["ma_short"])) if pd.notna(row["ma_short"]) else Decimal("0"),
        ma_long=Decimal(str(row["ma_long"])) if pd.notna(row["ma_long"]) else Decimal("0"),
        stoch_k=float(row["stoch_k"]) if pd.notna(row["stoch_k"]) else 50.0,
        stoch_d=float(row["stoch_d"]) if pd.notna(row["stoch_d"]) else 50.0,
        atr=(Decimal(str(row["atr"])) if "atr" in row.index and pd.notna(row["atr"]) else None),
    )


def _indicator_snapshot(win: pd.DataFrame, config: GoldenCrossConfigDTO) -> IndicatorSnapshot:
    prepared = TechnicalIndicators.prepare_golden_cross_indicators(
        win.drop(columns=["day"]),
        short_ma_period=config.ma_config.short_period,
        long_ma_period=config.ma_config.long_period,
        stoch_k_period=config.stochastic_config.k_period,
        stoch_d_period=config.stochastic_config.d_period,
    )
    return _snapshot(prepared.iloc[-1])


# ==================== 한 봉 평가(엔진 1회 실행과 같은 입력) ====================


@dataclass(slots=True)
class _Position:
    entry_price: Decimal | None
    entry_dt: datetime | None
    highest: Decimal | None = None
    trailing: bool = False


def _step(
    sm: GoldenCrossStateMachine,
    config: GoldenCrossConfigDTO,
    df: pd.DataFrame,
    idx: int,
    pos: _Position,
) -> tuple[str | None, bool]:
    """idx 봉에서 엔진 1회 실행과 같은 판정·상태 갱신을 한다. (청산 사유|None, 가격 전용 여부)"""
    _, min_candles = _engine_window(config)
    win = _window(df, idx, config)
    close = Decimal(str(df["close"].iloc[idx]))

    if len(win) < min_candles:
        # 엔진 가격 전용 경로: 손절만 평가. 미발동이면 최고가만 올리고 플래그는 그대로.
        transition = sm.process_price_stop(
            current_price=close, entry_price=pos.entry_price, highest_price=pos.highest
        )
        if transition is not None:
            return transition.reason, True
        candidates = [close, pos.entry_price, pos.highest]
        positive = [v for v in candidates if v is not None and v > 0]
        pos.highest = max(positive) if positive else pos.highest
        return None, True

    current = _indicator_snapshot(win, config)
    transition = sm.evaluate_exit(current, pos.entry_price, pos.entry_dt, pos.highest, pos.trailing)
    if transition.signal == Signal.SELL:
        return transition.reason, False
    # 엔진 6-1: 판정 뒤 최고가·트레일링 활성화 갱신
    if pos.highest is None or current.close > pos.highest:
        pos.highest = current.close
    if pos.entry_price and pos.entry_price > 0:
        pnl = float((current.close - pos.entry_price) / pos.entry_price)
        if pnl >= config.risk_config.trailing_stop_activation and not pos.trailing:
            pos.trailing = True
    return None, False


def _enabled_rules(config: GoldenCrossConfigDTO) -> list[str]:
    risk = config.risk_config
    rules = []
    if risk.use_stop_loss or risk.use_atr_stop_loss:
        rules.append(RULE_STOP_LOSS)
    rules.append(RULE_DEAD_CROSS)
    if risk.use_take_profit:
        rules.append(RULE_TAKE_PROFIT)
    if risk.use_trailing_stop or risk.use_atr_trailing_stop:
        rules.append(RULE_TRAILING_STOP)
    if risk.use_max_hold:
        rules.append(RULE_MAX_HOLD)
    return rules


def _finish(
    *,
    df: pd.DataFrame,
    now: datetime,
    triggered: bool,
    reason: str | None,
    trigger_date: date | None,
    unevaluated: list[str],
    config_source: str,
    mode: str,
    note: str | None = None,
) -> LiveExitResult:
    bar_day = df["day"].iloc[-1]
    bar_close = Decimal(str(df["close"].iloc[-1]))
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today_kst = now.astimezone(timezone(timedelta(hours=9))).date()
    if today_kst - bar_day > MAX_BAR_AGE:
        status = STATUS_STALE
    elif unevaluated and not triggered:
        status = STATUS_PARTIAL
    else:
        status = STATUS_EVALUATED
    return LiveExitResult(
        status=status,
        triggered=triggered,
        reason=reason,
        trigger_date=trigger_date,
        bar_date=bar_day,
        bar_close=bar_close,
        unevaluated=tuple(unevaluated) if not triggered else (),
        config_source=config_source,
        mode=mode,
        note=note,
    )


# ==================== 공개 API ====================


def evaluate_tracked_position(
    config: GoldenCrossConfigDTO,
    candles: pd.DataFrame | None,
    *,
    entry_price: Decimal | float | None,
    entry_date: date | datetime | None,
    now: datetime,
    config_source: str = CONFIG_SOURCE_DEFAULT,
) -> LiveExitResult:
    """추적 목록의 포지션을 실주문 청산 규칙으로 판정한다.

    진입일·진입가가 모두 있으면 진입일 다음 확정 봉부터 재생한다(mode=replay).
    하나라도 없으면 마지막 확정 봉만 평가하고 평가하지 못한 규칙을 `unevaluated`에 남긴다.
    """
    df = confirmed_candles(candles, now)
    if df.empty:
        return unavailable("확정 일봉 없음", config_source=config_source)

    price = Decimal(str(entry_price)) if entry_price is not None else None
    if price is not None and price <= 0:
        price = None
    entry_day = normalize_day(entry_date) if entry_date is not None else None
    sm = GoldenCrossStateMachine(config)

    if price is not None and entry_day is not None:
        return _replay(sm, config, df, price, entry_day, now, config_source)
    return _latest_only(sm, config, df, price, entry_day, now, config_source)


def _replay(
    sm: GoldenCrossStateMachine,
    config: GoldenCrossConfigDTO,
    df: pd.DataFrame,
    entry_price: Decimal,
    entry_day: date,
    now: datetime,
    config_source: str,
) -> LiveExitResult:
    if entry_day < df["day"].iloc[0]:
        return unavailable(
            f"진입일({entry_day}) 이전 일봉 이력 부족(확보 시작 {df['day'].iloc[0]})",
            config_source=config_source,
        )
    if entry_day >= df["day"].iloc[-1]:
        # 진입 이후 확정 봉이 아직 없다 → 평가할 것이 없음(미발동, 미평가 없음).
        return _finish(
            df=df, now=now, triggered=False, reason=None, trigger_date=None, unevaluated=[],
            config_source=config_source, mode=MODE_REPLAY, note="진입 이후 확정 일봉 없음",
        )  # fmt: skip

    pos = _Position(entry_price, datetime(entry_day.year, entry_day.month, entry_day.day))
    for idx in range(len(df)):
        if df["day"].iloc[idx] <= entry_day:
            continue  # 진입 실행에서는 청산을 평가하지 않는다(엔진과 동일)
        reason, _ = _step(sm, config, df, idx, pos)
        if reason is not None:
            return _finish(
                df=df, now=now, triggered=True, reason=reason, trigger_date=df["day"].iloc[idx],
                unevaluated=[], config_source=config_source, mode=MODE_REPLAY,
            )  # fmt: skip
    return _finish(
        df=df, now=now, triggered=False, reason=None, trigger_date=None, unevaluated=[],
        config_source=config_source, mode=MODE_REPLAY,
    )  # fmt: skip


def _latest_only(
    sm: GoldenCrossStateMachine,
    config: GoldenCrossConfigDTO,
    df: pd.DataFrame,
    entry_price: Decimal | None,
    entry_day: date | None,
    now: datetime,
    config_source: str,
) -> LiveExitResult:
    """진입일 또는 진입가가 없을 때: 마지막 확정 봉 하나만 평가(일부 규칙은 평가 불가)."""
    idx = len(df) - 1
    enabled = _enabled_rules(config)
    if entry_day is not None and df["day"].iloc[idx] <= entry_day:
        return _finish(
            df=df, now=now, triggered=False, reason=None, trigger_date=None, unevaluated=[],
            config_source=config_source, mode=MODE_LATEST_ONLY, note="진입 이후 확정 일봉 없음",
        )  # fmt: skip
    entry_dt = (
        datetime(entry_day.year, entry_day.month, entry_day.day) if entry_day is not None else None
    )
    pos = _Position(entry_price, entry_dt)
    reason, price_only = _step(sm, config, df, idx, pos)

    missing: list[str] = []
    if entry_price is None:
        # 진입가·최고가가 모두 없으면 손절·익절·트레일링을 판정할 근거가 없다.
        missing += [RULE_STOP_LOSS, RULE_TAKE_PROFIT, RULE_TRAILING_STOP]
    else:
        # 진입 후 고점 이력을 모른다 → 손절은 '진입가와 현재 종가 중 큰 값' 기준으로만 평가됨.
        missing += [f"{RULE_STOP_LOSS}(진입 후 고점 이력 없음)", RULE_TRAILING_STOP]
    if entry_day is None:
        missing.append(RULE_MAX_HOLD)
    if price_only:
        missing += [RULE_DEAD_CROSS, RULE_TAKE_PROFIT, RULE_TRAILING_STOP, RULE_MAX_HOLD]

    unevaluated: list[str] = []
    for item in missing:
        rule = item.split("(")[0]
        if rule in enabled and not any(u.split("(")[0] == rule for u in unevaluated):
            unevaluated.append(item)
    return _finish(
        df=df, now=now, triggered=reason is not None, reason=reason,
        trigger_date=df["day"].iloc[idx] if reason is not None else None,
        unevaluated=unevaluated, config_source=config_source, mode=MODE_LATEST_ONLY,
    )  # fmt: skip


def evaluate_with_stored_state(
    config: GoldenCrossConfigDTO,
    candles: pd.DataFrame | None,
    *,
    in_position: bool,
    entry_price: Decimal | float | None,
    entry_date: datetime | date | None,
    highest_price: Decimal | float | None,
    trailing_stop_activated: bool,
    now: datetime,
    config_source: str,
) -> LiveExitResult:
    """전략이 저장한 포지션 상태로 마지막 확정 봉을 평가한다(엔진 1회 실행과 같은 입력)."""
    if not in_position:
        return unavailable("전략이 보유 중인 포지션이 아님", config_source=config_source)
    df = confirmed_candles(candles, now)
    if df.empty:
        return unavailable("확정 일봉 없음", config_source=config_source)

    price = Decimal(str(entry_price)) if entry_price is not None else None
    highest = Decimal(str(highest_price)) if highest_price is not None else None
    entry_dt = _to_utc_naive(entry_date) if isinstance(entry_date, datetime) else None
    if entry_dt is None and isinstance(entry_date, date):
        entry_dt = datetime(entry_date.year, entry_date.month, entry_date.day)

    idx = len(df) - 1
    if entry_dt is not None and df["day"].iloc[idx] <= entry_dt.date():
        return _finish(
            df=df, now=now, triggered=False, reason=None, trigger_date=None, unevaluated=[],
            config_source=config_source, mode=MODE_STORED_STATE, note="진입 이후 확정 일봉 없음",
        )  # fmt: skip

    sm = GoldenCrossStateMachine(config)
    pos = _Position(price, entry_dt, highest, bool(trailing_stop_activated))
    reason, price_only = _step(sm, config, df, idx, pos)

    enabled = _enabled_rules(config)
    missing: list[str] = []
    if price is None:
        missing += [RULE_TAKE_PROFIT, RULE_TRAILING_STOP]
        if highest is None:
            missing.append(RULE_STOP_LOSS)
    if entry_dt is None:
        missing.append(RULE_MAX_HOLD)
    if price_only:
        missing += [RULE_DEAD_CROSS, RULE_TAKE_PROFIT, RULE_TRAILING_STOP, RULE_MAX_HOLD]
    unevaluated = [rule for rule in dict.fromkeys(missing) if rule in enabled]
    return _finish(
        df=df, now=now, triggered=reason is not None, reason=reason,
        trigger_date=df["day"].iloc[idx] if reason is not None else None,
        unevaluated=unevaluated, config_source=config_source, mode=MODE_STORED_STATE,
    )  # fmt: skip
