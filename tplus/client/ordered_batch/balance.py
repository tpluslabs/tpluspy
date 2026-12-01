from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from tplus.client.ordered_batch.actions import FUNDING_ACCOUNT
from tplus.exceptions import UnlistedUserError, UnreadableBalanceError
from tplus.model.asset_identifier import AssetIdentifier
from tplus.utils.decimals import to_inventory_decimals

if TYPE_CHECKING:
    from tplus.client.orderbook import OrderBookClient


class FullBalanceReader:
    """Reads the amount a transfer of an account's whole balance sends."""

    def __init__(self, client: "OrderBookClient") -> None:
        self.client = client

    async def read(self, account_index: int, target_index: int, asset: AssetIdentifier) -> int:
        """The account's whole balance of ``asset`` a transfer to ``target_index`` moves."""
        account = await self.read_account(account_index)
        if account is None:
            return 0

        if asset.indexed:
            return read_balance(account.get("spot_canonical_balances", {}), f"{asset}")

        token_balance = read_balance(account.get("spot_token_balances", {}), f"{asset}")
        redeems_into_funding = target_index == FUNDING_ACCOUNT
        if token_balance or not redeems_into_funding:
            return token_balance

        return await self.read_redeemable_balance(account, asset)

    async def read_account(self, account_index: int) -> dict[str, Any] | None:
        """The account, or ``None`` when the user has no such account."""
        inventory = await self.client.get_user_inventory()
        if not inventory:
            raise UnlistedUserError("the OMS does not list this user")

        return inventory.get("accounts", {}).get(f"{account_index}")

    async def read_redeemable_balance(self, account: dict[str, Any], token: AssetIdentifier) -> int:
        asset_index = find_asset_index(await self.client.assets.get_asset_config(), token)
        if asset_index is None:
            return 0

        return read_balance(account.get("spot_canonical_balances", {}), asset_index)


def find_asset_index(asset_config: dict[str, dict[str, Any]], token: AssetIdentifier) -> str | None:
    """The index the clearing engine resolves ``token`` to: highest admission cap, then lowest index."""
    listings = {
        index: tokens[f"{token}"] for index, tokens in asset_config.items() if f"{token}" in tokens
    }
    if not listings:
        return None

    return min(listings, key=lambda index: (-int(listings[index]["admission_cap"]), int(index)))


def read_balance(balances: Mapping[str, Any], asset_key: str) -> int:
    """A balance in inventory units; an asset the account does not list holds none."""
    if asset_key not in balances:
        return 0

    rendered_balance = balances[asset_key]
    if rendered_balance is None:
        raise UnreadableBalanceError(
            f"the OMS returned no value for the balance of asset {asset_key}", asset_key
        )

    try:
        balance = Decimal(f"{rendered_balance}")

    except InvalidOperation:
        balance = Decimal("NaN")

    if not balance.is_finite():
        raise UnreadableBalanceError(
            f"unreadable balance of asset {asset_key}: {rendered_balance!r}", asset_key
        )

    if balance < 0:
        raise UnreadableBalanceError(f"negative balance of asset {asset_key}: {balance}", asset_key)

    return balance_to_inventory_units(balance)


def balance_to_inventory_units(balance: Decimal) -> int:
    """A non-negative token balance in inventory units (1e18)."""
    _, digits, exponent = balance.as_tuple()
    places = max(-int(exponent), 0)
    atomic = int("".join([f"{digit}" for digit in digits])) * 10 ** max(int(exponent), 0)
    return to_inventory_decimals(atomic, places, "down")
