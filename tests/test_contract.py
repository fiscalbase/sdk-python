import inspect
import json
import re
from pathlib import Path

import httpx
import pytest

from fiscalbase import Fiscalbase, types

SPEC = json.loads((Path(__file__).parents[1] / "spec/openapi.json").read_text())
OPERATIONS = [
    (op["operationId"], method.upper(), path, op)
    for path, item in SPEC["paths"].items()
    for method, op in item.items()
]


def test_contract_surface():
    assert len(OPERATIONS) == 114
    assert all(hasattr(types, name) for name in SPEC["components"]["schemas"])
    assert types.EVENT_NAMES == SPEC["webhooks"].keys()
    assert len(types.EVENT_NAMES) == 53


@pytest.mark.parametrize("op_id,method,path,op", OPERATIONS, ids=[row[0] for row in OPERATIONS])
async def test_every_public_operation(op_id, method, path, op):
    args = {}
    params = []
    expected_headers = {}
    for p in op.get("parameters", []):
        if "$ref" in p:
            p = SPEC["components"]["parameters"][p["$ref"].split("/")[-1]]
        name = p["name"]
        if p["in"] == "path":
            args[name] = "fixture"
            path = path.replace("{" + name + "}", "fixture")
        elif p["in"] == "header":
            args[name.lower().removeprefix("fiscalbase-").replace("-", "_")] = "fixture"
            expected_headers[name] = "fixture"
        elif name == "preview_id":
            args[name] = "fixture"
            params.append((name, "fixture"))
        elif p["in"] == "query":
            args.setdefault("query", {})[name] = "fixture"
            params.append((name, "fixture"))
    if "requestBody" in op:
        content = op["requestBody"]["content"]["application/json"]
        args["body"] = content.get("example", {})
    status, success = next((k, v) for k, v in op["responses"].items() if k.startswith("2"))
    media = next(iter(success.get("content", {})), None)
    calls = []

    def handle(req):
        calls.append(req)
        assert req.method == method and req.url.path == path
        assert sorted(req.url.params.multi_items()) == sorted(params)
        for name, value in expected_headers.items():
            assert req.headers[name] == value
        if "body" in args:
            assert json.loads(req.content) == args["body"]
        else:
            assert not req.content
        if media == "application/json":
            return httpx.Response(int(status), json={"id": "fixture", "future_field": [1]})
        return httpx.Response(int(status), content=b"sample" if media else b"")

    async with Fiscalbase("fb_sandbox_fixture", transport=httpx.MockTransport(handle)) as sdk:
        operation = getattr(sdk.api, re.sub(r"(?<!^)(?=[A-Z])", "_", op_id).lower())
        if media == "text/event-stream":
            async with operation(**args) as response:
                assert [line async for line in response.aiter_lines()] == ["sample"]
            assert response.is_closed
        else:
            result = await operation(**args)
            assert result.response.status_code == int(status)
            if media == "application/json":
                assert result.data == {"id": "fixture", "future_field": [1]}
            elif media == "application/xml":
                assert result.data == "sample"
            elif media:
                assert result.data == b"sample"
            else:
                assert result.data is None
    assert len(calls) == 1


FAMILIES = [
    ("invoices", "invoice"),
    ("credit_notes", "credit_note"),
    ("debit_notes", "debit_note"),
    ("delivery_notes", "delivery_note"),
    ("withholdings", "withholding"),
    ("purchase_settlements", "purchase_settlement"),
]


@pytest.mark.parametrize("name,singular", FAMILIES)
async def test_family_bindings(name, singular):
    paths = []

    def handle(req):
        paths.append(req.url.path)
        assert json.loads(req.content) == {"sample": name}
        if req.url.path.endswith("resubmit"):
            assert req.headers["idempotency-key"] == "correction"
        elif req.url.path.endswith("preview"):
            assert req.headers["fiscalbase-emission-point"] == ""
            assert "idempotency-key" not in req.headers
        else:
            assert req.url.params["preview_id"] == "preview"
            assert req.headers["fiscalbase-emission-point"] == ""
            assert req.headers["fiscalbase-draft"] == ""
            assert req.headers["fiscalbase-cash-shift"] == "none"
            assert req.headers["idempotency-key"] == "sale"
        return httpx.Response(200, json={})

    async with Fiscalbase("fb_sandbox_fixture", transport=httpx.MockTransport(handle)) as sdk:
        family = getattr(sdk, name)
        body = {"sample": name}
        await family.preview(body, emission_point="")
        await family.create(
            body,
            idempotency_key="sale",
            preview_id="preview",
            emission_point="",
            draft="",
            cash_shift="none",
        )
        await family.resubmit("one", body, idempotency_key="correction")
        assert family.create == getattr(sdk.api, "ec_create_" + singular)
        with pytest.raises(TypeError):
            await family.create(body)
        with pytest.raises(TypeError):
            await family.resubmit("one", body)
    route = "/v1/ec/" + name.replace("_", "-")
    assert paths == [route + "/preview", route, route + "/one/resubmit"]


async def test_other_named_operations_share_tested_contract_methods():
    async with Fiscalbase(
        "fb_sandbox_fixture", transport=httpx.MockTransport(lambda _: None)
    ) as sdk:
        for resource, names in [
            (sdk.account, {"me": "get_me"}),
            (sdk.taxpayers, {"lookup": "ec_get_taxpayer"}),
            (sdk.invoices, {"returnable": "ec_get_invoice_returnable"}),
            (
                sdk.documents,
                {
                    "list": "ec_list_documents",
                    "get": "ec_get_document",
                    "xml": "ec_download_document_xml",
                    "pdf": "ec_download_document_pdf",
                },
            ),
            (
                sdk.quotes,
                {
                    "create": "ec_create_quote",
                    "list": "ec_list_quotes",
                    "get": "ec_get_quote",
                    "update": "ec_update_quote",
                    "delete": "ec_delete_quote",
                    "send": "ec_send_quote",
                    "accept": "ec_accept_quote",
                    "duplicate": "ec_duplicate_quote",
                    "convert": "ec_convert_quote",
                    "pdf": "ec_download_quote_pdf",
                },
            ),
        ]:
            for short, long in names.items():
                assert getattr(resource, short) == getattr(sdk.api, long)
                assert inspect.iscoroutinefunction(getattr(resource, short))
