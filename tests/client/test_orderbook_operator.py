import asyncio

from tplus.client.orderbook_operator import OrderbookOperatorClient


def test_get_book_settings_path_and_value(mock_book_settings_get):
    client = OrderbookOperatorClient(base_url="http://127.0.0.1:8082")

    assert asyncio.run(client.get_book_settings()) == {"taker_speed_bump_ns": 0}
    mock_book_settings_get.assert_awaited_once_with("admin/book-settings")
