"""Optional host preferences. Each invocation uses one immutable snapshot."""
from dataclasses import dataclass
from functools import cache
import tomllib

from . import paths


@dataclass(frozen=True)
class Limits:
    updates: int = 2
    preparation: int = 4
    health: int = 4
    reboots: int = 2


@cache
def limits():
    path = paths.SITE / "config.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        if path.is_symlink():
            raise ValueError(f"Broken settings link: {path}") from error
        return Limits()
    except (ValueError, OSError) as error:
        raise ValueError(f"Cannot read {path}: {error}") from error
    values = data.get("concurrency", {})
    if set(data) - {"concurrency"} or not isinstance(values, dict):
        raise ValueError(f"{path}: expected a [concurrency] table")
    for key, value in values.items():
        if key not in vars(Limits()):
            raise ValueError(f"{path}: unknown concurrency setting {key}")
        if type(value) is not int or not 1 <= value <= 16:
            raise ValueError(f"{path}: concurrency.{key} must be an integer from 1 to 16")
    return Limits(**values)
