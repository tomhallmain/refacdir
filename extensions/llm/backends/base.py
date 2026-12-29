"""The interface every backend implements, and helpers they share."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Iterator, List, Protocol

from extensions.llm.cancel import CancelToken
from extensions.llm.types import BackendCapabilities, BackendEvent, ContentPart, GenerationRequest


@dataclass(frozen=True)
class HealthStatus:
    reachable: bool
    # The model is loaded and requests will be served without a load wait.
    ready: bool
    detail: str = ""


class Backend(Protocol):
    name: str

    @property
    def capabilities(self) -> BackendCapabilities: ...

    def generate(
        self,
        req: GenerationRequest,
        *,
        model: str,
        stream: bool,
        timeout: float,
        cancel: CancelToken,
    ) -> Iterator[BackendEvent]:
        """Yield Deltas, then one Final. Raise LLMGenerationCancelled once
        *cancel* is set and LLMResponseException for any failure."""
        ...

    def list_models(self, *, timeout: float) -> List[str]: ...

    def health(self, *, timeout: float) -> HealthStatus: ...


def part_bytes(part: ContentPart) -> bytes:
    """The media bytes of *part*, read from its path if it has one."""
    if part.data is not None:
        return part.data
    with open(part.path, "rb") as f:
        return f.read()


def to_data_url(part: ContentPart) -> str:
    encoded = base64.b64encode(part_bytes(part)).decode("ascii")
    return f"data:{part.mime_type};base64,{encoded}"


def to_base64(part: ContentPart) -> str:
    return base64.b64encode(part_bytes(part)).decode("ascii")

