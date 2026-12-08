from functools import cached_property
from typing import TYPE_CHECKING, Any, TypeAlias

from eth_pydantic_types.address import AddressType
from eth_pydantic_types.hex.str import HexStr32
from pydantic import model_serializer, model_validator
from pydantic_core.core_schema import str_schema, with_info_before_validator_function
from typing_extensions import Self

from tplus.model.chain_address import ChainAddress, validate_chain_address
from tplus.utils.address import to_evm_address

AssetAddress: TypeAlias = ChainAddress
EvmAddress: TypeAlias = AddressType


class Address32(HexStr32):
    """
    An unprefixed 32-byte hex string type.
    """

    @classmethod
    def __get_pydantic_core_schema__(cls, value, handler=None):
        str_size = cls.size * 2
        return with_info_before_validator_function(
            cls.__eth_pydantic_validate__,
            str_schema(max_length=str_size, min_length=str_size),
        )

    @classmethod
    def __eth_pydantic_validate__(cls, value, info=None, **kwargs):
        return super().__eth_pydantic_validate__(value, info=info, prefixed=False, **kwargs)

    @classmethod
    def from_evm_address(cls, address: "EvmAddress | str") -> Self:
        address_hex = to_evm_address(address).removeprefix("0x").lower()
        return cls(address_hex.ljust(cls.size * 2, "0"))

    @cached_property
    def evm_address(self) -> "EvmAddress":
        return to_evm_address(self)


class AssetIdentifier(ChainAddress):
    """
    A t+ asset identifier — either a registry index (e.g. ``"200"``) or
    an ``address@chain`` string where ``chain`` is the 18-hex-char t+
    chain ID. Over JSON the backend sends both forms as plain strings.
    """

    root: str

    if TYPE_CHECKING:
        # A registry index may be given as an int; the before-validator stringifies it.
        def __init__(self, root: "str | int") -> None: ...

    @model_validator(mode="before")
    @classmethod
    def _validate_input(cls, data: Any) -> Any:
        # Index.
        if isinstance(data, int) or isinstance(data, str) and data.isnumeric():
            return f"{int(data)}"

        return validate_chain_address(data)

    def __str__(self) -> str:
        return str(self.root)

    @cached_property
    def indexed(self):
        return "@" not in self.root

    @model_serializer
    def serialize_model(self) -> str:
        return self.root

    @property
    def evm_address(self) -> str:
        if self.indexed:
            raise ValueError("Indexed asset identifiers do not have an address.")

        return super().evm_address


USD_INDEX = 0
"""Registry index of the canonical USD asset."""

USD = AssetIdentifier(USD_INDEX)
"""The canonical USD asset."""
