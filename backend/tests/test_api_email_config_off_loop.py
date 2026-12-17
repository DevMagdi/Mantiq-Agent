"""The email test send must not run a blocking SMTP conversation on the event loop.

``email_provider.send`` is synchronous (smtplib) with a 20-second timeout. Calling it directly from the
async route means one admin pressing "send test" holds the worker's event loop for as long as the mail
server takes — every other request on that worker waits behind it. The route hands the call to the
threadpool, and this test proves the call leaves the loop thread.
"""
from __future__ import annotations

import threading

from app.services import email_config, email_provider
from app.services.email_provider import SenderConfig, SendResult


async def test_the_test_send_runs_off_the_event_loop(client, admin, monkeypatch):
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    async def fake_sender_for(session, tenant):
        return SenderConfig(host="smtp.example.com", port=587, from_address="buyer@nile.example.com")

    def fake_send(sender, *, to, subject, body, reply_to="", attachment=None, transport=None):
        seen["thread"] = threading.get_ident()
        return SendResult(accepted=list(to), message_id="<test@nile.example.com>", response="250 OK")

    monkeypatch.setattr(email_config, "sender_for", fake_sender_for)
    monkeypatch.setattr(email_provider, "send", fake_send)

    response = await client.post("/api/v1/admin/email-config/test", headers=admin["headers"], json={})

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert "thread" in seen, "the send was never attempted"
    assert seen["thread"] != loop_thread, "the blocking SMTP send ran on the event loop thread"
