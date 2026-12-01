import pytest
from pydantic import BaseModel

from tplus.model.types import ChainID, UserPublicKey, parse_int_or_prefixed_hex
from tplus.utils.user import User


class TestChainID:
    @pytest.mark.parametrize(
        "value",
        [
            "0x000000000000aa36a7",
            "000000000000aa36a7",
            bytes.fromhex("000000000000aa36a7"),
            [0, 0, 0, 0, 0, 0, 170, 54, 167],
            {"routing_id": 0, "vm_id": 11155111},
        ],
    )
    def test_chain_id(self, value):
        class MyModel(BaseModel):
            chain_id: ChainID

        model = MyModel(chain_id=value)
        assert model.chain_id.routing_id == 0
        assert model.chain_id.vm_id == 11155111

        # Show it serializes back to equivalent of rust's [u8; 8].
        model_json = model.model_dump_json()
        assert model_json == '{"chain_id":"000000000000aa36a7"}'

        # Ensure is hashable.
        chain_id = ChainID("000000000000aa36a7")
        my_dict = {chain_id: 123}
        assert my_dict[chain_id] == 123

    @pytest.mark.parametrize("mode", ["validation", "serialization"])
    def test_json_schema(self, mode):
        class MyModel(BaseModel):
            chain_id: ChainID

        schema = MyModel.model_json_schema(mode=mode)
        assert schema["properties"]["chain_id"] == {
            "pattern": "^(0x)?[0-9a-fA-F]{18}$",
            "title": "Chain Id",
            "type": "string",
        }

    @pytest.mark.parametrize("other", [None, 0, object()])
    def test_eq(self, other):
        chain_id1 = ChainID("000000000000aa36a7")
        chain_id2 = ChainID("000000000000aa36a7")
        assert chain_id1 == chain_id2

    @pytest.mark.parametrize("other", [None, 0, object()])
    def test_eq_non_string(self, other):
        chain_id = ChainID("000000000000aa36a7")
        assert chain_id != other


class TestUserPublicKey:
    @pytest.mark.parametrize(
        "value",
        [
            106534544547867510712044657293315148109814522807111346850843650182212281952302,
            "0xeb886a56f9f0efa64432678cebf1270e9314a758e6eb697a606202a451e3e82e",
            (
                106534544547867510712044657293315148109814522807111346850843650182212281952302
            ).to_bytes(32, "big"),
            [
                235,
                136,
                106,
                86,
                249,
                240,
                239,
                166,
                68,
                50,
                103,
                140,
                235,
                241,
                39,
                14,
                147,
                20,
                167,
                88,
                230,
                235,
                105,
                122,
                96,
                98,
                2,
                164,
                81,
                227,
                232,
                46,
            ],
        ],
    )
    def test_user_public_key(self, value):
        class MyModel(BaseModel):
            user: UserPublicKey

        model = MyModel(user=value)
        assert model.user == "eb886a56f9f0efa64432678cebf1270e9314a758e6eb697a606202a451e3e82e"

        # Show it serializes back to equivalent of rust's [u8; 8].
        model_json = model.model_dump_json()
        assert (
            model_json
            == '{"user":"eb886a56f9f0efa64432678cebf1270e9314a758e6eb697a606202a451e3e82e"}'
        )

    def test_validate_user_for_key(self):
        class MyModel(BaseModel):
            user: UserPublicKey

        user = User()
        model = MyModel(user=user)  # type: ignore
        assert model.user == user.public_key


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        pytest.param("0x64", 100, id="lower-prefix"),
        pytest.param("0X64", 100, id="upper-prefix"),
        pytest.param("0x00ff", 255, id="leading-zero"),
    ],
)
def test_parse_int_or_prefixed_hex_reads(given, expected):
    assert parse_int_or_prefixed_hex(given) == expected


@pytest.mark.parametrize(
    ("given", "error"),
    [
        pytest.param(True, "expected an integer", id="bool"),
        pytest.param(1.5, "expected an integer", id="float"),
        pytest.param("0xzz", "invalid literal", id="bad-hex"),
    ],
)
def test_parse_int_or_prefixed_hex_refuses(given, error):
    with pytest.raises(ValueError, match=error):
        parse_int_or_prefixed_hex(given)
