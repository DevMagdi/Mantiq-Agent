"""The ETA transport, against a stub that speaks the collection's wire format.

The stub asserts the parts that a real submission depends on: the identity service is called with
HTTP Basic and `client_credentials`, the document body is exactly the signed text wrapped in
`documents`, the bearer token is reused until it expires, and the ETA's error body (code, message,
Retry-After) survives into the exception.
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.adapters.eta import EtaClient
from app.services.eta.errors import EtaRequestError

API = "https://api.preprod.invoicing.eta.gov.eg"
IDENTITY = "https://id.preprod.eta.gov.eg"


def _client(handler) -> EtaClient:
    return EtaClient(api_base_url=API, identity_base_url=IDENTITY, client_id="cid",
                     client_secret="csecret", transport=httpx.MockTransport(handler))


async def test_login_uses_basic_auth_and_client_credentials():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization", "")
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"access_token": "tok", "token_type": "Bearer",
                                         "expires_in": 3600})

    client = _client(handler)
    assert await client.token() == "tok"
    assert seen["url"] == f"{IDENTITY}/connect/token"
    expected = base64.b64encode(b"cid:csecret").decode()
    assert seen["auth"] == f"Basic {expected}"
    assert "grant_type=client_credentials" in seen["body"]
    assert "scope=InvoicingAPI" in seen["body"]


async def test_token_is_cached_until_it_expires():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(200, json={"access_token": f"tok{calls['count']}", "expires_in": 3600})

    client = _client(handler)
    assert await client.token() == "tok1"
    assert await client.token() == "tok1"
    assert calls["count"] == 1


async def test_submit_sends_the_signed_text_on_the_collection_path():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/connect/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization", "")
        seen["content_type"] = request.headers.get("content-type", "")
        seen["body"] = request.content.decode()
        return httpx.Response(202, json={
            "submissionUUID": "SUB-1",
            "acceptedDocuments": [{"uuid": "DOC-1", "longId": "LONG-1", "internalId": "INV-1"}],
            "rejectedDocuments": [],
        })

    client = _client(handler)
    text = '{"documentType":"I","internalID":"INV-1","signatures":[{"signatureType":"I","value":"x"}]}'
    answer = await client.submit_text(text)
    assert seen["path"] == "/api/v1/documentsubmissions", "the collection's path, not the prose page's"
    assert seen["auth"] == "Bearer tok"
    assert seen["content_type"] == "application/json"
    assert seen["body"] == '{"documents":[' + text + "]}"
    assert answer["submissionUUID"] == "SUB-1"
    assert answer["acceptedDocuments"][0]["uuid"] == "DOC-1"


async def test_duplicate_submission_carries_the_code_and_retry_after():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/connect/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return httpx.Response(422, headers={"Retry-After": "120"}, json={
            "error": {"code": "DuplicateSubmission",
                      "message": "An identical submission was received in the last 10 minutes."}})

    client = _client(handler)
    with pytest.raises(EtaRequestError) as caught:
        await client.submit_text('{"documentType":"I"}')
    assert caught.value.status == 422
    assert caught.value.code == "DuplicateSubmission"
    assert caught.value.retry_after == "120"


async def test_bad_credentials_are_reported_with_the_eta_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_client",
                                         "error_description": "User blocked"})

    client = _client(handler)
    with pytest.raises(EtaRequestError) as caught:
        await client.token()
    assert caught.value.code == "invalid_client"
    assert "User blocked" in str(caught.value)


async def test_status_paths_come_from_the_collection():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/connect/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        seen.append(request.url.path)
        return httpx.Response(200, json={"uuid": "SUB-1", "overallStatus": "valid",
                                         "documentSummary": []})

    client = _client(handler)
    await client.submission("SUB-1")
    await client.document_details("DOC-1")
    assert seen == ["/api/v1.0/documentSubmissions/SUB-1", "/api/v1/documents/DOC-1/details"]


def test_client_refuses_to_be_built_without_credentials():
    with pytest.raises(ValueError, match="Client ID"):
        EtaClient(api_base_url=API, identity_base_url=IDENTITY, client_id="", client_secret="x")


async def test_intermediary_login_sends_the_on_behalf_of_header():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["onbehalfof"] = request.headers.get("onbehalfof", "")
        return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})

    client = EtaClient(api_base_url=API, identity_base_url=IDENTITY, client_id="cid",
                       client_secret="s", on_behalf_of="100015840",
                       transport=httpx.MockTransport(handler))
    await client.token()
    assert seen["onbehalfof"] == "100015840"


def test_document_body_is_valid_json_with_the_document_verbatim():
    text = json.dumps({"documentType": "I", "totalAmount": 1.5})
    body = '{"documents":[' + text + "]}"
    assert json.loads(body)["documents"][0]["documentType"] == "I"
