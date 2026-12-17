"""Saving the LLM provider must not delete the tenant's API key.

The screen shows the stored key as ******** and posts `api_key: ""` when nobody retyped it. The
endpoint used to write that empty string into a new default row, so an admin who opened the screen
only to change the model walked away having deleted the tenant's key - with a success toast.
"""
from __future__ import annotations

import pytest
from sqlalchemy import delete, select
from tenant_db import bound_session

from app.db.models.entities import LlmProviderConfig, Tenant
from app.services.crypto import decrypt_text


@pytest.fixture(autouse=True)
async def _clean_llm_rows(client, admin):
    """This suite shares the platform tenant, so a row left here would decide the LLM for later tests."""
    me = (await client.get("/api/v1/auth/me", headers=admin["headers"])).json()
    tenant_id = me["tenant"]["id"]
    yield
    async with bound_session(tenant_id) as session:
        await session.execute(delete(LlmProviderConfig).where(LlmProviderConfig.tenant_id == tenant_id))
        await session.commit()


async def _stored_key(tenant_id: str) -> str:
    async with bound_session(tenant_id) as session:
        row = (await session.execute(
            select(LlmProviderConfig).where(LlmProviderConfig.tenant_id == tenant_id,
                                            LlmProviderConfig.is_default.is_(True))
            .order_by(LlmProviderConfig.created_at.desc()).limit(1)
        )).scalar_one()
        if not row.api_key_enc:
            return ""
        tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
        return await decrypt_text(session, tenant, row.api_key_enc, row.key_id)


async def test_saving_without_a_key_keeps_the_stored_one(client, admin):
    first = await client.put("/api/v1/llm-config", headers=admin["headers"], json={
        "provider": "anthropic", "model": "claude-sonnet-4-5", "api_key": "sk-ant-first",
    })
    assert first.status_code == 200, first.text
    assert first.json()["has_key"] is True
    tenant_id = (await client.get("/api/v1/auth/me", headers=admin["headers"])).json()["tenant"]["id"]
    assert await _stored_key(tenant_id) == "sk-ant-first"

    # The screen's real behaviour: same provider, new model, the key field left as an empty string.
    second = await client.put("/api/v1/llm-config", headers=admin["headers"], json={
        "provider": "anthropic", "model": "claude-opus-4", "api_key": "",
    })
    assert second.status_code == 200, second.text
    assert second.json()["has_key"] is True, "an empty field must not report the key as gone"
    assert await _stored_key(tenant_id) == "sk-ant-first", "the stored key was replaced by an empty string"

    # And an absent field behaves the same way.
    third = await client.put("/api/v1/llm-config", headers=admin["headers"], json={
        "provider": "anthropic", "model": "claude-haiku-4",
    })
    assert third.status_code == 200, third.text
    assert await _stored_key(tenant_id) == "sk-ant-first"


async def test_saving_a_new_key_replaces_the_stored_one(client, admin):
    await client.put("/api/v1/llm-config", headers=admin["headers"], json={
        "provider": "anthropic", "model": "claude-sonnet-4-5", "api_key": "sk-ant-old",
    })
    me = (await client.get("/api/v1/auth/me", headers=admin["headers"])).json()
    tenant_id = me["tenant"]["id"]

    replaced = await client.put("/api/v1/llm-config", headers=admin["headers"], json={
        "provider": "anthropic", "model": "claude-sonnet-4-5", "api_key": "sk-ant-new",
    })
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["has_key"] is True
    assert await _stored_key(tenant_id) == "sk-ant-new"
