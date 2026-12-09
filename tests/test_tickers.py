"""A record naming its listing by `ticker` alone, under a venue, and no
`symbol`: placed and priced by that ticker where the venue is one this plugin
lists (`ticker_venues`) and the record is a stock or a fund
(`ticker_asset_classes`), on the connectivity `Trading` and the data role's
`Lake` alike. From SDK 0.39.0 a placement is sent only under the symbol the
record holds under Alpaca's source: where it holds none, its ticker is looked
up in Alpaca's assets (`listed_symbols`), the one row equal to it resolved
onto the record, and the record's symbol sent. SIMULATED ONLY: the simulated
brokerage and the synthetic exchange, nothing reaching Alpaca."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from meridian.plugin.v1 import operations_pb2 as ops
from meridian.roles.connectivity import ListedSymbol, Trader
from meridian.suites import Recorder

from alpaca.__main__ import Process, Trading
from alpaca.broker import NoKey
from alpaca.convert import US_COMPOSITE
from alpaca.settings import Config
from alpaca.venue import AlpacaVenue, listed_symbols
from trading_cases import INSTRUMENT, Rig, clock, placement

from conftest import Clock, synthetic_lake

#: Nasdaq's venue master ID, as the venue master answers its MIC here.
NASDAQ = "VEN-01M5XZVVMW5WSASNRRYCFJ0NAS"
#: NYSE's and NYSE Arca's venue master IDs, as answered here.
NYSE = "VEN-01M5XZVVMW5WSASNRRYCFJ0NYS"
ARCA = "VEN-01M5XZVVMW5WSASNRRYCFJ0ARC"
#: A venue this plugin does not list.
ELSEWHERE = "VEN-01M5XZVVMW5WSASNRRYCFJ0LSE"
HELD = "the instrument's record holds no symbol under alpaca"
#: Why a record holding a ticker under no venue listed is not placed.
NO_TICKER = f"{HELD}, and no ticker under a venue this connection routes to"
#: Each MIC's venue master ID, as ResolveVenue answers it here.
VENUES = {"XNAS": NASDAQ, "XNYS": NYSE, "ARCX": ARCA, "XLON": ELSEWHERE}


def ticker_only(
    ticker: str, venue: str, asset_class: ops.AssetClass = ops.ASSET_CLASS_EQUITY
) -> ops.InstrumentRecord:
    """A record the platform minted: its listing by `ticker` under `venue`."""
    return ops.InstrumentRecord(
        instrument_id=INSTRUMENT,
        currency="USD",
        asset_class=asset_class,
        identifiers=[ops.Identifier(scheme="ticker", value=ticker, source=venue)],
    )


def by_mic(params: Any) -> ops.ResolveVenueResult:
    (named,) = params.identifiers
    known = VENUES.get(named.value, "")
    return ops.ResolveVenueResult(found=bool(known), venue=ops.VenueRecord(venue_id=known))


class Core:
    """The deployment's record as core answers: read whole, and a resolve
    joining the symbol asked onto it, where `joins` (this plugin holds the
    data and custody roles, which may record one)."""

    def __init__(self, recorder: Recorder, record: ops.InstrumentRecord, joins: bool) -> None:
        self.record, self.joins = record, joins
        self.resolved: list[ops.ResolveIdentifierParams] = []
        recorder.answer("ResolveInstrument", self.read)
        recorder.answer("ResolveIdentifier", self.resolve)

    def read(self, _: Any) -> ops.ResolveInstrumentResult:
        held = ops.InstrumentRecord()
        held.CopyFrom(self.record)
        return ops.ResolveInstrumentResult(found=True, instrument=held)

    def resolve(self, params: ops.ResolveIdentifierParams) -> ops.ResolveIdentifierResult:
        self.resolved.append(params)
        if self.joins:
            for asked in params.identifiers:
                if asked.scheme == "symbol":
                    self.record.identifiers.append(
                        ops.Identifier(
                            scheme="symbol", value=asked.value, source=asked.source,
                            valid_from_ns=params.as_of_ns,
                        )
                    )  # fmt: skip
        return ops.ResolveIdentifierResult(found=True, instrument_id=self.record.instrument_id)


class Routed(Rig):
    """The plugin's rig, its Trader listing the venues and asset classes
    `Trading` lists, and looking a ticker up as `Trading` does."""

    def make(self) -> Trader:
        assert isinstance(self.venue, AlpacaVenue)
        alpaca = self.venue
        trader = Trader(
            lambda: self.venue,
            now=clock,
            sent=self.sent,
            enabled=self.enabled,
            scope=lambda: self.scope,
            watched=self.watched,
            market_zone=self.market_zone,
            latency=self.latency,
            ticker_venues=Trading.ticker_venues,
            ticker_asset_classes=Trading.ticker_asset_classes,
            listed_symbols=lambda ticker, _venue: listed_symbols(alpaca, ticker),
        )
        self.recorder.bind(trader)
        trader.started.set()
        return trader


def placed_for(record: ops.InstrumentRecord, joins: bool = True) -> tuple[Recorder, Routed, Core]:
    recorder = Recorder("alpaca")
    recorder.answer("ResolveVenue", by_mic)
    rig = Routed(recorder)
    core = Core(recorder, record, joins)
    held = placement()
    rig.holds(held)
    asyncio.run(rig.hear(held))
    return recorder, rig, core


def sent_symbols(rig: Routed) -> list[str]:
    return [o["symbol"] for o in rig.brokerage.held["orders"] if o["id"].startswith("syn-ord-")]


def looked_up(rig: Routed) -> list[str]:
    return [path for method, path in rig.brokerage.asked if path.startswith("/v2/assets/")]


def refused(recorder: Recorder, rig: Routed) -> str:
    """The refusal's reason, asserting nothing was sent."""
    assert sent_symbols(rig) == []
    (rejected,) = recorder.on("ReportPlacement")
    assert rejected.event == ops.PLACEMENT_EVENT_REJECTED
    assert rejected.rejection_reason == ops.REJECTION_REASON_UNSUPPORTED
    kept = rig.store.get(rejected.raw_record.key)
    assert kept is not None
    why: str = kept["stated"]["why"]
    return why


def joined(core: Core) -> list[tuple[str, str, str]]:
    (resolved,) = core.resolved
    return [(i.scheme, i.value, i.source) for i in resolved.identifiers]


# ── Placed: the symbol Alpaca lists, resolved onto the record, then sent ──


def test_a_ticker_under_the_us_composite_is_sent_as_the_symbol_resolved() -> None:
    recorder, rig, core = placed_for(ticker_only("AAPL", US_COMPOSITE))
    assert looked_up(rig) == ["/v2/assets/AAPL"]
    assert joined(core) == [("ticker", "AAPL", US_COMPOSITE), ("symbol", "AAPL", "alpaca")]
    assert sent_symbols(rig) == ["AAPL"]
    (sent,) = recorder.on("ReportPlacement")
    assert sent.event == ops.PLACEMENT_EVENT_ACKNOWLEDGED


def test_a_ticker_under_nasdaqs_mic_is_sent_as_the_symbol_resolved() -> None:
    recorder, rig, core = placed_for(ticker_only("AAPL", "XNAS"))
    assert joined(core) == [("ticker", "AAPL", "XNAS"), ("symbol", "AAPL", "alpaca")]
    assert sent_symbols(rig) == ["AAPL"]
    (sent,) = recorder.on("ReportPlacement")
    assert sent.event == ops.PLACEMENT_EVENT_ACKNOWLEDGED


def test_a_share_class_alpaca_lists_as_its_ticker_is_sent_under_it() -> None:
    recorder, rig, core = placed_for(ticker_only("BRK.B", "XNYS"))
    assert joined(core) == [("ticker", "BRK.B", "XNYS"), ("symbol", "BRK.B", "alpaca")]
    assert sent_symbols(rig) == ["BRK.B"]


def test_a_symbol_not_recorded_on_the_record_is_not_sent() -> None:
    # Core recorded nothing: only what the record then holds is sent.
    recorder, rig, core = placed_for(ticker_only("AAPL", "XNAS"), joins=False)
    assert core.resolved, "the listed symbol was resolved"
    assert refused(recorder, rig) == (
        f"{HELD}, and the symbol alpaca lists, AAPL, was not recorded on it"
    )


def test_an_etf_is_placed_by_its_ticker() -> None:
    recorder, rig, core = placed_for(ticker_only("SPY", "ARCX", ops.ASSET_CLASS_FUND))
    assert joined(core) == [("ticker", "SPY", "ARCX"), ("symbol", "SPY", "alpaca")]
    assert sent_symbols(rig) == ["SPY"]
    (sent,) = recorder.on("ReportPlacement")
    assert sent.event == ops.PLACEMENT_EVENT_ACKNOWLEDGED


# ── Refused: nothing sent, and why ───────────────────────────────────────


def test_a_share_class_with_no_equal_row_is_refused_with_nothing_sent() -> None:
    # Another source's spelling of Berkshire's class B: Alpaca lists no row
    # equal to it, and no spelling is made from it.
    recorder, rig, core = placed_for(ticker_only("BRK/B", "XNYS"))
    assert looked_up(rig) == ["/v2/assets/BRK%2FB"]
    assert not core.resolved
    assert refused(recorder, rig) == f"{HELD}, and alpaca lists no symbol equal to its ticker BRK/B"


def test_a_ticker_on_another_listing_venue_than_alpacas_row_is_refused() -> None:
    # AAPL is listed on Nasdaq at Alpaca; a record naming it on NYSE is not it.
    recorder, rig, core = placed_for(ticker_only("AAPL", "XNYS"))
    assert not core.resolved
    assert refused(recorder, rig) == f"{HELD}, and alpaca lists no symbol equal to its ticker AAPL"


def test_a_ticker_under_a_venue_not_listed_is_rejected_with_nothing_sent() -> None:
    for venue in (ELSEWHERE, "XLON"):
        recorder, rig, _ = placed_for(ticker_only("AAPL", venue))
        assert looked_up(rig) == []
        assert refused(recorder, rig) == NO_TICKER, "the venues were read"


def test_a_derivative_is_not_placed_by_its_ticker() -> None:
    recorder, rig, _ = placed_for(ticker_only("AAPL", "XNAS", ops.ASSET_CLASS_DERIVATIVE))
    assert looked_up(rig) == []
    assert refused(recorder, rig) == (f"{HELD}, and the plugin reads no ticker for its asset class")


# ── Alpaca's rows, from its assets ───────────────────────────────────────


def sample_trading() -> Trading:
    process = Process()
    process.account.use(Config(sample_data=True))
    return Trading(process)


async def test_trading_lists_alpacas_row_on_its_exchange_and_the_us_composite() -> None:
    trading = sample_trading()
    assert set(await trading.listed_symbols("AAPL", "XNAS")) == {
        ListedSymbol("AAPL", "XNAS"),
        ListedSymbol("AAPL", US_COMPOSITE),
    }
    assert set(await trading.listed_symbols("SPY", "ARCX")) == {
        ListedSymbol("SPY", "ARCX"),
        ListedSymbol("SPY", US_COMPOSITE),
    }


async def test_trading_lists_no_row_for_a_symbol_alpaca_does_not_hold() -> None:
    trading = sample_trading()
    assert await trading.listed_symbols("BRK/B", "XNYS") == []
    assert await trading.listed_symbols("NOSUCH", "XNAS") == []


async def test_trading_lists_no_row_for_an_inactive_or_unmapped_asset() -> None:
    trading = sample_trading()
    # Delisted (inactive), and on an exchange with no MIC here (OTC).
    assert await trading.listed_symbols("SYNGONE", "XNAS") == []
    assert await trading.listed_symbols("SYNOTC", "XNAS") == []


async def test_trading_with_no_key_looks_nothing_up() -> None:
    trading = Trading(Process())
    with pytest.raises(NoKey):
        await trading.listed_symbols("AAPL", "XNAS")


# ── Priced ───────────────────────────────────────────────────────────────


def lake_for(tmp_path: Path, record: ops.InstrumentRecord) -> tuple[Recorder, Any]:
    recorder = Recorder("alpaca")
    recorder.answer("ResolveVenue", by_mic)
    lake = synthetic_lake(recorder, Clock(0), tmp_path)
    recorder.answer(
        "ResolveInstrument", lambda _: ops.ResolveInstrumentResult(found=True, instrument=record)
    )
    return recorder, lake


async def test_the_lake_names_a_ticker_under_the_us_composite(tmp_path: Path) -> None:
    _, lake = lake_for(tmp_path, ticker_only("AAPL", US_COMPOSITE))
    assert await lake.symbol_of(INSTRUMENT) == "AAPL"


async def test_the_lake_names_a_ticker_under_nasdaqs_mic(tmp_path: Path) -> None:
    _, lake = lake_for(tmp_path, ticker_only("AAPL", "XNAS"))
    assert await lake.symbol_of(INSTRUMENT) == "AAPL"


async def test_the_lake_prices_an_etf_by_its_ticker(tmp_path: Path) -> None:
    _, lake = lake_for(tmp_path, ticker_only("SPY", "ARCX", ops.ASSET_CLASS_FUND))
    assert await lake.symbol_of(INSTRUMENT) == "SPY"


async def test_the_lake_names_no_ticker_under_a_venue_not_listed(tmp_path: Path) -> None:
    for venue in (ELSEWHERE, "XLON"):
        recorder, lake = lake_for(tmp_path / venue, ticker_only("AAPL", venue))
        assert await lake.symbol_of(INSTRUMENT) is None
        assert recorder.on("ResolveVenue"), "the venues it lists were read"


async def test_the_lake_names_no_ticker_for_a_derivative(tmp_path: Path) -> None:
    _, lake = lake_for(tmp_path, ticker_only("AAPL", "XNAS", ops.ASSET_CLASS_DERIVATIVE))
    assert await lake.symbol_of(INSTRUMENT) is None
