# -*- coding: utf-8 -*-
"""매매 규칙 기본값의 단일 출처(의존성 없는 상수 모듈).

settings·DTO·계약·서비스·API·화면이 모두 이 값을 참조한다. 이 모듈은 다른 프로젝트 모듈을
import하지 않는다(settings ↔ strategy DTO 순환 import 방지).
규칙 색인: docs/trading-rules.md / 핀 테스트: tests/domain/test_threshold_ssot.py
"""

from typing import Final

# 골든크로스 눌림(과매도) 기준. Stochastic %K가 이 값 미만이면 눌림으로 본다.
# 실주문 상태 머신(StochasticConfig 기본값)과 매수 스캔·추천·알림·공개 스캔이 같은 값을 쓴다.
# ⚠️ 이 값을 바꾸면 실주문 진입 판정이 바뀐다 → 백테스트 재검증 후에만 변경.
#    (2026-11-10 이전: 실주문 25.0 / 스캔·알림 30.0으로 달랐다. 실주문 값으로 통일.)
GC_OVERSOLD_THRESHOLD: Final[float] = 25.0
