from decimal import Decimal
from typing import Annotated, Any, Literal, get_args

from pydantic import BeforeValidator, Field
from pydantic import NonNegativeInt as PydanticNonNegativeInt
from pydantic import PositiveInt as PydanticPositiveInt
from pydantic_core.core_schema import (
    no_info_before_validator_function,
    no_info_plain_validator_function,
    str_schema,
)

from tplus.model.registry_asset import RegistryChainId
from tplus.utils.serializers import hex_serialize_no_prefix

U64_MAX = (1 << 64) - 1
U256_MAX = (1 << 256) - 1


def parse_int_or_prefixed_hex(value: Any) -> Any:
    """Turn a ``0x``-prefixed hex string into an int and refuse floats and bools."""
    if isinstance(value, bool | float):
        raise ValueError(f"expected an integer, got {value!r}")

    if isinstance(value, str) and value.lower().startswith("0x"):
        return int(value, 16)

    return value


PositiveInt = Annotated[PydanticPositiveInt, BeforeValidator(parse_int_or_prefixed_hex)]
"""Pydantic's ``PositiveInt``, also accepting a ``0x`` hex string."""

NonNegativeInt = Annotated[PydanticNonNegativeInt, BeforeValidator(parse_int_or_prefixed_hex)]
"""Pydantic's ``NonNegativeInt``, also accepting a ``0x`` hex string."""


def refuse_number(value: Any) -> Any:
    """Refuse an ``int`` or ``float``, the form a JSON number arrives in."""
    if isinstance(value, int | float):
        raise ValueError("Write whole units as a Decimal, or as a string in JSON")

    return value


WholeUnits = Annotated[Decimal, Field(gt=0), BeforeValidator(refuse_number)]
"""A positive ``Decimal`` in whole units, written as a string in JSON."""

MultisigPermissionLevel = Literal["read_only", "low", "medium", "high"]
"""A multisig permission level, ordered read_only < low < medium < high."""

MULTISIG_PERMISSION_LEVELS: tuple[str, ...] = get_args(MultisigPermissionLevel)


class UserPublicKey(str):
    """
    A value that validates str, bytes, or list[int] and serializes
    to hex-str without the 0x prefix.
    """

    @classmethod
    def __get_pydantic_core_schema__(cls, value, handler=None):
        schema = no_info_before_validator_function(cls.__validate_user__, str_schema())
        schema["serialization"] = hex_serialize_no_prefix()
        return schema

    @classmethod
    def __validate_user__(cls, value):
        if isinstance(value, str | int | bytes | list):
            return validate_hex_str(value, size=32, pad_right=True)

        from tplus.utils.user import User

        if isinstance(value, User):
            return value.public_key

        # Let pydantic try to handle it.
        return value


def validate_hex_str(value, size: int | None = None, pad_right: bool = False) -> str:
    if isinstance(value, str):
        if value.startswith("0x"):
            value = value[2:]

        value_bytes = bytes.fromhex(value)

    elif isinstance(value, int) and size is not None:
        value_bytes = value.to_bytes(size, "big")

    elif isinstance(value, bytes):
        value_bytes = value

    elif isinstance(value, list):
        value_bytes = bytes(value)

    else:
        raise TypeError(type(value))

    if size is None:
        return value_bytes.hex()

    # Resize.
    adjusted = value_bytes.rjust(size, b"\x00") if pad_right else value_bytes.ljust(size, b"\x00")
    return adjusted.hex()


def validate_hex_int(value, **kwargs):
    if isinstance(value, int):
        return value

    elif isinstance(value, str):
        if value.isnumeric():
            return int(value)

        # Hex-str or fail.
        return int(value, 16)

    elif isinstance(value, bytes):
        return int.from_bytes(value, byteorder="big")

    elif isinstance(value, list):
        return int.from_bytes(bytes(value), byteorder="big")

    raise TypeError(type(value))


class ChainID(str):
    def __new__(cls, value: str):
        # Always store as lowercase hex string
        return super().__new__(cls, value.lower())

    def __hash__(self):
        return hash(str(self))

    @property
    def routing_id(self) -> int:
        return int(self[:2], 16)

    @property
    def vm_id(self) -> int:
        return int(self[2:], 16)

    @classmethod
    def evm(cls, vm_id: int) -> "ChainID":
        return cls.from_parts(0, vm_id)

    @classmethod
    def from_parts(cls, routing_id: int, vm_id: int) -> "ChainID":
        if not (0 <= routing_id < 256):
            raise ValueError("routing_id must be 0-255")

        elif not (0 <= vm_id <= U64_MAX):
            raise ValueError("vm_id must fit in 8 bytes")

        return cls(f"{routing_id:02x}{vm_id:016x}")

    def to_registry_chain(self) -> RegistryChainId:
        """The `ChainId` struct the Registry takes."""
        return RegistryChainId(routingId=self.routing_id, vmId=self.vm_id)

    def to_bytes(self) -> bytes:
        return bytes.fromhex(self)

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type, handler):
        """
        This tells Pydantic how to validate / coerce ChainID.
        Accepts str, bytes, or dict.
        """
        return no_info_plain_validator_function(cls._validator)

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        """
        The JSON form of a ChainID: 9 bytes as a hex string, with or without the 0x prefix.
        """
        return {"type": "string", "pattern": "^(0x)?[0-9a-fA-F]{18}$"}

    @classmethod
    def _validator(cls, value: str | bytes | dict) -> "ChainID":
        if isinstance(value, str):
            value = value.removeprefix("0x")
            if len(value) != 18:
                raise ValueError("Hex string must be exactly 18 chars (9 bytes)")

            return cls(value)

        elif isinstance(value, bytes):
            if len(value) != 9:
                raise ValueError("Bytes must be exactly 9 bytes")

            return cls(value.hex())

        elif isinstance(value, dict):
            if "routing_id" not in value or "vm_id" not in value:
                raise ValueError("Dict must contain routing_id and vm_id")

            return cls.from_parts(int(value["routing_id"]), int(value["vm_id"]))

        elif isinstance(value, list):
            if len(value) != 9:
                raise ValueError(
                    f"List[int] must have exactly 9 elements (received {len(value)} elements)"
                )

            elif not all(isinstance(b, int) and 0 <= b < 256 for b in value):
                raise ValueError("All list elements must be ints 0-255")

            return cls(bytes(value).hex())

        raise TypeError(f"Cannot coerce {type(value)} to ChainID")

    def __eq__(self, other):
        if other is None:
            return False

        if not isinstance(other, ChainID):
            other = f"{other}"
            if other.startswith("0x"):
                other = other[2:]

        return f"{self}" == other
