"""What the ETA publishes, as constants, each one with the source it came from.

There are two ETA sources and they disagree in places. The rule used here, stated by the reviewer who
read both: **the Postman collection is the wire format; the prose pages explain it.** Where they
disagree the collection wins, and the disagreement is recorded below so nobody "fixes" it later by
reading only the prose.

* Prose: https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/ says `documentType` is `i`,
  `internalId`, `branchId`, and the signature element is `type`.
* Collection (Egyptian eInvoicing SDK R3.0,
  https://sdk.invoicing.eta.gov.eg/files/Egyptian%20eInvoicing%20SDK.postman_collection.json) and the
  ETA's own sample document https://sdk.invoicing.eta.gov.eg/files/one-doc.json use `documentType: "I"`,
  `internalID`, `branchID`, `signatureType`, and the submit path `/api/v1/documentsubmissions`.

The collection's invoice sample is document type version 0.9, so the *version-specific* facts (the
version string, the set of fields) still come from the v1.0 prose page; the *wire names* come from the
collection. Validation accepts either spelling on input, so a document produced by an older client is
checked rather than rejected on a capital letter.
"""
from __future__ import annotations

SPEC_BASE = "https://sdk.invoicing.eta.gov.eg"
COLLECTION_URL = f"{SPEC_BASE}/files/Egyptian eInvoicing SDK.postman_collection.json"
SAMPLE_DOCUMENT_URL = f"{SPEC_BASE}/files/one-doc.json"

#: Where each rule in this package comes from. Kept as URLs so a reviewer can check the bytes.
SOURCES: dict[str, str] = {
    "start": f"{SPEC_BASE}/start/",
    "invoice_v1": f"{SPEC_BASE}/documents/invoice-v1-0/",
    "types": f"{SPEC_BASE}/types/",
    "submit": f"{SPEC_BASE}/einvoicingapi/01-submit-documents/",
    "submission": f"{SPEC_BASE}/einvoicingapi/09-get-submission/",
    "document_details": f"{SPEC_BASE}/einvoicingapi/11-get-document-details/",
    "login": f"{SPEC_BASE}/api/01-login-as-taxpayer-system/",
    "signature_creation": f"{SPEC_BASE}/signature-creation/",
    "serialization": f"{SPEC_BASE}/document-serialization-approach/",
    "validation_rules": f"{SPEC_BASE}/document-validation-rules/",
    "activity_types": f"{SPEC_BASE}/codes/activity-types/",
    "tax_types": f"{SPEC_BASE}/codes/tax-types/",
    "unit_types": f"{SPEC_BASE}/codes/unit-types/",
    "faq": f"{SPEC_BASE}/faq/",
    "governance": f"{SPEC_BASE}/apigovernance/",
    "integration": f"{SPEC_BASE}/integrationpractices/",
    "collection": COLLECTION_URL,
    "sample_document": SAMPLE_DOCUMENT_URL,
}

#: The document type name and version. `types` lists v0.9 (signature validation disabled) and v1.0;
#: v1.0 is the current invoice version.
DOCUMENT_TYPE_NAME = "invoice"
DOCUMENT_TYPE_VALUE = "I"  # collection + sample document; the v1.0 prose page says "i"
DOCUMENT_TYPE_VERSION = "1.0"

#: Wire names, as the collection writes them.
WIRE_INTERNAL_ID = "internalID"
WIRE_BRANCH_ID = "branchID"
WIRE_SIGNATURE_TYPE = "signatureType"

#: The prose names, kept so validation can read documents written to the prose spelling.
PROSE_INTERNAL_ID = "internalId"
PROSE_BRANCH_ID = "branchId"
PROSE_SIGNATURE_TYPE = "type"

#: Signature types in the document's `signatures` element: Issuer and ServiceProvider.
SIGNATURE_ISSUER = "I"
SIGNATURE_SERVICE_PROVIDER = "S"

#: Party types: business in Egypt, natural person, foreigner. P and F are reserved by the ETA.
PARTY_BUSINESS = "B"
PARTY_PERSON = "P"
PARTY_FOREIGN = "F"

#: OAuth 2.0 client-credentials login. The token is issued by the identity service, not by the API
#: host: "Authentication of the systems is done on identity service, not on the service hosting
#: actual integration APIs." See `login`.
TOKEN_PATH = "/connect/token"
TOKEN_GRANT_TYPE = "client_credentials"
TOKEN_SCOPE = "InvoicingAPI"

#: Submission and status paths, from the collection (`Common` and `eInvoicing` folders). The prose
#: pages spell the submission path `/api/v1.0/documentsubmissions/`; the collection is the wire.
SUBMISSIONS_PATH = "/api/v1/documentsubmissions"
SUBMISSION_PATH = "/api/v1.0/documentSubmissions/{uuid}"
DOCUMENT_DETAILS_PATH = "/api/v1/documents/{uuid}/details"

#: The four environments the ETA publishes, from the FAQ table. The pre-production environment is
#: signed by an internally issued root CA that must be trusted on the calling machine; that is an
#: operator step, not something this code can do. There is no anonymous sandbox: preprod requires a
#: registered taxpayer's credentials and certificate.
ENVIRONMENTS: dict[str, dict[str, str]] = {
    "preprod": {
        "registration_portal": "https://profile.preprod.eta.gov.eg",
        "invoicing_portal": "https://preprod.invoicing.eta.gov.eg",
        "api_base_url": "https://api.preprod.invoicing.eta.gov.eg",
        "identity_base_url": "https://id.preprod.eta.gov.eg",
    },
    "prod": {
        "registration_portal": "https://profile.eta.gov.eg",
        "invoicing_portal": "https://invoicing.eta.gov.eg",
        "api_base_url": "https://api.invoicing.eta.gov.eg",
        "identity_base_url": "https://id.eta.gov.eg",
    },
}

#: Tax types the ETA accepts, from `tax_types`.
TAX_TYPES: tuple[str, ...] = tuple(f"T{n}" for n in range(1, 21))
TAXABLE_FEE_TYPES: tuple[str, ...] = tuple(f"T{n}" for n in range(5, 13))
NON_TAXABLE_FEE_TYPES: tuple[str, ...] = tuple(f"T{n}" for n in range(13, 21))

#: Line item coding schemes accepted in v1.0: GS1 or EGS.
ITEM_TYPES: tuple[str, ...] = ("GS1", "EGS")

#: How many decimal digits the ETA allows on money fields ("5 decimal digits allowed").
MONEY_PLACES = 5


def pick(document: dict, *names: str, default: object = "") -> object:
    """Read a field by any of its published spellings (wire first)."""
    for name in names:
        if isinstance(document, dict) and name in document:
            return document[name]
    return default
