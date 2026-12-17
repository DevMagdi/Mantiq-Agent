"""Failures of the ETA path, each one naming the thing that is actually missing.

The rule this module exists for: a refusal has to say *which* credential, field or authority is
absent. "ETA is not configured" is not an answer an operator can act on, and an obscure stack trace
from inside a signing library is worse.
"""
from __future__ import annotations

from dataclasses import dataclass


class EtaError(Exception):
    """Base class: anything the ETA path refuses with."""


class EtaConfigurationError(EtaError):
    """A credential, key or taxpayer fact the submission needs is not configured.

    ``missing`` holds the configuration keys (never values), so the screen and the log can name
    exactly what to fill in.
    """

    def __init__(self, missing: list[str], *, detail: str = ""):
        self.missing = list(missing)
        self.detail = detail
        names = ", ".join(self.missing) if self.missing else "unknown"
        super().__init__(detail or f"ETA submission is not configured; missing: {names}")

    def as_dict(self) -> dict:
        return {"code": "ETA_NOT_CONFIGURED", "missing": self.missing, "message": str(self)}


@dataclass(frozen=True)
class Issue:
    """One validation finding, addressed to the field that caused it."""

    code: str
    field: str
    message: str
    severity: str = "error"  # error | warning

    def as_dict(self) -> dict:
        return {"code": self.code, "field": self.field, "message": self.message,
                "severity": self.severity}


class EtaValidationError(EtaError):
    """The document cannot be filed because fields required by the published structure are absent
    or the arithmetic does not hold."""

    def __init__(self, issues: list[Issue]):
        self.issues = list(issues)
        errors = [issue for issue in self.issues if issue.severity == "error"]
        summary = "; ".join(f"{issue.field}: {issue.message}" for issue in errors[:5])
        super().__init__(f"ETA document is not valid ({len(errors)} error(s)): {summary}")


class EtaNotIssuer(EtaError):
    """The tenant is not the party that issued the document, so it cannot sign or submit it."""

    def __init__(self, issuer_id: str, tenant_id: str, *, detail: str = ""):
        self.issuer_id = issuer_id
        self.tenant_id = tenant_id
        super().__init__(detail or (
            f"The document is issued by {issuer_id or 'an unknown party'}, not by this taxpayer "
            f"({tenant_id or 'not configured'}). Only the issuer can sign and submit an ETA invoice; "
            "the buyer of a purchase invoice cannot file it on the supplier's behalf."))


class EtaRequestError(EtaError):
    """The ETA service answered with an error, or could not be reached."""

    def __init__(self, *, status: int | None, code: str, message: str,
                 retry_after: str = "", body: object = None):
        self.status = status
        self.code = code
        self.retry_after = retry_after
        self.body = body
        suffix = f" (HTTP {status})" if status else ""
        super().__init__(f"{code}{suffix}: {message}")

    def as_dict(self) -> dict:
        return {"status": self.status, "code": self.code, "message": str(self),
                "retry_after": self.retry_after}
