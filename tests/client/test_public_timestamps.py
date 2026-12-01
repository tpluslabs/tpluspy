import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from tplus.client import MarketDataClient
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.klines import Timebar, parse_klines_page, parse_timebars
from tplus.model.ticker import Ticker
from tplus.model.trades import Trade, parse_single_trade, parse_trades

NOW = 1_750_146_943_779_456_128


def trade_payload(ns):
    return {
        "asset_id": "1",
        "trade_id": 42,
        "price": "1",
        "quantity": "2",
        "timestamp_ns": ns,
        "buyer_is_maker": True,
        "status": "Finalized",
    }


def bar_payload(ns):
    return {
        "open": "1",
        "close": "2",
        "low": "1",
        "high": "2",
        "volume": "10",
        "open_timestamp_ns": ns,
        "close_timestamp_ns": ns,
    }


def ticker_payload(ns):
    return {
        "asset_id": "1",
        "volume_24h": "10",
        "timestamp_ns": ns,
        "open_interest": {"long": "10", "short": None, "timestamp_ns": 999_999},
    }


@pytest.mark.parametrize("ns", [0, 999_999, 1_000_000, NOW, 2**64 - 1])
@pytest.mark.parametrize("aliases_present", [False, True])
def test_public_models_and_rest_parsers_expose_milliseconds(ns, aliases_present):
    trade = trade_payload(ns)
    bar = bar_payload(ns)
    ticker = ticker_payload(ns)
    if aliases_present:
        trade["timestamp_ms"] = ns // 1_000_000
        bar["open_timestamp_ms"] = ns // 1_000_000
        bar["close_timestamp_ms"] = ns // 1_000_000
        ticker["timestamp_ms"] = ns // 1_000_000
        ticker["open_interest"]["timestamp_ms"] = 0

    assert parse_single_trade(trade).timestamp_ms == ns // 1_000_000
    assert parse_trades([trade])[0].timestamp_ms == ns // 1_000_000
    parsed_bar = parse_timebars([bar])[0]
    assert parsed_bar.open_timestamp_ms == ns // 1_000_000
    assert parsed_bar.close_timestamp_ms == ns // 1_000_000
    parsed_ticker = Ticker.model_validate(ticker)
    assert parsed_ticker.timestamp_ms == ns // 1_000_000
    assert parsed_ticker.open_interest is not None
    assert parsed_ticker.open_interest.timestamp_ms == 0
    assert parsed_ticker.open_interest.short is None
    assert ("timestamp_ms" in trade) == aliases_present

    for cutoff in [None, 0, ns]:
        page = {"items": [bar], "has_next_page": False, "truncated_before_ns": cutoff}
        if aliases_present:
            page["truncated_before_ms"] = None if cutoff is None else cutoff // 1_000_000
        parsed_page = parse_klines_page(page)
        assert parsed_page.truncated_before_ms == (None if cutoff is None else cutoff // 1_000_000)


@pytest.mark.anyio
@pytest.mark.parametrize("channel", ["klines", "trades", "ticker"])
async def test_public_websocket_decoders_expose_milliseconds(monkeypatch, channel):
    client = MarketDataClient(base_url="http://example.com")
    payload = {"klines": bar_payload, "trades": trade_payload, "ticker": ticker_payload}[channel](
        NOW
    )
    socket = MagicMock()
    socket.__aiter__.return_value = [
        json.dumps({"type": "subscriptions", "channels": [{"name": channel}]}),
        json.dumps(payload),
    ]
    connection = AsyncMock()
    connection.__aenter__.return_value = socket
    monkeypatch.setattr(client, "_open_ws", AsyncMock(return_value=connection))
    streams = {
        "klines": lambda: client.stream_klines(AssetIdentifier("1")),
        "trades": client.stream_finalized_trades,
        "ticker": lambda: client.stream_ticker(AssetIdentifier("1")),
    }
    frames = [frame async for frame in streams[channel]()]
    assert len(frames) == 1
    frame = frames[0]
    if channel == "klines":
        assert isinstance(frame, Timebar)
        assert frame.open_timestamp_ms == NOW // 1_000_000
        assert frame.close_timestamp_ms == NOW // 1_000_000
    else:
        assert isinstance(frame, (Trade, Ticker))
        assert frame.timestamp_ms == NOW // 1_000_000
    await client.close()
