<p align="center">
  <a href="https://fiscalbase.io/api-facturacion-electronica-sri-ecuador?utm_source=sdk-python&amp;utm_medium=readme"><img src="https://assets.fiscalbase.io/packages/sdk-python/banner.svg" alt="Fiscalbase para Python: del pedido a la factura autorizada" width="100%"></a>
</p>

# Fiscalbase para Python

Consulta un RUC o una cédula, emite los seis comprobantes electrónicos de Ecuador y recupera el XML autorizado y su PDF desde tu servidor.

[Consultar un contribuyente](#consulta-un-contribuyente) · [Emitir una factura](#emite-una-factura-en-sandbox) · [Referencia de la API](https://docs.fiscalbase.io/reference) · [In English](#in-english)

## Instalación

Necesitas Python 3.11 o posterior. Instala el SDK desde el repositorio en el entorno de tu aplicación:

```bash
python -m pip install "fiscalbase @ git+https://github.com/fiscalbase/sdk-python.git@main"
```

Para fijar la versión que probaste, sustituye `main` por el SHA del commit. También puedes clonar el repositorio y ejecutar `python -m pip install .` en su raíz.

## Consulta un contribuyente

Guarda una clave de [Sandbox](https://sandbox.fiscalbase.io/sign-up) en la variable de entorno `FISCALBASE_API_KEY` de tu servidor. Prueba este RUC ficticio: la consulta no crea un contacto ni emite una factura.

```python
import asyncio
import os

from fiscalbase import Fiscalbase


async def consultar() -> None:
    clave = os.environ["FISCALBASE_API_KEY"]
    if not clave.startswith("fb_sandbox_"):
        raise ValueError("Este ejemplo necesita una clave de Sandbox")

    async with Fiscalbase(clave) as fb:
        contribuyente = (await fb.taxpayers.lookup("1790012345001")).data
        print(contribuyente["name"])  # CLIENTE FISCALBASE S.A.
        if registro := contribuyente["registration"]:
            print(registro["status"])  # ACTIVO


asyncio.run(consultar())
```

Pasa la identificación como texto para conservar los ceros iniciales. Con un RUC obtienes la razón social y el registro; con una cédula sin RUC, `registration` puede ser `None`. Un `404` indica que no se encontró la identificación. Si `stale` es `True`, el SRI no respondió y la API devolvió una consulta anterior.

## Emite una factura en Sandbox

```python
import asyncio
import os

from fiscalbase import CreateInvoice, Fiscalbase, FiscalbaseError


async def facturar() -> None:
    clave = os.environ["FISCALBASE_API_KEY"]
    if not clave.startswith("fb_sandbox_"):
        raise ValueError("Este ejemplo necesita una clave de Sandbox")
    venta: CreateInvoice = {
        "buyer": {"identification_type": "consumidor_final"},
        "lines": [
            {
                "code": "CAFE",
                "description": "Café",
                "quantity": "1",
                "unit_price": "1.00",
                "taxes": [{"type": "iva", "rate": "iva_15"}],
            }
        ],
        "payments": [{"method": "sin_sistema_financiero"}],
    }
    async with Fiscalbase(clave) as fb:
        previa = await fb.invoices.preview(venta)
        try:
            factura = await fb.invoices.create(
                venta,
                idempotency_key="pedido-1041",
                preview_id=previa.data["preview_id"],
            )
        except FiscalbaseError as error:
            print(error.response.status_code, error.problem["title"], error.request_id)
            raise
        print(factura.data["id"], factura.data["status"])


asyncio.run(facturar())
```

Guarda con cada pedido su clave de idempotencia, el cuerpo y las opciones originales (incluidos `preview_id` y `emission_point`, si los usaste). Si pierdes la respuesta, repite **esa misma solicitud**. Un pedido distinto necesita otra clave. Cancelar la espera no anula la emisión.

El `201` confirma que se emitió la factura; la autorización del SRI puede llegar después. Espera un evento `invoice.authorized` verificado antes de entregar los archivos. `documents.xml(id)` devuelve texto y `documents.pdf(id)` devuelve `bytes`, ambos en `.data`. Ante `409 file_not_ready`, vuelve a pedir el archivo del mismo ID.

## Comprobantes, devoluciones y proformas

| Recurso | Operaciones |
| --- | --- |
| `invoices`, `credit_notes`, `debit_notes`, `withholdings`, `delivery_notes`, `purchase_settlements` | `preview(body)`, `create(body, idempotency_key=...)` y `resubmit(id, body, idempotency_key=...)` |
| `invoices.returnable(id)` | Cantidades que aún puedes devolver de una factura autorizada y saldo cuando corresponde |
| `documents` | `get`, `list`, `iterate`, `xml`, `pdf` |
| `quotes` | `create`, `list`, `get`, `update`, `delete`, `send`, `accept`, `duplicate`, `convert`, `pdf` |
| `taxpayers.lookup(identificacion)` | Consulta de solo lectura por RUC o cédula |
| `account.me()` | Negocio y ambiente de la clave |

`resubmit` corrige un comprobante devuelto o no autorizado. Para una devolución parcial, consulta `invoices.returnable(id)` y referencia la factura original de Fiscalbase mediante `modified_document.document_id` al emitir la nota de crédito. La nota no mueve dinero en la pasarela de pago.

Una proforma se crea con `quotes.create({"document": ..., "valid_until": ...})`. Enviarla con `quotes.send(id, {})` o aceptarla con `quotes.accept(id)` no emite una factura. `await fb.quotes.convert(id, {}, idempotency_key=...)` sí la emite; conserva la clave de conversión. Puedes consultar después la referencia `invoice` con `quotes.get(id)`.

`documents.list(filtros)` devuelve una página con `data` y `next_cursor`. Para conciliar varias páginas, itera dentro del contexto del cliente; salir del bucle evita pedir la página siguiente:

```python
async for documento in fb.documents.iterate({"status": ["authorized"], "limit": 25}):
    print(documento["id"])
```

## Respuestas, errores y reintentos

Las operaciones devuelven `Result` con `data`, la `response` original de HTTPX y `request_id`. Ante un rechazo HTTP, `FiscalbaseError` conserva `problem`, `response` y `request_id`, incluso si la respuesta no trae JSON. Una respuesta exitosa sin el cuerpo esperado también lanza `FiscalbaseError`. Un fallo de transporte lanza una excepción de HTTPX, y el vencimiento del plazo total, `TimeoutError`.

El plazo predeterminado es de 30 segundos por operación, incluidos hasta dos reintentos. Se reintentan lecturas y `POST` con cuerpo JSON y clave ante fallos de conexión, `429`, `500`, `502`, `503`, `504` y `409 idempotency_key_in_progress`. El cliente respeta `Retry-After` si cabe en el plazo. No repite conflictos `idempotency_key_reused`, cancelaciones, comandos sin cuerpo, archivos ni escrituras sin clave. Configura, por ejemplo, `Fiscalbase(clave, timeout=10, max_retries=0)`. En un servidor con `asyncio`, reutiliza el cliente y llama a `await fb.aclose()` al cerrarlo.

El prefijo `fb_sandbox_` usa el simulador; `fb_test_` usa las pruebas del SRI y `fb_live_`, producción. Las claves son de servidor. `fb.api` expone **todas las operaciones** del [contrato v1](./spec/openapi.json) por su `operationId` en `snake_case`: por ejemplo, `await fb.api.ec_list_products({"limit": 10})`. Los cuerpos, filtros y respuestas tipados están en `fiscalbase.types`. Los datos conservan las claves y los valores del servidor, incluidos campos nuevos. Los tipos no sustituyen la validación de la API.

`fb.api.stream_events()` es la excepción a `Result`: usa `async with fb.api.stream_events() as respuesta` y lee `respuesta.aiter_lines()` con `async for`. El plazo total cubre el establecimiento de la conexión; una vez abierta, se aplica el tiempo de espera entre lecturas. Si se interrumpe, puedes reconectar con `last_event_id` usando el último ID procesado.

## Verifica un webhook sin clave de API

```python
from fiscalbase.webhooks import verify_webhook


def recibir(cuerpo: bytes, cabeceras: dict[str, str], secreto: str) -> None:
    entrega = verify_webhook(cuerpo, cabeceras, secreto)
    if entrega["known"]:
        evento = entrega["event"]
        if evento["type"] == "invoice.authorized":
            print(evento["id"], evento["data"]["id"])
```

Pasa el cuerpo original, sin volver a serializar el JSON. Se comprueban la firma estándar, la antigüedad de la entrega, el ID firmado y la estructura del sobre; no se validan todos los campos del recurso. Un tipo o versión auténticos que el SDK aún no conoce se devuelve con `known: False`. Deduplica por `event["id"]` y responde `2xx` después de guardar el evento. [Referencia de webhooks](https://docs.fiscalbase.io/reference/webhooks).

## Desarrollo

```bash
uv sync --locked
uv run python scripts/generate.py
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
uv build
```

El generador lee únicamente `spec/openapi.json`. Si actualizas el contrato, confirma juntos la especificación y los cambios generados en `src/fiscalbase/api.py` y `src/fiscalbase/types.py`. Las pruebas usan un transporte simulado y no necesitan credenciales.

[Licencia Apache 2.0](./LICENSE).

## In English

Install from the Git repository with Python 3.11+. Use `await fb.taxpayers.lookup("1790012345001")` for a read-only Sandbox lookup. To invoice an order, preview it, issue it with a stable idempotency key, and wait for a verified `invoice.authorized` event before delivering the XML or PDF. The async client covers the complete public v1 API.
