from collections.abc import AsyncIterator
from copy import deepcopy
from types import TracebackType
from typing import Self

import httpx

from . import types as t
from ._transport import Transport
from .api import API

Document = (
    t.Invoice | t.CreditNote | t.DebitNote | t.Withholding | t.DeliveryNote | t.PurchaseSettlement
)
DocumentFilters = t.EcListDocumentsQuery
QuoteFilters = t.EcListQuotesQuery


class Account:
    def __init__(self, api: API):
        self.me = api.get_me


class Taxpayers:
    def __init__(self, api: API):
        self.lookup = api.ec_get_taxpayer


class Invoices:
    def __init__(self, api: API):
        self.preview = api.ec_preview_invoice
        self.create = api.ec_create_invoice
        self.resubmit = api.ec_resubmit_invoice
        self.returnable = api.ec_get_invoice_returnable


class CreditNotes:
    def __init__(self, api: API):
        self.preview = api.ec_preview_credit_note
        self.create = api.ec_create_credit_note
        self.resubmit = api.ec_resubmit_credit_note


class DebitNotes:
    def __init__(self, api: API):
        self.preview = api.ec_preview_debit_note
        self.create = api.ec_create_debit_note
        self.resubmit = api.ec_resubmit_debit_note


class DeliveryNotes:
    def __init__(self, api: API):
        self.preview = api.ec_preview_delivery_note
        self.create = api.ec_create_delivery_note
        self.resubmit = api.ec_resubmit_delivery_note


class PurchaseSettlements:
    def __init__(self, api: API):
        self.preview = api.ec_preview_purchase_settlement
        self.create = api.ec_create_purchase_settlement
        self.resubmit = api.ec_resubmit_purchase_settlement


class Withholdings:
    def __init__(self, api: API):
        self.preview = api.ec_preview_withholding
        self.create = api.ec_create_withholding
        self.resubmit = api.ec_resubmit_withholding


class Quotes:
    def __init__(self, api: API):
        self.create = api.ec_create_quote
        self.list = api.ec_list_quotes
        self.get = api.ec_get_quote
        self.update = api.ec_update_quote
        self.delete = api.ec_delete_quote
        self.send = api.ec_send_quote
        self.accept = api.ec_accept_quote
        self.duplicate = api.ec_duplicate_quote
        self.convert = api.ec_convert_quote
        self.pdf = api.ec_download_quote_pdf


class Documents:
    def __init__(self, api: API):
        self.list = api.ec_list_documents
        self.get = api.ec_get_document
        self.xml = api.ec_download_document_xml
        self.pdf = api.ec_download_document_pdf

    def iterate(self, query: DocumentFilters | None = None) -> AsyncIterator[Document]:
        """Snapshot filters now, but fetch each page only as items are consumed."""
        return self._items(deepcopy(query) if query is not None else {})

    async def _items(self, query: DocumentFilters) -> AsyncIterator[Document]:
        seen = set()
        while True:
            if cursor := query.get("cursor"):
                if cursor in seen:
                    raise ValueError("The API returned a repeated document cursor")
                seen.add(cursor)
            page = (await self.list(query)).data
            for item in page["data"]:
                yield item
            if not (cursor := page["next_cursor"]):
                break
            query["cursor"] = cursor


class Fiscalbase:
    """An asyncio client. Keep it open to reuse connections; close with async with or aclose()."""

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._transport = Transport(api_key, timeout, max_retries, transport)
        self.api = API(self._transport)
        self.account = Account(self.api)
        self.taxpayers = Taxpayers(self.api)
        self.invoices = Invoices(self.api)
        self.credit_notes = CreditNotes(self.api)
        self.debit_notes = DebitNotes(self.api)
        self.delivery_notes = DeliveryNotes(self.api)
        self.purchase_settlements = PurchaseSettlements(self.api)
        self.withholdings = Withholdings(self.api)
        self.quotes = Quotes(self.api)
        self.documents = Documents(self.api)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._transport.aclose()
