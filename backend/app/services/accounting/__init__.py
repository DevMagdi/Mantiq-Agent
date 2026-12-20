"""Double-entry accounting: the chart, the journal, the postings and the reports.

The module was 1141 lines and four contexts. It is a package now, and this __init__ re-exports every
public name the rest of the codebase already imports, so `from app.services.accounting import X`
keeps working unchanged:

* `base`      - account codes, tolerances, entry kinds, the error type
* `chart`     - the chart of accounts and cost centres
* `journal`   - draft, post, reverse; line validation and base-currency resolution
* `posting`   - the entries drafted from a receipt, an invoice and a payment
* `reporting` - trial balance, cost report, supplier account, FX differences
"""
from __future__ import annotations

from .base import (
    ACCOUNT_AP,
    ACCOUNT_BANK,
    ACCOUNT_EXPENSE_MATERIALS,
    ACCOUNT_GRIR,
    ACCOUNT_INVENTORY,
    ACCOUNT_PRICE_VARIANCE,
    ACCOUNT_ROUNDING,
    ACCOUNT_VAT_INPUT,
    ACCOUNTS,
    ENTRY_KINDS,
    EPSILON,
    RATE_PRECISION,
    STATUS_LABELS,
    SYSTEM_ACCOUNTS,
    UNALLOCATED_CENTER,
    AccountingError,
    log,
)
from .chart import (
    account_map,
    create_account,
    create_cost_center,
    ensure_account,
    ensure_cost_center,
    list_accounts,
    list_cost_centers,
    update_account,
    update_cost_center,
)
from .journal import (
    create_entry,
    post_entry,
    reverse_entry,
    validate_lines,
)
from .posting import (
    draft_invoice_posting,
    draft_payment_posting,
    draft_receipt_accrual,
)
from .reporting import (
    cost_report,
    entry_view,
    fingerprint,
    fx_differences,
    list_entries,
    postings_for_po,
    supplier_account,
    trial_balance,
)

__all__ = [
    "ACCOUNTS",
    "ACCOUNT_AP",
    "ACCOUNT_BANK",
    "ACCOUNT_EXPENSE_MATERIALS",
    "ACCOUNT_GRIR",
    "ACCOUNT_INVENTORY",
    "ACCOUNT_PRICE_VARIANCE",
    "ACCOUNT_ROUNDING",
    "ACCOUNT_VAT_INPUT",
    "AccountingError",
    "ENTRY_KINDS",
    "EPSILON",
    "RATE_PRECISION",
    "STATUS_LABELS",
    "SYSTEM_ACCOUNTS",
    "UNALLOCATED_CENTER",
    "account_map",
    "cost_report",
    "create_account",
    "create_cost_center",
    "create_entry",
    "draft_invoice_posting",
    "draft_payment_posting",
    "draft_receipt_accrual",
    "ensure_account",
    "ensure_cost_center",
    "entry_view",
    "fingerprint",
    "fx_differences",
    "list_accounts",
    "list_cost_centers",
    "list_entries",
    "log",
    "post_entry",
    "postings_for_po",
    "reverse_entry",
    "supplier_account",
    "trial_balance",
    "update_account",
    "update_cost_center",
    "validate_lines",
]
