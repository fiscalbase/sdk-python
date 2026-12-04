"""Authenticate a Standard Webhooks delivery before dispatching on its Fiscalbase event."""

import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Never, NotRequired, TypedDict, cast

from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from .types import EVENT_NAMES, KnownEvent

__all__ = [
    "FutureDelivery",
    "FutureEvent",
    "KnownDelivery",
    "VerifiedEvent",
    "WebhookVerificationError",
    "verify_webhook",
]


class FutureEvent(TypedDict):
    id: str
    type: str
    api_version: str
    timestamp: str
    data: object
    replay: NotRequired[object]


class KnownDelivery(TypedDict):
    known: Literal[True]
    event: KnownEvent


class FutureDelivery(TypedDict):
    known: Literal[False]
    event: FutureEvent


VerifiedEvent = KnownDelivery | FutureDelivery


def _invalid_constant(value: str) -> Never:
    raise ValueError(f"Invalid JSON constant: {value}")


def verify_webhook(raw_body: bytes | str, headers: Mapping[str, str], secret: str) -> VerifiedEvent:
    named = {name.lower(): value for name, value in headers.items()}
    if not re.fullmatch(r"[0-9]+", named.get("webhook-timestamp", "")):
        raise WebhookVerificationError("Invalid webhook timestamp")
    Webhook(secret).verify(raw_body, named, json_parse=False)
    payload = raw_body.decode("utf-8") if isinstance(raw_body, bytes) else raw_body
    event = json.loads(payload, parse_constant=_invalid_constant)
    if (
        not isinstance(event, dict)
        or event.get("id") != named["webhook-id"]
        or not all(isinstance(event.get(k), str) for k in ("type", "api_version", "timestamp"))
        or "data" not in event
    ):
        raise ValueError("Invalid Fiscalbase webhook envelope")
    datetime.fromisoformat(event["timestamp"])
    if event["api_version"] == "1" and event["type"] in EVENT_NAMES:
        if not isinstance(event["data"], dict) or event.get("replay", True) is not True:
            raise ValueError("Invalid Fiscalbase v1 webhook envelope")
        return {"known": True, "event": cast(KnownEvent, event)}
    return {"known": False, "event": cast(FutureEvent, event)}
