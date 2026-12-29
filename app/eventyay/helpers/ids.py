# Largest value a signed bigint primary key can hold.
MAX_PK = 2**63 - 1


def is_valid_pk(value: str) -> bool:
    """Tell whether a string from a request can safely be used to look up an integer primary key."""
    return value.isascii() and value.isdigit() and int(value) <= MAX_PK
