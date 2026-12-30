"""Checks a deposit address from the deposit sweeper against the chain before sending funds.

Configure via env::

    NETWORK=ethereum:sepolia:alchemy TPLUS_USER=0x.. CHAIN_ID=11155111 INDEX=0 \
    VAULT=0x.. DEPOSIT_ADDRESS=0x.. FACTORY=0x.. python examples/verify_deposit_address.py
"""

import asyncio
import os

from ape import networks
from ape.cli import select_account

from tplus.evm.contracts import DepositVault
from tplus.evm.managers.deposit import DepositManager
from tplus.model.deposit_address import DepositAddress


async def main():
    with networks.parse_network_choice(os.environ["NETWORK"]):
        chain_id = int(os.environ["CHAIN_ID"])
        vault = DepositVault(chain_id=chain_id, address=os.environ["VAULT"])
        manager = DepositManager(
            select_account("Select the account that will send the deposit"), vault=vault
        )
        deposit_address = DepositAddress(
            chain_id=chain_id,
            index=int(os.environ["INDEX"]),
            address=os.environ["DEPOSIT_ADDRESS"],
            factory=os.environ["FACTORY"],
            retired=False,
        )
        user = os.environ["TPLUS_USER"]
        await manager.verify_deposit_address(deposit_address, user=user)
        print(f"{deposit_address.address} is {user}'s deposit address.")


if __name__ == "__main__":
    asyncio.run(main())
