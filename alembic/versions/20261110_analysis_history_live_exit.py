# -*- coding: utf-8 -*-
"""analysis_history에 진입일과 실주문 청산 판정 결과 필드를 추가한다.

매도 알림·추적 목록이 실주문 청산 규칙(GoldenCrossStateMachine)으로 판정한 결과를 저장한다.
최고가·트레일링 상태는 저장하지 않는다(진입일부터 확정 봉을 재생해 구한다).
모든 컬럼은 nullable이며 기존 행·기존 컬럼의 의미는 바뀌지 않는다.

Revision ID: 20261110_analysis_history_live_exit
Revises: 20260824_analysis_history_peak
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "20261110_analysis_history_live_exit"
down_revision: Union[str, Sequence[str], None] = "20260824_analysis_history_peak"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str], ...] = (
    ("entry_date", sa.Date(), "진입 거래일 (실주문 청산 규칙 재생 시작점)"),
    ("live_exit_status", sa.String(length=16), "실주문 청산 판정 상태"),
    ("live_exit_triggered", sa.Boolean(), "실주문 청산 조건 충족 여부"),
    ("live_exit_reason", sa.String(length=32), "실주문 청산 사유"),
    ("live_exit_trigger_date", sa.Date(), "청산 조건이 처음 충족된 확정 봉 날짜"),
    ("live_exit_bar_date", sa.Date(), "판정에 쓴 마지막 확정 봉 날짜"),
    ("live_exit_bar_close", sa.Numeric(precision=18, scale=2), "판정에 쓴 마지막 확정 봉 종가"),
    ("live_exit_unevaluated", sa.Text(), "평가하지 못한 규칙 (JSON 배열)"),
    ("live_exit_config_source", sa.String(length=32), "판정에 쓴 전략 설정 출처"),
    ("live_exit_mode", sa.String(length=16), "판정 방식 (replay/latest_only/stored_state)"),
    ("live_exit_note", sa.String(length=200), "판정 부가 설명"),
    ("live_exit_evaluated_at", sa.DateTime(timezone=True), "실주문 청산 판정 시각"),
)


def upgrade() -> None:
    for name, column_type, comment in _COLUMNS:
        op.add_column(
            "analysis_history", sa.Column(name, column_type, nullable=True, comment=comment)
        )


def downgrade() -> None:
    for name, _, _ in reversed(_COLUMNS):
        op.drop_column("analysis_history", name)
