from decimal import Decimal

from tplus.model.orderbook import DepthTop, OrderBook, OrderBookDiff
from tplus.model.ticker import Ticker


def test_depth_diff_is_not_a_reset_unless_told():
    diff = OrderBookDiff.model_validate({"bids": [["98", "1"]], "asks": [], "sequence_number": 4})

    assert not diff.reset


def test_depth_diff_reset_carries_no_levels():
    diff = OrderBookDiff(bids=[], asks=[], sequence_number=5, reset=True)

    assert diff.reset
    assert diff.bids == [] and diff.asks == []


def test_depth_is_trustworthy_unless_told_stale():
    assert not OrderBook(asks=[], bids=[], sequence_number=1).stale
    assert not OrderBookDiff(bids=[[Decimal("98"), Decimal("1")]], asks=[], sequence_number=4).stale


def test_depth_reads_the_stale_flag_mds_serves():
    snapshot = OrderBook.model_validate(
        {"asks": [], "bids": [], "sequence_number": 1, "stale": True}
    )
    diff = OrderBookDiff.model_validate(
        {"bids": [], "asks": [], "sequence_number": 2, "stale": True}
    )

    assert snapshot.stale
    assert diff.stale


def test_depth_reads_the_orderbook_time_mds_serves():
    snapshot = OrderBook.model_validate(
        {
            "asks": [],
            "bids": [],
            "sequence_number": 1,
            "timestamp_ns": 5_000_000,
            "timestamp_ms": 5,
        }
    )
    diff = OrderBookDiff.model_validate(
        {
            "bids": [],
            "asks": [],
            "sequence_number": 2,
            "timestamp_ns": 7_000_000,
            "timestamp_ms": 7,
        }
    )
    legacy = OrderBook.model_validate({"asks": [], "bids": [], "sequence_number": 1})

    assert (snapshot.timestamp_ns, snapshot.timestamp_ms) == (5_000_000, 5)
    assert (diff.timestamp_ns, diff.timestamp_ms) == (7_000_000, 7)
    assert (legacy.timestamp_ns, legacy.timestamp_ms) == (None, None)


def test_top_of_book_and_ticker_read_the_book_time():
    top = DepthTop.model_validate(
        {
            "asset_id": "1",
            "best_bid": None,
            "best_ask": None,
            "timestamp_ns": 9_000_000,
            "timestamp_ms": 9,
            "book_timestamp_ns": 5_000_000,
            "book_timestamp_ms": 5,
        }
    )
    ticker = Ticker.model_validate(
        {"asset_id": "1", "volume_24h": "0", "timestamp_ns": 9_000_000, "book_timestamp_ns": None}
    )
    dated = Ticker.model_validate(
        {
            "asset_id": "1",
            "volume_24h": "0",
            "timestamp_ns": 9_000_000,
            "book_timestamp_ns": 5_000_000,
        }
    )

    assert (top.book_timestamp_ns, top.book_timestamp_ms) == (5_000_000, 5)
    assert (ticker.book_timestamp_ns, ticker.book_timestamp_ms) == (None, None)
    assert (dated.book_timestamp_ns, dated.book_timestamp_ms) == (5_000_000, 5)


def test_adjacent_prices_a_float_would_merge_stay_apart():
    """Two eight-decimal asks one unit apart are two levels: a zero-size diff for the first
    removes it alone, and the second still holds 5."""
    snapshot = OrderBook.model_validate(
        {
            "asks": [["90071992.54740993", "6"], ["90071992.54740994", "5"]],
            "bids": [],
            "sequence_number": 1,
        }
    )
    diff = OrderBookDiff.model_validate(
        {"asks": [["90071992.54740993", "0"]], "bids": [], "sequence_number": 2}
    )

    ladder = {price: size for price, size in snapshot.asks}
    for price, size in diff.asks:
        if size == 0:
            ladder.pop(price, None)
        else:
            ladder[price] = size

    assert ladder == {Decimal("90071992.54740994"): Decimal("5")}
