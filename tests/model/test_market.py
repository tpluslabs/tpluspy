from decimal import Decimal

from tplus.model.market import MarketResponse, MarketsPage

MARKET = {
    "asset_id": "200",
    "book_price_decimals": 2,
    "book_quantity_decimals": 4,
    "min_order_size": "0.0001",
    "min_order_value": "5",
}


def test_min_order_value_parses_as_decimal():
    market = MarketResponse.model_validate(MARKET)

    assert market.min_order_value == Decimal("5")
    assert isinstance(market.min_order_value, Decimal)
    assert market.min_order_size == "0.0001"


def test_min_order_value_is_none_when_the_oms_predates_it():
    data = {key: value for key, value in MARKET.items() if key != "min_order_value"}

    assert MarketResponse.model_validate(data).min_order_value is None


def test_markets_page_parses_min_order_value():
    page = MarketsPage.model_validate(
        {
            "markets": [MARKET],
            "total_markets": 1,
            "page": 0,
            "limit": 100,
            "cursor_size": 1,
            "total_pages": 1,
            "has_next_page": False,
        }
    )

    assert page[0].min_order_value == Decimal("5")
