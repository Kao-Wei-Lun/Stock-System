"""
QuantVision Pro — Shared provider instances.

Centralises all service provider singletons so that routers can
import them without circular dependency issues.
"""

from alert_engine import AlertEngine
from data_fetcher import DataFetcher
from database import db
from fubon_data_fetcher import HybridDataFetcher
from fubon_futopt_provider import FubonFutoptProvider
from fubon_market_snapshot_provider import FubonMarketSnapshotProvider
from fubon_realtime_pool import FubonRealtimeSubscriptionPool
from fubon_history_pool import FubonHistoryPool
from fubon_symbols import (
    is_exact_futopt_contract,
    is_futopt_base_alias,
    supports_fubon_stock_realtime_ticker,
    tw_ticker_to_fubon,
)
from fubon_quote_provider import FubonQuoteProvider, HybridQuoteProvider
from external_notifications import ExternalNotificationDispatcher
from fubon_provider import FubonSDKManager
from fundamentals_provider import FundamentalsProvider
from fx_rate_provider import TaifexDailyFxRateProvider
from market_intelligence import MacroSnapshotProvider, MarketEventProvider, NewsProvider
from quote_provider import YahooFinanceQuoteProvider
from screener_engine import ScreenerEngine
from taiwan_chip_provider import TaiwanChipProvider
from taiwan_security_status import TaiwanSecurityStatusService
from ws_manager import ConnectionManager
from opportunity_service import OpportunityService
from company_evidence import CompanyEvidenceService
from pathlib import Path
from capital_flow import CapitalFlowService

_yahoo_fetcher = DataFetcher()
fubon_manager = FubonSDKManager()
fetcher = HybridDataFetcher(_yahoo_fetcher, fubon_manager)
yahoo_quote_provider = YahooFinanceQuoteProvider(_yahoo_fetcher)
fubon_quote_provider = FubonQuoteProvider(fubon_manager)
fubon_futopt_provider = FubonFutoptProvider(fubon_manager)
fubon_market_snapshot_provider = FubonMarketSnapshotProvider(fubon_manager, db=db)
capital_flow_service = CapitalFlowService(Path(__file__).resolve().parents[1] / 'log')
opportunity_service = OpportunityService(db, fetcher, Path(__file__).resolve().parents[1] / 'log',
                                           snapshot_provider=fubon_market_snapshot_provider, pipeline_mode=True, capital_flow=capital_flow_service)
company_evidence_service = CompanyEvidenceService(Path(__file__).resolve().parents[1]/'log')
from market_news_service import market_news_service
from market_news_sources import register_market_sources
register_market_sources(market_news_service, company_evidence_service, fubon_futopt_provider)
async def _enrich_market_items(items):
    from market_news_entities import enrich
    # One bulk local metadata read, no remote ticker queries or watchlist limit.
    roster = await db._fetchall('SELECT ticker,name,sector FROM stock_info')
    return await __import__('isolated_io').run_io('news-enrich', enrich, items, roster)
market_news_service.enricher = _enrich_market_items


async def _resolve_realtime_futopt_contract(ticker: str) -> dict | None:
    # AUTO follows the currently tradable TAIFEX session.  This is important on
    # expiry day, when the night session has already rolled to the next contract
    # while the expiring contract can still appear in the regular-session list.
    return await fubon_futopt_provider.resolve_contract(ticker, session="AUTO")


fubon_realtime_pool = FubonRealtimeSubscriptionPool(
    fubon_manager,
    resolve_futopt_contract=_resolve_realtime_futopt_contract,
)
fubon_history_pool = FubonHistoryPool(
    fubon_realtime_pool.get_stock_history_managers,
    fubon_realtime_pool.stock_candle_budget,
)
fetcher.configure_history_provider(fubon_history_pool)
from stock_minute_ingestion import MinuteIngestion
minute_ingestion = MinuteIngestion(db, fubon_history_pool, Path(__file__).resolve().parents[1]/'log',
                                   budget=fubon_realtime_pool.stock_candle_budget)
from history_quota_monitor import HistoryQuotaMonitor
history_quota_monitor = HistoryQuotaMonitor(
    fubon_history_pool, Path(__file__).resolve().parents[1] / "log" / "history_quota",
)
from flow_stream import StockFlowStream
stock_flow_stream = StockFlowStream(Path(__file__).resolve().parents[1]/'log', fubon_realtime_pool, fubon_manager)
opportunity_service.flow_stream = stock_flow_stream
from stock_plan_service import StockPlanService
stock_plan_service = StockPlanService(db, Path(__file__).resolve().parents[1]/'log', minute_ingestion)
opportunity_service.stock_plans = stock_plan_service
from stock_research_runs import StockResearchService
stock_research_service = StockResearchService(db, stock_plan_service, Path(__file__).resolve().parents[1]/'log')

from stock_research_pipeline import ResearchPipeline
stock_research_pipeline = ResearchPipeline(db, stock_plan_service, stock_research_service, Path(__file__).resolve().parents[1]/'log')
from afterhours_context import AfterhoursContextService
afterhours_context_service = AfterhoursContextService(db, stock_plan_service, Path(__file__).resolve().parents[1]/'log')
fubon_futopt_provider.configure_margin_manager_provider(fubon_realtime_pool.get_futures_manager)
quote_provider = HybridQuoteProvider(fubon_quote_provider, yahoo_quote_provider)
external_notifier = ExternalNotificationDispatcher.from_env()
alert_engine = AlertEngine(db, quote_provider, external_notifier=external_notifier)
market_event_provider = MarketEventProvider()
news_provider = NewsProvider()
macro_snapshot_provider = MacroSnapshotProvider(DataFetcher(quote_lane='macro-read'))
fundamentals_provider = FundamentalsProvider()
taiwan_chip_provider = TaiwanChipProvider(fetcher)
from report_data_repair import ReportDataRepair
report_data_repair = ReportDataRepair(db,fetcher,taiwan_chip_provider,Path(__file__).resolve().parents[1]/'log')
security_status_service = TaiwanSecurityStatusService(db)
screener_engine = ScreenerEngine()
latest_public_fx_provider = TaifexDailyFxRateProvider()
ws_manager = ConnectionManager()


def _fubon_stock_channels() -> tuple[str, ...]:
    if fubon_manager.ws_mode == "Normal":
        return ("aggregates", "books", "candles")
    return ("trades", "books")


def _fubon_futopt_channels() -> tuple[str, ...]:
    if fubon_manager.ws_mode == "Normal":
        return ("aggregates", "books", "candles")
    return ("trades", "books")


def _subscribe_fubon_streams(ticker: str) -> None:
    normalized = str(ticker or "").strip()
    if not normalized:
        return
    # Dynamic near-month aliases such as *TMFF and *TXFF must enter the
    # realtime pool as the requested ticker. The pool resolves them to the
    # physical contract and maps books/quotes back to the alias used by UI.
    if not supports_fubon_stock_realtime_ticker(normalized) and not (
        is_exact_futopt_contract(normalized) or is_futopt_base_alias(normalized)
    ):
        return
    fubon_realtime_pool.track_ticker(normalized, source="ws")


def _unsubscribe_fubon_streams(ticker: str) -> None:
    normalized = str(ticker or "").strip()
    if not normalized:
        return
    fubon_realtime_pool.untrack_ticker(normalized, source="ws")


ws_manager.configure_market_data_hooks(
    on_first_subscribe=_subscribe_fubon_streams,
    on_last_unsubscribe=_unsubscribe_fubon_streams,
)
