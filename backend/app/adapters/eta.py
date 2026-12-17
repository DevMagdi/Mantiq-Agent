"""The ETA transport: OAuth 2.0 client credentials, document submission and status.

This is an adapter in the repository's sense (`app/adapters/`): it speaks to an external system and
holds no business rules. The mapping, validation and signing live in `app/services/eta/`.

Paths and wire names come from the ETA's Postman collection (R3.0), which is the wire format; the
prose pages describe the same calls and disagree on the version segment and on several field names.
See `app/services/eta/spec.py` for the exact disagreements and which side was followed.

Nothing here decides whether a submission is allowed. It sends what it is given and reports what the
ETA answered, including the error code and `Retry-After`, so the service layer can refuse honestly.
"""
from __future__ import annotations

import base64
import logging
import time

import httpx

from app.services.eta import spec
from app.services.eta.errors import EtaRequestError

log = logging.getLogger("procureai.eta.client")

DEFAULT_TIMEOUT = 30.0


class EtaClient:
    """One taxpayer system's client. Construct it per request or per tenant; it caches its token."""

    name = "eta"

    def __init__(self, *, api_base_url: str, identity_base_url: str, client_id: str,
                 client_secret: str, on_behalf_of: str = "",
                 transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = DEFAULT_TIMEOUT):
        if not api_base_url or not identity_base_url:
            raise ValueError("an ETA client needs both an API base URL and an identity base URL")
        if not client_id or not client_secret:
            raise ValueError("an ETA client needs a Client ID and Client Secret")
        self.api_base_url = api_base_url.rstrip("/")
        self.identity_base_url = identity_base_url.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.on_behalf_of = on_behalf_of.strip()
        self._transport = transport
        self._timeout = timeout
        self._token = ""
        self._token_expires_at = 0.0

    # ------------------------------------------------------------------ auth
    async def token(self, *, force: bool = False) -> str:
        """The cached access token, or a fresh one from the identity service."""
        if not force and self._token and time.monotonic() < self._token_expires_at - 60:
            return self._token
        credentials = base64.b64encode(
            f"{self.client_id}:{self.client_secret}".encode()).decode()
        headers = {"Authorization": f"Basic {credentials}",
                   "Content-Type": "application/x-www-form-urlencoded"}
        if self.on_behalf_of:
            # Only an intermediary (a service provider submitting for a taxpayer) sends this, and the
            # taxpayer must have granted the permission on its profile.
            headers["onbehalfof"] = self.on_behalf_of
        data = {"grant_type": spec.TOKEN_GRANT_TYPE, "scope": spec.TOKEN_SCOPE}
        async with self._client() as client:
            response = await client.post(f"{self.identity_base_url}{spec.TOKEN_PATH}",
                                         headers=headers, data=data)
        body = self._json(response)
        if response.status_code >= 400:
            raise EtaRequestError(status=response.status_code,
                                  code=str(body.get("error") or "LoginFailed"),
                                  message=str(body.get("error_description") or response.text[:300]),
                                  body=body)
        token = str(body.get("access_token") or "")
        if not token:
            raise EtaRequestError(status=response.status_code, code="LoginFailed",
                                  message="the identity service returned no access_token", body=body)
        expires_in = int(body.get("expires_in") or 3600)
        self._token = token
        self._token_expires_at = time.monotonic() + expires_in
        return token

    # ------------------------------------------------------------------ documents
    async def submit_text(self, document_text: str) -> dict:
        """Submit one document, exactly as it was signed.

        The body is assembled around the stored text rather than re-serialized from a dict: a
        signature covers the canonical form of the document, and re-encoding could change the bytes
        the ETA parses (key order, number formatting).
        """
        payload = '{"documents":[' + document_text + "]}"
        return await self._request("POST", spec.SUBMISSIONS_PATH, content=payload,
                                   content_type="application/json")

    async def submission(self, submission_uuid: str) -> dict:
        path = spec.SUBMISSION_PATH.format(uuid=submission_uuid)
        return await self._request("GET", path)

    async def document_details(self, document_uuid: str) -> dict:
        path = spec.DOCUMENT_DETAILS_PATH.format(uuid=document_uuid)
        return await self._request("GET", path)

    # ------------------------------------------------------------------ plumbing
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {"value": body}

    async def _request(self, method: str, path: str, *, content: str = "",
                       content_type: str = "application/json") -> dict:
        token = await self.token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": content_type}
        async with self._client() as client:
            response = await client.request(method, f"{self.api_base_url}{path}", headers=headers,
                                            content=content or None)
        body = self._json(response)
        if response.status_code >= 400:
            error = body.get("error") or {}
            if isinstance(error, dict):
                code = str(error.get("code") or error.get("error") or "EtaError")
                message = str(error.get("message") or response.text[:300])
                details = error.get("details")
            else:
                code = str(error or "EtaError")
                message = str(body.get("message") or response.text[:300])
                details = body.get("details")
            raise EtaRequestError(status=response.status_code, code=code, message=message,
                                  retry_after=response.headers.get("Retry-After", ""),
                                  body=details or body)
        return body
