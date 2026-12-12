# -*- coding: utf-8 -*-
"""LiveExitResult ↔ 저장 컬럼 ↔ 응답 DTO 변환(한 곳에서만 한다)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from src.application.domain.strategy.dto import (
    LIVE_EXIT_REASON_NAMES,
    LIVE_EXIT_STATUS_NAMES,
    LiveExitDTO,
)
from src.application.domain.strategy.live_exit import STATUS_UNAVAILABLE, LiveExitResult

# analysis_history의 판정 결과 컬럼(진입가·진입일이 바뀌면 전부 지운다).
LIVE_EXIT_COLUMNS: tuple[str, ...] = (
    "live_exit_status",
    "live_exit_triggered",
    "live_exit_reason",
    "live_exit_trigger_date",
    "live_exit_bar_date",
    "live_exit_bar_close",
    "live_exit_unevaluated",
    "live_exit_config_source",
    "live_exit_mode",
    "live_exit_note",
    "live_exit_evaluated_at",
)


def cleared_live_exit_columns() -> dict[str, None]:
    return {name: None for name in LIVE_EXIT_COLUMNS}


def live_exit_to_columns(result: LiveExitResult, evaluated_at: datetime) -> dict[str, Any]:
    return {
        "live_exit_status": result.status,
        "live_exit_triggered": result.triggered,
        "live_exit_reason": result.reason,
        "live_exit_trigger_date": result.trigger_date,
        "live_exit_bar_date": result.bar_date,
        "live_exit_bar_close": result.bar_close,
        "live_exit_unevaluated": json.dumps(list(result.unevaluated), ensure_ascii=False),
        "live_exit_config_source": result.config_source,
        "live_exit_mode": result.mode,
        "live_exit_note": (result.note or "")[:200] or None,
        "live_exit_evaluated_at": evaluated_at,
    }


def live_exit_to_dto(result: LiveExitResult, evaluated_at: datetime | None = None) -> LiveExitDTO:
    return LiveExitDTO(
        status=result.status,
        status_name=LIVE_EXIT_STATUS_NAMES.get(result.status, result.status),
        triggered=result.triggered,
        reason=result.reason,
        reason_name=LIVE_EXIT_REASON_NAMES.get(result.reason or "", result.reason),
        trigger_date=result.trigger_date,
        bar_date=result.bar_date,
        bar_close=result.bar_close,
        unevaluated=list(result.unevaluated),
        config_source=result.config_source,
        mode=result.mode,
        note=result.note,
        evaluated_at=evaluated_at,
    )


def live_exit_dto_from_model(model: Any) -> LiveExitDTO:
    """저장된 판정 결과만 읽는다. 아직 판정한 적이 없으면 '평가 불가'."""
    status = getattr(model, "live_exit_status", None)
    if not status:
        return LiveExitDTO(
            status=STATUS_UNAVAILABLE,
            status_name=LIVE_EXIT_STATUS_NAMES[STATUS_UNAVAILABLE],
            note="아직 판정하지 않음(갱신 필요)",
        )
    raw = getattr(model, "live_exit_unevaluated", None)
    try:
        unevaluated = [str(item) for item in json.loads(raw)] if raw else []
    except (json.JSONDecodeError, TypeError):
        unevaluated = []
    reason = getattr(model, "live_exit_reason", None)
    return LiveExitDTO(
        status=status,
        status_name=LIVE_EXIT_STATUS_NAMES.get(status, status),
        triggered=bool(getattr(model, "live_exit_triggered", False)),
        reason=reason,
        reason_name=LIVE_EXIT_REASON_NAMES.get(reason or "", reason),
        trigger_date=getattr(model, "live_exit_trigger_date", None),
        bar_date=getattr(model, "live_exit_bar_date", None),
        bar_close=getattr(model, "live_exit_bar_close", None),
        unevaluated=unevaluated,
        config_source=getattr(model, "live_exit_config_source", None),
        mode=getattr(model, "live_exit_mode", None),
        note=getattr(model, "live_exit_note", None),
        evaluated_at=getattr(model, "live_exit_evaluated_at", None),
    )
