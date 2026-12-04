import json
import re
import runpy
from pathlib import Path

import httpx

import fiscalbase


def test_sandbox_quickstarts(monkeypatch, capsys, tmp_path):
    requests = []
    sale = None

    def handle(request):
        nonlocal sale
        requests.append(request.url.path)
        if request.url.path == "/v1/ec/taxpayers/1790012345001":
            return httpx.Response(
                200, json={"name": "CLIENTE FISCALBASE S.A.", "registration": {"status": "ACTIVO"}}
            )
        if request.url.path == "/v1/ec/invoices/preview":
            sale = json.loads(request.content)
            return httpx.Response(200, json={"preview_id": "preview"})
        assert request.url.path == "/v1/ec/invoices"
        assert sale == json.loads(request.content)
        assert request.headers["idempotency-key"] == "pedido-1041"
        assert request.url.params["preview_id"] == "preview"
        return httpx.Response(201, json={"id": "factura", "status": "pending"})

    client = fiscalbase.Fiscalbase
    monkeypatch.setattr(
        fiscalbase, "Fiscalbase", lambda key: client(key, transport=httpx.MockTransport(handle))
    )
    monkeypatch.setenv("FISCALBASE_API_KEY", "fb_sandbox_fixture")
    readme = (Path(__file__).parents[1] / "README.md").read_text()
    for snippet in re.findall(r"```python\n(.*?)\n```", readme, re.DOTALL):
        if "asyncio.run(" in snippet:
            example = tmp_path / "example.py"
            example.write_text(snippet)
            runpy.run_path(str(example))
    assert requests == [
        "/v1/ec/taxpayers/1790012345001",
        "/v1/ec/invoices/preview",
        "/v1/ec/invoices",
    ]
    assert capsys.readouterr().out.splitlines() == [
        "CLIENTE FISCALBASE S.A.",
        "ACTIVO",
        "factura pending",
    ]
