"""LLMClient: runs generations against a backend.

Handles what is the same for every backend: model selection, capability
checks, the per-server request queue, the overall time limit, cancellation,
redundancy stops, failure counting and the optional prompt/response history.
generate() blocks; callers run it on a worker thread.
"""

from __future__ import annotations

import heapq
import itertools
import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from extensions.llm import usage
from extensions.llm.backends import Backend, HealthStatus, create_backend
from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMGenerationCancelled, LLMResponseException, LLMUnavailable
from extensions.llm.postprocess import THINKING_CLOSE_TAG, THINKING_OPEN_TAG, clean_response, split_thinking
from extensions.llm.redundancy import DefaultRedundancyPolicy, RedundancyPolicy
from extensions.llm.settings import AUTO, LLMSettings
from extensions.llm.transport import HTTPStatusError, Opener
from extensions.llm.types import (
    PART_AUDIO,
    PART_DOCUMENT,
    PART_IMAGE,
    PART_VIDEO,
    Delta,
    Final,
    GenerationRequest,
    GenerationResult,
    StreamChunk,
    TokenLogprob,
)
from refacdir.utils.logger import setup_logger
from refacdir.utils.translations import _

logger = setup_logger("llm.client")

PRIORITY_INTERACTIVE = 0
PRIORITY_BACKGROUND = 1

FAILURE_THRESHOLD = 3
FAILURE_COOLDOWN_SECONDS = 60.0
HEALTH_CACHE_SECONDS = 30.0
SERVICE_TIMEOUT_SECONDS = 10.0
THINKING_MODEL_MIN_TIMEOUT = 300.0
# Model name prefixes of models that emit reasoning before answering.
THINKING_MODEL_PREFIXES = ("deepseek-r1", "qwen3", "qwq")
HISTORY_MAX_ITEMS = 200

# Omit redundancy_policy to follow LLMSettings.stream_redundancy.
USE_SETTINGS = object()

StreamCallback = Callable[[StreamChunk], None]


# ---------------------------------------------------------------------------
# State shared by all clients in the process
# ---------------------------------------------------------------------------

class _RequestGate:
    """Admits at most *slots* requests at a time to one server; waiting
    requests go in priority order, then arrival order."""

    POLL_SECONDS = 0.1

    def __init__(self, slots: int) -> None:
        self.slots = slots
        self._cond = threading.Condition()
        self._active = 0
        self._waiting: List[Tuple[int, int]] = []
        self._seq = itertools.count()

    def acquire(self, priority: int, cancel: Optional[CancelToken]) -> None:
        with self._cond:
            ticket = (priority, next(self._seq))
            heapq.heappush(self._waiting, ticket)
            try:
                while self._active >= self.slots or self._waiting[0] != ticket:
                    if cancel is not None and cancel.is_cancelled:
                        raise LLMGenerationCancelled()
                    self._cond.wait(self.POLL_SECONDS)
            except BaseException:
                self._waiting.remove(ticket)
                heapq.heapify(self._waiting)
                self._cond.notify_all()
                raise
            heapq.heappop(self._waiting)
            self._active += 1
            # A free slot may remain for the next waiter.
            self._cond.notify_all()

    def release(self) -> None:
        with self._cond:
            self._active -= 1
            self._cond.notify_all()

    @property
    def waiting(self) -> int:
        with self._cond:
            return len(self._waiting)


@dataclass
class _FailureState:
    count: int = 0
    last_failure: float = 0.0


_shared_lock = threading.Lock()
_gates: Dict[str, _RequestGate] = {}
_failures: Dict[str, _FailureState] = {}
_health_cache: Dict[str, Tuple[float, HealthStatus]] = {}


def _gate_for(url: str, slots: int) -> _RequestGate:
    with _shared_lock:
        gate = _gates.get(url)
        if gate is None:
            gate = _gates[url] = _RequestGate(slots)
        else:
            gate.slots = slots
        return gate


def reset_shared_state() -> None:
    """Forget failure counts, cached health and request gates (after a
    configuration change, and in tests)."""
    with _shared_lock:
        _gates.clear()
        _failures.clear()
        _health_cache.clear()


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class _Accumulator:
    """Builds the full output with reasoning inline in thinking tags, so
    redundancy checks and post-processing see one shape from every backend."""

    def __init__(self) -> None:
        self.text = ""
        self._in_reasoning = False

    def add(self, delta: Delta) -> str:
        added = ""
        if delta.reasoning:
            if not self._in_reasoning:
                added += THINKING_OPEN_TAG
                self._in_reasoning = True
            added += delta.reasoning
        if delta.text:
            if self._in_reasoning:
                added += THINKING_CLOSE_TAG
                self._in_reasoning = False
            added += delta.text
        self.text += added
        return added

    def finish(self) -> None:
        if self._in_reasoning:
            self.text += THINKING_CLOSE_TAG
            self._in_reasoning = False


class LLMClient:
    def __init__(
        self,
        settings: LLMSettings,
        backend: Optional[Backend] = None,
        *,
        opener: Optional[Opener] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.backend = backend if backend is not None else create_backend(settings, opener)
        self._clock = clock
        self._models: Optional[List[str]] = None
        self._history: List[dict] = []
        self._history_lock = threading.Lock()

    # -- Failure tracking ---------------------------------------------------

    @property
    def state_key(self) -> str:
        return self.settings.state_key

    def failure_count(self) -> int:
        with _shared_lock:
            state = _failures.get(self.state_key)
            return state.count if state else 0

    def is_failing(self) -> bool:
        """True after FAILURE_THRESHOLD failures in a row, until
        FAILURE_COOLDOWN_SECONDS have passed since the last one; then one
        request is let through to test the server again."""
        with _shared_lock:
            state = _failures.get(self.state_key)
            if state is None or state.count < FAILURE_THRESHOLD:
                return False
            return self._clock() - state.last_failure < FAILURE_COOLDOWN_SECONDS

    def _record_failure(self) -> None:
        with _shared_lock:
            state = _failures.setdefault(self.state_key, _FailureState())
            state.count += 1
            state.last_failure = self._clock()
            count = state.count
        logger.warning("LLM failure count increased to %s for \"%s\"", count, self.state_key)

    def _record_success(self) -> None:
        with _shared_lock:
            state = _failures.get(self.state_key)
            if state is not None:
                state.count = 0

    # -- Server information -------------------------------------------------

    def health(self, *, use_cache: bool = True) -> HealthStatus:
        url = self.settings.resolved_base_url
        now = self._clock()
        if use_cache:
            with _shared_lock:
                cached = _health_cache.get(url)
            if cached is not None and now - cached[0] < HEALTH_CACHE_SECONDS:
                return cached[1]
        status = self.backend.health(timeout=SERVICE_TIMEOUT_SECONDS)
        with _shared_lock:
            _health_cache[url] = (now, status)
        return status

    def is_available(self) -> bool:
        return self.health().ready

    def list_models(self, *, refresh: bool = False) -> List[str]:
        if self._models is None or refresh:
            self._models = self.backend.list_models(timeout=SERVICE_TIMEOUT_SECONDS)
        return list(self._models)

    def server_software(self) -> str:
        """Name of the software behind the server, for backends that can
        tell; empty when the backend cannot or the server is unreachable."""
        identify = getattr(self.backend, "server_software", None)
        if identify is None:
            return ""
        try:
            return identify(timeout=SERVICE_TIMEOUT_SECONDS)
        except (LLMUnavailable, LLMResponseException) as e:
            logger.debug("Server software lookup failed: %s", e)
            return ""

    def resolve_model(self, requested: Optional[str] = None) -> str:
        model = (requested or "").strip() or self.settings.model
        if model:
            return model
        models = self.list_models()
        if not models:
            raise LLMUnavailable(
                _("The LLM server at {0} lists no models").format(self.settings.resolved_base_url)
            )
        return models[0]

    def is_thinking_model(self, model: str) -> bool:
        if self.settings.thinking_model != AUTO:
            return bool(self.settings.thinking_model)
        return model.lower().startswith(THINKING_MODEL_PREFIXES)

    # -- Generation ---------------------------------------------------------

    def _check_capabilities(self, req: GenerationRequest) -> None:
        caps = self.backend.capabilities
        kinds = {p.kind for m in req.messages for p in m.media_parts}
        if PART_IMAGE in kinds and not caps.vision:
            raise LLMUnavailable(_("The configured LLM does not accept images"))
        if PART_VIDEO in kinds and not caps.video:
            raise LLMUnavailable(_("The configured LLM does not accept video"))
        if PART_DOCUMENT in kinds and not caps.documents:
            raise LLMUnavailable(_("The configured LLM does not accept documents"))
        if PART_AUDIO in kinds and not caps.audio:
            raise LLMUnavailable(_("The configured LLM does not accept audio"))

    def _resolve_policy(self, redundancy_policy) -> Optional[RedundancyPolicy]:
        if redundancy_policy is not USE_SETTINGS:
            return redundancy_policy
        if not self.settings.stream_redundancy:
            return None
        if self.settings.thinking_budget_chars is not None:
            return DefaultRedundancyPolicy(thinking_budget_chars=self.settings.thinking_budget_chars)
        return DefaultRedundancyPolicy()

    def _timeout(self, req: GenerationRequest, model: str) -> float:
        if req.timeout is not None:
            return float(req.timeout)
        timeout = self.settings.timeout_seconds
        if self.is_thinking_model(model):
            timeout = max(timeout, THINKING_MODEL_MIN_TIMEOUT)
        return timeout

    def generate(
        self,
        req: GenerationRequest,
        *,
        cancel: Optional[CancelToken] = None,
        priority: int = PRIORITY_BACKGROUND,
        on_chunk: Optional[StreamCallback] = None,
        redundancy_policy=USE_SETTINGS,
    ) -> GenerationResult:
        """Run *req* and return the result.

        Raises LLMUnavailable without contacting the server when the client
        is failing or the request needs a capability the backend lacks,
        LLMGenerationCancelled when *cancel* is set, and LLMResponseException
        for every other failure. *req.timeout* bounds the whole generation,
        queue wait excluded.
        """
        cancel = cancel or CancelToken()
        if self.is_failing():
            raise LLMUnavailable(
                _("The LLM server at {0} failed {1} times in a row; requests resume after a pause").format(
                    self.settings.resolved_base_url, FAILURE_THRESHOLD
                )
            )
        self._check_capabilities(req)
        policy = self._resolve_policy(redundancy_policy)
        stream = req.stream if req.stream is not None else self.settings.use_streaming
        if policy is not None:
            stream = True

        gate = _gate_for(self.settings.resolved_base_url, self.settings.max_concurrent_requests)
        gate.acquire(priority, cancel)
        try:
            # Counted once the request is about to go out; over the daily
            # limit it does not, and that is not a server failure.
            usage.record_request(self.settings)
        except LLMUnavailable:
            gate.release()
            raise
        model = (req.model or "").strip() or self.settings.model or "?"
        try:
            model = self.resolve_model(req.model)
            timeout = self._timeout(req, model)
            result = self._run(req, model, stream, timeout, cancel, on_chunk, policy)
        except LLMGenerationCancelled:
            raise
        except HTTPStatusError as e:
            # A 4xx is about this request (a wrong model name or key, say),
            # so it does not count towards pausing the server.
            if e.status >= 500:
                self._record_failure()
            if e.status == 404:
                raise LLMResponseException(
                    _("The {0} server at {1} does not know the model \"{2}\": {3}").format(
                        getattr(self.backend, "name", "LLM"),
                        self.settings.resolved_base_url,
                        model,
                        e.body or e,
                    )
                ) from e
            raise
        except LLMResponseException:
            self._record_failure()
            raise
        except Exception as e:
            self._record_failure()
            raise LLMResponseException(_("LLM generation failed: {0}").format(e)) from e
        finally:
            gate.release()
        self._record_success()
        self._track(req, model, result)
        return result

    def _run(
        self,
        req: GenerationRequest,
        model: str,
        stream: bool,
        timeout: float,
        cancel: CancelToken,
        on_chunk: Optional[StreamCallback],
        policy: Optional[RedundancyPolicy],
    ) -> GenerationResult:
        logger.debug("LLM request: model=%s stream=%s messages=%d", model, stream, len(req.messages))
        deadline = self._clock() + timeout
        acc = _Accumulator()
        logprobs: List[TokenLogprob] = []
        final: Optional[Final] = None
        truncation_reason = ""
        truncate_to: Optional[str] = None

        events = self.backend.generate(req, model=model, stream=stream, timeout=timeout, cancel=cancel)
        try:
            for event in events:
                cancel.raise_if_cancelled()
                if isinstance(event, Final):
                    final = event
                    break
                added = acc.add(event)
                logprobs.extend(event.logprobs)
                if added:
                    chunk = StreamChunk(text=added, accumulated=acc.text, done=False)
                    if on_chunk is not None:
                        on_chunk(chunk)
                    if policy is not None:
                        verdict = policy.on_chunk(chunk)
                        if verdict.should_stop:
                            truncation_reason = verdict.reason or "redundancy"
                            truncate_to = verdict.truncate_to
                            logger.debug("LLM stream stopped early: %s", truncation_reason)
                            break
                if self._clock() > deadline:
                    raise LLMResponseException(
                        _("The LLM did not finish within {0} seconds").format(timeout)
                    )
        finally:
            # Closes the backend's response when the loop stopped early.
            close = getattr(events, "close", None)
            if close is not None:
                close()

        acc.finish()
        if on_chunk is not None:
            on_chunk(StreamChunk(text="", accumulated=acc.text, done=True))
        reasoning, _answer = split_thinking(acc.text)
        text = truncate_to if truncate_to is not None else clean_response(acc.text)
        return GenerationResult(
            text=text,
            raw_text=acc.text,
            reasoning=reasoning,
            model=model,
            finish_reason=final.finish_reason if final else None,
            truncated=bool(truncation_reason) or (final is not None and final.finish_reason == "length"),
            truncation_reason=truncation_reason or ("length" if final and final.finish_reason == "length" else ""),
            usage=final.usage if final else None,
            logprobs=logprobs,
            raw=final.raw if final else None,
            yes_probability=final.yes_probability if final else None,
        )

    # -- History ------------------------------------------------------------

    def history_file(self) -> Optional[str]:
        if not self.settings.history_dir:
            return None
        suffix = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.state_key)
        return os.path.join(self.settings.history_dir, f"llm_prompt_response_history_{suffix}.json")

    def _track(self, req: GenerationRequest, model: str, result: GenerationResult) -> None:
        if not self.settings.track_prompts_and_responses:
            return
        path = self.history_file()
        if path is None:
            return
        entry = {
            "timestamp": time.time(),
            "model": model,
            # Media is recorded by source path and type only, never its bytes.
            "messages": [
                {
                    "role": m.role,
                    "text": m.text,
                    "media": [
                        {"kind": p.kind, "mime_type": p.mime_type, "source": p.source_path or p.path}
                        for p in m.media_parts
                    ],
                }
                for m in req.messages
            ],
            "response": result.raw_text,
            "truncated": result.truncated,
            "truncation_reason": result.truncation_reason,
        }
        if req.history_tags:
            entry["tags"] = dict(req.history_tags)
        with self._history_lock:
            self._history.append(entry)
            del self._history[:-HISTORY_MAX_ITEMS]
            payload = {"state_key": self.state_key, "updated_at": time.time(), "items": self._history}
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=2, ensure_ascii=False)
            except OSError as e:
                logger.warning("Could not write the LLM prompt/response history: %s", e)


def create_client(settings: LLMSettings, *, opener: Optional[Opener] = None) -> LLMClient:
    return LLMClient(settings, opener=opener)
