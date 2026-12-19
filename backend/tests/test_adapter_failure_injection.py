"""Failure injection for the adapters that talk to the outside world.

These are the "wired, not witnessed" gaps: the vendors were never called for real, so the only thing
that can be proven here is how the code behaves when the far side misbehaves. Every case below points
the real adapter at a local server that times out, answers 500, answers 429, answers a body that is
not the documented shape, or closes the socket, and then asserts the adapter turns that into a value
instead of an exception, a retry where a retry is warranted, and no retry where it is not.
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.adapters.email import SmtpEmailProvider
from app.adapters.erp_fx_payment import LocalStorage
from app.adapters.twilio import TwilioWhatsAppProvider, post_form
from app.adapters.whatsapp import CloudWhatsAppProvider


class _Vendor(BaseHTTPRequestHandler):
    """A local stand-in that answers however the test asks it to."""

    behaviour = "ok"
    hits: list[str] = []
    lock = threading.Lock()

    def do_POST(self):  # noqa: N802 - http.server's spelling
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        with self.lock:
            self.hits.append(self.path)
        mode = self.behaviour
        if mode == "slow":
            import time
            time.sleep(3)
            mode = "ok"
        if mode == "500":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error": {"message": "internal"}}')
            return
        if mode == "429":
            self.send_response(429)
            self.end_headers()
            self.wfile.write(b'{"error": {"message": "slow down"}}')
            return
        if mode == "400":
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"error": {"message": "bad number", "code": 21211}}')
            return
        if mode == "malformed":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html>not json at all</html>")
            return
        if mode == "partial":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")
            return
        if mode == "flaky":
            # first call fails, the second succeeds: exactly the case a retry exists for
            with self.lock:
                first = self.hits.count(self.path) == 1
            if first:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b'{"error": {"message": "try again"}}')
                return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"sid": "SM123", "messages": [{"id": "wamid.1"}]}).encode())

    def log_message(self, *args):  # keep the test output clean
        return


@pytest.fixture()
def vendor():
    _Vendor.hits = []
    _Vendor.behaviour = "ok"
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Vendor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", _Vendor
    server.shutdown()
    server.server_close()


def _dead_port() -> int:
    """A port nothing listens on: the connection is refused, which is not a timeout."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --------------------------------------------------------------------- Meta (WhatsApp Cloud API)
def test_meta_answers_500_and_the_send_is_a_failure_not_a_crash(vendor):
    base, server = vendor
    server.behaviour = "500"
    provider = CloudWhatsAppProvider(token="t", phone_id="p", base_url=base)
    result = asyncio.run(provider.send_text(to="201000000000", body="hello"))
    assert result.ok is False
    assert "internal" in (result.error or "")


def test_meta_answers_html_instead_of_json_and_the_send_is_a_failure(vendor):
    base, server = vendor
    server.behaviour = "malformed"
    provider = CloudWhatsAppProvider(token="t", phone_id="p", base_url=base)
    result = asyncio.run(provider.send_text(to="201000000000", body="hello"))
    assert result.ok is False, "a body that is not the documented shape must not read as delivered"


def test_meta_answers_200_with_no_message_id_and_the_failure_is_visible(vendor):
    base, server = vendor
    server.behaviour = "partial"
    provider = CloudWhatsAppProvider(token="t", phone_id="p", base_url=base)
    result = asyncio.run(provider.send_text(to="201000000000", body="hello"))
    # A 200 with nothing in it is not proof of delivery: the provider id is empty, and the caller can
    # see that instead of recording a message id it never received.
    assert result.provider_message_id == ""


def test_meta_timeout_becomes_a_failed_send(vendor, monkeypatch):
    base, server = vendor
    server.behaviour = "slow"
    real_client = __import__("httpx").AsyncClient

    def fast_client(*args, **kwargs):  # noqa: ANN002, ANN003 - mirrors httpx.AsyncClient
        kwargs["timeout"] = 0.3
        return real_client(*args, **kwargs)

    monkeypatch.setattr("app.adapters.whatsapp.httpx.AsyncClient", fast_client)
    provider = CloudWhatsAppProvider(token="t", phone_id="p", base_url=base)
    result = asyncio.run(provider.send_text(to="201000000000", body="hello"))
    assert result.ok is False
    assert result.error


def test_meta_connection_refused_becomes_a_failed_send():
    provider = CloudWhatsAppProvider(token="t", phone_id="p", base_url=f"http://127.0.0.1:{_dead_port()}")
    result = asyncio.run(provider.send_text(to="201000000000", body="hello"))
    assert result.ok is False


# --------------------------------------------------------------------- Twilio
def test_twilio_retries_a_500_then_gives_up_with_the_vendor_message(vendor):
    base, server = vendor
    server.behaviour = "500"
    provider = TwilioWhatsAppProvider(account_sid="AC1", auth_token="tok", from_number="+10000000000",
                                      base_url=base, max_retries=2)
    result = asyncio.run(provider.send_text(to="+201000000000", body="hello"))
    assert result.ok is False
    assert "500" in (result.error or "")
    assert len(server.hits) == 3, f"expected the initial call plus two retries, saw {len(server.hits)}"


def test_twilio_does_not_retry_a_4xx(vendor):
    base, server = vendor
    server.behaviour = "400"
    provider = TwilioWhatsAppProvider(account_sid="AC1", auth_token="tok", from_number="+10000000000",
                                      base_url=base, max_retries=2)
    result = asyncio.run(provider.send_text(to="+201000000000", body="hello"))
    assert result.ok is False
    assert "bad number" in (result.error or "")
    assert len(server.hits) == 1, "a bad number stays bad: retrying it only burns the rate limit"


def test_twilio_succeeds_after_a_retry(vendor):
    base, server = vendor
    server.behaviour = "flaky"
    provider = TwilioWhatsAppProvider(account_sid="AC1", auth_token="tok", from_number="+10000000000",
                                      base_url=base, max_retries=2)
    result = asyncio.run(provider.send_text(to="+201000000000", body="hello"))
    assert result.ok is True
    assert result.provider_message_id == "SM123"
    assert len(server.hits) == 2


def test_twilio_rate_limit_is_retried(vendor):
    base, server = vendor
    server.behaviour = "429"
    provider = TwilioWhatsAppProvider(account_sid="AC1", auth_token="tok", from_number="+10000000000",
                                      base_url=base, max_retries=1)
    result = asyncio.run(provider.send_text(to="+201000000000", body="hello"))
    assert result.ok is False
    assert len(server.hits) == 2


def test_twilio_answers_html_and_post_form_keeps_the_body_as_text(vendor):
    base, server = vendor
    server.behaviour = "malformed"
    response = asyncio.run(post_form(f"{base}/x", sid="AC1", token="t", data={"a": "b"}, max_retries=0))
    assert response.status_code == 200
    assert "raw" in response.body, "a body that is not JSON must be kept, not thrown away"


def test_twilio_connection_refused_is_a_value(vendor):
    response = asyncio.run(post_form(f"http://127.0.0.1:{_dead_port()}/x", sid="AC1", token="t",
                                     data={"a": "b"}, max_retries=1))
    assert not response.ok
    assert "Connect" in response.message or "refused" in response.message.lower()


# --------------------------------------------------------------------- SMTP
def test_smtp_to_a_closed_port_is_a_failed_send_not_an_exception():
    provider = SmtpEmailProvider(host="127.0.0.1", port=_dead_port(), user="", password="",
                                 sender="no-reply@example.com", use_tls=False)
    result = asyncio.run(provider.send(to="buyer@example.com", subject="s", body="b"))
    assert result.ok is False
    assert result.error


def test_smtp_to_a_server_that_hangs_up_is_a_failed_send():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def hang_up():
        conn, _ = server.accept()
        conn.close()
        server.close()

    threading.Thread(target=hang_up, daemon=True).start()
    provider = SmtpEmailProvider(host="127.0.0.1", port=port, user="", password="",
                                 sender="no-reply@example.com", use_tls=False)
    result = asyncio.run(provider.send(to="buyer@example.com", subject="s", body="b"))
    assert result.ok is False
    assert result.error


def test_smtp_verify_reports_the_failure_instead_of_raising():
    provider = SmtpEmailProvider(host="127.0.0.1", port=_dead_port(), user="", password="",
                                 sender="no-reply@example.com", use_tls=False)
    ok, message = asyncio.run(provider.verify())
    assert ok is False
    assert message


# --------------------------------------------------------------------- storage
def test_local_storage_round_trips_and_missing_keys_are_loud(tmp_path):
    storage = LocalStorage(root=str(tmp_path / "objects"))
    storage.put("quotes/1/offer.pdf", b"%PDF-1.4")
    assert storage.get("quotes/1/offer.pdf") == b"%PDF-1.4"
    assert storage.exists("quotes/1/offer.pdf") is True
    with pytest.raises(FileNotFoundError):
        storage.get("quotes/1/missing.pdf")
    storage.delete("quotes/1/offer.pdf")
    assert storage.exists("quotes/1/offer.pdf") is False


def test_local_storage_refuses_to_pretend_it_can_sign_urls(tmp_path):
    storage = LocalStorage(root=str(tmp_path / "objects"))
    with pytest.raises(RuntimeError) as excinfo:
        storage.signed_url("quotes/1/offer.pdf")
    assert "S3" in str(excinfo.value), "the message must name the setting that fixes it"
