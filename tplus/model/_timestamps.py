from typing import Any


def with_millisecond_aliases(value: Any, pairs: tuple[tuple[str, str], ...]) -> Any:
    """Fill missing aliases for responses from servers that send nanoseconds only."""
    if not isinstance(value, dict):
        return value

    missing = {}
    for source, alias in pairs:
        if value.get(alias) is None and value.get(source) is not None:
            missing[alias] = int(value[source]) // 1_000_000
    return value | missing if missing else value
