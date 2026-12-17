"""The ETA document: mapping, canonicalization, validation and signing.

Every assertion here is against the ETA's published material: the Invoice v1.0 page for the
structure, the Postman collection for the wire names, the serialization page for the canonical
string, and the signature page for the CAdES-BES shape. The certificate used here is a locally
generated test seal: it proves the structure, not that the ETA will accept it — the ETA only accepts
certificates from an approved Egyptian provider issued to the taxpayer.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.services.eta import canonical, mapping, signing, validation
from app.services.eta.activity_codes import ACTIVITY_CODES, is_valid_activity_code
from app.services.eta.profile import validate_values

TAX_ID = "113317713"

#: Every code on https://sdk.invoicing.eta.gov.eg/codes/unit-types/ that this module maps to.
PUBLISHED_UNIT_CODES = {"EA", "KGM", "GRM", "TNE", "LTR", "MTK", "MTQ", "BOX", "BG", "BO", "RO",
                        "SET", "PF", "DRM", "HUR", "DAY", "MON"}


def make_seal(tax_id: str = TAX_ID) -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "EG"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Nile Industries"),
        x509.NameAttribute(x509.ObjectIdentifier("2.5.4.97"), f"VATEG-{tax_id}"),
        x509.NameAttribute(NameOID.COMMON_NAME, "Nile eSeal"),
    ])
    now = datetime.now(UTC)
    certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(days=1))
                   .not_valid_after(now + timedelta(days=365))
                   .sign(key, hashes.SHA256()))
    return (certificate.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


def issuer_party() -> mapping.Party:
    return mapping.Party(type="B", id=TAX_ID, name="Nile Industries", branch_id="1",
                         governate="Cairo", region_city="Nasr City", street="1 Industrial Rd",
                         building_number="12")


def receiver_party() -> mapping.Party:
    return mapping.Party(type="B", id="10201020102", name="Acme Trading", governate="Giza",
                         region_city="Dokki", street="17 Nabil", building_number="17")


def document() -> dict:
    lines = [
        mapping.EtaLine(description="Rebar 12mm B420D", item_type="EGS", item_code="EG-113317713-1",
                        unit_type="TNE", quantity=Decimal("2"), unit_price=Decimal("20500"),
                        taxes=(mapping.EtaTax("T1", rate=Decimal("14")),)),
        mapping.EtaLine(description="Stretch film 500mm", item_type="GS1", item_code="10003752",
                        unit_type="RO", quantity=Decimal("40"), unit_price=Decimal("455"),
                        discount_rate=Decimal("5"),
                        taxes=(mapping.EtaTax("T1", rate=Decimal("14")),)),
    ]
    return mapping.build_invoice(issuer=issuer_party(), receiver=receiver_party(),
                                 internal_id="INV-2026-001", issued_at=datetime.now(UTC),
                                 activity_code="4620", lines=lines,
                                 purchase_order_reference="PO-2026-001")


def test_document_uses_the_wire_names_the_collection_publishes():
    doc = document()
    assert doc["documentType"] == "I", "the collection writes the invoice type as a capital I"
    assert doc["documentTypeVersion"] == "1.0"
    assert "internalID" in doc and "internalId" not in doc
    assert "branchID" in doc["issuer"]["address"] and "branchId" not in doc["issuer"]["address"]
    seal = signing.load_seal(*make_seal())
    doc["signatures"] = [{"signatureType": "I", "value": signing.sign_document(doc, seal)}]
    assert doc["signatures"][0]["signatureType"] == "I"
    assert "type" not in doc["signatures"][0]


def test_line_and_invoice_totals_follow_the_published_definitions():
    doc = document()
    first, second = doc["invoiceLines"]
    assert first["salesTotal"] == Decimal("41000.00000")
    assert first["netTotal"] == Decimal("41000.00000")
    assert first["taxableItems"][0]["amount"] == Decimal("5740.00000")
    assert first["total"] == Decimal("46740.00000")
    # 5% of 18,200 is 910; the tax is 14% of the net total, not of the sales total.
    assert second["discount"]["amount"] == Decimal("910.00000")
    assert second["netTotal"] == Decimal("17290.00000")
    assert second["taxableItems"][0]["amount"] == Decimal("2420.60000")
    assert second["total"] == Decimal("19710.60000")
    assert doc["totalSalesAmount"] == Decimal("59200.00000")
    assert doc["totalDiscountAmount"] == Decimal("910.00000")
    assert doc["netAmount"] == Decimal("58290.00000")
    assert doc["taxTotals"] == [{"taxType": "T1", "amount": Decimal("8160.60000")}]
    assert doc["totalAmount"] == Decimal("66450.60000")


def test_a_fee_bearing_line_round_trips_through_build_and_validate():
    """A stamping fee (T5) is inside the tax sum, not a second term.

    The reviewer's case: VAT 14% and a 1% stamping fee on 200. Before the fix the builder wrote a
    line total of 232.00 while the validator demanded 230.00, so no fee-bearing invoice could pass.
    """
    lines = [mapping.EtaLine(
        description="Stamped item", item_type="EGS", item_code="EG-113317713-2", unit_type="EA",
        quantity=Decimal("1"), unit_price=Decimal("200"),
        taxes=(mapping.EtaTax("T1", rate=Decimal("14")), mapping.EtaTax("T5", rate=Decimal("1"))),
    )]
    doc = mapping.build_invoice(issuer=issuer_party(), receiver=receiver_party(),
                                internal_id="INV-FEE", issued_at=datetime.now(UTC),
                                activity_code="4620", lines=lines)
    line = doc["invoiceLines"][0]
    assert line["totalTaxableFees"] == Decimal("2.00000")
    assert line["total"] == Decimal("230.00000")
    assert doc["totalAmount"] == Decimal("230.00000")
    assert validation.validate_invoice(doc) == []


def test_withholding_tax_is_subtracted_from_the_line_total():
    lines = [mapping.EtaLine(
        description="Professional fee", item_type="EGS", item_code="EG-1", unit_type="EA",
        quantity=Decimal("1"), unit_price=Decimal("1000"),
        taxes=(mapping.EtaTax("T1", rate=Decimal("14")),
               mapping.EtaTax("T4", rate=Decimal("3"), sub_type="W010")),
    )]
    doc = mapping.build_invoice(issuer=issuer_party(), receiver=receiver_party(),
                                internal_id="INV-WHT", issued_at=datetime.now(UTC),
                                activity_code="4620", lines=lines)
    # 1000 + 140 - 30
    assert doc["invoiceLines"][0]["total"] == Decimal("1110.00000")
    assert validation.validate_invoice(doc) == []


def test_unit_codes_come_from_the_published_table():
    assert mapping.unit_code("pcs") == "EA"
    assert mapping.unit_code("pallet") == "PF"
    assert mapping.unit_code("drum") == "DRM"
    assert mapping.unit_code("t") == "TNE"
    assert mapping.unit_code("m") == "", "the ETA publishes no metre code; do not guess one"
    for code in mapping.UNIT_CODES.values():
        assert code in PUBLISHED_UNIT_CODES, f"{code} is not on the ETA unit-types page"


def test_validation_passes_a_complete_document():
    assert validation.validate_invoice(document()) == []


def test_canonical_string_follows_the_published_algorithm():
    doc = {"issuer": {"type": "B", "id": "1"}, "documentType": "I",
           "invoiceLines": [{"quantity": Decimal("1.0")}, {"quantity": Decimal("2.50")}],
           "totalAmount": Decimal("0.00")}
    expected = ('"ISSUER""TYPE""B""ID""1"'
                '"DOCUMENTTYPE""I"'
                '"INVOICELINES""INVOICELINES""QUANTITY""1.0"'
                '"INVOICELINES""QUANTITY""2.50"'
                '"TOTALAMOUNT""0.00"')
    assert canonical.canonical_string(doc) == expected


def test_canonical_ignores_the_signature_section():
    doc = document()
    before = canonical.canonical_string(doc)
    doc["signatures"] = [{"signatureType": "I", "value": "not-a-real-signature"}]
    assert canonical.canonical_string(doc) == before


def test_validation_names_every_missing_required_field():
    doc = document()
    del doc["internalID"]
    doc["taxpayerActivityCode"] = ""
    doc["issuer"]["id"] = ""
    doc["issuer"]["address"].pop("branchID")
    doc["receiver"]["id"] = ""
    doc["invoiceLines"][0]["itemCode"] = ""
    doc["invoiceLines"][0]["unitType"] = ""
    codes = {issue.code for issue in validation.validate_invoice(doc)}
    assert {"INTERNAL_ID", "ACTIVITY_CODE", "ISSUER_ID", "ISSUER_BRANCH_ID", "RECEIVER_ID",
            "LINE_ITEM_CODE", "LINE_UNIT_TYPE"} <= codes


def test_validation_refuses_the_same_party_on_both_sides():
    doc = document()
    doc["receiver"] = dict(doc["issuer"])
    codes = {issue.code for issue in validation.validate_invoice(doc)}
    assert "SAME_PARTIES" in codes


def test_validation_refuses_a_future_issue_date():
    doc = document()
    doc["dateTimeIssued"] = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    codes = {issue.code for issue in validation.validate_invoice(doc)}
    assert "DATE_TIME_FUTURE" in codes


def test_validation_catches_arithmetic_that_does_not_hold():
    doc = document()
    doc["totalAmount"] = Decimal("1.00000")
    codes = {issue.code for issue in validation.validate_invoice(doc)}
    assert {"TOTAL_AMOUNT_SUM", "TOTAL_AMOUNT_NET"} <= codes


def test_validation_accepts_the_prose_spelling_of_the_ids():
    doc = document()
    doc["internalId"] = doc.pop("internalID")
    doc["issuer"]["address"]["branchId"] = doc["issuer"]["address"].pop("branchID")
    assert validation.validate_invoice(doc) == []


def test_signature_round_trip_and_tamper_detection():
    doc = document()
    seal = signing.load_seal(*make_seal())
    signature = signing.sign_document(doc, seal)
    report = signing.verify_signature(doc, signature)
    assert report["structure"] and report["digest"] and report["certificate"] and report["signature"]
    assert report["tax_id"] == TAX_ID

    tampered = document()
    tampered["invoiceLines"][0]["unitValue"]["amountEGP"] = Decimal("1.00000")
    report = signing.verify_signature(tampered, signature)
    assert report["digest"] is False, "the message digest must cover the canonical document"
    assert report["signature"] is True, "the RSA signature itself is over the attributes, not the text"


def test_signature_is_cades_bes_with_signing_certificate_v2():
    from asn1crypto import cms, tsp

    doc = document()
    seal = signing.load_seal(*make_seal())
    signature = signing.sign_document(doc, seal)
    import base64

    content = cms.ContentInfo.load(base64.b64decode(signature))
    assert content["content_type"].native == "signed_data"
    signed_data = content["content"]
    signer = signed_data["signer_infos"][0]
    attributes = {attribute["type"].native for attribute in signer["signed_attrs"]}
    assert {"content_type", "message_digest", "signing_time", "signing_certificate_v2"} <= attributes
    assert signer["digest_algorithm"]["algorithm"].native == "sha256"
    ess = next(attribute for attribute in signer["signed_attrs"]
               if attribute["type"].native == "signing_certificate_v2")["values"][0]
    assert isinstance(ess, tsp.SigningCertificateV2)


def test_signing_refuses_a_document_that_already_claims_a_signature():
    doc = document()
    doc["signatures"] = [{"signatureType": "I", "value": "x"}]
    with pytest.raises(ValueError, match="already carries a signature"):
        signing.sign_document(doc, signing.load_seal(*make_seal()))


def test_activity_codes_come_from_the_published_table():
    assert len(ACTIVITY_CODES) > 400
    assert ACTIVITY_CODES["4620"] == "Wholesale trade in agricultural raw materials and live animals"
    assert is_valid_activity_code("4620")
    assert not is_valid_activity_code("9999")


def _profile_values(**overrides) -> dict:
    certificate, key = make_seal()
    values = {
        "environment": "preprod", "taxpayer_registration_number": TAX_ID,
        "taxpayer_name": "Nile Industries", "activity_code": "4620", "branch_id": "1",
        "country": "EG", "governate": "Cairo", "region_city": "Nasr City",
        "street": "1 Industrial Rd", "building_number": "12", "client_id": "client-1",
        "client_secret": "secret-1", "seal_certificate_pem": certificate,
        "seal_private_key_pem": key, "seal_key_password": "",
    }
    values.update(overrides)
    return values


def test_profile_validation_rejects_an_activity_code_outside_the_table():
    codes = {issue.code for issue in validate_values(_profile_values(activity_code="9999"))}
    assert "ETA_ACTIVITY_CODE" in codes


def test_profile_validation_rejects_a_non_numeric_registration_number():
    codes = {issue.code for issue in
             validate_values(_profile_values(taxpayer_registration_number="EG-1133"))}
    assert "ETA_REGISTRATION_FORMAT" in codes


def test_profile_validation_rejects_a_seal_for_another_taxpayer():
    certificate, key = make_seal(tax_id="999999999")
    codes = {issue.code for issue in validate_values(
        _profile_values(seal_certificate_pem=certificate, seal_private_key_pem=key))}
    assert "ETA_SEAL_TAX_ID" in codes


def test_profile_validation_accepts_a_complete_profile():
    assert [issue for issue in validate_values(_profile_values()) if issue.severity == "error"] == []
