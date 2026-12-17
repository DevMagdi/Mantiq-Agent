"""Embeddings are a real HTTP call when configured, and absent when they are not.

The local server speaks `/v1/embeddings`. Nothing in the application fabricates a vector.
"""
from __future__ import annotations

import contextlib
import socket

import pytest
from fastapi import FastAPI, Request
from sqlalchemy import select
from tenant_db import bound_session, tenant_id_for

from app.core.config import settings
from app.db.models.entities import Supplier, Tenant
from app.services.suppliers import create_supplier, search_suppliers

#: The width PostgreSQL stores in `supplier.embedding_vec` (migration 0011). A provider that returns
#: any other length is accepted by the JSON column and silently dropped from the vector column, so
#: the fake provider has to speak the same width as the real one.
DIMENSIONS = 1536


def _vector_for(text: str, dimensions: int = DIMENSIONS) -> list[float]:
    # The query token is not a substring of any supplier name, so the lexical filter misses
    # and only the stored vector can find the row. Two axes are enough to prove cosine; the rest of
    # the vector is padding, because a 4-wide vector never reaches embedding_vec at all.
    if "rebar" in text.lower() or text.strip() == "semantic-query-token":
        return [1.0] + [0.0] * (dimensions - 1)
    return [0.0, 1.0] + [0.0] * (dimensions - 2)


class Embeddings:
    def __init__(self, dimensions: int = DIMENSIONS) -> None:
        self.calls = 0
        self.base = ""
        #: The width this fake provider answers in. Anything but DIMENSIONS is a provider that does
        #: not match what this deployment stores, which is what the two guard tests below are about.
        self.dimensions = dimensions


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.asynccontextmanager
async def embed_server(vendor: Embeddings):
    import uvicorn

    app = FastAPI()

    @app.post("/v1/embeddings")
    async def embeddings(request: Request):
        payload = await request.json()
        vendor.calls += 1
        inputs = payload.get("input")
        if isinstance(inputs, str):
            inputs = [inputs]
        data = [{"index": index, "embedding": _vector_for(str(text), vendor.dimensions)}
                for index, text in enumerate(inputs or [])]
        return {"data": data, "model": payload.get("model")}

    port = _free_port()
    vendor.base = f"http://127.0.0.1:{port}/v1"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    import asyncio

    task = asyncio.create_task(server.serve())
    try:
        for _ in range(50):
            if server.started:
                break
            await asyncio.sleep(0.05)
        yield
    finally:
        server.should_exit = True
        await task


def _enable(monkeypatch, vendor: Embeddings) -> None:
    monkeypatch.setattr(settings, "embedding_provider", "openai_compatible")
    monkeypatch.setattr(settings, "embedding_api_key", "sk-test")
    monkeypatch.setattr(settings, "embedding_base_url", vendor.base)
    monkeypatch.setattr(settings, "embedding_model", "text-embedding-3-small")


@pytest.mark.asyncio
async def test_a_query_with_no_lexical_hit_still_returns_the_embedded_supplier(monkeypatch):
    vendor = Embeddings()
    tenant_id = await tenant_id_for("nile")
    async with embed_server(vendor):
        _enable(monkeypatch, vendor)
        async with bound_session(tenant_id) as session:
            tenant = await session.get(Tenant, tenant_id)
            steel = await create_supplier(
                session, tenant, name="Nile Steel Works", categories=["rebar"], status="approved",
            )
            cement = await create_supplier(
                session, tenant, name="Delta Cement", categories=["cement"], status="approved",
            )
            cement.overall_score = 99
            steel.overall_score = 10
            await session.flush()
            rows, total = await search_suppliers(session, tenant.id, "semantic-query-token")
            assert total >= 1
            assert rows[0].id == steel.id
            assert all(row.id != cement.id or rows[0].id == steel.id for row in rows[:1])
            assert isinstance(steel.embedding, list) and steel.embedding[0] == 1.0
            assert vendor.calls >= 2  # one per supplier at create, plus the query
            await session.rollback()


@pytest.mark.asyncio
async def test_embeddings_off_does_not_call_out_and_keeps_the_lexical_order(monkeypatch):
    monkeypatch.setattr(settings, "embedding_provider", "off")
    monkeypatch.setattr(settings, "embedding_base_url", "http://127.0.0.1:1/v1")
    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        tenant = await session.get(Tenant, tenant_id)
        await create_supplier(session, tenant, name="Lexical Only Steel", categories=["steel"])
        rows, _total = await search_suppliers(session, tenant.id, "Lexical Only")
        assert rows and rows[0].name == "Lexical Only Steel"
        stored = (await session.execute(
            select(Supplier).where(Supplier.name == "Lexical Only Steel")
        )).scalar_one()
        assert stored.embedding is None
        await session.rollback()


@pytest.mark.asyncio
async def test_a_wrong_length_provider_vector_is_refused_instead_of_half_stored(monkeypatch, caplog):
    """A provider answering in another width is refused at the boundary, and nothing keeps the vector.

    Before this, the write looked successful: the JSON column accepted four numbers, `embedding_vec`
    stayed NULL, and the only trace was a warning - so semantic search answered "nothing" for every
    query while the supplier list looked healthy.
    """
    vendor = Embeddings(dimensions=4)
    tenant_id = await tenant_id_for("nile")
    async with embed_server(vendor):
        _enable(monkeypatch, vendor)
        async with bound_session(tenant_id) as session:
            tenant = await session.get(Tenant, tenant_id)
            with caplog.at_level("ERROR", logger="procureai.embeddings"):
                created = await create_supplier(
                    session, tenant, name="Four Wide Steel", categories=["steel"], status="approved",
                )
            await session.flush()
            stored = (await session.execute(
                select(Supplier).where(Supplier.id == created.id)
            )).scalar_one()
            assert stored.embedding is None, "a vector this deployment cannot store must not be kept"
            messages = [record.getMessage() for record in caplog.records]
            assert any("EMBEDDING_DIMENSIONS" in message for message in messages), messages
            await session.rollback()


@pytest.mark.asyncio
async def test_nearest_falls_back_to_the_lexical_index_when_no_vector_can_be_used(monkeypatch):
    """A dead vector path answers from the keyword index instead of an empty page."""
    from app.services.embeddings import nearest

    vendor = Embeddings(dimensions=4)
    tenant_id = await tenant_id_for("nile")
    async with embed_server(vendor):
        _enable(monkeypatch, vendor)
        async with bound_session(tenant_id) as session:
            tenant = await session.get(Tenant, tenant_id)
            steel = await create_supplier(
                session, tenant, name="Nile Steel Works", categories=["rebar"], status="approved",
            )
            await session.flush()
            found = await nearest(session, tenant_id, "Nile Steel")
            assert [row.id for row in found] == [steel.id]
            await session.rollback()


@pytest.mark.asyncio
async def test_nearest_survives_a_vector_the_database_refuses(monkeypatch):
    """A vector that got past the boundary anyway must not turn a search into a 500.

    pgvector refuses to compare two widths at all ("different vector dimensions 1536 and 4"), so a
    provider that changes width after rows already hold 1536-dimensional vectors is a database error
    on the query side, not an empty result. Guarding the provider boundary is not enough: the search
    itself has to answer from the lexical index.
    """
    import app.services.embeddings as embeddings
    from app.services.embeddings import nearest

    monkeypatch.setattr(settings, "embedding_provider", "openai_compatible")
    monkeypatch.setattr(settings, "embedding_api_key", "sk-test")

    async def _four_wide(_texts):  # noqa: ANN001, ANN202 - stands in for the provider boundary
        return [[1.0, 0.0, 0.0, 0.0]]

    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        tenant = await session.get(Tenant, tenant_id)
        steel = await create_supplier(
            session, tenant, name="Nile Steel Works", categories=["rebar"], status="approved",
        )
        await session.flush()
        monkeypatch.setattr(embeddings, "embed_texts", _four_wide)
        found = await nearest(session, tenant_id, "Nile Steel")
        assert [row.id for row in found] == [steel.id]
        await session.rollback()
