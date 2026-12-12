# -*- coding: utf-8 -*-
"""프리셋 활성화는 프리셋의 골든크로스 설정 전체(청산·눌림 기준 포함)를 저장해야 한다.

이전에는 `GoldenCrossConfigDTO`를 범용 `config`(StrategyConfigDTO) 필드로 넘겨
risk_config·stochastic_config가 버려지고 기본값으로 저장됐다(공격형 90일 → 60일 등).
"""

import json
from unittest.mock import AsyncMock

import pytest

from src.application.domain.strategy.dto import GoldenCrossConfigDTO, PresetActivateRequestDTO
from src.application.domain.strategy.presets import STRATEGY_PRESETS
from src.application.domain.strategy.strategy_service import StrategyService


def _stored_json(request) -> str:
    """create_strategy가 저장할 JSON을 같은 분기 규칙으로 만든다."""
    if request.strategy_type == "golden_cross" and request.golden_cross_config:
        return request.golden_cross_config.model_dump_json()
    return request.config.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("preset_id", sorted(STRATEGY_PRESETS))
async def test_activated_preset_round_trips_full_golden_cross_config(preset_id: str) -> None:
    service = StrategyService(strategy_repo=AsyncMock())
    service.create_strategy = AsyncMock(return_value="created")

    await service.activate_preset(preset_id, PresetActivateRequestDTO(symbols=["069500"]))

    request = service.create_strategy.await_args.args[0]
    stored = GoldenCrossConfigDTO(**json.loads(_stored_json(request)))
    assert stored == STRATEGY_PRESETS[preset_id].config
