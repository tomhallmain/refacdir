"""Connection and behaviour settings for an LLM client.

The host application builds these from its own configuration; the package
never reads configuration itself.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Optional, Union
from urllib.parse import urlparse

BACKEND_OPENAI_COMPATIBLE = "openai_compatible"
BACKEND_OLLAMA = "ollama"
BACKEND_SYSTEMONE = "systemone"
BACKEND_ANTHROPIC = "anthropic"
BACKENDS = (BACKEND_OPENAI_COMPATIBLE, BACKEND_OLLAMA, BACKEND_SYSTEMONE, BACKEND_ANTHROPIC)

DEFAULT_BASE_URLS = {
    # Basalt's port comes from its own config; 8080 is its example value.
    BACKEND_OPENAI_COMPATIBLE: "http://127.0.0.1:8080/v1",
    BACKEND_OLLAMA: "http://127.0.0.1:11434",
    BACKEND_SYSTEMONE: "http://127.0.0.1:8000",
    BACKEND_ANTHROPIC: "https://api.anthropic.com/v1",
}

AUTO = "auto"


def is_remote_url(url: str) -> bool:
    """True if *url* points at another machine, so media sent there leaves
    this computer. Unparseable URLs count as remote."""
    try:
        host = urlparse(url if "://" in url else "http://" + url).hostname
    except ValueError:
        return True
    if not host:
        return True
    if host.lower() == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True
TriState = Union[bool, str]  # True, False or AUTO


def normalize_tri_state(value, name: str) -> TriState:
    """Accept True/False/"auto" and their common string spellings."""
    if value is None:
        return AUTO
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("", AUTO):
            return AUTO
        if v in ("true", "on", "yes", "1"):
            return True
        if v in ("false", "off", "no", "0"):
            return False
    raise ValueError(f"{name} must be true, false or 'auto', not {value!r}")


@dataclass
class LLMSettings:
    backend: str = BACKEND_OPENAI_COMPATIBLE
    # None or empty: DEFAULT_BASE_URLS[backend].
    base_url: Optional[str] = None
    # Empty: the first model the server lists.
    model: str = ""
    api_key: str = field(default="", repr=False)
    timeout_seconds: float = 180.0
    thinking_model: TriState = AUTO
    supports_vision: TriState = AUTO
    supports_video: TriState = AUTO
    image_max_dim: int = 1536
    # Every image (also video frames and rendered pages) re-encoded as JPEG,
    # without metadata. A video sent whole stays as it is.
    send_images_as_jpeg: bool = False
    max_concurrent_requests: int = 1
    use_streaming: bool = False
    stream_redundancy: bool = False
    thinking_budget_chars: Optional[int] = None
    track_prompts_and_responses: bool = False
    # Directory for the prompt/response history file; tracking needs it.
    history_dir: Optional[str] = None
    # Failure counting is shared by all clients with the same key.
    state_key: str = "default"
    # Audio backends: language code of the questions, and the longest stretch
    # of audio sent (from the start of the file).
    language: str = "en"
    audio_max_seconds: float = 30.0
    # Ollama's native API only. Context size in tokens (None: the model's
    # default), and how long the model stays loaded after a request ("":
    # the server's default; a duration such as "10m", or seconds, -1 for
    # always).
    context_length: Optional[int] = None
    keep_alive: str = ""
    # Requests per day to a server on another machine; 0: no limit. Local
    # servers are not limited.
    daily_request_limit: int = 0
    # Sent as the User-Agent header; blank: urllib's own.
    user_agent: str = ""

    def __post_init__(self) -> None:
        self.backend = (self.backend or BACKEND_OPENAI_COMPATIBLE).strip().lower()
        if self.backend not in BACKENDS:
            raise ValueError(
                f"Unknown LLM backend {self.backend!r}; expected one of {', '.join(BACKENDS)}"
            )
        self.model = (self.model or "").strip()
        self.thinking_model = normalize_tri_state(self.thinking_model, "thinking_model")
        self.supports_vision = normalize_tri_state(self.supports_vision, "supports_vision")
        self.supports_video = normalize_tri_state(self.supports_video, "supports_video")
        self.timeout_seconds = float(self.timeout_seconds)
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.image_max_dim = int(self.image_max_dim)
        if self.image_max_dim < 64:
            raise ValueError("image_max_dim must be at least 64")
        self.max_concurrent_requests = max(1, int(self.max_concurrent_requests))
        if self.thinking_budget_chars is not None:
            self.thinking_budget_chars = int(self.thinking_budget_chars)
        self.send_images_as_jpeg = bool(self.send_images_as_jpeg)
        self.use_streaming = bool(self.use_streaming)
        self.stream_redundancy = bool(self.stream_redundancy)
        self.track_prompts_and_responses = bool(self.track_prompts_and_responses)
        self.language = (self.language or "en").strip().lower()
        self.audio_max_seconds = float(self.audio_max_seconds)
        if self.audio_max_seconds <= 0:
            raise ValueError("audio_max_seconds must be positive")
        if self.context_length is not None:
            self.context_length = int(self.context_length)
            if self.context_length < 0:
                raise ValueError("context_length must not be negative")
            # 0 means the model's default, like None.
            self.context_length = self.context_length or None
        self.keep_alive = str(self.keep_alive or "").strip()
        self.daily_request_limit = int(self.daily_request_limit or 0)
        if self.daily_request_limit < 0:
            raise ValueError("daily_request_limit must not be negative")

    @property
    def is_remote(self) -> bool:
        return is_remote_url(self.resolved_base_url)

    @property
    def resolved_base_url(self) -> str:
        url = (self.base_url or "").strip() or DEFAULT_BASE_URLS[self.backend]
        return url.rstrip("/")
