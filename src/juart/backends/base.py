"""Byte-oriented transport contracts, independent of terminal and vendor libraries."""

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Target:
    cable: str | None = None
    device: int | None = None
    instance: int | None = None


class TransportError(Exception):
    """An operation failed; uncertain writes may already have reached the driver."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "transport_error",
        uncertain: bool = False,
        accepted: int = 0,
    ):
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain
        # Bytes accepted within this failed write invocation, before a later failure.
        self.accepted = accepted


class Transport(Protocol):
    # The transport's own bounds, in seconds, for a connect and for a close. The
    # session waits a margin longer so the transport's message arrives first.
    connect_timeout: float
    operation_timeout: float

    async def connect(self, target: Target) -> None: ...
    async def read(self, max_bytes: int, timeout: float) -> bytes: ...
    async def write(self, data: bytes, timeout: float) -> int: ...
    async def close(self) -> None: ...
    def info(self) -> dict[str, Any]: ...
