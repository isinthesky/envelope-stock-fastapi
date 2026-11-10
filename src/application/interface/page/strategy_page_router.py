# -*- coding: utf-8 -*-
"""
Strategy Page Router - 전략 관리 페이지
"""

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from src.settings.config import settings
from src.settings.trading_constants import GC_OVERSOLD_THRESHOLD

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(prefix="/mypage/strategy", tags=["MyPage-Strategy"], include_in_schema=False)


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def strategy_page(request: Request) -> HTMLResponse:
    """전략 관리 페이지"""
    return templates.TemplateResponse(
        request,
        "page/strategy.html",
        {
            "active_page": "strategy",
            "static_version": settings.app_version,
            "gc_short_ma": settings.gc_short_ma_period,
            "gc_long_ma": settings.gc_long_ma_period,
            "gc_oversold_threshold": GC_OVERSOLD_THRESHOLD,
            "etf_universe_enabled": settings.etf_universe_enabled,
            "etf_universe_count": len(settings.etf_universe_symbols),
            # [regime] 진입 국면 게이트 현재값(상태 배지용, 읽기전용)
            "gc_regime_filter_enabled": settings.gc_regime_filter_enabled,
            "gc_regime_mode": settings.gc_regime_mode,
            "gc_regime_ma": settings.gc_regime_ma,
            "gc_regime_adx_min": settings.gc_regime_adx_min,
            "gc_regime_benchmark": settings.gc_regime_benchmark,
        },
    )
