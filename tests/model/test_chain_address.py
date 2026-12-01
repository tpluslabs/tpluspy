import pytest

from tests.conftest import EXAMPLE_TOKEN, EXAMPLE_TOKEN_ADDRESS32, EXAMPLE_TOKEN_HEX
from tplus.model.asset_identifier import ChainAddress


class TestChainAddress:
    def test_from_evm_address(self, example_token_hex):
        chain_address = ChainAddress.from_evm_address(example_token_hex, 123)
        assert chain_address.evm_address == f"0x{example_token_hex}"
        assert chain_address.chain_id.vm_id == 123

    def test_address(self, example_token_sepolia_asset, example_token_address32):
        assert example_token_sepolia_asset.address == example_token_address32
        assert example_token_sepolia_asset.chain_hex == "000000000000aa36a7"
        assert f"{example_token_sepolia_asset}" == f"{example_token_address32}@000000000000aa36a7"

    def test_evm_address(self, example_token_sepolia_asset, example_token):
        """
        Evm address should be 20 bytes and checksummed.
        """
        assert example_token_sepolia_asset.evm_address == example_token

    @pytest.mark.parametrize(
        "key,expected",
        (
            pytest.param(bytes.fromhex(EXAMPLE_TOKEN_HEX), True, id="20-bytes"),
            pytest.param(EXAMPLE_TOKEN, True, id="checksummed-str"),
            pytest.param(
                bytes.fromhex(EXAMPLE_TOKEN_ADDRESS32),
                True,
                id="left-aligned-32-bytes",
            ),
            pytest.param(
                bytes.fromhex(EXAMPLE_TOKEN_HEX.rjust(64, "0")),
                False,
                id="right-aligned-32-bytes",
            ),
            pytest.param(bytes.fromhex("11" * 20), False, id="other-address"),
            pytest.param(1, False, id="not-an-address"),
        ),
    )
    def test_contains(self, example_token_sepolia_asset, key, expected):
        assert (key in example_token_sepolia_asset) is expected

    def test_chain_id(self, example_token_sepolia_asset):
        assert example_token_sepolia_asset.chain_id.vm_id == 11155111

    def test_model_validate_vault_entry_dict(self, example_token_hex, example_token_address32):
        miscased_token = f"0x{example_token_hex.swapcase()}"
        entry = {"chainId": 42161, "routingId": 0, "address": miscased_token}
        chain_address = ChainAddress.model_validate(entry)
        assert f"{chain_address}" == f"{example_token_address32}@00000000000000a4b1"
        assert chain_address.chain_id.vm_id == 42161
        assert chain_address.chain_id.routing_id == 0
        assert chain_address.chain_hex == "00000000000000a4b1"

    def test_model_validate_vault_entry_dict_non_evm(self):
        entry = {"chainId": 101, "routingId": 1, "address": f"0x{'ab' * 32}"}
        chain_address = ChainAddress.model_validate(entry)
        assert str(chain_address) == f"{'ab' * 32}@010000000000000065"
        assert chain_address.chain_id.vm_id == 101
        assert chain_address.chain_id.routing_id == 1
        assert chain_address.address == "ab" * 32
        assert chain_address.chain_hex == "010000000000000065"

    @pytest.mark.parametrize(
        "solana_hex",
        (
            pytest.param("ab" * 32, id="no-leading-zero"),
            pytest.param("00" + "ab" * 31, id="leading-zero-byte"),
            pytest.param("02" + "ab" * 31, id="leading-02"),
        ),
    )
    def test_evm_address_non_evm(self, solana_hex):
        solana_address = ChainAddress.from_str(f"{solana_hex}@010000000000000065")

        with pytest.raises(ValueError, match="not an EVM address"):
            _ = solana_address.evm_address

        assert solana_address.address == solana_hex
        assert bytes.fromhex(solana_hex) in solana_address
        assert bytes.fromhex(solana_hex)[:20] not in solana_address
