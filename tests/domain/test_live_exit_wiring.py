# -*- coding: utf-8 -*-
"""추적 목록 ↔ 실주문 청산 판정(live_exit) 배선 테스트.

판정 로직 자체는 tests/domain/test_live_exit.py가 검증한다. 여기서는 저장·전달·무효화 경로를 고정한다.
"""

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.domain.strategy.dto import AnalysisHistoryCreateDTO, AnalysisHistoryUpdateDTO
from src.application.domain.strategy.live_exit_dto import LIVE_EXIT_COLUMNS
from src.application.domain.strategy.strategy_service import StrategyService
from src.application.interface.api.strategy_router import update_analysis_history

TODAY = datetime.now(timezone.utc).date()


def _recent_candles(closes: list[float]) -> pd.DataFrame:
    """어제까지 이어지는 영업일 일봉(오래된 봉으로 판정되지 않게 현재 시각 기준으로 만든다)."""
    days = pd.bdate_range(end=TODAY - timedelta(days=1), periods=len(closes))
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


def _row(row_id: int, **overrides):
    base = dict(
        id=row_id,
        analysis_type="sell",
        symbol="005930",
        name="삼성전자",
        current_price=Decimal("100"),
        ma_short=None,
        ma_long=None,
        ma_gap_ratio=None,
        stoch_k=None,
        stoch_d=None,
        gc_state=None,
        is_gc_active=None,
        rsi=None,
        is_death_cross=None,
        is_stoch_overbought=None,
        is_rsi_overbought=None,
        sell_phase="NONE",
        sell_stage="HOLD",
        sell_ratio_min=None,
        sell_ratio_max=None,
        sell_reasons=None,
        analyzed_at=datetime(2026, 7, 20, 9, 30, tzinfo=timezone.utc),
        entry_price=Decimal("100"),
        entry_date=None,
        highest_price=Decimal("100"),
        note=None,
        is_active=True,
        candle_count=200,
        created_at=None,
        updated_at=None,
        **{name: None for name in LIVE_EXIT_COLUMNS},
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _repo(rows: list[SimpleNamespace]):
    by_id = {row.id: row for row in rows}

    async def update_by_id(row_id, *args, **kwargs):
        kwargs.pop("session", None)
        for key, value in kwargs.items():
            setattr(by_id[row_id], key, value)
        return by_id[row_id]

    return SimpleNamespace(
        get_active_symbols=AsyncMock(return_value=["005930"]),
        get_latest_by_symbol=AsyncMock(return_value=rows[0]),
        get_active_by_symbol=AsyncMock(return_value=list(rows)),
        get_by_id=AsyncMock(side_effect=lambda row_id, *a, **k: by_id.get(row_id)),
        update_by_id=AsyncMock(side_effect=update_by_id),
        raise_highest_price=AsyncMock(),
    )


def _service(repo, candles: pd.DataFrame, analyze) -> tuple[StrategyService, MagicMock]:
    service = StrategyService(strategy_repo=MagicMock(), analysis_repo=repo)
    service._universe_repo = lambda session: SimpleNamespace(
        get_by_symbol=AsyncMock(return_value=None)
    )
    service._load_confirmed_candles = AsyncMock(return_value=candles)
    return service, MagicMock(spec=AsyncSession)


@pytest.fixture
def flat_candles() -> pd.DataFrame:
    """MA가 같아 실주문 규칙으로는 데드크로스(= 청산)인 봉."""
    return _recent_candles([100.0] * 260)


@pytest.mark.asyncio
async def test_refresh_stores_live_exit_even_when_reference_analysis_fails(
    monkeypatch, flat_candles
) -> None:
    row = _row(1)
    repo = _repo([row])
    service, session = _service(repo, flat_candles, None)

    class FailingSellService:
        def __init__(self, *_a, **_k) -> None:
            pass

        async def analyze_sell_signal(self, **_k):
            raise RuntimeError("지표 부족")

        async def load_latest_close(self, *_a, **_k) -> float:
            return 100.0

    monkeypatch.setattr(
        "src.application.domain.strategy.sell_strategy_service.SellStrategyService",
        FailingSellService,
    )

    result = await service.refresh_analysis_history(session, "sell")

    assert row.live_exit_status == "evaluated"
    assert row.live_exit_triggered is True
    assert row.live_exit_reason == "dead_cross"
    assert row.live_exit_config_source == "default"
    assert row.live_exit_mode == "latest_only"  # 진입일이 없으므로 마지막 봉만 평가
    assert json.loads(row.live_exit_unevaluated) == []
    item = next(i for i in result.items if i.id == 1)
    assert item.live_exit.triggered is True
    assert item.live_exit.reason_name.startswith("데드크로스")


@pytest.mark.asyncio
async def test_refresh_replays_from_entry_date_and_evaluates_every_active_row(
    monkeypatch,
) -> None:
    candles = _recent_candles([100.0 + i * 0.2 for i in range(260)])  # 완만한 상승: 미발동
    entry_day = pd.Timestamp(candles["timestamp"].iloc[-20]).date()
    latest = _row(1, entry_price=Decimal("148"), entry_date=entry_day)
    older = _row(2, entry_price=Decimal("60"), entry_date=None)  # 같은 종목의 다른 활성 포지션
    repo = _repo([latest, older])
    service, session = _service(repo, candles, None)

    class SellService:
        def __init__(self, *_a, **_k) -> None:
            pass

        async def analyze_sell_signal(self, **_k):
            raise RuntimeError("참고 분석 생략")

        async def load_latest_close(self, *_a, **_k) -> float:
            return 151.0

    monkeypatch.setattr(
        "src.application.domain.strategy.sell_strategy_service.SellStrategyService", SellService
    )

    result = await service.refresh_analysis_history(session, "sell")

    assert (latest.live_exit_mode, latest.live_exit_status) == ("replay", "evaluated")
    assert latest.live_exit_triggered is False
    # 진입가만 있는 행: 종가 151.8은 진입가 60 대비 +153%. 기본 규칙에 고정 익절이 없으므로
    # (2026-12-12~) 청산되지 않고, 고점 이력이 없어 손절만 미평가로 남는다.
    assert (older.live_exit_mode, older.live_exit_triggered) == ("latest_only", False)
    assert older.live_exit_status == "partial"
    assert json.loads(older.live_exit_unevaluated) == ["stop_loss(진입 후 고점 이력 없음)"]
    assert {item.id for item in result.items} == {1, 2}
    service._load_confirmed_candles.assert_any_await(
        session, "005930", entry_day, service._load_confirmed_candles.await_args_list[0].args[3]
    )


@pytest.mark.asyncio
async def test_changing_entry_inputs_clears_the_stored_verdict() -> None:
    stored = {name: "x" for name in LIVE_EXIT_COLUMNS}
    row = _row(1, entry_date=date(2026, 9, 1), **stored)
    repo = _repo([row])
    service = StrategyService(analysis_repo=repo)
    service._history_to_dto = lambda model, sell_result=None: model  # 자리표시 값은 DTO로 못 바꾼다

    await service.update_analysis_history.__wrapped__(service, None, 1, note="메모만 수정")
    assert row.live_exit_status == "x"  # 진입 정보가 그대로면 판정을 지우지 않는다

    await service.update_analysis_history.__wrapped__(service, None, 1, entry_date=date(2026, 9, 2))
    assert row.entry_date == date(2026, 9, 2)
    assert all(getattr(row, name) is None for name in LIVE_EXIT_COLUMNS)

    for name in LIVE_EXIT_COLUMNS:
        setattr(row, name, "x")
    await service.update_analysis_history.__wrapped__(service, None, 1, clear_entry_date=True)
    assert row.entry_date is None
    assert all(getattr(row, name) is None for name in LIVE_EXIT_COLUMNS)

    for name in LIVE_EXIT_COLUMNS:
        setattr(row, name, "x")
    await service.update_analysis_history.__wrapped__(service, None, 1, entry_price=Decimal("120"))
    assert all(getattr(row, name) is None for name in LIVE_EXIT_COLUMNS)


@pytest.mark.asyncio
async def test_patch_distinguishes_omitted_entry_date_from_explicit_null() -> None:
    service = SimpleNamespace(update_analysis_history=AsyncMock(return_value=None))

    await update_analysis_history(1, AnalysisHistoryUpdateDTO(note="n"), service)
    assert service.update_analysis_history.await_args.kwargs["clear_entry_date"] is False

    await update_analysis_history(
        1, AnalysisHistoryUpdateDTO.model_validate({"entry_date": None}), service
    )
    assert service.update_analysis_history.await_args.kwargs["clear_entry_date"] is True

    await update_analysis_history(
        1, AnalysisHistoryUpdateDTO.model_validate({"entry_date": "2026-09-01"}), service
    )
    kwargs = service.update_analysis_history.await_args.kwargs
    assert (kwargs["entry_date"], kwargs["clear_entry_date"]) == (date(2026, 9, 1), False)


@pytest.mark.asyncio
async def test_create_persists_entry_date_for_sell_rows_only() -> None:
    created: dict = {}

    async def create(**kwargs):
        created.update(kwargs)
        return _row(1, entry_date=kwargs.get("entry_date"))

    service = StrategyService(analysis_repo=SimpleNamespace(create=create))
    dto = AnalysisHistoryCreateDTO(
        analysis_type="sell",
        symbol="005930",
        current_price=Decimal("100"),
        entry_price=Decimal("90"),
        entry_date=date(2026, 9, 1),
    )

    result = await service.save_analysis_history.__wrapped__(service, None, dto)

    assert created["entry_date"] == date(2026, 9, 1)
    assert result.entry_date == date(2026, 9, 1)
    assert result.live_exit.status == "unavailable"  # 아직 판정 전
    assert result.live_exit.note == "아직 판정하지 않음(갱신 필요)"


def test_history_dto_reads_only_the_stored_verdict() -> None:
    row = _row(
        1,
        live_exit_status="partial",
        live_exit_triggered=False,
        live_exit_reason=None,
        live_exit_bar_date=date(2026, 11, 9),
        live_exit_bar_close=Decimal("101.00"),
        live_exit_unevaluated=json.dumps(["trailing_stop", "max_hold"]),
        live_exit_config_source="default",
        live_exit_mode="latest_only",
    )

    dto = StrategyService()._history_to_dto(row)

    assert (dto.live_exit.status, dto.live_exit.status_name) == ("partial", "일부 규칙 미평가")
    assert dto.live_exit.unevaluated == ["trailing_stop", "max_hold"]
    assert dto.live_exit.bar_date == date(2026, 11, 9)
    assert dto.sell_stage == "HOLD"  # 참고 단계는 그대로
