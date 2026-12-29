"""HTTP for the backends: JSON requests, cancellable responses, SSE parsing
and the mapping of network failures to the package's exceptions."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Callable, Dict, Iterable, Iterator, Optional

from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMGenerationCancelled, LLMResponseException, LLMUnavailable
from refacdir.utils.translations import _

# Error bodies are cut to this length in exception messages.
MAX_ERROR_BODY_CHARS = 500

Opener = Callable[..., object]


class HTTPStatusError(LLMResponseException):
    """The server answered with an HTTP error status."""

    def __init__(self, message: str, status: int, body: str) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def _shutdown_socket(response) -> None:
    # Closing the response alone does not always wake a thread blocked in a
    # read on it; shutting the socket down does. The attribute chain is
    # http.client internals, so it is only attempted.
    try:
        sock = response.fp.raw._sock
        sock.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass


def close_response(response) -> None:
    _shutdown_socket(response)
    try:
        response.close()
    except Exception:
        pass


class Transport:
    def __init__(
        self, base_url: str, api_key: str = "", opener: Optional[Opener] = None, user_agent: str = "",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._user_agent = user_agent
        self._opener = opener or urllib.request.urlopen

    def url(self, path: str) -> str:
        return self.base_url + "/" + path.lstrip("/")

    def _headers(self, extra: Optional[Dict[str, str]]) -> Dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key
        if self._user_agent:
            headers["User-Agent"] = self._user_agent
        if extra:
            headers.update(extra)
        return headers

    def open(
        self,
        url: str,
        payload: Optional[dict] = None,
        *,
        timeout: float,
        headers: Optional[Dict[str, str]] = None,
        cancel: Optional[CancelToken] = None,
    ):
        """Send a GET (no *payload*) or a JSON POST and return the open
        response. The caller closes it; *cancel* closes it from outside."""
        if cancel is not None:
            cancel.raise_if_cancelled()
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers=self._headers(headers),
            method="POST" if data is not None else "GET",
        )
        try:
            response = self._opener(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raise http_status_error(url, e) from e
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                raise LLMResponseException(
                    _("The LLM server at {0} did not respond within {1} seconds").format(url, timeout)
                ) from e
            raise LLMUnavailable(
                _("Cannot reach the LLM server at {0}: {1}").format(url, e.reason)
            ) from e
        except (socket.timeout, TimeoutError) as e:
            raise LLMResponseException(
                _("The LLM server at {0} did not respond within {1} seconds").format(url, timeout)
            ) from e
        except ConnectionError as e:
            raise LLMUnavailable(_("Cannot reach the LLM server at {0}: {1}").format(url, e)) from e
        if cancel is not None:
            cancel.register(lambda: close_response(response))
        return response

    def get_json(self, path: str, *, timeout: float) -> dict:
        response = self.open(self.url(path), timeout=timeout)
        try:
            return read_json(response, self.url(path))
        finally:
            close_response(response)


def http_status_error(url: str, e: urllib.error.HTTPError) -> HTTPStatusError:
    try:
        body = e.read().decode("utf-8", errors="replace")
    except Exception:
        body = ""
    body = body[:MAX_ERROR_BODY_CHARS]
    return HTTPStatusError(
        _("The LLM server at {0} answered HTTP {1}: {2}").format(url, e.code, body or e.reason),
        e.code,
        body,
    )


def read_json(response, url: str) -> dict:
    try:
        return json.loads(response.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise LLMResponseException(
            _("The LLM server at {0} sent a response that is not JSON: {1}").format(url, e)
        ) from e


def iter_lines(response, cancel: Optional[CancelToken], timeout: float) -> Iterator[bytes]:
    """Lines of *response*. A read that fails because *cancel* closed the
    response raises LLMGenerationCancelled."""
    while True:
        try:
            line = response.readline()
        except (socket.timeout, TimeoutError) as e:
            if cancel is not None and cancel.is_cancelled:
                raise LLMGenerationCancelled() from e
            raise LLMResponseException(
                _("The LLM server stopped sending for {0} seconds").format(timeout)
            ) from e
        except Exception as e:
            if cancel is not None and cancel.is_cancelled:
                raise LLMGenerationCancelled() from e
            raise LLMResponseException(_("The LLM response stream broke off: {0}").format(e)) from e
        if cancel is not None and cancel.is_cancelled:
            raise LLMGenerationCancelled()
        if not line:
            return
        yield line


def iter_sse_data(lines: Iterable[bytes]) -> Iterator[str]:
    """The data of each server-sent event; multi-line data is joined with
    newlines. Comments and fields other than data are ignored."""
    data = []
    for raw in lines:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data:
                yield "\n".join(data)
                data = []
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if field != "data" or not sep:
            continue
        data.append(value[1:] if value.startswith(" ") else value)
    if data:
        yield "\n".join(data)
