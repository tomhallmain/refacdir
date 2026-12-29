"""Backend for the systemone audio service (POST /v1/systemone), which
answers yes/no questions about audio with the probability of yes.

A request carries the instructions (the text of the last user message), the
audio parts of the conversation as Base64, and the question language. The
service has no model names and no system prompt; system messages are left
out. The answer comes back as a Delta "yes" or "no" and a Final with
yes_probability set.
"""

from __future__ import annotations

from typing import Iterator, List, Optional

from extensions.llm.backends.base import HealthStatus, to_base64
from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMResponseException, LLMUnavailable
from extensions.llm.settings import LLMSettings
from extensions.llm.transport import HTTPStatusError, Opener, Transport, close_response, read_json
from extensions.llm.types import (
    PART_AUDIO,
    ROLE_USER,
    BackendCapabilities,
    BackendEvent,
    Delta,
    Final,
    GenerationRequest,
)
from refacdir.utils.translations import _

ENDPOINT = "v1/systemone"
# The service's single question type: a yes/no question answered with a
# probability.
QUESTION_TYPE = "noul"
# The name the question goes under in the request; the answer comes back
# under the same name.
QUESTION_NAME = "answer"
# Stands in for a model name, which the service does not have.
MODEL_NAME = "systemone"


class SystemOneBackend:
    name = "systemone"

    def __init__(self, settings: LLMSettings, opener: Optional[Opener] = None) -> None:
        self._settings = settings
        self._transport = Transport(settings.resolved_base_url, settings.api_key, opener, settings.user_agent)

    @property
    def capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(
            streaming=False,
            system_role=False,
            audio=True,
            yes_no_probability=True,
        )

    def build_payload(self, req: GenerationRequest) -> dict:
        users = [m for m in req.messages if m.role == ROLE_USER]
        instructions = users[-1].text.strip() if users else ""
        if not instructions:
            raise LLMUnavailable(_("The audio service needs a question"))
        media = []
        for message in req.messages:
            for part in message.media_parts:
                if part.kind != PART_AUDIO:
                    raise LLMUnavailable(_("The audio service accepts audio only"))
                media.append({"type": "audio", "data": to_base64(part)})
        if not media:
            raise LLMUnavailable(_("The audio service needs an audio file"))
        return {
            "state": "",
            "lang": self._settings.language,
            "media": media,
            "questions": {QUESTION_NAME: {"type": QUESTION_TYPE, "instructions": instructions}},
        }

    def generate(
        self,
        req: GenerationRequest,
        *,
        model: str,
        stream: bool,
        timeout: float,
        cancel: CancelToken,
    ) -> Iterator[BackendEvent]:
        url = self._transport.url(ENDPOINT)
        response = self._transport.open(url, self.build_payload(req), timeout=timeout, cancel=cancel)
        try:
            data = read_json(response, url)
        finally:
            close_response(response)
        cancel.raise_if_cancelled()
        probability = self.read_probability(data)
        yield Delta(text="yes" if probability >= 0.5 else "no")
        yield Final("stop", None, data, yes_probability=probability)

    @staticmethod
    def read_probability(data) -> float:
        answer = data.get("answers", {}).get(QUESTION_NAME) if isinstance(data, dict) else None
        probability = answer.get("probability") if isinstance(answer, dict) else None
        if isinstance(probability, bool) or not isinstance(probability, (int, float)):
            raise LLMResponseException(
                _("The audio service sent no probability: {0}").format(str(data)[:300])
            )
        return float(probability)

    def list_models(self, *, timeout: float) -> List[str]:
        return [MODEL_NAME]

    def health(self, *, timeout: float) -> HealthStatus:
        """The service has no status endpoint: any HTTP answer from the base
        URL, an error status included, means it is up."""
        try:
            response = self._transport.open(self._transport.url(""), timeout=timeout)
        except HTTPStatusError:
            return HealthStatus(True, True)
        except (LLMUnavailable, LLMResponseException) as e:
            return HealthStatus(False, False, str(e))
        close_response(response)
        return HealthStatus(True, True)
