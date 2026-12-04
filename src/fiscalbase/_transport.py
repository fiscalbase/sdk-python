import asyncio
import math
import re
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Generic, Literal, TypeVar, cast
from urllib.parse import quote

import httpx

from .types import Problem

T = TypeVar("T")


@dataclass(frozen=True)
class Result(Generic[T]):
    data: T
    response: httpx.Response

    @property
    def request_id(self) -> str | None:
        return cast(str | None, self.response.headers.get("x-request-id"))


class FiscalbaseError(Exception):
    """An HTTP refusal or unexpected response, with the original response for diagnostics."""

    def __init__(self, problem: Problem, response: httpx.Response):
        self.problem = problem
        self.response = response
        self.request_id = response.headers.get("x-request-id") or problem.get("request_id")
        super().__init__(f"HTTP {response.status_code}: {problem['title']}")


def key(value: str | None, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 255 or value.strip() != value:
        raise ValueError("Expected a stable idempotency_key of 1–255 characters")
    return value


def segment(value: str) -> str:
    if not isinstance(value, str) or value in {"", ".", ".."}:
        raise ValueError("Expected a non-empty path segment")
    return quote(value, safe="")


def _params(query: Mapping[str, object] | None) -> httpx.QueryParams:
    def text(value: object) -> str:
        return str(value).lower() if isinstance(value, bool) else str(value)

    pairs: list[tuple[str, str]] = []
    for name, value in (query or {}).items():
        if isinstance(value, Mapping):
            pairs.extend((f"{name}[{k}]", text(v)) for k, v in value.items())
        elif isinstance(value, list):
            pairs.extend((name, text(item)) for item in value)
        elif value is not None:
            pairs.append((name, text(value)))
    return httpx.QueryParams(tuple(pairs))


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _failure(response: httpx.Response, kind: str, title: str) -> FiscalbaseError:
    problem: Problem = {"type": kind, "title": title, "status": response.status_code}
    if request_id := response.headers.get("x-request-id"):
        problem["request_id"] = request_id
    return FiscalbaseError(problem, response)


def _check_status(response: httpx.Response) -> None:
    if response.is_success:
        return
    value = _json(response)
    if (
        isinstance(value, dict)
        and isinstance(value.get("type"), str)
        and isinstance(value.get("title"), str)
        and type(value.get("status")) is int
    ):
        raise FiscalbaseError(cast(Problem, value), response)
    raise _failure(response, "http_error", response.reason_phrase or f"HTTP {response.status_code}")


def _transient(response: httpx.Response) -> bool:
    if response.status_code == 409:
        problem = _json(response)
        return isinstance(problem, dict) and problem.get("code") == "idempotency_key_in_progress"
    return response.status_code in {429, 500, 502, 503, 504}


def _retry_after(response: httpx.Response) -> float:
    value = response.headers.get("retry-after", "")
    if not value:
        return 0
    if re.fullmatch(r"[0-9]+", value):
        return float(value)
    try:
        return parsedate_to_datetime(value).timestamp() - time.time()
    except (ValueError, TypeError, OverflowError):
        return 0


class Transport:
    def __init__(
        self,
        api_key: str,
        timeout: float,
        max_retries: int,
        transport: httpx.AsyncBaseTransport | None,
    ):
        if not isinstance(api_key, str) or not re.fullmatch(r"fb_(sandbox|live|test)_\S+", api_key):
            raise ValueError(
                "Expected a Fiscalbase server API key (fb_sandbox_, fb_test_, or fb_live_)"
            )
        if (
            isinstance(timeout, bool)
            or not math.isfinite(timeout)
            or not 0.001 <= timeout <= 2147483.647
        ):
            raise ValueError("timeout must be between 0.001 and 2147483.647 seconds")
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be an integer from 0 to 5")
        origin = (
            "https://api-sandbox.fiscalbase.io"
            if api_key.startswith("fb_sandbox_")
            else "https://api.fiscalbase.io"
        )
        self._http = httpx.AsyncClient(
            base_url=origin,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )
        self._timeout = timeout
        self._max_retries = max_retries

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, object] | None,
        headers: Mapping[str, str | None] | None,
        body: object = None,
        files: list[tuple[str, bytes]] | None = None,
        stream: bool = False,
    ) -> httpx.Response:
        if files is not None and (body is not None or not files):
            raise ValueError("Pass either a JSON body or a non-empty list of files")
        # Build once: retries replay the original headers, URL and serialized JSON bytes.
        request = self._http.build_request(
            method,
            path,
            params=_params(query),
            json=body,
            headers={k: v for k, v in (headers or {}).items() if v is not None},
            files=[("file", file) for file in files] if files else None,
        )
        base = self._http.base_url
        url = request.url
        if (url.scheme, url.host, url.port) != (base.scheme, base.host, base.port):
            raise ValueError("Request origin does not match the API key")
        retryable = method == "GET" or (
            method == "POST" and body is not None and "idempotency-key" in request.headers
        )
        retries = self._max_retries if retryable else 0
        deadline = asyncio.get_running_loop().time() + self._timeout
        async with asyncio.timeout_at(deadline):
            for attempt in range(retries + 1):
                delay = min(0.2 * 2**attempt, 2.0)
                try:
                    response = await self._http.send(request, stream=stream)
                    if stream and not response.is_success:
                        try:
                            await response.aread()
                        finally:
                            await response.aclose()
                except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.TimeoutException):
                    if attempt == retries:
                        raise
                else:
                    if attempt == retries or not _transient(response):
                        return response
                    delay = max(delay, _retry_after(response))
                    if delay >= deadline - asyncio.get_running_loop().time():
                        return response
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def request(
        self,
        method: str,
        path: str,
        *,
        mode: Literal["json", "empty", "bytes", "text"],
        body: object = None,
        files: list[tuple[str, bytes]] | None = None,
        headers: Mapping[str, str | None] | None = None,
        query: Mapping[str, object] | None = None,
    ) -> Result[Any]:
        response = await self._send(
            method, path, body=body, files=files, headers=headers, query=query
        )
        _check_status(response)
        if response.status_code == 204 and mode == "empty":
            return Result(None, response)
        if mode == "bytes" and response.content:
            return Result(response.content, response)
        if mode == "text" and response.content:
            return Result(response.text, response)
        if mode == "json" and (data := _json(response)) is not None:
            return Result(data, response)
        raise _failure(response, "protocol_error", "Unexpected response body from Fiscalbase")

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str | None] | None = None,
        query: Mapping[str, object] | None = None,
    ) -> AsyncIterator[httpx.Response]:
        response = await self._send(method, path, headers=headers, query=query, stream=True)
        try:
            _check_status(response)
            yield response
        finally:
            await response.aclose()
