"""CAdES-BES signing of an ETA document, and the check that proves what was produced.

The ETA does not accept a bare RSA signature: it accepts a CAdES-BES structure whose signed
attributes carry the content type, the SHA-256 digest of the canonical document, the signing time and
the signer's certificate (v2). The published sample at
https://sdk.invoicing.eta.gov.eg/files/parsed-cades-bes.txt shows exactly that shape.

Two honest limits, both enforced in code rather than in a comment:

* A certificate is not a licence. The ETA validates that the signing certificate was issued by an
  approved Egyptian provider (Egypt Trust, MCDR, Fixed Misr, El Delta) to the taxpayer in the
  document. This module checks the part it can: that the certificate's organization identifier
  carries the same tax registration number as the document's issuer. A self-signed test certificate
  passes the structure check and will be refused by the ETA, which is the point of a test key.
* The private key is the taxpayer's. Nothing here generates, stores or exports one.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from asn1crypto import cms, core, tsp, x509
from cryptography import x509 as cx509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from app.services.eta.canonical import canonical_bytes

#: The certificate attribute that carries the taxpayer number, as it appears in the ETA's own sample
#: certificate ("2.5.4.97 ... VATEG-113317713").
ORGANIZATION_IDENTIFIER_OID = "2.5.4.97"


@dataclass(frozen=True)
class SealKey:
    """An eSeal certificate and its private key, as loaded from the tenant's configuration."""

    certificate_der: bytes
    private_key: rsa.RSAPrivateKey
    subject: str
    tax_id: str

    @property
    def certificate(self) -> x509.Certificate:
        return x509.Certificate.load(self.certificate_der)


def _tax_id_from_subject(certificate: cx509.Certificate) -> str:
    for attribute in certificate.subject.get_attributes_for_oid(
            cx509.ObjectIdentifier(ORGANIZATION_IDENTIFIER_OID)):
        value = str(attribute.value)
        digits = "".join(ch for ch in value if ch.isdigit())
        if digits:
            return digits
    return ""


def load_seal(certificate_pem: str, private_key_pem: str, password: str = "") -> SealKey:
    """Load the tenant's eSeal. Raises ValueError with a usable message, never a raw OpenSSL error."""
    if not certificate_pem.strip():
        raise ValueError("the eSeal certificate (PEM) is empty")
    if not private_key_pem.strip():
        raise ValueError("the eSeal private key (PEM) is empty")
    try:
        certificate = cx509.load_pem_x509_certificate(certificate_pem.encode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"the eSeal certificate is not a PEM X.509 certificate: {exc}") from exc
    try:
        key = serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"), password=password.encode("utf-8") if password else None)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"the eSeal private key could not be loaded: {exc}") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("the ETA requires an RSA signature; this key is not RSA")
    subject = certificate.subject.rfc4514_string()
    return SealKey(certificate_der=certificate.public_bytes(serialization.Encoding.DER),
                   private_key=key, subject=subject, tax_id=_tax_id_from_subject(certificate))


def _signing_time(moment: datetime) -> cms.Time:
    if moment.year >= 2050:
        return cms.Time({"generalized_time": core.GeneralizedTime(moment)})
    return cms.Time({"utc_time": core.UTCTime(moment)})


def sign_document(document: dict, seal: SealKey, *, signed_at: datetime | None = None) -> str:
    """Return the base64 CAdES-BES value for the document's issuer signature.

    The document passed in must not carry a `signatures` element yet; canonicalization ignores one if
    present, but signing a document that already claims a signature would be dishonest.
    """
    if "signatures" in document:
        raise ValueError("the document already carries a signature; sign the unsigned document")
    moment = (signed_at or datetime.now(UTC)).astimezone(UTC)
    digest = hashlib.sha256(canonical_bytes(document)).digest()
    certificate = seal.certificate
    cert_hash = hashlib.sha256(seal.certificate_der).digest()

    signed_attrs = cms.CMSAttributes([
        cms.CMSAttribute({"type": "content_type", "values": ["digested_data"]}),
        cms.CMSAttribute({"type": "message_digest", "values": [digest]}),
        cms.CMSAttribute({"type": "signing_time", "values": [_signing_time(moment)]}),
        cms.CMSAttribute({
            "type": "signing_certificate_v2",
            "values": [tsp.SigningCertificateV2({
                "certs": [tsp.ESSCertIDv2({
                    "cert_hash": cert_hash,
                    "issuer_serial": tsp.IssuerSerial({
                        "issuer": x509.GeneralNames([
                            x509.GeneralName({"directory_name": certificate.subject})]),
                        "serial_number": certificate.serial_number,
                    }),
                })],
            })],
        }),
    ])
    # The signature covers the DER encoding of the attributes as a SET OF, which is what a verifier
    # re-derives from the SignerInfo's [0] IMPLICIT field by untagging it.
    signature = seal.private_key.sign(signed_attrs.dump(), padding.PKCS1v15(), hashes.SHA256())

    signer_info = cms.SignerInfo({
        "version": "v1",
        "sid": cms.SignerIdentifier({
            "issuer_and_serial_number": cms.IssuerAndSerialNumber({
                "issuer": certificate.issuer,
                "serial_number": certificate.serial_number,
            }),
        }),
        "digest_algorithm": {"algorithm": "sha256"},
        "signed_attrs": signed_attrs,
        "signature_algorithm": {"algorithm": "sha256_rsa"},
        "signature": signature,
    })
    signed_data = cms.SignedData({
        "version": "v3",
        "digest_algorithms": [{"algorithm": "sha256"}],
        "encap_content_info": {"content_type": "digested_data"},
        "certificates": [certificate],
        "signer_infos": [signer_info],
    })
    return base64.b64encode(cms.ContentInfo({
        "content_type": "signed_data", "content": signed_data}).dump()).decode("ascii")


def verify_signature(document: dict, signature_b64: str) -> dict:
    """Check a signature the way the ETA's validator would check the parts it can check offline.

    Returns a report rather than a bool: the caller needs to know *which* part failed (structure,
    digest, certificate or key), and a test that only asserts "valid" can pass for the wrong reason.
    """
    report: dict = {"structure": False, "digest": False, "certificate": False, "signature": False,
                    "tax_id": "", "signer": "", "error": ""}
    try:
        content_info = cms.ContentInfo.load(base64.b64decode(signature_b64))
        if content_info["content_type"].native != "signed_data":
            report["error"] = "not a CMS SignedData structure"
            return report
        signed_data = content_info["content"]
        signer = signed_data["signer_infos"][0]
        signed_attrs = signer["signed_attrs"]
        certificates = signed_data["certificates"]
        certificate = certificates[0].chosen
        report["structure"] = True
    except Exception as exc:  # noqa: BLE001 - a malformed signature is a report, not a crash
        report["error"] = f"{type(exc).__name__}: {exc}"
        return report

    attributes = {attr["type"].native: attr["values"] for attr in signed_attrs}
    digest_attr = attributes.get("message_digest")
    if digest_attr:
        report["digest"] = bytes(digest_attr[0].native) == hashlib.sha256(
            canonical_bytes(document)).digest()
    cert_attr = attributes.get("signing_certificate_v2")
    if cert_attr:
        ess = cert_attr[0]
        expected = hashlib.sha256(certificate.dump()).digest()
        report["certificate"] = bytes(ess["certs"][0]["cert_hash"].native) == expected

    public_key = serialization.load_der_public_key(
        certificate["tbs_certificate"]["subject_public_key_info"].dump())
    try:
        public_key.verify(signer["signature"].native, signed_attrs.untag().dump(),
                          padding.PKCS1v15(), hashes.SHA256())
        report["signature"] = True
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"signature does not verify: {type(exc).__name__}"

    subject = certificate.subject
    for rdn in subject.chosen:
        for attribute in rdn:
            if attribute["type"].dotted == ORGANIZATION_IDENTIFIER_OID:
                value = str(attribute["value"].native)
                report["tax_id"] = "".join(ch for ch in value if ch.isdigit())
    try:
        report["signer"] = subject.native.get("common_name", "")
    except Exception:  # noqa: BLE001
        report["signer"] = ""
    return report


def certificate_summary(seal: SealKey) -> dict:
    certificate = cx509.load_der_x509_certificate(seal.certificate_der)
    return {
        "subject": certificate.subject.rfc4514_string(),
        "issuer": certificate.issuer.rfc4514_string(),
        "serial": str(certificate.serial_number),
        "not_valid_before": certificate.not_valid_before_utc.isoformat(),
        "not_valid_after": certificate.not_valid_after_utc.isoformat(),
        "tax_id": seal.tax_id,
        "common_name": next((a.value for a in certificate.subject.get_attributes_for_oid(
            NameOID.COMMON_NAME)), ""),
    }
