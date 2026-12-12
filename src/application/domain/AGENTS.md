# DOMAIN KNOWLEDGE BASE

## OVERVIEW
Business orchestration layer: services, engines, schedulers, DTOs, and trading policy. Keep it
framework-free and route-free.

## STRUCTURE
```text
domain/
|-- access_log/    # access log query, stats, retention cleanup
|-- admin_auth/    # admin ID/PW login, Redis session, IP lockout (fail-closed)
|-- account/       # balance and position use cases
|-- auth/          # KIS token and approval-key use cases
|-- backtest/      # simulation engine, data loader, order/position managers, walk-forward, live-parity replay
|-- market_data/   # current price, orderbook, candles
|-- ohlcv/         # cache manager, warmup/core loaders, scheduler
|-- order/         # order lifecycle and pacing/risk workflow
|-- paper_trade/   # paper ledger/bridge (not wired to the live scheduler)
|-- recommendation/ # candidate scan, rule sets, walk-forward validation
|-- risk/          # reusable guards such as SafetyGuard
|-- screener/      # Naver/value stock screening
`-- strategy/      # golden-cross, sell signal, universe, schedulers, notifications
```

## WHERE TO LOOK
| Task | Location | Notes |
|------|----------|-------|
| Strategy CRUD (facade) | `strategy/strategy_service.py` | facade; delegates universe/recommendation/cash-plan collaborators |
| Universe refresh | `strategy/universe_service.py` | KRX scraping via `adapters/external/krx/kind_client.py` |
| Recommendation scoring | `strategy/recommendation_service.py` | scan → financial filter → score → Top-N |
| Golden-cross candidate scan | `strategy/buy_strategy_service.py` | scan concurrency and financial filters |
| Sell signal analysis | `strategy/sell_strategy_service.py` | load/overlay/score/format stages; `ScoreRule` in `sell_score_rules.py` |
| Telegram/ops alerts | `strategy/notification_scheduler.py` | wiring; payloads in `alert_builders.py`, dedupe in `notification_dedupe.py` |
| OHLCV cache warmup | `ohlcv/warmup_service.py`, `ohlcv/core_loader.py` | KIS paging and freshness policy |
| Backtest facade | `backtest/service.py` | wraps engine and result summaries |
| Live golden-cross execution | `strategy/golden_cross_engine.py` | kill-switch, regime gate, closing-auction orders, `reconcile_open_orders` |
| Market regime gate | `strategy/market_regime.py` | shared ADX gate; scan/alerts fail-open, live fail-closed |
| Risk guard | `risk/safety_guard.py` | market-crash (-2%) and per-run new-entry cap 3; no other limits (max holdings/allocation live in strategy config) |
| Order operations | `order/service.py` | KIS order calls and repository updates |
| Common indicators | `../common/indicators.py` | shared technical indicators, not strategy-only |
| Access log use cases | `access_log/service.py` | owns its own session via `@transaction`; called from `api/access_log_router.py` |

> Note: the legacy Bollinger `strategy/engine.py` was removed; only `golden_cross` strategies run via the scheduler.

## CONVENTIONS
- Services own policy: cache TTL choices, risk limits, scan filters, scheduler timing, retry budgets,
  and DTO shaping.
- External I/O goes through `src/adapters/*`; direct `httpx`, Redis, or SQLAlchemy model work in
  domain should be limited to established patterns already present in that service.
- Accept `AsyncSession | None` only where existing services support both repository-backed and
  read-only/network-only execution.
- Raise domain/application exceptions from `application/common/exceptions.py`; avoid leaking KIS,
  SQLAlchemy, or provider-specific exceptions to routers.
- Public service methods should be async when they touch KIS, DB, Redis, Telegram, or schedulers.

## ANTI-PATTERNS
- No FastAPI `Request`, `Response`, `APIRouter`, or dependency aliases in domain services.
- No route response wrapping here; `ResponseDTO` is an interface concern unless a shared DTO already
  requires it.
- No business decisions in adapters to compensate for missing domain logic.
- No live order submission from background jobs without existing safety guards and settings gates.

## TESTING NOTES
- Put domain tests under `tests/domain/`; `risk/` already uses a nested package pattern.
- Existing tests use inline fixtures and `@pytest.mark.asyncio`; there is no shared `conftest.py`.
- High-value existing coverage: order ops, notification scheduler, golden-cross, sell strategy,
  OHLCV loader, transaction decorator, screener.
