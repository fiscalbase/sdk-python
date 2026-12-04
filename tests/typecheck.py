"""Consumer-side type contracts, checked by mypy (no requests are sent)."""

from typing import assert_type

from fiscalbase import Document, Fiscalbase, Result, types
from fiscalbase.webhooks import verify_webhook


async def workflows(
    sdk: Fiscalbase,
    credit: types.CreateCreditNote,
    revised: types.ResubmitCreditNote,
) -> None:
    sale: types.CreateInvoice = {
        "buyer": {"identification_type": "consumidor_final"},
        "lines": [
            {
                "description": "Café",
                "quantity": "1",
                "unit_price": "1.00",
                "taxes": [{"type": "iva", "rate": "iva_15"}],
            }
        ],
        "payments": [{"method": "sin_sistema_financiero"}],
    }
    person = await sdk.taxpayers.lookup("1790012345001")
    assert_type(person.data["registration"], types.RucRegistration | None)
    preview = await sdk.invoices.preview(sale)
    invoice = await sdk.invoices.create(
        sale, preview_id=preview.data["preview_id"], idempotency_key="sale"
    )
    assert_type(invoice, Result[types.Invoice])
    remaining = await sdk.invoices.returnable(invoice.data["id"])
    assert_type(remaining.data, types.Returnable)
    await sdk.credit_notes.preview(credit)
    issued = await sdk.credit_notes.create(credit, idempotency_key="credit")
    fixed = await sdk.credit_notes.resubmit(issued.data["id"], revised, idempotency_key="fix")
    assert_type(fixed.data, types.CreditNote)
    converted = await sdk.quotes.convert("quote", {}, idempotency_key="convert")
    assert_type(converted.data, types.Invoice)
    assert_type((await sdk.quotes.delete("quote")).data, None)
    assert_type((await sdk.documents.xml("id")).data, str)
    assert_type((await sdk.documents.pdf("id")).data, bytes)
    async for doc in sdk.documents.iterate(
        {"status": ["pending", "authorized"], "metadata": {"q": "1"}}
    ):
        assert_type(doc, Document)
    assert_type((await sdk.api.ec_list_products({"limit": 1})).data, types.ProductList)


def receiver(body: bytes, headers: dict[str, str], secret: str) -> None:
    delivery = verify_webhook(body, headers, secret)
    if delivery["known"]:
        event = delivery["event"]
        if event["type"] == "quote.converted":
            assert_type(event["data"], types.Quote)
        elif event["type"] == "invoice.authorized":
            assert_type(event["data"], types.Invoice)
    else:
        assert_type(delivery["event"]["data"], object)
