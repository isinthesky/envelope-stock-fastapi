# -*- coding: utf-8 -*-
"""
Strategy Service - 전략 관리 서비스

전략 CRUD, 상태 관리, 유니버스 관리 등 핵심 기능 제공
매수/매도 분석은 별도 서비스로 위임

세션 계약 (2026-01-14 업데이트):
- Repository는 DI로 주입받고, session은 @transaction 데코레이터가 메서드에 주입
- 새 패턴: 생성자에서 Repository만 받고 session 받지 않음
- 기존 패턴: 하위 호환을 위해 생성자에서 session 받는 것도 지원
"""

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from src.adapters.database.models.stock_universe import MarketType
from src.adapters.database.models.strategy import StrategyStatus
from src.adapters.database.repositories.stock_universe_repository import (
    StockUniverseRepository,
)
from src.adapters.database.repositories.strategy_repository import StrategyRepository
from src.adapters.database.repositories.strategy_signal_repository import (
    StrategySignalRepository,
)
from src.adapters.database.repositories.strategy_symbol_state_repository import (
    StrategySymbolStateRepository,
)
from src.application.common.decorators import transaction
from src.application.common.exceptions import NotFoundError, StrategyError
from src.application.domain.strategy.dto import (
    SELL_PHASE_INFO,
    SELL_STAGE_INFO,
    AnalysisHistoryCreateDTO,
    AnalysisHistoryDTO,
    AnalysisHistoryListDTO,
    AnalysisHistoryRefreshResultDTO,
    GoldenCrossConfigDTO,
    GoldenCrossRecommendationDTO,
    GoldenCrossScanItemDTO,
    GoldenCrossScanListDTO,
    PortfolioCashPlanDTO,
    PresetActivateRequestDTO,
    SellSignalAnalysisDTO,
    SignalListDTO,
    SignalStatisticsDTO,
    StockUniverseItemDTO,
    StockUniverseListDTO,
    StrategyConfigDTO,
    StrategyCreateRequestDTO,
    StrategyDetailResponseDTO,
    StrategyExecuteResultDTO,
    StrategyListResponseDTO,
    StrategyPresetDTO,
    StrategyPresetListDTO,
    StrategySignalDTO,
    StrategyUpdateRequestDTO,
    SymbolStateDTO,
    SymbolStateListDTO,
)
from src.application.domain.strategy.live_exit import (
    CONFIG_SOURCE_DEFAULT,
    LiveExitResult,
    evaluate_tracked_position,
    evaluate_with_stored_state,
    unavailable,
)
from src.application.domain.strategy.live_exit_dto import (
    cleared_live_exit_columns,
    live_exit_dto_from_model,
    live_exit_to_columns,
    live_exit_to_dto,
)
from src.application.domain.strategy.risk_contract import (
    DEFAULT_PEAK_DRAWDOWN_STOP_RATIO,
    effective_peak_price,
)
from src.application.domain.strategy.symbol_validation import split_valid_symbol_pairs
from src.settings.config import settings
from src.settings.trading_constants import GC_OVERSOLD_THRESHOLD

if TYPE_CHECKING:
    from src.adapters.database.repositories.analysis_history_repository import (
        AnalysisHistoryRepository,
    )


class StrategyService:
    """
    전략 서비스

    전략 생성, 조회, 수정, 삭제 및 실행 관리

    세션 계약:
    - 새 패턴: Repository를 DI로 주입, @transaction이 session 주입
    - 기존 패턴: session을 생성자에 전달 (하위 호환)
    """

    def __init__(
        self,
        strategy_repo: StrategyRepository | None = None,
        analysis_repo: "AnalysisHistoryRepository | None" = None,
        session: AsyncSession | None = None,
    ) -> None:
        """
        Args:
            strategy_repo: Strategy Repository (새 패턴: DI 주입)
            analysis_repo: Analysis History Repository (새 패턴: DI 주입)
            session: AsyncSession (기존 패턴: 하위 호환)
        """
        # 새 패턴: Repository가 DI로 주입된 경우
        if strategy_repo is not None or analysis_repo is not None:
            self.strategy_repo = strategy_repo or StrategyRepository()
            self.analysis_repo = analysis_repo
            self._session = None
        # 기존 패턴: session으로 Repository 생성 (하위 호환)
        elif session is not None:
            self.strategy_repo = StrategyRepository(session)
            self.analysis_repo = None
            self._session = session
        else:
            # session 없이 생성 (나중에 @transaction으로 주입)
            self.strategy_repo = StrategyRepository()
            self.analysis_repo = None
            self._session = None

    # 하위 호환을 위한 session property
    @property
    def session(self) -> AsyncSession | None:
        """기존 코드 호환을 위한 session 접근자"""
        return self._session

    @session.setter
    def session(self, value: AsyncSession | None) -> None:
        """session 설정"""
        self._session = value

    # ==================== 프리셋 ====================

    def get_preset_list(self) -> StrategyPresetListDTO:
        """프리셋 목록 조회 (DB 불필요, 동기 메서드)"""
        from src.application.domain.strategy.presets import list_presets

        presets = list_presets()
        preset_dtos = [
            StrategyPresetDTO(
                preset_id=p.preset_id,
                name=p.name,
                description=p.description,
                strategy_type=p.strategy_type,
                tags=p.tags,
                risk_level=p.risk_level,
            )
            for p in presets
        ]
        return StrategyPresetListDTO(presets=preset_dtos, total_count=len(preset_dtos))

    async def activate_preset(
        self,
        preset_id: str,
        request: PresetActivateRequestDTO,
    ) -> StrategyDetailResponseDTO:
        """프리셋으로 전략 생성 (기존 create_strategy 재사용)"""
        from src.application.domain.strategy.presets import get_preset

        preset = get_preset(preset_id)
        if not preset:
            raise StrategyError(f"Preset not found: {preset_id}")

        # 심볼 결정: 요청에 없으면 유니버스 상위 eligible 종목 사용
        symbols = request.symbols
        if not symbols:
            universe = await self.get_stock_universe(eligible_only=True, limit=50)
            symbols = [s.symbol for s in universe.stocks]
            if not symbols:
                raise StrategyError("No eligible symbols found in universe")

        name = request.name_override or f"{preset.name} ({preset_id})"

        # 골든크로스 설정은 전용 필드로 넘긴다. 범용 `config`(StrategyConfigDTO)로 넘기면
        # risk_config·stochastic_config가 버려져 기본값으로 저장된다.
        create_request = StrategyCreateRequestDTO(
            name=name,
            description=preset.description,
            strategy_type=preset.strategy_type,
            symbols=symbols,
            golden_cross_config=preset.config,
        )

        return await self.create_strategy(create_request)

    # ==================== 전략 생성 ====================

    @transaction
    async def create_strategy(
        self, session: AsyncSession, request: StrategyCreateRequestDTO
    ) -> StrategyDetailResponseDTO:
        """
        전략 생성

        Args:
            session: Database Session (@transaction이 주입)
            request: 전략 생성 요청

        Returns:
            StrategyDetailResponseDTO: 생성된 전략 정보
        """
        account_no = request.account_no or settings.current_kis_account_no

        # 전략명 중복 체크 (session을 메서드 파라미터로 전달)
        existing = await self.strategy_repo.get_by_name(
            request.name,
            account_no=account_no,
            session=session,
        )
        if existing:
            raise StrategyError(
                f"Strategy with name '{request.name}' already exists for account '{account_no}'"
            )

        # 종목 리스트 문자열 변환
        symbols_str = ",".join(request.symbols)

        # 설정 JSON 변환 (전략 유형에 따라 적절한 config 사용)
        if request.strategy_type == "golden_cross" and request.golden_cross_config:
            config_json = request.golden_cross_config.model_dump_json()
        elif request.config:
            config_json = request.config.model_dump_json()
        elif request.strategy_type == "golden_cross":
            # golden_cross인데 config가 없으면 기본값 사용
            config_json = GoldenCrossConfigDTO().model_dump_json()
        else:
            config_json = StrategyConfigDTO().model_dump_json()

        # 전략 생성 (session을 메서드 파라미터로 전달)
        strategy = await self.strategy_repo.create(
            session=session,
            name=request.name,
            description=request.description or "",
            strategy_type=request.strategy_type,
            account_no=account_no,
            symbols=symbols_str,
            config_json=config_json,
            status=StrategyStatus.PAUSED.value,
        )

        return self._to_detail_dto(strategy)

    # ==================== 전략 조회 ====================

    @transaction
    async def get_strategy(
        self, session: AsyncSession, strategy_id: int
    ) -> StrategyDetailResponseDTO:
        """
        전략 상세 조회

        Args:
            session: Database Session (@transaction이 주입)
            strategy_id: 전략 ID

        Returns:
            StrategyDetailResponseDTO: 전략 상세 정보
        """
        strategy = await self._get_or_raise(strategy_id, session)

        return self._to_detail_dto(strategy)

    @transaction
    async def get_strategy_list(
        self,
        session: AsyncSession,
        account_no: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> StrategyListResponseDTO:
        """
        전략 목록 조회

        Args:
            session: Database Session (@transaction이 주입)
            account_no: 계좌번호
            status: 전략 상태 필터
            limit: 조회 개수
            offset: 오프셋

        Returns:
            StrategyListResponseDTO: 전략 목록
        """
        account_no = account_no or settings.current_kis_account_no

        if status:
            try:
                status_enum = StrategyStatus(status)
            except ValueError:
                raise StrategyError(f"유효하지 않은 전략 상태: {status}")
            strategies = await self.strategy_repo.get_by_status(
                status_enum, account_no=account_no, limit=limit, offset=offset, session=session
            )
        else:
            strategies = await self.strategy_repo.get_by_account(
                account_no, limit=limit, offset=offset, session=session
            )

        strategy_list = [self._to_detail_dto(s) for s in strategies]

        total_count = await self.strategy_repo.count_by_account(
            account_no, status=StrategyStatus(status) if status else None, session=session
        )

        return StrategyListResponseDTO(strategies=strategy_list, total_count=total_count)

    # ==================== 전략 수정 ====================

    @transaction
    async def update_strategy(
        self, session: AsyncSession, strategy_id: int, request: StrategyUpdateRequestDTO
    ) -> StrategyDetailResponseDTO:
        """
        전략 수정

        Args:
            session: Database Session (@transaction이 주입)
            strategy_id: 전략 ID
            request: 전략 수정 요청

        Returns:
            StrategyDetailResponseDTO: 수정된 전략 정보
        """
        strategy = await self._get_or_raise(strategy_id, session)

        # 수정할 필드 준비
        update_data = {}
        if request.name:
            duplicate = await self.strategy_repo.get_by_name(
                request.name,
                account_no=strategy.account_no,
                session=session,
            )
            if duplicate and duplicate.id != strategy_id:
                raise StrategyError(
                    f"Strategy with name '{request.name}' already exists for account '{strategy.account_no}'"
                )
            update_data["name"] = request.name
        if request.description is not None:
            update_data["description"] = request.description
        if request.symbols:
            update_data["symbols"] = ",".join(request.symbols)
        # 전략 유형에 따라 적절한 config 사용
        if request.golden_cross_config:
            update_data["config_json"] = request.golden_cross_config.model_dump_json()
        elif request.config:
            update_data["config_json"] = request.config.model_dump_json()
        if request.status:
            update_data["status"] = request.status

        # 전략 업데이트 (session을 메서드 파라미터로 전달)
        await self.strategy_repo.update_by_id(strategy_id, session=session, **update_data)

        # 업데이트된 전략 조회
        updated_strategy = await self.strategy_repo.get_by_id(strategy_id, session=session)
        if not updated_strategy:
            raise StrategyError("Failed to retrieve updated strategy")

        return self._to_detail_dto(updated_strategy)

    # ==================== 전략 삭제 ====================

    @transaction
    async def delete_strategy(self, session: AsyncSession, strategy_id: int) -> None:
        """
        전략 삭제 (Soft Delete)

        Args:
            session: Database Session (@transaction이 주입)
            strategy_id: 전략 ID
        """
        strategy = await self._get_or_raise(strategy_id, session)

        # 활성 상태 전략은 삭제 불가
        if strategy.is_active:
            raise StrategyError("Cannot delete active strategy. Stop it first.")

        await self.strategy_repo.soft_delete_by_id(strategy_id, session=session)

    # ==================== 전략 상태 관리 ====================

    @transaction
    async def start_strategy(
        self, session: AsyncSession, strategy_id: int
    ) -> StrategyDetailResponseDTO:
        """전략 시작 (활성화)"""
        return await self._transition_status(
            strategy_id, self.strategy_repo.activate_strategy, session
        )

    @transaction
    async def pause_strategy(
        self, session: AsyncSession, strategy_id: int
    ) -> StrategyDetailResponseDTO:
        """전략 일시정지"""
        return await self._transition_status(
            strategy_id, self.strategy_repo.pause_strategy, session
        )

    @transaction
    async def stop_strategy(
        self, session: AsyncSession, strategy_id: int
    ) -> StrategyDetailResponseDTO:
        """전략 중지"""
        return await self._transition_status(strategy_id, self.strategy_repo.stop_strategy, session)

    # ==================== Helper Methods ====================

    async def _get_or_raise(self, strategy_id: int, session: AsyncSession):
        """전략 조회 후 없으면 StrategyError(not found) 발생"""
        strategy = await self.strategy_repo.get_by_id(strategy_id, session=session)
        if not strategy:
            raise StrategyError(f"Strategy not found: {strategy_id}")
        return strategy

    async def _transition_status(
        self, strategy_id: int, repo_fn, session: AsyncSession
    ) -> StrategyDetailResponseDTO:
        """전략 상태 전이(activate/pause/stop) 공통 처리"""
        await repo_fn(strategy_id, session=session)

        strategy = await self.strategy_repo.get_by_id(strategy_id, session=session)
        if not strategy:
            raise StrategyError("Failed to retrieve strategy")

        return self._to_detail_dto(strategy)

    def _symbol_state_repo(self, session: AsyncSession) -> StrategySymbolStateRepository:
        """StrategySymbolStateRepository 지연 획득(세션 바인딩)"""
        return StrategySymbolStateRepository(session)

    def _signal_repo(self, session: AsyncSession) -> StrategySignalRepository:
        """StrategySignalRepository 지연 획득(세션 바인딩)"""
        return StrategySignalRepository(session)

    def _universe_repo(self, session: AsyncSession) -> StockUniverseRepository:
        """StockUniverseRepository 지연 획득(세션 바인딩)"""
        return StockUniverseRepository(session)

    @staticmethod
    def _build_config_dto(config_dict: dict, dto_class):
        """config dict → DTO 변환 (실패 시 기본값)"""
        try:
            return dto_class(**config_dict)
        except Exception:
            return dto_class()

    def _parse_strategy_config(
        self, strategy
    ) -> "tuple[StrategyConfigDTO | None, GoldenCrossConfigDTO | None]":
        """Strategy config_json을 전략 유형에 맞는 DTO로 파싱

        Returns:
            (config, golden_cross_config) 튜플. 전략 유형에 해당하지 않는 쪽은 None.
        """
        config_dict = json.loads(strategy.config_json)
        if strategy.strategy_type == "golden_cross":
            return None, self._build_config_dto(config_dict, GoldenCrossConfigDTO)
        return self._build_config_dto(config_dict, StrategyConfigDTO), None

    def _to_detail_dto(self, strategy) -> StrategyDetailResponseDTO:
        """Strategy Model을 DetailResponseDTO로 변환"""
        # 전략 유형에 따라 적절한 config 파싱 (파싱 실패 시 기본값)
        config, golden_cross_config = self._parse_strategy_config(strategy)

        return StrategyDetailResponseDTO(
            id=strategy.id,
            name=strategy.name,
            description=strategy.description,
            strategy_type=strategy.strategy_type,
            account_no=strategy.account_no,
            symbols=strategy.symbol_list,
            status=strategy.status,
            config=config,
            golden_cross_config=golden_cross_config,
            total_executions=strategy.total_executions,
            successful_executions=strategy.successful_executions,
            failed_executions=strategy.failed_executions,
            success_rate=strategy.success_rate,
            last_executed_at=strategy.last_executed_at,
            started_at=strategy.started_at,
            stopped_at=strategy.stopped_at,
            created_at=strategy.created_at,
            updated_at=strategy.updated_at,
        )

    # ==================== Golden Cross Strategy Methods ====================

    @transaction
    async def get_golden_cross_config(
        self, session: AsyncSession, strategy_id: int
    ) -> GoldenCrossConfigDTO:
        """골든크로스 전략 설정 조회"""
        strategy = await self._get_or_raise(strategy_id, session)

        try:
            config_dict = json.loads(strategy.config_json)
            return self._build_config_dto(config_dict, GoldenCrossConfigDTO)
        except Exception:
            return GoldenCrossConfigDTO()

    @transaction
    async def update_golden_cross_config(
        self,
        session: AsyncSession,
        strategy_id: int,
        config: GoldenCrossConfigDTO,
    ) -> GoldenCrossConfigDTO:
        """골든크로스 전략 설정 수정"""
        await self._get_or_raise(strategy_id, session)  # 존재 검증

        config_json = config.model_dump_json()
        await self.strategy_repo.update_by_id(strategy_id, session=session, config_json=config_json)

        return config

    @transaction
    async def get_symbol_states(
        self, session: AsyncSession, strategy_id: int
    ) -> SymbolStateListDTO:
        """종목별 상태 조회"""
        state_repo = self._symbol_state_repo(session)
        states = await state_repo.get_all_by_strategy(strategy_id)
        state_counts = await state_repo.count_by_state(strategy_id)

        state_dtos = [
            SymbolStateDTO(
                strategy_id=s.strategy_id,
                symbol=s.symbol,
                state=s.state,
                gc_date=s.gc_date,
                pullback_date=s.pullback_date,
                entry_date=s.entry_date,
                entry_price=s.entry_price,
                quantity=s.quantity,
                last_ma_short=s.last_ma_short,
                last_ma_long=s.last_ma_long,
                last_stoch_k=s.last_stoch_k,
                last_stoch_d=s.last_stoch_d,
                last_close=s.last_close,
                unrealized_pnl_ratio=s.unrealized_pnl_ratio,
                days_since_entry=s.days_since_entry,
                last_checked_at=s.last_checked_at,
                created_at=s.created_at,
                updated_at=s.updated_at,
            )
            for s in states
        ]

        return SymbolStateListDTO(
            states=state_dtos,
            total_count=len(state_dtos),
            state_counts=state_counts,
        )

    @transaction
    async def get_signals(
        self, session: AsyncSession, strategy_id: int, limit: int = 50, offset: int = 0
    ) -> SignalListDTO:
        """시그널 이력 조회"""
        signal_repo = self._signal_repo(session)
        signals = await signal_repo.get_by_strategy(strategy_id, limit, offset)

        signal_dtos = [
            StrategySignalDTO(
                id=s.id,
                strategy_id=s.strategy_id,
                symbol=s.symbol,
                signal_type=s.signal_type,
                signal_status=s.signal_status,
                signal_price=s.signal_price,
                target_quantity=s.target_quantity,
                executed_price=s.executed_price,
                executed_quantity=s.executed_quantity,
                exit_reason=s.exit_reason,
                realized_pnl=s.realized_pnl,
                realized_pnl_ratio=s.realized_pnl_ratio,
                ma_short=s.ma_short,
                ma_long=s.ma_long,
                stoch_k=s.stoch_k,
                stoch_d=s.stoch_d,
                prev_state=s.prev_state,
                new_state=s.new_state,
                note=s.note,
                signal_at=s.signal_at,
                executed_at=s.executed_at,
                created_at=s.created_at,
            )
            for s in signals
        ]

        return SignalListDTO(
            signals=signal_dtos,
            total_count=len(signal_dtos),
        )

    @transaction
    async def get_signal_statistics(
        self, session: AsyncSession, strategy_id: int, days: int = 30
    ) -> SignalStatisticsDTO:
        """시그널 통계 조회"""
        signal_repo = self._signal_repo(session)
        stats = await signal_repo.get_statistics(strategy_id, days)

        return SignalStatisticsDTO(**stats)

    async def execute_golden_cross(
        self, strategy_id: int, dry_run: bool = True, force: bool = False
    ) -> StrategyExecuteResultDTO:
        """골든크로스 전략 수동 실행 (스케줄러 사용, 별도 세션)"""
        from src.application.domain.strategy.scheduler import get_strategy_scheduler

        scheduler = get_strategy_scheduler()
        execution = await scheduler.execute_now(strategy_id, dry_run=dry_run, force=force)

        if not execution.get("success"):
            raise StrategyError(execution.get("error", "Execution failed"))

        return StrategyExecuteResultDTO(**execution["result"])

    # ==================== Stock Universe Methods ====================

    @transaction
    async def get_stock_universe(
        self,
        session: AsyncSession,
        market: str | None = None,
        eligible_only: bool = True,
        limit: int = 1000,
    ) -> StockUniverseListDTO:
        """종목 유니버스 조회"""
        universe_repo = self._universe_repo(session)

        market_type = MarketType(market) if market else None

        if eligible_only:
            stocks = await universe_repo.get_eligible_stocks(market=market_type, limit=limit)
        else:
            if market_type:
                stocks = await universe_repo.get_many(market=market_type.value, limit=limit)
            else:
                stocks = await universe_repo.get_many(limit=limit)

        stock_dtos = [
            StockUniverseItemDTO(
                symbol=s.symbol,
                name=s.name,
                market=s.market,
                sector=s.sector,
                market_cap=s.market_cap,
                avg_volume_20d=s.avg_volume_20d,
                current_price=s.current_price,
                is_eligible=s.is_eligible,
                screening_score=s.screening_score,
            )
            for s in stocks
        ]

        eligible_count = sum(1 for s in stocks if s.is_eligible)

        return StockUniverseListDTO(
            stocks=stock_dtos,
            total_count=len(stock_dtos),
            eligible_count=eligible_count,
        )

    @transaction
    async def refresh_universe(self, session: AsyncSession) -> dict:
        """유니버스 갱신 (UniverseService로 위임)

        - B-1: 기존 종목 대상 기본 데이터 갱신 + 스크리닝 재적용
        - B-2: 상위 500개까지 갱신/스캔 대상으로 확장(KRX KIND 시드)
        """
        from src.application.domain.strategy.universe_service import UniverseService

        return await UniverseService().refresh(session)

    # ==================== Buy/Sell Strategy Delegation ====================

    @transaction
    async def scan_golden_cross_candidates(
        self,
        session: AsyncSession,
        market: str | None = None,
        stoch_threshold: float = GC_OVERSOLD_THRESHOLD,
        gc_only: bool = True,
        include_etf: bool = True,
        limit: int = 1000,
        max_concurrent: int | None = None,
    ) -> GoldenCrossScanListDTO:
        """
        골든크로스 종목 스캔 (BuyStrategyService로 위임)

        Args:
            session: Database Session (@transaction이 주입)
            market: 시장 필터 (KOSPI/KOSDAQ/ETF)
            stoch_threshold: Stochastic 과매도 임계값
            gc_only: 골든크로스 활성 종목만 반환
            include_etf: ETF 종목 포함 여부 (기본 True)
            max_concurrent: 스캔 동시 처리 수 (None이면 설정값 사용)
        """
        from src.application.domain.strategy.buy_strategy_service import BuyStrategyService

        buy_service = BuyStrategyService(session=session)
        return await buy_service.scan_golden_cross_candidates(
            market=market,
            stoch_threshold=stoch_threshold,
            gc_only=gc_only,
            include_etf=include_etf,
            limit=limit,
            max_concurrent=max_concurrent,
        )

    @transaction
    async def get_golden_cross_recommendations(
        self,
        session: AsyncSession,
        market: str | None = None,
        stoch_threshold: float = GC_OVERSOLD_THRESHOLD,
        gc_only: bool = True,
        include_etf: bool = True,
        limit: int = 1000,
        max_concurrent: int | None = None,
        top_n: int = 5,
        top_industries_n: int = 3,
        target_states: list[str] | None = None,
        min_recommendation_score: float = 0.0,
        apply_financial_filter: bool = False,
        financial_filter_max_concurrent: int = 3,
    ) -> GoldenCrossRecommendationDTO:
        """골든크로스 추천 요약 (RecommendationService로 위임)

        - Top 종목: 대상 상태 후보 중 추천 점수 상위 N개
        - Top 업종: 대상 상태 후보에서 업종별 count 상위 N개
        """
        from src.application.domain.strategy.recommendation_service import (
            RecommendationService,
        )

        return await RecommendationService(session).recommend(
            market=market,
            stoch_threshold=stoch_threshold,
            gc_only=gc_only,
            include_etf=include_etf,
            limit=limit,
            max_concurrent=max_concurrent,
            top_n=top_n,
            top_industries_n=top_industries_n,
            target_states=target_states,
            min_recommendation_score=min_recommendation_score,
            apply_financial_filter=apply_financial_filter,
            financial_filter_max_concurrent=financial_filter_max_concurrent,
        )

    @staticmethod
    def _validate_recommendation_target_states(target_states: list[str]) -> list[str]:
        from src.application.domain.strategy.recommendation_service import RecommendationScorer

        return RecommendationScorer.validate_target_states(target_states)

    def _attach_recommendation_explainability(
        self,
        stock: GoldenCrossScanItemDTO,
        *,
        target_state_set: set[str],
        min_recommendation_score: float,
        financial_filter_applied: bool = False,
    ) -> GoldenCrossScanItemDTO:
        from src.application.domain.strategy.recommendation_service import RecommendationScorer

        return RecommendationScorer().attach_explainability(
            stock,
            target_state_set=target_state_set,
            min_recommendation_score=min_recommendation_score,
            financial_filter_applied=financial_filter_applied,
        )

    @transaction
    async def analyze_sell_signal(
        self,
        session: AsyncSession,
        symbol: str,
        stoch_overbought: float = 70.0,
        rsi_overbought: float = 70.0,
        entry_price: float | None = None,
        highest_price: float | None = None,
        trailing_stop_activated: bool = False,
        force_refresh: bool = False,
        use_scoring: bool = True,
        merge_strategy: str = "conservative",
        sell_mode: str = "hybrid",
        include_overlays: bool = True,
        trailing_stop_distance: float | None = None,
    ) -> SellSignalAnalysisDTO:
        """
        매도 시그널 분석 (SellStrategyService로 위임)

        Args:
            session: Database Session (@transaction이 주입)
            symbol: 종목코드
            stoch_overbought: Stochastic 과매수 임계값
            rsi_overbought: RSI 과매수 임계값
            entry_price: 진입가 (수익률 기반 동적 임계값 적용)
            highest_price: 포지션 최고가 (트레일링 스탑용)
            trailing_stop_activated: 트레일링 스탑 활성화 여부
            include_overlays: 개인 수급·시장 신용 오버레이 포함 여부
        """
        from src.application.domain.strategy.sell_strategy_service import SellStrategyService

        sell_service = SellStrategyService(session)
        return await sell_service.analyze_sell_signal(
            symbol=symbol,
            stoch_overbought=stoch_overbought,
            rsi_overbought=rsi_overbought,
            entry_price=entry_price,
            highest_price=highest_price,
            trailing_stop_activated=trailing_stop_activated,
            force_refresh=force_refresh,
            use_scoring=use_scoring,
            merge_strategy=merge_strategy,
            sell_mode=sell_mode,
            include_overlays=include_overlays,
            trailing_stop_distance=trailing_stop_distance,
        )

    # ==================== Analysis History Methods ====================

    @transaction
    async def save_analysis_history(
        self, session: AsyncSession, dto: AnalysisHistoryCreateDTO
    ) -> AnalysisHistoryDTO:
        """분석 이력 저장"""
        history_repo = self._get_analysis_repo(session)

        # sell_reasons를 JSON 문자열로 변환
        sell_reasons_json = None
        if dto.sell_reasons:
            sell_reasons_json = json.dumps(dto.sell_reasons, ensure_ascii=False)

        effective_highest = (
            effective_peak_price(
                current_price=dto.current_price,
                entry_price=dto.entry_price,
                highest_price=dto.highest_price,
            )
            if dto.analysis_type == "sell"
            else None
        )

        model = await history_repo.create(
            session=session,
            analysis_type=dto.analysis_type,
            symbol=dto.symbol,
            name=dto.name,
            current_price=dto.current_price,
            ma_short=dto.ma_short,
            ma_long=dto.ma_long,
            ma_gap_ratio=dto.ma_gap_ratio,
            stoch_k=dto.stoch_k,
            stoch_d=dto.stoch_d,
            gc_state=dto.gc_state,
            is_gc_active=dto.is_gc_active,
            rsi=dto.rsi,
            is_death_cross=dto.is_death_cross,
            is_stoch_overbought=dto.is_stoch_overbought,
            is_rsi_overbought=dto.is_rsi_overbought,
            sell_phase=dto.sell_phase,
            sell_stage=dto.sell_stage,
            sell_ratio_min=dto.sell_ratio_min,
            sell_ratio_max=dto.sell_ratio_max,
            sell_reasons=sell_reasons_json,
            analyzed_at=datetime.now(),
            entry_price=dto.entry_price,
            entry_date=dto.entry_date if dto.analysis_type == "sell" else None,
            highest_price=(
                Decimal(str(effective_highest)) if effective_highest is not None else None
            ),
            note=dto.note,
            is_active=dto.is_active if dto.is_active is not None else True,
            candle_count=dto.candle_count,
        )

        return self._history_to_dto(model)

    @transaction
    async def get_analysis_history(
        self, session: AsyncSession, history_id: int
    ) -> AnalysisHistoryDTO:
        """분석 이력 상세 조회"""
        history_repo = self._get_analysis_repo(session)
        model = await history_repo.get_by_id(history_id, session=session)

        if not model:
            raise NotFoundError(f"Analysis history not found: {history_id}")

        return self._history_to_dto(model)

    @transaction
    async def list_analysis_history(
        self,
        session: AsyncSession,
        analysis_type: str,
        is_active: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AnalysisHistoryListDTO:
        """분석 이력 목록 조회"""
        history_repo = self._get_analysis_repo(session)
        histories = await history_repo.get_by_type(
            analysis_type=analysis_type,
            is_active=is_active,
            limit=limit,
            offset=offset,
            session=session,
        )
        total_count = await history_repo.count_by_type(analysis_type, is_active, session=session)

        items = [self._history_to_dto(h) for h in histories]

        return AnalysisHistoryListDTO(
            items=items,
            total_count=total_count,
        )

    @transaction
    async def delete_analysis_history(self, session: AsyncSession, history_id: int) -> bool:
        """분석 이력 삭제"""
        history_repo = self._get_analysis_repo(session)
        return await history_repo.delete_by_id(history_id, session=session)

    @transaction
    async def set_analysis_history_active(
        self, session: AsyncSession, history_id: int, is_active: bool
    ) -> AnalysisHistoryDTO:
        """분석 이력 활성 추적 상태 변경"""
        history_repo = self._get_analysis_repo(session)
        updated = await history_repo.set_active(history_id, is_active, session=session)
        if not updated:
            raise NotFoundError(f"Analysis history not found: {history_id}")
        return self._history_to_dto(updated)

    @transaction
    async def update_analysis_history(
        self,
        session: AsyncSession,
        history_id: int,
        entry_price: Decimal | None = None,
        highest_price: Decimal | None = None,
        note: str | None = None,
        entry_date: date | None = None,
        clear_entry_date: bool = False,
    ) -> AnalysisHistoryDTO:
        """분석 이력 업데이트 (진입가, 진입일, 메모)

        진입가·진입일이 바뀌면 저장된 실주문 청산 판정을 지운다(다음 갱신에서 새 입력으로 재생).
        `clear_entry_date=True`면 진입일을 미상(null)으로 되돌린다.
        """
        history_repo = self._get_analysis_repo(session)

        # 기존 레코드 확인
        existing = await history_repo.get_by_id(history_id, session=session)
        if not existing:
            raise NotFoundError(f"Analysis history not found: {history_id}")

        # 업데이트할 필드 준비
        update_kwargs = {}
        peak_candidate: Decimal | None = None
        if entry_price is not None:
            update_kwargs["entry_price"] = entry_price
            effective = effective_peak_price(
                current_price=existing.current_price,
                entry_price=entry_price,
                highest_price=getattr(existing, "highest_price", None),
            )
            if effective is not None:
                peak_candidate = Decimal(str(effective))
        if highest_price is not None:
            existing_peak = getattr(existing, "highest_price", None)
            if existing_peak is not None and highest_price < existing_peak:
                raise StrategyError("highest_price cannot be decreased")
            peak_candidate = max(peak_candidate or highest_price, highest_price)
        if peak_candidate is not None:
            await history_repo.raise_highest_price(history_id, peak_candidate, session=session)
        if note is not None:
            update_kwargs["note"] = note
        if clear_entry_date:
            update_kwargs["entry_date"] = None
        elif entry_date is not None:
            update_kwargs["entry_date"] = entry_date
        position_changed = (
            (entry_price is not None and entry_price != getattr(existing, "entry_price", None))
            or (clear_entry_date and getattr(existing, "entry_date", None) is not None)
            or (entry_date is not None and entry_date != getattr(existing, "entry_date", None))
        )
        if position_changed:
            update_kwargs.update(cleared_live_exit_columns())

        if update_kwargs:
            await history_repo.update_by_id(history_id, session=session, **update_kwargs)

        # 업데이트된 레코드 반환
        updated = await history_repo.get_by_id(history_id, session=session)
        return self._history_to_dto(updated)

    def _get_analysis_repo(self, session: AsyncSession):
        """Analysis History Repository 획득 헬퍼"""
        if self.analysis_repo is not None:
            return self.analysis_repo
        # DI로 주입되지 않은 경우 임시 생성
        from src.adapters.database.repositories.analysis_history_repository import (
            AnalysisHistoryRepository,
        )

        return AnalysisHistoryRepository(session)

    def build_portfolio_cash_plan(
        self,
        histories: list,
        *,
        target_cash_ratio: float = 0.30,
        current_cash_ratio: float | None = None,
    ) -> PortfolioCashPlanDTO:
        """활성 매도 분석 이력 기준 사전 현금화 계획 (PortfolioCashPlanner로 위임)"""
        from src.application.domain.strategy.portfolio_cash_planner import (
            PortfolioCashPlanner,
        )

        return PortfolioCashPlanner().build(
            histories,
            target_cash_ratio=target_cash_ratio,
            current_cash_ratio=current_cash_ratio,
        )

    @transaction
    async def get_portfolio_cash_plan(
        self,
        session: AsyncSession,
        target_cash_ratio: float = 0.30,
        current_cash_ratio: float | None = None,
    ) -> PortfolioCashPlanDTO:
        """활성 매도 분석 이력 기반 포트폴리오 사전 현금화 계획"""
        history_repo = self._get_analysis_repo(session)
        histories = list(
            await history_repo.get_by_type(
                "sell", is_active=True, limit=200, offset=0, session=session
            )
        )
        enriched_histories = []

        from src.application.domain.strategy.sell_strategy_service import SellStrategyService

        sell_service = SellStrategyService(session)
        universe_repo = self._universe_repo(session)
        for model in histories:
            universe_stock = await universe_repo.get_by_symbol(model.symbol, session=session)
            resolved_name = model.name or (universe_stock.name if universe_stock else None)
            resolved_market = universe_stock.market if universe_stock else None
            try:
                live = await sell_service.analyze_sell_signal(
                    symbol=model.symbol,
                    entry_price=float(model.entry_price) if model.entry_price is not None else None,
                    highest_price=(
                        float(getattr(model, "highest_price"))
                        if getattr(model, "highest_price", None) is not None
                        else None
                    ),
                    force_refresh=True,
                    name=resolved_name,
                    market=resolved_market,
                )
                if live.highest_price is not None:
                    await history_repo.raise_highest_price(
                        model.id,
                        live.highest_price,
                        session=session,
                    )
                enriched_histories.append(
                    SimpleNamespace(
                        symbol=live.symbol,
                        name=live.name or resolved_name,
                        market=resolved_market,
                        sell_stage=(
                            live.final_stage.value
                            if hasattr(live.final_stage, "value")
                            else live.final_stage or live.sell_stage
                        ),
                        final_stage=live.final_stage,
                        sell_reasons=live.sell_stage_reasons or live.sell_reasons,
                        entry_price=live.entry_price,
                        highest_price=live.highest_price,
                        current_price=live.current_price,
                        is_death_cross=live.is_death_cross,
                        is_volume_sell_signal=live.is_volume_sell_signal,
                        is_volume_spike=live.is_volume_spike,
                        is_volume_peak=live.is_volume_peak,
                        overbought_sell_blocked=live.overbought_sell_blocked,
                        volume_ratio=live.volume_ratio,
                        **self._stored_live_exit_fields(model),
                    )
                )
            except Exception:
                try:
                    fallback_close = await sell_service.load_latest_close(
                        model.symbol, force_refresh=True
                    )
                except Exception:
                    fallback_close = float(model.current_price)
                fallback_highest = effective_peak_price(
                    current_price=fallback_close,
                    entry_price=model.entry_price,
                    highest_price=getattr(model, "highest_price", None),
                )
                fallback_stage = self._insufficient_data_stage(
                    entry_price=model.entry_price,
                    highest_price=getattr(model, "highest_price", None),
                    current_price=fallback_close,
                )
                if fallback_highest is not None:
                    await history_repo.raise_highest_price(
                        model.id,
                        Decimal(str(fallback_highest)),
                        session=session,
                    )
                enriched_histories.append(
                    SimpleNamespace(
                        symbol=model.symbol,
                        name=resolved_name,
                        market=resolved_market,
                        sell_phase="INSUFFICIENT_DATA",
                        analysis_status="INSUFFICIENT_DATA",
                        sell_stage=fallback_stage,
                        sell_reasons=self._decode_sell_reasons(model.sell_reasons)
                        + ["최신 기술 지표 분석 실패: 데이터 점검 필요"],
                        entry_price=model.entry_price,
                        highest_price=(
                            Decimal(str(fallback_highest)) if fallback_highest is not None else None
                        ),
                        current_price=Decimal(str(fallback_close)),
                        is_death_cross=model.is_death_cross,
                        is_volume_sell_signal=False,
                        is_volume_spike=False,
                        is_volume_peak=False,
                        overbought_sell_blocked=False,
                        volume_ratio=None,
                        **self._stored_live_exit_fields(model),
                    )
                )
        return self.build_portfolio_cash_plan(
            enriched_histories,
            target_cash_ratio=target_cash_ratio,
            current_cash_ratio=current_cash_ratio,
        )

    @transaction
    async def refresh_analysis_history(
        self, session: AsyncSession, analysis_type: str, market_data_service=None
    ) -> AnalysisHistoryRefreshResultDTO:
        """활성 추적 종목 분석 갱신"""
        import logging

        logger = logging.getLogger(__name__)
        errors: list[str] = []
        updated_items: list[AnalysisHistoryDTO] = []

        history_repo = self._get_analysis_repo(session)
        raw_active_symbols = await history_repo.get_active_symbols(analysis_type, session=session)

        # 메모 행(MEMO-BROADCAST-* 등) 등 종목코드 형식이 아닌 값은 분석 대상에서 제외.
        # 공백만 다른 원본 행이 공존해도 각 행을 개별 조회/갱신할 수 있도록
        # (raw, stripped) 쌍을 보존한다. DB 행 조회/갱신=raw, 외부 조회=stripped.
        symbol_pairs, skipped_symbols = split_valid_symbol_pairs(raw_active_symbols)
        if skipped_symbols:
            logger.info(
                f"[Refresh] Skipping non-symbol rows (memo etc.): {', '.join(skipped_symbols)}"
            )

        if not symbol_pairs:
            return AnalysisHistoryRefreshResultDTO(
                updated_count=0,
                items=[],
                errors=["No active tracking items found"],
            )

        logger.info(f"[Refresh] Refreshing {len(symbol_pairs)} {analysis_type} items")

        # 종목명 조회를 위한 유니버스 레포지토리
        universe_repo = self._universe_repo(session)
        sell_service = None
        if analysis_type == "sell":
            from src.application.domain.strategy.sell_strategy_service import (
                SellStrategyService,
            )

            sell_service = SellStrategyService(session)

        for db_symbol, symbol in symbol_pairs:
            # DB 행 조회/갱신에는 원본(raw) 값, KIS/유니버스 등 외부·정규화 조회에는
            # stripped 값(symbol)을 사용한다.
            latest = None
            try:
                # 종목명 조회 (DB에 없는 경우)
                stock_name = None
                latest = await history_repo.get_latest_by_symbol(
                    db_symbol, analysis_type, is_active=True, session=session
                )
                if latest and not latest.name:
                    # DB 유니버스에서 조회
                    universe_stock = await universe_repo.get_by_symbol(symbol, session=session)
                    if universe_stock and universe_stock.name:
                        stock_name = universe_stock.name
                    elif market_data_service:
                        # API 폴백 (일반주식 + ETF 지원)
                        try:
                            stock_name = await market_data_service.get_stock_name(symbol)
                        except Exception:
                            pass

                if analysis_type == "sell":
                    assert sell_service is not None
                    # force_refresh=True로 최신 데이터 요청
                    sell_result = await sell_service.analyze_sell_signal(
                        symbol=symbol,
                        entry_price=(
                            float(latest.entry_price)
                            if latest is not None and latest.entry_price is not None
                            else None
                        ),
                        highest_price=(
                            float(getattr(latest, "highest_price"))
                            if latest is not None
                            and getattr(latest, "highest_price", None) is not None
                            else None
                        ),
                        force_refresh=True,
                    )
                    sell_reasons_json = json.dumps(sell_result.sell_reasons, ensure_ascii=False)

                    if latest:
                        update_kwargs = {
                            "current_price": sell_result.current_price,
                            "ma_short": sell_result.ma_short,
                            "ma_long": sell_result.ma_long,
                            "ma_gap_ratio": sell_result.ma_gap_ratio,
                            "stoch_k": sell_result.stoch_k,
                            "stoch_d": sell_result.stoch_d,
                            "rsi": sell_result.rsi,
                            "is_death_cross": sell_result.is_death_cross,
                            "is_stoch_overbought": sell_result.is_stoch_overbought,
                            "is_rsi_overbought": sell_result.is_rsi_overbought,
                            "sell_phase": sell_result.sell_phase,
                            "sell_stage": (
                                sell_result.final_stage.value
                                if hasattr(sell_result.final_stage, "value")
                                else sell_result.final_stage or sell_result.sell_stage
                            ),
                            "sell_ratio_min": sell_result.final_ratio_min,
                            "sell_ratio_max": sell_result.final_ratio_max,
                            "sell_reasons": sell_reasons_json,
                            "analyzed_at": datetime.now(),
                        }
                        if stock_name:
                            update_kwargs["name"] = stock_name

                        await history_repo.update_by_id(latest.id, session=session, **update_kwargs)
                        if sell_result.highest_price is not None:
                            await history_repo.raise_highest_price(
                                latest.id,
                                sell_result.highest_price,
                                session=session,
                            )
                        updated = await history_repo.get_by_id(latest.id, session=session)
                        if updated:
                            # sell_result를 전달하여 실시간 지표(ADX, Volume 등) 포함
                            updated_items.append(self._history_to_dto(updated, sell_result))

                elif analysis_type == "buy":
                    from src.application.domain.strategy.buy_strategy_service import (
                        BuyStrategyService,
                    )

                    buy_service = BuyStrategyService(session=session)
                    # 단일 종목만 스캔 (force_refresh=True로 최신 데이터 요청)
                    scan_result = await buy_service.scan_symbols(
                        symbols=[{"symbol": symbol, "name": stock_name or symbol}],
                        gc_only=False,
                        force_refresh=True,
                    )

                    stock_data = scan_result.stocks[0] if scan_result.stocks else None
                    if stock_data and latest:
                        update_kwargs = {
                            "current_price": stock_data.current_price,
                            "ma_short": stock_data.ma_short,
                            "ma_long": stock_data.ma_long,
                            "ma_gap_ratio": stock_data.ma_gap_ratio,
                            "stoch_k": stock_data.stoch_k,
                            "stoch_d": stock_data.stoch_d,
                            "gc_state": stock_data.gc_state,
                            "is_gc_active": stock_data.is_gc_active,
                            "analyzed_at": datetime.now(),
                        }
                        if stock_name:
                            update_kwargs["name"] = stock_name

                        await history_repo.update_by_id(latest.id, session=session, **update_kwargs)
                        updated = await history_repo.get_by_id(latest.id, session=session)
                        if updated:
                            updated_items.append(self._history_to_dto(updated))

            except Exception as e:
                # 공백만 다른 행이 공존해도 구분되도록 raw(db_symbol) 기준.
                # 제어문자 포함 값이 로그/알림 형식을 깨지 않도록 repr 이스케이프.
                error_msg = f"{db_symbol!r}: {str(e)}"
                logger.warning(f"[Refresh] Error: {error_msg}")
                errors.append(error_msg)
                if analysis_type == "sell" and latest:
                    try:
                        latest_close = await sell_service.load_latest_close(
                            symbol, force_refresh=True
                        )
                        effective_highest = effective_peak_price(
                            current_price=latest_close,
                            entry_price=latest.entry_price,
                            highest_price=getattr(latest, "highest_price", None),
                        )
                        failure_reasons = json.dumps(
                            ["기술 지표 산출에 필요한 데이터 부족", str(e)],
                            ensure_ascii=False,
                        )
                        failure_stage = self._insufficient_data_stage(
                            entry_price=latest.entry_price,
                            highest_price=getattr(latest, "highest_price", None),
                            current_price=latest_close,
                        )
                        await history_repo.update_by_id(
                            latest.id,
                            session=session,
                            sell_phase="INSUFFICIENT_DATA",
                            sell_stage=failure_stage,
                            sell_ratio_min=1.0 if failure_stage == "EXIT_ALL" else 0.0,
                            sell_ratio_max=1.0 if failure_stage == "EXIT_ALL" else 0.0,
                            sell_reasons=failure_reasons,
                            current_price=Decimal(str(latest_close)),
                            analyzed_at=datetime.now(),
                        )
                        if effective_highest is not None:
                            await history_repo.raise_highest_price(
                                latest.id,
                                Decimal(str(effective_highest)),
                                session=session,
                            )
                        updated = await history_repo.get_by_id(latest.id, session=session)
                        if updated:
                            updated_items.append(self._history_to_dto(updated))
                    except Exception as persist_error:
                        persist_error_msg = (
                            f"{db_symbol!r}: insufficient-data 상태 저장 실패: " f"{persist_error}"
                        )
                        logger.warning(f"[Refresh] Error: {persist_error_msg}")
                        errors.append(persist_error_msg)

            if analysis_type == "sell":
                await self._refresh_live_exit_for_symbol(
                    session, history_repo, db_symbol, symbol, updated_items, errors
                )

        return AnalysisHistoryRefreshResultDTO(
            updated_count=len(updated_items),
            items=updated_items,
            errors=errors,
        )

    # ==================== 실주문 청산 판정 (strategy/live_exit.py) ====================

    @staticmethod
    def _stored_live_exit_fields(model) -> dict:
        """현금 계획 입력용: 저장된 실주문 청산 판정(갱신 시 계산된 값)을 그대로 전달한다."""
        live = live_exit_dto_from_model(model)
        return {
            "live_exit_triggered": live.triggered,
            "live_exit_reason": live.reason_name if live.triggered else None,
        }

    async def _load_confirmed_candles(
        self, session: AsyncSession, symbol: str, entry_date: date | None, now: datetime
    ):
        """DB에 저장된 일봉을 진입일 이전 워밍업 구간부터 읽는다.

        공용 로더는 캐시 경로에서 최근 min_candles+50봉만 돌려주므로(재생에 필요한 진입 이전
        구간이 잘린다) 범위 조회를 쓴다. DB에는 확정 봉만 저장된다(save_candles_bulk 가드).
        """
        from src.adapters.database.repositories.ohlcv_repository import OHLCVRepository

        config = GoldenCrossConfigDTO()
        fetch_days = max(config.lookback_days, int((config.ma_config.long_period + 20) * 1.6))
        anchor = entry_date or now.date()
        start = datetime(anchor.year, anchor.month, anchor.day, tzinfo=timezone.utc) - timedelta(
            days=fetch_days + 30
        )
        return await OHLCVRepository(session).get_candles_to_dataframe(
            symbol=symbol, start_date=start, end_date=now.astimezone(timezone.utc), interval="1d"
        )

    async def _evaluate_tracked_live_exit(
        self, session: AsyncSession, symbol: str, row, now: datetime
    ) -> LiveExitResult:
        """추적 행 하나를 실주문 청산 규칙으로 판정한다(추적 목록은 항상 기본 설정 기준)."""
        entry_date = getattr(row, "entry_date", None)
        try:
            candles = await self._load_confirmed_candles(session, symbol, entry_date, now)
            return evaluate_tracked_position(
                GoldenCrossConfigDTO(),
                candles,
                entry_price=row.entry_price,
                entry_date=entry_date,
                now=now,
                config_source=CONFIG_SOURCE_DEFAULT,
            )
        except Exception as exc:  # 판정 실패가 참고 분석 저장을 막지 않게 한다
            return unavailable(f"판정 실패: {exc}")

    async def _refresh_live_exit_for_symbol(
        self,
        session: AsyncSession,
        history_repo,
        db_symbol: str,
        symbol: str,
        updated_items: list[AnalysisHistoryDTO],
        errors: list[str],
    ) -> None:
        """종목의 활성 추적 행 전부를 판정·저장하고 응답 항목에 반영한다.

        참고 분석(analyze_sell_signal)의 성공·실패와 무관하게 실행한다. 같은 종목에 진입가·진입일이
        다른 활성 행이 여러 개면 행마다 따로 판정한다(참고 분석은 최신 행만 갱신한다).
        """
        now = datetime.now(timezone.utc)
        try:
            rows = await history_repo.get_active_by_symbol(db_symbol, "sell", session=session)
        except Exception as exc:
            errors.append(f"{db_symbol!r}: 실주문 청산 판정 대상 조회 실패: {exc}")
            return
        for row in rows:
            result = await self._evaluate_tracked_live_exit(session, symbol, row, now)
            try:
                await history_repo.update_by_id(
                    row.id, session=session, **live_exit_to_columns(result, now)
                )
            except Exception as exc:
                errors.append(f"{db_symbol!r}: 실주문 청산 판정 저장 실패: {exc}")
                continue
            live_dto = live_exit_to_dto(result, now)
            existing = next((item for item in updated_items if item.id == row.id), None)
            if existing is not None:
                existing.live_exit = live_dto
                existing.entry_date = getattr(row, "entry_date", None)
                continue
            refreshed = await history_repo.get_by_id(row.id, session=session)
            if refreshed is not None:
                updated_items.append(self._history_to_dto(refreshed))

    def _history_to_dto(
        self, model, sell_result: "SellSignalAnalysisDTO | None" = None
    ) -> AnalysisHistoryDTO:
        """AnalysisHistoryModel을 DTO로 변환

        Args:
            model: AnalysisHistoryModel 인스턴스
            sell_result: 매도 분석 결과 (선택적, 실시간 지표 포함용)
        """
        sell_reasons = None
        if model.sell_reasons:
            try:
                sell_reasons = json.loads(model.sell_reasons)
            except (json.JSONDecodeError, TypeError):
                sell_reasons = [model.sell_reasons] if model.sell_reasons else None

        # Phase 정보 조회
        sell_phase = model.sell_phase or "NONE"
        phase_info = SELL_PHASE_INFO.get(sell_phase, SELL_PHASE_INFO["NONE"])
        analysis_status = "INSUFFICIENT_DATA" if sell_phase == "INSUFFICIENT_DATA" else "READY"

        # 기본 DTO 필드
        dto_kwargs = {
            "id": model.id,
            "analysis_type": model.analysis_type,
            "symbol": model.symbol,
            "name": model.name,
            "current_price": model.current_price,
            "analysis_status": analysis_status,
            "ma_short": model.ma_short,
            "ma_long": model.ma_long,
            "ma_gap_ratio": model.ma_gap_ratio,
            "stoch_k": model.stoch_k,
            "stoch_d": model.stoch_d,
            "gc_state": model.gc_state,
            "is_gc_active": model.is_gc_active,
            "rsi": model.rsi,
            "is_death_cross": model.is_death_cross,
            "is_stoch_overbought": model.is_stoch_overbought,
            "is_rsi_overbought": model.is_rsi_overbought,
            "sell_phase": sell_phase,
            "sell_phase_name": phase_info["name"],
            "sell_phase_action": phase_info["action"],
            "sell_reasons": sell_reasons,
            "sell_stage": getattr(model, "sell_stage", None),
            "sell_ratio_min": getattr(model, "sell_ratio_min", None),
            "sell_ratio_max": getattr(model, "sell_ratio_max", None),
            "analyzed_at": model.analyzed_at,
            "entry_price": model.entry_price,
            "entry_date": getattr(model, "entry_date", None),
            "highest_price": getattr(model, "highest_price", None),
            "live_exit": live_exit_dto_from_model(model),
            "note": model.note,
            "is_active": model.is_active,
            "candle_count": model.candle_count,
            "created_at": model.created_at,
            "updated_at": model.updated_at,
        }

        persisted_stage = getattr(model, "sell_stage", None)
        if persisted_stage in SELL_STAGE_INFO:
            persisted_stage_info = SELL_STAGE_INFO[persisted_stage]
            dto_kwargs.update(
                {
                    "sell_stage_name": persisted_stage_info["name"],
                }
            )

        if analysis_status == "INSUFFICIENT_DATA":
            stage_value = self._insufficient_data_stage(
                entry_price=model.entry_price,
                highest_price=getattr(model, "highest_price", None),
                current_price=model.current_price,
            )
            stage_info = SELL_STAGE_INFO[stage_value]
            dto_kwargs.update(
                {
                    "sell_stage": stage_value,
                    "sell_stage_name": stage_info["name"],
                    "sell_ratio_min": 1.0 if stage_value == "EXIT_ALL" else 0.0,
                    "sell_ratio_max": 1.0 if stage_value == "EXIT_ALL" else 0.0,
                }
            )

        # sell_result가 있으면 실시간 지표 추가 (DB에 없는 필드들)
        if sell_result is not None:
            stage_value = (
                sell_result.final_stage.value
                if hasattr(sell_result.final_stage, "value")
                else sell_result.final_stage or sell_result.sell_stage
            )
            stage_info = SELL_STAGE_INFO.get(stage_value, SELL_STAGE_INFO["HOLD"])
            dto_kwargs.update(
                {
                    # 비중축소 분석
                    "sell_stage": stage_value,
                    "sell_stage_name": stage_info["name"],
                    "sell_ratio_min": sell_result.final_ratio_min or sell_result.sell_ratio_min,
                    "sell_ratio_max": sell_result.final_ratio_max or sell_result.sell_ratio_max,
                    # 거래량 분석
                    "volume_ratio": sell_result.volume_ratio,
                    "is_volume_spike": sell_result.is_volume_spike,
                    "is_volume_sell_signal": sell_result.is_volume_sell_signal,
                    # ADX 분석
                    "adx": sell_result.adx,
                    "plus_di": sell_result.plus_di,
                    "minus_di": sell_result.minus_di,
                    "is_strong_uptrend": sell_result.is_strong_uptrend,
                    "overbought_sell_blocked": sell_result.overbought_sell_blocked,
                    # 과열 보조지표
                    "is_personal_buying_overheated": sell_result.is_personal_buying_overheated,
                    "market_credit_label": sell_result.market_credit_label,
                    "is_market_credit_overheated": sell_result.is_market_credit_overheated,
                    # candle_count
                    "candle_count": sell_result.candle_count,
                }
            )

        return AnalysisHistoryDTO(**dto_kwargs)

    @staticmethod
    def _decode_sell_reasons(raw_reasons) -> list[str]:
        if not raw_reasons:
            return []
        if isinstance(raw_reasons, list):
            return [str(reason) for reason in raw_reasons]
        try:
            decoded = json.loads(raw_reasons)
            return decoded if isinstance(decoded, list) else [str(decoded)]
        except (json.JSONDecodeError, TypeError):
            return [str(raw_reasons)]

    @staticmethod
    def _insufficient_data_stage(*, entry_price, highest_price, current_price) -> str:
        """지표 부족 시에도 가격 기반 긴급 손절을 HOLD보다 먼저 보존한다."""
        from src.application.domain.strategy.risk_contract import (
            is_peak_drawdown_stop_triggered,
        )

        if is_peak_drawdown_stop_triggered(
            current_price=current_price,
            entry_price=entry_price,
            highest_price=highest_price,
            stop_ratio=DEFAULT_PEAK_DRAWDOWN_STOP_RATIO,
        ):
            return "EXIT_ALL"
        return "INSUFFICIENT_DATA"

    # ==================== Sell Signal Helper Methods ====================

    @transaction
    async def get_symbol_state_for_sell_signal(
        self,
        session: AsyncSession,
        strategy_id: int,
        symbol: str,
    ) -> dict | None:
        """
        매도 시그널용 종목 상태 조회

        Router에서 session 없이 Repository 호출이 어려워 Service에서 처리
        """
        state_repo = self._symbol_state_repo(session)
        state = await state_repo.get_by_strategy_and_symbol(strategy_id, symbol, session=session)
        if not state:
            return None

        # 전략의 트레일링 거리(프리셋별 0.05/0.07/0.10)를 매도 분석에 그대로 전달한다.
        trailing_stop_distance: float | None = None
        strategy = await self.strategy_repo.get_by_id(strategy_id, session=session)
        if strategy is not None and strategy.config_json:
            try:
                risk = json.loads(strategy.config_json).get("risk_config") or {}
                if risk.get("trailing_stop_distance") is not None:
                    trailing_stop_distance = float(risk["trailing_stop_distance"])
            except (TypeError, ValueError):
                trailing_stop_distance = None

        return {
            "entry_price": float(state.entry_price) if state.entry_price else None,
            "highest_price": float(state.highest_price) if state.highest_price else None,
            "trailing_stop_activated": state.trailing_stop_activated,
            "trailing_stop_distance": trailing_stop_distance,
        }

    @transaction
    async def evaluate_live_exit_for_symbol(
        self,
        session: AsyncSession,
        symbol: str,
        strategy_id: int | None = None,
        entry_price: float | None = None,
    ):
        """단일 종목 매도 분석 API용 실주문 청산 판정.

        - strategy_id가 있으면 그 전략의 설정과 **저장된 포지션 상태**(진입가·진입 시각·최고가·
          트레일링 플래그)로 마지막 확정 봉을 평가한다(엔진 1회 실행과 같은 입력).
          요청으로 받은 진입가·최고가는 쓰지 않는다.
        - 없으면 요청의 진입가만으로 기본 설정 기준 평가(진입일을 모르므로 일부 규칙 미평가).
        """
        now = datetime.now(timezone.utc)
        try:
            candles = await self._load_confirmed_candles(session, symbol, None, now)
            if strategy_id is None:
                result = evaluate_tracked_position(
                    GoldenCrossConfigDTO(),
                    candles,
                    entry_price=entry_price,
                    entry_date=None,
                    now=now,
                    config_source=CONFIG_SOURCE_DEFAULT,
                )
                return live_exit_to_dto(result, now)

            source = f"strategy:{strategy_id}"
            state = await self._symbol_state_repo(session).get_by_strategy_and_symbol(
                strategy_id, symbol, session=session
            )
            strategy = await self.strategy_repo.get_by_id(strategy_id, session=session)
            if state is None or strategy is None:
                return live_exit_to_dto(
                    unavailable("전략의 종목 상태 없음", config_source=source), now
                )
            config = GoldenCrossConfigDTO(**json.loads(strategy.config_json or "{}"))
            result = evaluate_with_stored_state(
                config,
                candles,
                in_position=str(state.state) == "IN_POSITION",
                entry_price=state.entry_price,
                entry_date=state.entry_date,
                highest_price=state.highest_price,
                trailing_stop_activated=bool(state.trailing_stop_activated),
                now=now,
                config_source=source,
            )
            return live_exit_to_dto(result, now)
        except Exception as exc:
            return live_exit_to_dto(unavailable(f"판정 실패: {exc}"), now)

    @transaction
    async def get_stock_name_for_sell_signal(
        self,
        session: AsyncSession,
        symbol: str,
    ) -> str | None:
        """
        매도 시그널용 종목명 조회

        DB 유니버스에서 종목명 조회
        """
        universe_repo = self._universe_repo(session)
        stock = await universe_repo.get_by_symbol(symbol, session=session)
        if stock and stock.name:
            return stock.name
        return None
