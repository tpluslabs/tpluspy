import pytest

from tplus.model.asset_identifier import AssetIdentifier


class TestAssetIdentifier:
    def test_index_str(self):
        asset_id = AssetIdentifier("0")
        actual = f"{asset_id}"
        assert actual == "0"
        assert f"{AssetIdentifier('0200')}" == "200"

    def test_address_str(self, example_token_address32):
        """
        Shows it automatically pads and utilizes an asset address str.
        """
        raw_str = f"{example_token_address32}@00000000000000a4b1"
        asset_id = AssetIdentifier(raw_str)
        actual = asset_id.model_dump()
        assert actual == raw_str

    def test_address_str_unpadded_address(self, example_token_hex, example_token_address32):
        """
        Shows it automatically pads and utilizes an asset address str.
        """
        raw_str = f"{example_token_hex}@00000000000000a4b1"
        asset_id = AssetIdentifier(raw_str)
        actual = asset_id.model_dump()
        assert actual == f"{example_token_address32}@00000000000000a4b1"

    def test_address_chain_str_full_circle(self):
        addr = "0x0000000000000000000000000000000000000000"
        asset_str = f"{addr}@000000000000000001"
        model = AssetIdentifier(asset_str)

        # Note: `mode_dump()` calls our custom model serializer.
        data = model.model_dump()

        expected = (
            "0000000000000000000000000000000000000000000000000000000000000000@000000000000000001"
        )
        assert data == expected

    def test_index_str_full_circle(self):
        model = AssetIdentifier("1")

        # Note: `mode_dump()` calls our custom model serializer.
        data = model.model_dump()

        expected = "1"
        assert data == expected

    def test_index_int_full_circle(self):
        model = AssetIdentifier("1")

        # Note: `mode_dump()` calls our custom model serializer.
        data = model.model_dump()

        expected = "1"
        assert data == expected

    def test_index_dict_full_circle(self):
        init_data = {"Index": 1}
        model = AssetIdentifier.model_validate(init_data)
        data = model.model_dump()
        assert data == "1"

    def test_address_dict_full_circle(self):
        init_data = {
            "Address": {
                "address": [0] * 32,
                "chain": [0, 0, 0, 0, 0, 0, 0, 1],
            }
        }
        model = AssetIdentifier.model_validate(init_data)
        data = model.model_dump()
        expected = (
            "0000000000000000000000000000000000000000000000000000000000000000@0000000000000001"
        )
        assert data == expected

    def test_address_str_missing_chain_raises(self, example_token):
        with pytest.raises(ValueError):
            AssetIdentifier(example_token)

    def test_word_string_raises(self):
        with pytest.raises(ValueError):
            AssetIdentifier("TestToken")

    def test_contains(self, example_token_hex):
        long_addr = f"{example_token_hex}000000000000000000000000"
        asset_id = AssetIdentifier(f"{example_token_hex}@00000000000000a4b1")
        assert example_token_hex in asset_id
        assert bytes.fromhex(example_token_hex) in asset_id
        assert long_addr in asset_id
        assert bytes.fromhex(long_addr) in asset_id

    def test_chain_id_too_small(self, example_token_hex):
        raw_str = f"{example_token_hex}@a4b1"
        with pytest.raises(ValueError):
            _ = AssetIdentifier(raw_str)

    def test_validate_from_chain_address(self, example_token_sepolia_asset):
        asset = AssetIdentifier.model_validate(example_token_sepolia_asset)
        assert asset == example_token_sepolia_asset
