"""Double-entry accounting for the procurement side of the ledger (phase 2).

Design rules, and why they are what they are:

* **The books are derived from documents, never typed from a guess.** Every automatic entry is built
  from a posted PO, a confirmed goods receipt, an approved invoice and its stored match result. The
  numbers are arithmetic over those records, so an entry can always be re-derived and audited.
* **Draft -> posted -> reversed.** A draft can be edited by its creator; a posted entry is immutable
  and can only be corrected by a linked reversal (same accounts, debits and credits swapped).
* **Human gate.** Drafting needs ``accounting:write``; posting needs ``accounting:post`` and a named
  user; reversing needs ``accounting:reverse``. No agent tool can reach any of it.
* **GR/IR is a real clearing account.** Goods received are accrued at PO cost (Dr inventory /
  Cr GR/IR); the supplier invoice clears GR/IR, books VAT and variance, and creates the payable
  (Cr AP). Paying settles AP against the bank. Three entries, three human approvals.
* **Analytical accounting rides on the entry.** Each inventory/expense line carries a cost centre,
  an optional unit number and an optional item, and the posting writes a ``cost_allocation`` fact so
  cost reports never recompute from mutable documents.
"""
from __future__ import annotations

import logging
from decimal import Decimal

log = logging.getLogger("procureai.accounting")

# Accounts the automatic postings depend on. They are seeded per tenant by bootstrap and by
# migration 0015; a tenant may rename them but the codes are the contract.
ACCOUNT_INVENTORY = "110100"
ACCOUNT_GRIR = "110200"
ACCOUNT_VAT_INPUT = "120100"
ACCOUNT_AP = "210100"
ACCOUNT_BANK = "100100"
ACCOUNT_EXPENSE_MATERIALS = "510100"
ACCOUNT_PRICE_VARIANCE = "530100"
ACCOUNT_ROUNDING = "540100"
UNALLOCATED_CENTER = "CC-000"

# Accounts that never carry an analytical dimension: control accounts, tax, bank and the two
# difference accounts. A cost report cannot attribute a price variance to a cost centre, and
# pretending otherwise would invent data.
SYSTEM_ACCOUNTS = {ACCOUNT_GRIR, ACCOUNT_VAT_INPUT, ACCOUNT_PRICE_VARIANCE, ACCOUNT_ROUNDING,
                   ACCOUNT_AP, ACCOUNT_BANK}

# The standard procurement chart, seeded per tenant (bootstrap and migration 0015). A tenant may add
# accounts freely; these codes are the ones the automatic postings depend on.
# (code, name, name_ar, kind, normal_balance, is_control)
ACCOUNTS: tuple[tuple[str, str, str, str, str, bool], ...] = (
    (ACCOUNT_INVENTORY, "Inventory — raw materials", "المخزون - مواد خام", "asset", "debit", False),
    (ACCOUNT_GRIR, "GR/IR clearing", "حساب الاستلام غير المفوتر", "asset", "debit", True),
    (ACCOUNT_VAT_INPUT, "VAT input — recoverable", "ضريبة القيمة المضافة - مشتريات", "asset", "debit", False),
    (ACCOUNT_AP, "Accounts payable — trade", "الدائنون - الموردون", "liability", "credit", True),
    ("220100", "Accrued expenses", "مصروفات مستحقة", "liability", "credit", False),
    (ACCOUNT_BANK, "Bank — operating account", "البنك - الحساب الجاري", "asset", "debit", False),
    ("510100", "Materials consumed", "تكلفة المواد المستهلكة", "expense", "debit", False),
    ("520100", "Freight and clearing", "الشحن والتخليص", "expense", "debit", False),
    (ACCOUNT_PRICE_VARIANCE, "Purchase price variance", "فرق أسعار الشراء", "expense", "debit", False),
    (ACCOUNT_ROUNDING, "Rounding differences", "فروق التقريب", "expense", "debit", False),
    ("300100", "Retained earnings", "الأرباح المحتجزة", "equity", "credit", False),
)

EPSILON = Decimal("0.01")
#: An FX rate is stored to ten places (the column's precision), so it is rounded once, here, rather
#: than left to whatever the provider happened to return.
RATE_PRECISION = Decimal("0.0000000001")

ENTRY_KINDS = {
    "receipt_accrual": ("Goods received — GR/IR accrual", "استلام بضاعة - استحقاق الاستلام غير المفوتر"),
    "invoice": ("Supplier invoice — GR/IR clearing and payable", "فاتورة مورد - إقفال الاستلام وإنشاء الدائن"),
    "payment": ("Payment settled outside the platform", "سداد منفذ خارج المنصة"),
    "manual": ("Manual journal entry", "قيد يدوي"),
    "reversal": ("Reversal entry", "قيد عكسي"),
}

STATUS_LABELS = {
    "draft": ("Draft", "مسودة"),
    "posted": ("Posted", "مُرحّل"),
    "reversed": ("Reversed", "معكوس"),
}


class AccountingError(ValueError):
    """A posting rule was violated; the message is safe to show to the user."""

    def __init__(self, message: str, code: str = "accounting_error", extra: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.extra = extra or {}


