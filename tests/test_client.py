import asyncio
import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from fiscalbase import Fiscalbase, FiscalbaseError


def client(handler, **kwargs):
    return Fiscalbase("fb_sandbox_fixture", transport=httpx.MockTransport(handler), **kwargs)


@pytest.mark.parametrize("env,host", [("sandbox", "api-sandbox"), ("test", "api"), ("live", "api")])
async def test_routing_lookup_and_leading_zero(env, host):
    key = f"fb_{env}_fixture"

    def handle(req):
        assert req.headers["authorization"] == f"Bearer {key}"
        assert str(req.url) == f"https://{host}.fiscalbase.io/v1/ec/taxpayers/0123456789"
        return httpx.Response(200, headers={"x-request-id": "trace"}, json={"registration": None})

    async with Fiscalbase(key, transport=httpx.MockTransport(handle)) as sdk:
        result = await sdk.taxpayers.lookup("0123456789")
    assert result.data["registration"] is None
    assert result.request_id == "trace"


@pytest.mark.parametrize("key", ["", "fb_sandbox_", "fb_live_a b", "fb_unknown_fixture", None])
def test_invalid_credentials(key):
    with pytest.raises(ValueError):
        Fiscalbase(key)


@pytest.mark.parametrize(
    "opts",
    [
        {"timeout": 0},
        {"timeout": float("inf")},
        {"timeout": float("nan")},
        {"timeout": True},
        {"max_retries": -1},
        {"max_retries": 6},
        {"max_retries": 1.5},
        {"max_retries": True},
    ],
)
def test_invalid_settings(opts):
    with pytest.raises(ValueError):
        Fiscalbase("fb_test_fixture", **opts)


@pytest.mark.parametrize("value", [None, "", " ", " leading", "trailing ", "x" * 256])
async def test_invalid_issue_key_not_sent(value):
    async with client(lambda _: pytest.fail("invalid key sent")) as sdk:
        with pytest.raises(ValueError):
            await sdk.quotes.convert("q", {}, idempotency_key=value)


async def test_location_never_followed_and_segment_escaped():
    urls = []

    def handle(req):
        urls.append(str(req.url))
        return httpx.Response(307, headers={"location": "https://example.invalid"})

    async with client(handle) as sdk:
        with pytest.raises(FiscalbaseError) as e:
            await sdk.documents.get("a/b?c#d")
        assert e.value.response.status_code == 307
        with pytest.raises(ValueError):
            await sdk.documents.get("..")
    assert urls == ["https://api-sandbox.fiscalbase.io/v1/ec/documents/a%2Fb%3Fc%23d"]


class BrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"id":'
        raise httpx.ReadError("connection lost")


@pytest.mark.parametrize("failure", ["connect", "body"])
async def test_ambiguous_write_replays_identical_request(failure):
    sent = []
    body = {"original": True}

    def handle(req):
        sent.append((req.url, req.content, dict(req.headers)))
        if len(sent) == 1:
            body["original"] = False
            if failure == "connect":
                raise httpx.ConnectError("connection lost")
            return httpx.Response(201, stream=BrokenStream())
        return httpx.Response(201, json={"id": "original"})

    async with client(handle) as sdk:
        result = await sdk.invoices.create(
            body, idempotency_key="one", preview_id="p", emission_point="e", draft="d"
        )
    assert result.data["id"] == "original"
    assert len(sent) == 2 and sent[0] == sent[1]
    assert json.loads(sent[1][1]) == {"original": True}


@pytest.mark.parametrize(
    "status,code,retries",
    [
        (429, "", 1),
        (500, "", 1),
        (502, "", 1),
        (503, "", 1),
        (504, "", 1),
        (409, "idempotency_key_in_progress", 1),
        (409, "idempotency_key_reused", 0),
        (409, "file_not_ready", 0),
        (400, "", 0),
        (501, "", 0),
    ],
)
async def test_retry_policy_and_structured_errors(status, code, retries):
    problem = {
        "title": "Refused",
        "type": "conflict",
        "status": status,
        "code": code,
        "request_id": "in-body",
    }
    calls = []

    def handle(req):
        calls.append(req)
        return httpx.Response(status, json=problem)

    async with client(handle, max_retries=1) as sdk:
        with pytest.raises(FiscalbaseError) as e:
            await sdk.quotes.convert("one", {}, idempotency_key="one")
    assert len(calls) == retries + 1
    assert e.value.response.status_code == status
    assert e.value.problem == problem and e.value.request_id == "in-body"


async def test_never_replay_unsafe_operations_or_multipart():
    calls = []

    def handle(req):
        calls.append(req)
        raise httpx.ReadError("response lost")

    async with client(handle) as sdk:
        for operation in [
            sdk.quotes.create({}),
            sdk.invoices.preview({}),
            sdk.quotes.update("q", {}),
            sdk.quotes.delete("q"),
            sdk.quotes.accept("q", idempotency_key="one"),
            sdk.quotes.duplicate("q", idempotency_key="two"),
            sdk.api.ec_create_import(files=[("sample.xml", b"<xml/>")], idempotency_key="import"),
        ]:
            with pytest.raises(httpx.ReadError):
                await operation
    assert len(calls) == 7
    assert calls[-1].headers["content-type"].startswith("multipart/form-data;")
    assert b'name="file"; filename="sample.xml"' in calls[-1].content
    assert b"<xml/>" in calls[-1].content


@pytest.mark.parametrize(
    "retry_after", ["60", format_datetime(datetime.now(UTC) + timedelta(hours=1))]
)
async def test_excessive_retry_after_returns_last_refusal(retry_after):
    calls = []

    def handle(req):
        calls.append(req)
        return httpx.Response(
            503, text="unavailable", headers={"retry-after": retry_after, "x-request-id": "trace"}
        )

    async with client(handle, timeout=1) as sdk:
        with pytest.raises(FiscalbaseError) as e:
            await sdk.account.me()
    assert len(calls) == 1
    assert e.value.request_id == "trace"
    assert e.value.problem["type"] == "http_error"
    assert e.value.response.text == "unavailable"


async def test_deadline_and_cancellation_cover_body_read():
    entered = asyncio.Event()
    closed = asyncio.Event()
    calls = []

    class WaitingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            entered.set()
            await asyncio.Event().wait()
            yield b"unreachable"

        async def aclose(self):
            closed.set()

    def handle(req):
        calls.append(req)
        return httpx.Response(201, stream=WaitingStream())

    async with client(handle, timeout=0.02) as sdk:
        with pytest.raises(TimeoutError):
            await sdk.invoices.create({}, idempotency_key="one")
        assert closed.is_set()
        closed.clear()
        entered.clear()
        task = asyncio.create_task(sdk.invoices.create({}, idempotency_key="two"))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert closed.is_set() and len(calls) == 2


async def test_total_deadline_includes_retry_sleep():
    calls = []

    async def handle(req):
        calls.append(req)
        if len(calls) == 1:
            raise httpx.ConnectError("offline")
        await asyncio.sleep(0.1)
        return httpx.Response(200, json={})

    async with client(handle, timeout=0.25) as sdk:
        with pytest.raises(TimeoutError):
            await sdk.account.me()
    assert len(calls) == 2


@pytest.mark.parametrize(
    "status,body,kind",
    [
        (201, b"", "protocol_error"),
        (200, b"null", "protocol_error"),
        (200, b"not JSON", "protocol_error"),
        (204, b"", "protocol_error"),
        (503, b"", "http_error"),
        (404, b"<html/>", "http_error"),
    ],
)
async def test_protocol_and_http_error_fallbacks(status, body, kind):
    async with client(
        lambda _: httpx.Response(status, content=body, headers={"x-request-id": "trace"}),
        max_retries=0,
    ) as sdk:
        with pytest.raises(FiscalbaseError) as e:
            await sdk.invoices.create({}, idempotency_key="one")
        assert e.value.problem == {
            "type": kind,
            "title": e.value.problem["title"],
            "status": status,
            "request_id": "trace",
        }
        assert e.value.request_id == "trace" and e.value.response.content == body


async def test_lazy_iteration_freezes_filters_and_stops_without_prefetch():
    cursors = []

    def handle(req):
        p = req.url.params
        assert p.get_list("status") == ["authorized", "returned"]
        assert p["metadata[C++ &/ñ]"] == "a+b"
        cursors.append(p.get("cursor"))
        return httpx.Response(
            200,
            json={
                "data": [{"id": p.get("cursor", "first")}],
                "next_cursor": None if "cursor" in p else "A+/==",
            },
        )

    async with client(handle) as sdk:
        filters = {"status": ["authorized", "returned"], "metadata": {"C++ &/ñ": "a+b"}}
        items = sdk.documents.iterate(filters)
        assert not cursors
        async for item in sdk.documents.iterate(filters):
            assert item["id"] == "first"
            break
        filters["status"].clear()
        filters["metadata"].clear()
        assert cursors == [None]
        assert [item["id"] async for item in items] == ["first", "A+/=="]
        assert cursors == [None, None, "A+/=="]


async def test_iteration_empty_pages_cursor_cycles_and_page_errors():
    calls = []

    def handle(req):
        calls.append(req.url.params.get("cursor"))
        return httpx.Response(200, json={"data": [], "next_cursor": "same"})

    async with client(handle) as sdk:
        with pytest.raises(ValueError, match="repeated"):
            await anext(sdk.documents.iterate())
        assert calls == [None, "same"]
    async with client(lambda _: httpx.Response(403, headers={"x-request-id": "page"})) as sdk:
        with pytest.raises(FiscalbaseError) as e:
            await anext(sdk.documents.iterate())
        assert e.value.request_id == "page"
