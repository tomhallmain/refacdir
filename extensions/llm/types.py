"""Backend-neutral request, result and stream types.

Messages carry a list of content parts so that images, video and documents
travel with the text; each backend maps them to its own wire format.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

ROLE_SYSTEM = "system"
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
ROLES = (ROLE_SYSTEM, ROLE_USER, ROLE_ASSISTANT)

PART_TEXT = "text"
PART_IMAGE = "image"
PART_VIDEO = "video"
PART_DOCUMENT = "document"
PART_AUDIO = "audio"
PART_KINDS = (PART_TEXT, PART_IMAGE, PART_VIDEO, PART_DOCUMENT, PART_AUDIO)


@dataclass(frozen=True)
class ContentPart:
    """One piece of a message. Text parts set *text*; media parts set *data*
    (encoded file bytes) or *path* (a file the backend reads when sending, for
    media too large to hold in memory), plus *mime_type*."""

    kind: str
    text: str = ""
    data: Optional[bytes] = field(default=None, repr=False)
    path: Optional[str] = None
    mime_type: str = ""
    # Media file the part was made from, for history and display only.
    source_path: Optional[str] = None

    def __post_init__(self) -> None:
        if self.kind not in PART_KINDS:
            raise ValueError(f"Unknown content part kind: {self.kind!r}")
        if self.kind == PART_TEXT:
            if self.data is not None or self.path is not None:
                raise ValueError("A text part carries no media")
        else:
            if (self.data is None) == (self.path is None):
                raise ValueError("A media part needs exactly one of data or path")
            if not self.mime_type:
                raise ValueError("A media part needs a MIME type")

    @classmethod
    def of_text(cls, text: str) -> "ContentPart":
        return cls(PART_TEXT, text=text)

    @classmethod
    def of_image(cls, data: bytes, mime_type: str, source_path: Optional[str] = None) -> "ContentPart":
        return cls(PART_IMAGE, data=data, mime_type=mime_type, source_path=source_path)

    @classmethod
    def of_video(
        cls,
        mime_type: str,
        *,
        data: Optional[bytes] = None,
        path: Optional[str] = None,
        source_path: Optional[str] = None,
    ) -> "ContentPart":
        return cls(PART_VIDEO, data=data, path=path, mime_type=mime_type, source_path=source_path)

    @classmethod
    def of_document(
        cls,
        mime_type: str,
        *,
        data: Optional[bytes] = None,
        path: Optional[str] = None,
        source_path: Optional[str] = None,
    ) -> "ContentPart":
        return cls(PART_DOCUMENT, data=data, path=path, mime_type=mime_type, source_path=source_path)

    @classmethod
    def of_audio(cls, data: bytes, mime_type: str, source_path: Optional[str] = None) -> "ContentPart":
        return cls(PART_AUDIO, data=data, mime_type=mime_type, source_path=source_path)

    @property
    def is_media(self) -> bool:
        return self.kind != PART_TEXT


@dataclass
class Message:
    role: str
    parts: List[ContentPart] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"Unknown message role: {self.role!r}")

    @classmethod
    def system(cls, text: str) -> "Message":
        return cls(ROLE_SYSTEM, [ContentPart.of_text(text)])

    @classmethod
    def user(cls, text: str = "", *media: ContentPart) -> "Message":
        parts = [ContentPart.of_text(text)] if text else []
        parts.extend(media)
        return cls(ROLE_USER, parts)

    @classmethod
    def assistant(cls, text: str) -> "Message":
        return cls(ROLE_ASSISTANT, [ContentPart.of_text(text)])

    @property
    def text(self) -> str:
        """The message's text parts joined by blank lines."""
        return "\n\n".join(p.text for p in self.parts if p.kind == PART_TEXT and p.text)

    @property
    def media_parts(self) -> List[ContentPart]:
        return [p for p in self.parts if p.is_media]

    @property
    def has_media(self) -> bool:
        return any(p.is_media for p in self.parts)


@dataclass
class GenerationRequest:
    """One generation. Fields left None fall back to the client's settings or
    the backend's defaults."""

    messages: List[Message]
    model: Optional[str] = None
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    json_mode: bool = False
    # A JSON schema the answer must follow. Ollama's native API enforces it;
    # other backends get JSON mode where they offer it.
    json_schema: Optional[dict] = None
    stream: Optional[bool] = None
    timeout: Optional[float] = None
    # "none", "low", "medium" or "high"; sent only to backends that accept it.
    reasoning_effort: Optional[str] = None
    # Number of alternatives per output token; sent only to backends that
    # report logprobs support.
    top_logprobs: Optional[int] = None
    # Lets a server keep a conversation on one slot and reuse its cache.
    session_id: Optional[str] = None
    # Written with the request to the prompt/response history (e.g. the
    # pipeline run and node that asked); never sent to the server.
    history_tags: Optional[Dict[str, str]] = None

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("A generation request needs at least one message")
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ValueError("max_tokens must be positive")
        if self.top_logprobs is not None and self.top_logprobs < 0:
            raise ValueError("top_logprobs must not be negative")

    @property
    def has_media(self) -> bool:
        return any(m.has_media for m in self.messages)


@dataclass
class Usage:
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


@dataclass
class TokenLogprob:
    """Log probability of one output token, with the most likely
    alternatives at that position as (token, logprob) pairs."""

    token: str
    logprob: float
    top: List[Tuple[str, float]] = field(default_factory=list)


@dataclass
class Delta:
    """Incremental output. *reasoning* holds reasoning text a backend reports
    apart from the answer; backends that report it inline leave it empty."""

    text: str = ""
    reasoning: str = ""
    logprobs: List[TokenLogprob] = field(default_factory=list)


@dataclass
class Final:
    finish_reason: Optional[str] = None
    usage: Optional[Usage] = None
    raw: Optional[dict] = field(default=None, repr=False)
    # Backends with capabilities.yes_no_probability: the probability of yes.
    yes_probability: Optional[float] = None


# A backend yields Deltas followed by exactly one Final. A buffered
# (non-streamed) call yields a single Delta and the Final.
BackendEvent = Union[Delta, Final]


@dataclass(frozen=True)
class BackendCapabilities:
    streaming: bool = True
    json_mode: bool = False
    system_role: bool = True
    vision: bool = False
    video: bool = False
    documents: bool = False
    audio: bool = False
    separate_reasoning: bool = False
    reasoning_effort: bool = False
    logprobs: bool = False
    list_models: bool = False
    # The backend answers yes/no questions with a probability rather than text.
    yes_no_probability: bool = False


@dataclass
class StreamChunk:
    """One increment of a streamed response, as passed to redundancy
    policies and stream callbacks. *accumulated* holds reasoning inline in
    thinking tags."""

    text: str
    accumulated: str
    done: bool


@dataclass
class GenerationResult:
    """*text* is the answer with thinking removed; *raw_text* is the full
    output with reasoning inline in thinking tags."""

    text: str
    raw_text: str = ""
    reasoning: str = ""
    model: str = ""
    finish_reason: Optional[str] = None
    truncated: bool = False
    truncation_reason: str = ""
    usage: Optional[Usage] = None
    logprobs: List[TokenLogprob] = field(default_factory=list)
    raw: Any = field(default=None, repr=False)
    # Set by backends with capabilities.yes_no_probability.
    yes_probability: Optional[float] = None

    def is_empty(self) -> bool:
        return not self.text or not self.text.strip()
