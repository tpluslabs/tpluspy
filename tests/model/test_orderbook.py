from decimal import Decimal

from tplus.model.orderbook import OrderBook, OrderBookDiff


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
