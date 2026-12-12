# -*- coding: utf-8 -*-
"""
Alert Builders - 알림 페이로드 조립 (순수 함수)

NotificationScheduler에서 분리한 ETF 대장주 판정 + 매수/매도 알림
페이로드 조립 로직. 분석 결과(analyzed data)를 받아 Telegram 발송/서명용
dict를 만들어 반환하는 순수 함수만 모은다. I/O나 스케줄러 상태에 의존하지 않는다.

매도 알림의 대상은 **실주문 청산 규칙 판정**(`live_exit`, strategy/live_exit.py)이 충족된 종목이다.
점수·단계(final_stage)는 참고 정보로만 싣는다. ETF 대장주 맵의 단일 소스는 settings.etf_leader_map.
"""

from src.settings.config import settings


def build_etf_leader_summary(symbol: str, analyzed_results: dict[str, dict]) -> str | None:
    """ETF 본체 알림에 붙일 대장주 보조 판정 요약 생성"""
    leader_symbols = settings.etf_leader_map.get((symbol or "").strip())
    if not leader_symbols:
        return None

    analyzed_leaders = [analyzed_results.get(leader_symbol) for leader_symbol in leader_symbols]
    analyzed_leaders = [item for item in analyzed_leaders if item]
    if not analyzed_leaders:
        return None

    weak_count = 0
    strong_sell_count = 0
    parts: list[str] = []
    for item in analyzed_leaders:
        final_stage = str(item.get("final_stage") or "")
        name = item.get("name") or item.get("symbol") or "-"
        parts.append(f"{name}:{final_stage or '-'}")
        if final_stage in {"REDUCE_1", "REDUCE_2", "EXIT_ALL"}:
            weak_count += 1
        if final_stage in {"REDUCE_2", "EXIT_ALL"}:
            strong_sell_count += 1

    return (
        f"대장주 확인: {weak_count}/{len(analyzed_leaders)} 약세"
        f" (강매도 {strong_sell_count}) | " + ", ".join(parts)
    )


def build_buy_signature_payload(notification_payload: dict) -> dict[str, object]:
    """매수 알림 중복 억제용 서명 페이로드 부분집합 생성"""
    return {
        "top_stocks": notification_payload.get("top_stocks", []),
        "top_industries": notification_payload.get("top_industries", []),
        "buy_candidate_count": notification_payload.get("buy_candidate_count"),
        "errors": notification_payload.get("errors", []),
    }


def _live_exit_of(item) -> dict:
    """분석 항목의 실주문 청산 판정을 dict로 꺼낸다(없으면 평가 불가)."""
    live = getattr(item, "live_exit", None)
    if live is None:
        return {"status": "unavailable", "triggered": False, "unevaluated": []}
    if hasattr(live, "model_dump"):
        return live.model_dump(mode="json")
    return dict(live)


def summarize_live_exit(analyzed_items: list) -> dict[str, int]:
    """추적 종목 전체의 실주문 청산 판정 집계(알림 머리에 자르지 않고 싣는다)."""
    summary = {
        "total": 0,
        "triggered": 0,
        "partial": 0,
        "not_evaluable": 0,  # 평가 불가 + 오래된 봉 기준(발동 제외)
        "reference_exit_all_not_triggered": 0,
    }
    for item in analyzed_items:
        live = _live_exit_of(item)
        summary["total"] += 1
        if live.get("triggered"):
            summary["triggered"] += 1
            continue
        status = live.get("status")
        if status == "partial":
            summary["partial"] += 1
        elif status in {"unavailable", "stale"}:
            summary["not_evaluable"] += 1
        if str(getattr(item, "sell_stage", "") or "") == "EXIT_ALL":
            summary["reference_exit_all_not_triggered"] += 1
    return summary


def build_live_exit_summary_lines(summary: dict[str, int]) -> list[str]:
    lines = [
        f"실주문 청산 판정(추적 {summary['total']}): 충족 {summary['triggered']} · "
        f"일부 미평가 {summary['partial']} · 평가 불가 {summary['not_evaluable']}"
    ]
    if summary["reference_exit_all_not_triggered"]:
        lines.append(
            f"참고 단계가 전량 청산인데 실주문 조건 미충족: "
            f"{summary['reference_exit_all_not_triggered']}종목"
        )
    return lines


def assemble_sell_alerts(analyzed_items: list) -> tuple[list[dict], list[str]]:
    """재분석 결과에서 매도 알림 페이로드와 상태 요약을 조립한다.

    - 알림 대상: 실주문 청산 규칙 판정(`live_exit.triggered`)이 충족된 종목 전부.
      점수·단계(final_stage)·Phase는 선별에 쓰지 않고 참고 정보로만 싣는다.
    - 실주문 조건이 충족된 종목은 ETF 대장주 중복 숨김 대상에서 제외한다(전부 개별 전달).
    - 상태 요약의 앞 줄은 전체 집계다(메시지 빌더가 요약을 잘라도 집계는 남는다).
    반환: (pending_sell_alerts, status_summary)
    """
    pending_sell_alerts: list[dict] = []
    analyzed_results: dict[str, dict] = {}
    item_lines: list[str] = []

    for item in analyzed_items:
        stage_value = str(item.sell_stage or "HOLD")
        live = _live_exit_of(item)
        # ETF 대장주 맵/요약 조회 키와 일치하도록 strip 정규화 키 사용
        analyzed_results[(item.symbol or "").strip()] = {
            "symbol": item.symbol,
            "name": item.name,
            "final_stage": stage_value,
        }

        stage_name = item.sell_stage_name or stage_value
        if live.get("triggered"):
            live_label = f"청산 조건 충족({live.get('reason_name') or live.get('reason')})"
        else:
            live_label = str(live.get("status_name") or live.get("status") or "평가 불가")
        if len(item_lines) < 4:
            item_lines.append(f"{item.name or item.symbol}: {live_label} / 참고 {stage_name}")

        if not live.get("triggered"):
            continue

        entry_price = getattr(item, "entry_price", None)
        profit_ratio = None
        try:
            if entry_price:
                profit_ratio = (
                    (float(item.current_price) - float(entry_price)) / float(entry_price) * 100.0
                )
        except (TypeError, ValueError, ZeroDivisionError):
            profit_ratio = None

        entry_date = getattr(item, "entry_date", None)
        pending_sell_alerts.append(
            {
                "history_id": getattr(item, "id", None),
                "symbol": item.symbol,
                "name": item.name,
                # ── 실주문 청산 규칙 판정 ──
                "live_exit_status": live.get("status"),
                "live_exit_reason": live.get("reason"),
                "live_exit_reason_name": live.get("reason_name"),
                "live_exit_trigger_date": live.get("trigger_date"),
                "live_exit_bar_date": live.get("bar_date"),
                "live_exit_bar_close": (
                    float(live["bar_close"]) if live.get("bar_close") is not None else None
                ),
                "live_exit_config_source": live.get("config_source"),
                "live_exit_mode": live.get("mode"),
                "entry_date": str(entry_date) if entry_date is not None else None,
                # ── 표시·참고 정보(장중 값일 수 있다) ──
                "current_price": float(item.current_price),
                "entry_price": float(entry_price) if entry_price else None,
                "profit_ratio": profit_ratio,
                "stoch_k": getattr(item, "stoch_k", None),
                "rsi": getattr(item, "rsi", None),
                "ma_gap_ratio": getattr(item, "ma_gap_ratio", None),
                "sell_ratio_min": getattr(item, "sell_ratio_min", None),
                "sell_ratio_max": getattr(item, "sell_ratio_max", None),
                "sell_phase": item.sell_phase,
                "sell_reasons": item.sell_reasons or [],
                "final_stage": stage_value,
                "sell_stage_name": item.sell_stage_name,
                "volume_ratio": getattr(item, "volume_ratio", None),
                "is_volume_sell_signal": bool(getattr(item, "is_volume_sell_signal", False)),
                "is_volume_spike": bool(getattr(item, "is_volume_spike", False)),
                "is_volume_peak": False,
                "is_personal_buying_overheated": bool(
                    getattr(item, "is_personal_buying_overheated", False)
                ),
                "market_credit_label": getattr(item, "market_credit_label", None),
                "is_market_credit_overheated": bool(
                    getattr(item, "is_market_credit_overheated", False)
                ),
            }
        )

    for alert in pending_sell_alerts:
        leader_summary = build_etf_leader_summary(alert["symbol"], analyzed_results)
        if leader_summary:
            alert["leader_summary"] = leader_summary

    status_summary = build_live_exit_summary_lines(summarize_live_exit(analyzed_items)) + item_lines
    return pending_sell_alerts, status_summary
