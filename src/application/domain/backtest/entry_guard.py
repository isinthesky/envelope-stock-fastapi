# -*- coding: utf-8 -*-
"""
Entry Guard - SafetyGuard 규칙의 백테스트 재현(신규 진입만 차단, 청산은 막지 않음)

기본값은 라이브 `domain/risk/safety_guard.py`가 실제로 적용하는 두 가드와 같다:
일 신규 진입 상한(`max_daily_entries`)과 시장 급락(`market_crash_threshold`).

손실 한도·연속 손실 필드는 **연구용**이다(기본 None = 미적용). 라이브에는 대응 가드가 없다
(2026-11-10 제거 — 입력이 채워지지 않아 발동한 적이 없었고, 2026-11-07 재현에서도 한 번도
걸리지 않았다: reports/entry_guard_eval_20261107.json). 값을 주면 아래 정의로 평가한다.
- 손실 한도는 실현손익이 아니라 일별 시가평가 자산(전일 종가 대비 당일 청산 후 자산) 기준이다.
- 연속 손실은 일 단위다(당일 연속 손실 청산 수).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True, slots=True)
class EntryGuardConfig:
    daily_loss_limit: float | None = None  # 연구용(라이브에 없음). 예: -0.04
    weekly_loss_limit: float | None = None  # 연구용. 5거래일 전 대비. 예: -0.07
    monthly_loss_limit: float | None = None  # 연구용. 21거래일 전 대비. 예: -0.15
    max_daily_entries: int | None = 3  # 라이브 RiskLimitConfigDTO.max_daily_trades
    max_consecutive_losses_today: int | None = None  # 연구용. 예: 3
    market_crash_threshold: float | None = -0.02  # 라이브와 동일. 벤치 당일 수익률
    benchmark_returns: dict[date, float] = field(default_factory=dict, compare=False, hash=False)

    def describe(self) -> str:
        parts = []
        for name in (
            "daily_loss_limit",
            "weekly_loss_limit",
            "monthly_loss_limit",
            "max_daily_entries",
            "max_consecutive_losses_today",
            "market_crash_threshold",
        ):
            value = getattr(self, name)
            if value is not None:
                parts.append(f"{name}={value}")
        return "guard(" + ",".join(parts) + ")" if parts else "guard(off)"


@dataclass(slots=True)
class EntryGuardDay:
    """하루 단위 판정 입력."""

    day: date
    equity_now: float  # 당일 청산 반영 후, 신규 진입 전 시가평가 자산
    equity_history: list[float]  # 전일까지의 일별 자산(시가평가)
    entries_today: int
    consecutive_losses_today: int


def check_entry(cfg: EntryGuardConfig, ctx: EntryGuardDay) -> str | None:
    """차단 사유(문자열) 또는 None(허용)."""
    hist = ctx.equity_history

    def _change(lookback: int) -> float | None:
        if len(hist) < lookback or hist[-lookback] <= 0:
            return None
        return ctx.equity_now / hist[-lookback] - 1.0

    if cfg.daily_loss_limit is not None:
        ch = _change(1)
        if ch is not None and ch <= cfg.daily_loss_limit:
            return "guard_daily_loss"
    if cfg.weekly_loss_limit is not None:
        ch = _change(5)
        if ch is not None and ch <= cfg.weekly_loss_limit:
            return "guard_weekly_loss"
    if cfg.monthly_loss_limit is not None:
        ch = _change(21)
        if ch is not None and ch <= cfg.monthly_loss_limit:
            return "guard_monthly_loss"
    if cfg.max_consecutive_losses_today is not None and (
        ctx.consecutive_losses_today >= cfg.max_consecutive_losses_today
    ):
        return "guard_consecutive_losses"
    if cfg.market_crash_threshold is not None:
        bench = cfg.benchmark_returns.get(ctx.day)
        if bench is not None and bench <= cfg.market_crash_threshold:
            return "guard_market_crash"
    if cfg.max_daily_entries is not None and ctx.entries_today >= cfg.max_daily_entries:
        return "guard_max_daily_entries"
    return None
