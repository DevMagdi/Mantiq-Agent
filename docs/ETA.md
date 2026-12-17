# Egyptian Tax Authority e-invoicing (ETA)

This is the ETA path in ProcureAI: the document mapping, validation, signing, submission client and
status, plus the taxpayer profile the ETA needs. Every rule below is taken from the ETA's own
published material; the source URL is printed with the claim. Nothing here is remembered from another
country's system.

## 1. What the ETA publishes

### Document types

The solution accepts invoices, credit notes, debit notes, export variants of all three, and a family
of receipts for the eReceipt (POS) solution. Invoice **v1.0** is the current invoice version; v0.9 is
still published but "signature validation is disabled on this version".
Sources: <https://sdk.invoicing.eta.gov.eg/types/>, <https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/>.

This build implements **Invoice v1.0** only. Credit and debit notes have a different field set
(reference document, no new lines) and are not built.

### Mandatory fields (Invoice v1.0)

`issuer` (type B/P/F, registration number, registered name, address with a `branchID` mandatory for a
type-B issuer), `receiver` (type, registration number, name, address; "Receiver and issuer cannot be
the same"), `documentType`, `documentTypeVersion`, `dateTimeIssued` ("Date and time cannot be in
future. Time to be supplied in UTC"), `taxpayerActivityCode`, `internalID`, at least one
`invoiceLines` entry, and the totals (`totalSalesAmount`, `totalDiscountAmount`, `netAmount`,
`taxTotals`, `totalAmount`). Each line needs `description`, `itemType` (`GS1` or `EGS`), `itemCode`,
`unitType`, `quantity` (> 0), `unitValue.currencySold` and `amountEGP`, `salesTotal`, `netTotal`,
`total`.
Source: <https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/>.

### The identifiers: internal id, UUID, long id, submission UUID

The published structure has **no invoice-number field**. The submitter's own document number goes in
`internalId` ("Internal document ID used to link back to the ERP document number. Value defined by the
submitter"). The ETA assigns, on acceptance: `uuid` (26 Latin alphanumeric characters, "unique
document ID in eInvoicing"), `longId` (42 characters, "used for inclusion in the document printouts"),
and one `submissionUUID` for the group of documents submitted together.
Sources: <https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/>,
<https://sdk.invoicing.eta.gov.eg/einvoicingapi/01-submit-documents/>.

The ETA's taxpayer guide adds the sequencing rule in prose: every document has a unique,
non-tamperable identifier that can be verified digitally, and on issuance the unique submission number
and the document id are determined (دليل الممول التعريفي, 2023,
<https://www.eta.gov.eg/sites/default/files/2023-01/Taxpayers-Introductory-Guide-Arabic_v2-2023.pdf>).
Where a client needs gap-free numbering, it lives in `internalId` and is the client's ERP's
responsibility; this build maps the recorded invoice number there and does not invent a sequence.

### Signing

The signature is **CAdES-BES**, base64-encoded, in the document's `signatures` element: at least the
issuer's signature, optionally a service provider's. The signed content is the whole document except
the signature section (for the issuer signature), SHA-256 hashed. The hash is taken over a
**canonical string**, not over the JSON text: property names uppercased, every name and simple value
in double quotes, arrays repeating the array name before each element, values left exactly as written
(`0.0` stays `0.0`). The certificate must be a valid CADES-BES structure issued to the issuer (tax
registration number in the certificate must match the document) by "one of the approved eSeal or
natural person signature certificates in Egypt".
Sources: <https://sdk.invoicing.eta.gov.eg/signature-creation/>,
<https://sdk.invoicing.eta.gov.eg/document-serialization-approach/>,
<https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/>.

The ETA publishes a length rule on its receipt-scoped calculations page: `seller.rin` must be nine
digits, and `buyer.id` must be nine digits when the buyer is a business
(<https://sdk.invoicing.eta.gov.eg/main-calculations/>). No invoice-scoped page states a length, and
every registration number in the ETA's own invoice samples is nine digits. This build therefore
treats a non-nine-digit number as a warning, not a block: nine digits is published for receipts and
every sample obeys it, but refusing a valid taxpayer on a rule no invoice page states is the worse
failure.

Certificates are issued by ITIDA-licensed providers (Egypt Trust, MCDR, Fixed Misr, El Delta); the
ETA's taxpayer guide names the providers and the documents required, and the certificate carries the
taxpayer number as an organization identifier (`2.5.4.97`, `VATEG-<number>` in the ETA's own sample
certificate at <https://sdk.invoicing.eta.gov.eg/files/parsed-cades-bes.txt>).

### Portal and API

The **portal** is the ETA's web application: a taxpayer representative signs in, manages
representatives and systems, and can view documents. The **API** is what an ERP calls: OAuth 2.0
client credentials at the identity service (`POST /connect/token`, HTTP Basic with Client ID and
secret, `grant_type=client_credentials`, token valid 3600 seconds), then document submission and
retrieval on the API host. An intermediary (service provider) adds an `onbehalfof` header with the
taxpayer's registration number.
Sources: <https://sdk.invoicing.eta.gov.eg/api/01-login-as-taxpayer-system/>,
<https://sdk.invoicing.eta.gov.eg/start/>.

### Environments

| | PreProd | Prod |
| --- | --- | --- |
| Registration portal | `https://profile.preprod.eta.gov.eg` | `https://profile.eta.gov.eg` |
| Invoicing portal | `https://preprod.invoicing.eta.gov.eg` | `https://invoicing.eta.gov.eg` |
| System API | `https://api.preprod.invoicing.eta.gov.eg` | `https://api.invoicing.eta.gov.eg` |
| Identity service | `https://id.preprod.eta.gov.eg` | `https://id.eta.gov.eg` |

There is **no anonymous sandbox**. PreProd is signed by an internally issued root CA that must be
trusted on the calling machine, and it requires a registered taxpayer's real credentials and
certificate. Source: <https://sdk.invoicing.eta.gov.eg/faq/>.

### What a taxpayer must do before any submission

1. Register a digital profile with the ETA (self-registration at `profile.eta.gov.eg/signUp` requires
   an eSeal certificate carrying the taxpayer's registration number first).
2. Receive the invitation and create the taxpayer administrator account.
3. Register each ERP system on that profile (the ERP is a "representative" with its own identity).
4. Obtain the Client ID and Client Secret issued for that system.
5. Obtain the eSeal X.509 certificate and install it where the ERP signs.

Sources: <https://sdk.invoicing.eta.gov.eg/start/> (the five pre-requisites),
<https://www.eta.gov.eg/sites/default/files/2022-12/E-INVOICING-SELF-REGISTRATION.pdf> (the
self-registration steps), <https://www.eta.gov.eg/sites/default/files/2023-01/Taxpayers-Readiness-Guide-Second%20Part-2023.pdf>
(eSeal providers and documents).

### Behaviour the client must handle

Submission is asynchronous: a successful call returns HTTP 202 with a `submissionUUID` and the
documents accepted for processing; the final status comes from `GET` on the submission or from a
callback. A duplicate payload within ten minutes returns 422 `DuplicateSubmission` with `Retry-After`.
Rate limits return 429 with `Retry-After` and 503 under global load. Tokens last an hour and must be
cached, not re-requested per call.
Sources: <https://sdk.invoicing.eta.gov.eg/einvoicingapi/01-submit-documents/>,
<https://sdk.invoicing.eta.gov.eg/apigovernance/>,
<https://sdk.invoicing.eta.gov.eg/integrationpractices/>.

## 2. The two published sources disagree

The prose pages and the ETA's Postman collection ("Egyptian eInvoicing SDK R3.0",
<https://sdk.invoicing.eta.gov.eg/files/Egyptian%20eInvoicing%20SDK.postman_collection.json>) do not
agree on the wire format. The collection is the wire format; the prose explains it. This build follows
the collection and accepts both spellings on input.

| Fact | Prose page | Collection / sample document | This build |
| --- | --- | --- | --- |
| Invoice type value | `i` | `"I"` | `"I"` |
| Internal id | `internalId` | `internalID` | `internalID` |
| Branch id | `branchId` | `branchID` | `branchID` |
| Signature element | `type` | `signatureType` | `signatureType` |
| Submit path | `/api/v1.0/documentsubmissions/` | `/api/v1/documentsubmissions` | `/api/v1/documentsubmissions` |
| Submission status | `/api/v1.0/documentsubmissions/{uuid}` | `/api/v1.0/documentSubmissions/{uuid}` | the collection's |
| Document details | `/api/v1.0/documents/{uuid}/details` | `/api/v1/documents/{uuid}/details` | the collection's |

The collection's invoice sample is document type version **0.9**; the version-specific facts (the
version string and the field set) therefore come from the v1.0 prose page. The disagreement is
recorded in `app/services/eta/spec.py` next to the constants, so it cannot be "fixed" by reading only
one source.

## 3. What is built, and what it proves

| Piece | Where | Proven by |
| --- | --- | --- |
| Invoice v1.0 mapping from the purchase order and its invoice | `app/services/eta/mapping.py` | `tests/test_services_eta.py` |
| Required-field and arithmetic validation | `app/services/eta/validation.py` | `tests/test_services_eta.py` |
| The published canonical string | `app/services/eta/canonical.py` | `tests/test_services_eta.py` |
| CAdES-BES signing and verification | `app/services/eta/signing.py` | `tests/test_services_eta.py` |
| OAuth, submission and status transport | `app/adapters/eta.py` | `tests/test_adapters_eta.py` |
| Taxpayer profile, validated against the ETA's activity table | `app/services/eta/profile.py`, `app/services/eta/activity_codes.py` | `tests/test_services_eta.py`, `tests/test_api_eta.py` |
| Prepare / submit / status endpoints | `app/api/v1/eta.py` | `tests/test_api_eta.py` |
| Settings screen | `frontend/src/components/EtaProfilePanel.tsx` | typecheck, lint, frontend suite |

Arithmetic is checked with the only tolerance the ETA publishes — ±0.5, stated on the receipt-scoped
calculations page — because a stricter check here would refuse documents the ETA accepts. The line
total adds every tax once and subtracts withholding tax (T4); the taxable-fee types (T5–T12) are part
of that sum, not a second term.

The activity table is copied from <https://sdk.invoicing.eta.gov.eg/codes/activity-types/> (435 codes)
so a submission never depends on the SDK site being reachable.

## 4. What cannot be proven without the client

* **A real submission.** It needs the client's registration on the ETA profile, the Client ID and
  secret issued to their ERP system, and their eSeal certificate and key. The tests exercise the
  client against a local stub that speaks the collection's wire format; nothing here was ever
  submitted to the ETA, and no test claims otherwise.
* **That the ETA accepts the document.** The ETA's validators check the tax registration number, the
  activity code against its register, the GS1/EGS item codes, and the signature certificate against
  its approved issuers. This machine can check shapes, the published code table and arithmetic; it
  cannot check a register.
* **Item codes.** Every invoice line needs a GS1 or EGS code registered with the ETA. The repository
  holds UNSPSC classifications, not ETA codes, so the caller supplies the code per line
  (`item_codes`) and a missing code is a validation error, never a placeholder.

## 5. Configuration

The taxpayer profile is per tenant, entered on Settings → ETA e-invoicing (or `PUT /api/v1/eta/profile`):

* environment (`preprod` or `prod`), registration number, registered name, activity code, branch id;
* structured address: country, governorate, region/city, street, building number, postal code, floor,
  room, landmark, additional information;
* Client ID, Client Secret, and — for an intermediary only — the `onbehalfof` registration number;
* eSeal certificate PEM, private key PEM, optional key password.

Values are validated when they are saved: the activity code must be in the ETA's published table, the
registration number must be digits, the certificate must load and must carry the same tax registration
number as the profile. Secrets are encrypted with the tenant's data key and never returned; an empty
secret field keeps the stored value. `POST /api/v1/eta/profile/verify` makes one real call — the
client-credentials login — and records whether it worked; it does not prove the seal.

## 6. Who may submit: the direction question

An ETA invoice is signed by **its issuer**. The repository's invoice (`POST /purchase-orders/{id}/invoices`)
is the **supplier's** invoice, recorded by the buyer. So:

* `issuer_role = "supplier"` builds and validates the document the supplier must file, with the
  supplier as issuer and this tenant as receiver. It cannot be signed or submitted here: the seal and
  the Client ID belong to the supplier. `POST .../eta/submit` refuses with 403 and names both parties.
* `issuer_role = "tenant"` builds the document with this tenant as the seller of record and the
  supplier as the receiver, signs it with the tenant's eSeal and can submit it. The caller must state
  this role explicitly — there is no default — because filing a purchase as a sale is a false tax
  document, and the source of every document this build produces is a supplier invoice. Declaring
  `tenant` therefore needs the separate `eta:file_as_issuer` permission (not just
  `invoice:create` + `invoice:approve`) and a written justification of at least ten characters,
  which is stored on the submission and written to the audit trail. The invariant is exactly this:
  **the holder of `eta:file_as_issuer` may file**. No other role carries it today, but the rule is
  the permission, not the role name — if role editing is ever added, a non-admin holding it would
  pass.

If the client is buyer-only, the right feature is not submission at all: it is **received-document
reconciliation**. The buyer's ETA profile receives every invoice its suppliers file against its
registration number, and `GET /api/v1.0/documents/search` with `direction=Received` (plus the
`Get Document Details` call for the validation results) lets the platform pull each one and match it
to the recorded supplier invoice by issuer registration number, `internalID` and total — so a
supplier invoice that was never filed, or was filed with different amounts, is caught before payment
instead of after. That is the ETA feature a buyer-side deployment needs; it is a different build from
this one, it needs the same Client ID/secret (no eSeal, because the buyer signs nothing), and it is
not implemented here.

## 7. Sources

All URLs are the ETA's own. The full list lives in `app/services/eta/spec.py::SOURCES`.
