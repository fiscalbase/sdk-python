import base64
import hmac
import json
import time

import pytest

from fiscalbase.types import EVENT_NAMES
from fiscalbase.webhooks import WebhookVerificationError, verify_webhook

KEY = b"test-fixture-only"
SECRET = "whsec_" + base64.b64encode(KEY).decode()


def signed(body, *, timestamp=None):
    ts = str(timestamp if timestamp is not None else int(time.time()))
    signature = hmac.digest(KEY, b"fixture." + ts.encode() + b"." + body, "sha256")
    return {
        "Webhook-Id": "fixture",
        "Webhook-Timestamp": ts,
        "Webhook-Signature": "v1,old v1," + base64.b64encode(signature).decode(),
    }


def event(**changes):
    return {
        "id": "fixture",
        "type": "invoice.authorized",
        "api_version": "1",
        "timestamp": "2026-02-11T10:20:00Z",
        "data": {"name": "Café"},
        **changes,
    }


def raw(value):
    return json.dumps(value, ensure_ascii=False).encode()


@pytest.mark.parametrize("name", sorted(EVENT_NAMES))
def test_known_discriminant_for_each_authenticated_event(name):
    value = event(type=name, replay=True, extra="future field")
    body = raw(value)
    for payload in (body, body.decode()):
        assert verify_webhook(payload, signed(body), SECRET) == {"known": True, "event": value}


@pytest.mark.parametrize(
    "fields",
    [
        {"type": "future.event", "data": None},
        {"type": "quote.converted", "api_version": "2", "data": [1, 2], "replay": "future"},
    ],
)
def test_future_event_remains_readable(fields):
    value = event(**fields)
    body = raw(value)
    assert verify_webhook(body, signed(body), SECRET) == {"known": False, "event": value}


@pytest.mark.parametrize("offset", [-601, 601])
def test_rejects_old_or_future_signature_time(offset):
    body = raw(event())
    with pytest.raises(WebhookVerificationError):
        verify_webhook(body, signed(body, timestamp=int(time.time()) + offset), SECRET)


def test_authenticates_exact_bytes_before_json_parsing():
    body = raw(event())
    with pytest.raises(WebhookVerificationError):
        verify_webhook(body + b" ", signed(body), SECRET)
    with pytest.raises(WebhookVerificationError):
        verify_webhook(b"not json", signed(body), SECRET)
    with pytest.raises(ValueError):
        verify_webhook(b"not json", signed(b"not json"), SECRET)
    for invalid in (b"\xff", b"\xef\xbb\xbf" + body):
        with pytest.raises(ValueError):
            verify_webhook(invalid, signed(invalid), SECRET)
    non_json = raw(event(data={"value": float("nan")}))
    with pytest.raises(ValueError):
        verify_webhook(non_json, signed(non_json), SECRET)


@pytest.mark.parametrize("field", ["Webhook-Id", "Webhook-Signature", "Webhook-Timestamp"])
def test_requires_each_signed_header(field):
    body = raw(event())
    headers = signed(body)
    del headers[field]
    with pytest.raises(WebhookVerificationError):
        verify_webhook(body, headers, SECRET)


@pytest.mark.parametrize("value", [".1", " 1", "-1", "1.0", "1e4", "١٢٣"])
def test_timestamp_only_accepts_ascii_decimal_seconds(value):
    body = raw(event())
    with pytest.raises(WebhookVerificationError):
        verify_webhook(body, signed(body, timestamp=value), SECRET)


@pytest.mark.parametrize(
    "value",
    [
        [],
        {},
        event(id="different"),
        event(type=None),
        event(api_version=1),
        event(timestamp="not a date"),
        event(replay=False),
        event(replay=1),
        event(data=[]),
        event(data=None),
        {k: v for k, v in event().items() if k != "data"},
    ],
)
def test_rejects_invalid_authenticated_envelopes(value):
    body = raw(value)
    with pytest.raises(ValueError):
        verify_webhook(body, signed(body), SECRET)
