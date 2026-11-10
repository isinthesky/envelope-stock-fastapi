from src.application.domain.strategy.notification_scheduler import NotificationScheduler


def test_build_etf_leader_summary_counts_weak_and_strong_sell() -> None:
    analyzed_results = {
        "196170": {"name": "알테오젠", "final_stage": "REDUCE_2"},
        "247540": {"name": "에코프로비엠", "final_stage": "HOLD"},
    }

    summary = NotificationScheduler._build_etf_leader_summary("270810", analyzed_results)

    assert summary is not None
    assert "대장주 확인: 1/2 약세" in summary
    assert "강매도 1" in summary
    assert "알테오젠:REDUCE_2" in summary
    assert "에코프로비엠:HOLD" in summary


def test_build_etf_leader_summary_returns_none_for_non_etf_symbol() -> None:
    summary = NotificationScheduler._build_etf_leader_summary("005930", {})

    assert summary is None
