"""Client for local LLM servers (Basalt, Ollama, llama.cpp, LM Studio, vLLM).

Imports from the host application only refacdir.utils.logger and
refacdir.utils.translations, and takes its configuration as LLMSettings, so it
runs in the GUI and headless apps alike and can move into a package of its own.
"""

from extensions.llm.backends import HealthStatus
from extensions.llm.cancel import CancelToken
from extensions.llm.client import (
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    LLMClient,
    create_client,
    reset_shared_state,
)
from extensions.llm.errors import (
    LLMGenerationCancelled,
    LLMResponseException,
    LLMUnavailable,
)
from extensions.llm.json_extract import extract_json_object, get_json_value
from extensions.llm.postprocess import clean_response, split_thinking, strip_thinking_blocks
from extensions.llm.redundancy import DefaultRedundancyPolicy, RedundancyPolicy, RedundancyVerdict
from extensions.llm.settings import LLMSettings
from extensions.llm.types import (
    BackendCapabilities,
    ContentPart,
    Delta,
    Final,
    GenerationRequest,
    GenerationResult,
    Message,
    StreamChunk,
    TokenLogprob,
    Usage,
)
from extensions.llm.yes_no import (
    KIND_NO,
    KIND_REFUSAL,
    KIND_UNCLEAR,
    KIND_UNSURE,
    KIND_YES,
    YesNo,
    normalize_expected,
    normalize_min_confidence,
    parse_yes_no,
    yes_no_from_probability,
)

__all__ = [
    "PRIORITY_BACKGROUND",
    "PRIORITY_INTERACTIVE",
    "HealthStatus",
    "LLMClient",
    "create_client",
    "reset_shared_state",
    "BackendCapabilities",
    "CancelToken",
    "ContentPart",
    "DefaultRedundancyPolicy",
    "Delta",
    "Final",
    "GenerationRequest",
    "GenerationResult",
    "LLMGenerationCancelled",
    "LLMResponseException",
    "LLMSettings",
    "LLMUnavailable",
    "Message",
    "RedundancyPolicy",
    "yes_no_from_probability",
    "RedundancyVerdict",
    "StreamChunk",
    "TokenLogprob",
    "Usage",
    "YesNo",
    "KIND_YES",
    "KIND_NO",
    "KIND_UNCLEAR",
    "KIND_UNSURE",
    "KIND_REFUSAL",
    "clean_response",
    "extract_json_object",
    "get_json_value",
    "normalize_expected",
    "normalize_min_confidence",
    "parse_yes_no",
    "split_thinking",
    "strip_thinking_blocks",
]
