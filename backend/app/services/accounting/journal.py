"""Accounting: journal entries."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import (
    CostAllocation,
    GLAccount,
    JournalEntry,
    JournalLine,
    Tenant,
)
from app.services import numbers
from app.services.common import get_fx_rate, lock_for_update, next_code, notify

from .base import (
    ACCOUNT_INVENTORY,
    EPSILON,
    RATE_PRECISION,
    SYSTEM_ACCOUNTS,
    AccountingError,
)
from .chart import (
    account_map,
    list_cost_centers,
)


# ------------------------------------------------------------------ journal entries
def _line(line_no: int, account_code: str, description: str, *, debit: Decimal | str = "0",
          credit: Decimal | str = "0", cost_center_code: str | None = None,
          unit_number: str | None = None, item_id: str | None = None,
          supplier_id: str | None = None) -> dict:
    return {
        "line_no": line_no,
        "account_code": account_code,
        "description": description[:400],
        "debit": str(numbers.money(numbers.parse_decimal(debit) or Decimal("0"))),
        "credit": str(numbers.money(numbers.parse_decimal(credit) or Decimal("0"))),
        "cost_center_code": cost_center_code,
        "unit_number": (unit_number or None) and str(unit_number)[:40],
        "item_id": item_id,
        "supplier_id": supplier_id,
    }


def validate_lines(lines: list[dict], accounts: dict[str, GLAccount]) -> tuple[Decimal, Decimal]:
    """Every line must hit one known, active account on exactly one side; the entry must balance."""
    if not lines:
        raise AccountingError("A journal entry needs at least two lines.", code="empty_entry")
    if len(lines) < 2:
        raise AccountingError("A journal entry needs at least two lines.", code="empty_entry")
    debit_total = Decimal("0")
    credit_total = Decimal("0")
    for line in lines:
        account = accounts.get(line.get("account_code", ""))
        if not account:
            raise AccountingError(f"Account {line.get('account_code')} does not exist.",
                                  code="unknown_account", extra={"account_code": line.get("account_code")})
        if not account.is_active:
            raise AccountingError(f"Account {account.code} is inactive.",
                                  code="inactive_account", extra={"account_code": account.code})
        debit = numbers.money(numbers.parse_decimal(line.get("debit")) or Decimal("0"))
        credit = numbers.money(numbers.parse_decimal(line.get("credit")) or Decimal("0"))
        if debit < 0 or credit < 0:
            raise AccountingError("Debits and credits cannot be negative.", code="negative_amount")
        if debit > 0 and credit > 0:
            raise AccountingError("A line is either a debit or a credit, never both.",
                                  code="both_sides")
        if debit == 0 and credit == 0:
            raise AccountingError("A line needs a non-zero amount.", code="zero_line")
        debit_total += debit
        credit_total += credit
    if abs(debit_total - credit_total) > EPSILON:
        raise AccountingError(
            f"The entry is not balanced: debits {numbers.money(debit_total)} vs credits "
            f"{numbers.money(credit_total)}.", code="unbalanced",
            extra={"debit": str(numbers.money(debit_total)), "credit": str(numbers.money(credit_total))},
        )
    if debit_total == 0:
        raise AccountingError("A journal entry cannot be zero.", code="zero_entry")
    return numbers.money(debit_total), numbers.money(credit_total)


async def create_entry(session: AsyncSession, tenant: Tenant, *, entry_date: datetime | None = None,
                       currency: str | None = None, memo: str = "", memo_ar: str = "",
                       lines: list[dict], source_type: str = "manual", source_id: str | None = None,
                       po_id: str | None = None, invoice_id: str | None = None,
                       receipt_id: str | None = None, supplier_id: str | None = None,
                       match_snapshot: dict | None = None, created_by: str | None = None) -> JournalEntry:
    """Validate and persist a *draft*. Nothing reaches the ledger until ``post_entry`` runs.

    Every line is stamped with its own currency here, defaulting to the header's. The base amount
    and the rate are not decided yet: they are fixed at posting, so a draft that waits a week is
    converted at the rate that applies when it enters the books.
    """
    entry_currency = (currency or tenant.currency).upper()[:3]
    lines = [{**line, "currency": (line.get("currency") or entry_currency).upper()[:3]}
             for line in lines]
    accounts = await account_map(session, tenant.id)
    debit, credit = validate_lines(lines, accounts)
    centers = {row.code for row in await list_cost_centers(session, tenant.id)}
    for line in lines:
        code = line.get("cost_center_code")
        if code and code not in centers:
            raise AccountingError(f"Cost centre {code} does not exist.", code="unknown_cost_center")
        account = accounts[line["account_code"]]
        line_debit = numbers.parse_decimal(line.get("debit")) or Decimal("0")
        analytical = (account.kind == "expense" or account.code == ACCOUNT_INVENTORY) \
            and account.code not in SYSTEM_ACCOUNTS
        if line_debit > 0 and analytical and not code:
            raise AccountingError(
                "A cost or inventory debit needs a cost centre so the amount stays analytical.",
                code="missing_cost_center", extra={"account_code": account.code},
            )
    entry = JournalEntry(
        tenant_id=tenant.id, number=await next_code(session, JournalEntry, tenant.id, "JE"),
        entry_date=entry_date or datetime.now(UTC), currency=entry_currency,
        memo=memo[:400], memo_ar=memo_ar[:400], status="draft", source_type=source_type,
        source_id=source_id, po_id=po_id, invoice_id=invoice_id, receipt_id=receipt_id,
        supplier_id=supplier_id, match_snapshot=match_snapshot or {}, total_debit=debit,
        total_credit=credit, lines=lines, created_by=created_by,
    )
    session.add(entry)
    await session.flush()
    return entry


async def _resolve_base_amounts(session: AsyncSession, tenant: Tenant, entry: JournalEntry,
                                posted_at: datetime) -> list[dict]:
    """Each line's amount in the tenant's base currency, and the rate that produced it.

    This is the only place a rate is chosen. It is written onto the line, so re-reading the entry a
    year later converts nothing again: a later FX change cannot rewrite what was posted. A line that
    already carries a rate keeps it (a reversal mirrors the entry it cancels), which is what makes the
    mirror cancel the original to the fils even after the market has moved.
    """
    base_currency = (tenant.currency or "EGP").upper()[:3]
    resolved: list[dict] = []
    for line in entry.lines or []:
        currency = (line.get("currency") or entry.currency or base_currency).upper()[:3]
        stored_rate = numbers.parse_decimal(line.get("fx_rate"))
        if stored_rate is not None and stored_rate > 0:
            rate = stored_rate
        else:
            rate = await get_fx_rate(session, currency, base_currency, tenant_id=tenant.id,
                                     as_of=posted_at)
        rate = Decimal(rate).quantize(RATE_PRECISION)
        debit = numbers.parse_decimal(line.get("debit")) or Decimal("0")
        credit = numbers.parse_decimal(line.get("credit")) or Decimal("0")
        debit_base = numbers.parse_decimal(line.get("debit_base"))
        credit_base = numbers.parse_decimal(line.get("credit_base"))
        resolved.append({
            **line, "currency": currency, "base_currency": base_currency, "fx_rate": str(rate),
            "debit_base": str(numbers.money(debit_base if debit_base is not None else debit * rate)),
            "credit_base": str(numbers.money(credit_base if credit_base is not None else credit * rate)),
        })
    return _balance_base_totals(resolved)


def _balance_base_totals(lines: list[dict]) -> list[dict]:
    """Make the two converted sides agree exactly.

    Lines are converted one at a time and rounded to four places, so the base debits and credits can
    miss each other by a fraction of a fils. That residue - never more than a few 0.0001 on a normal
    entry - lands on the entry's largest line, the way an FX rounding difference is normally absorbed,
    instead of leaving a trial balance that is off by a cent and cannot say why.
    """
    debit = sum((Decimal(line["debit_base"]) for line in lines), Decimal("0"))
    credit = sum((Decimal(line["credit_base"]) for line in lines), Decimal("0"))
    difference = debit - credit
    if difference == 0 or not lines:
        return lines
    index = max(range(len(lines)),
                key=lambda i: Decimal(lines[i]["debit_base"]) + Decimal(lines[i]["credit_base"]))
    line = lines[index]
    if Decimal(line["debit_base"]) > 0:
        line["debit_base"] = str(numbers.money(Decimal(line["debit_base"]) - difference))
    else:
        line["credit_base"] = str(numbers.money(Decimal(line["credit_base"]) + difference))
    return lines


def _write_allocations(session: AsyncSession, tenant: Tenant, entry: JournalEntry,
                       lines: list[dict]) -> None:
    """Materialise the analytical fact now that its amount and base amount are decided.

    A cost allocation is append-only in the database, so it is written once, at posting, from the
    line it describes: the dimension is on the line (cost centre, unit, item) and the amount is that
    line's debit in both currencies. Nothing has to be corrected later, and no draft can carry an
    allocation whose base amount would still change.
    """
    for line in lines:
        po_line = line.get("po_line_no")
        if not po_line or not line.get("cost_center_code"):
            continue
        debit = numbers.parse_decimal(line.get("debit")) or Decimal("0")
        if debit <= 0:
            continue
        session.add(CostAllocation(
            tenant_id=tenant.id, journal_entry_id=entry.id, po_id=entry.po_id,
            invoice_id=entry.invoice_id, receipt_id=entry.receipt_id,
            line_no=int(po_line), description=str(line.get("description") or "")[:400],
            cost_center_code=str(line["cost_center_code"])[:20],
            unit_number=(line.get("unit_number") or None) and str(line.get("unit_number"))[:40],
            item_id=line.get("item_id"), amount=debit,
            amount_base=Decimal(line["debit_base"]),
            quantity=numbers.parse_decimal(line.get("quantity")) or Decimal("0"),
            currency=line["currency"], base_currency=line["base_currency"],
            fx_rate=Decimal(line["fx_rate"]), entry_date=entry.entry_date,
        ))


async def post_entry(session: AsyncSession, tenant: Tenant, entry: JournalEntry, *,
                     posted_by: str | None, posted_at: datetime | None = None,
                     allow_own_draft: bool = False) -> dict:
    """Post a draft. Segregation of duties: the poster may not be the drafter unless overridden.

    Posting is where the entry enters the books, so it is also where each line is converted to the
    tenant's base currency: the rate is fixed on the line, and the line's base debit and credit are
    stored beside its own-currency amount. Nothing downstream converts anything again.
    """
    locked = await lock_for_update(session, JournalEntry, entry.id, tenant_id=tenant.id)
    if locked is not None:
        entry = locked
    if entry.status == "posted":
        raise AccountingError(f"Entry {entry.number} is already posted.", code="already_posted")
    if entry.status == "reversed":
        raise AccountingError(f"Entry {entry.number} has been reversed.", code="already_reversed")
    if not allow_own_draft and entry.created_by and posted_by and entry.created_by == posted_by:
        raise AccountingError(
            "A journal entry must be posted by someone other than its author.",
            code="segregation_of_duties",
        )
    accounts = await account_map(session, tenant.id)
    debit, credit = validate_lines(entry.lines or [], accounts)
    entry.total_debit, entry.total_credit = debit, credit
    posted_at = posted_at or datetime.now(UTC)
    lines = await _resolve_base_amounts(session, tenant, entry, posted_at)
    entry.status = "posted"
    entry.posted_by = posted_by
    entry.posted_at = posted_at
    entry.lines = lines
    await session.flush()
    for line in lines:
        session.add(JournalLine(
            tenant_id=tenant.id, entry_id=entry.id, line_no=int(line.get("line_no") or 1),
            account_code=line["account_code"], description=line.get("description", ""),
            currency=line["currency"], base_currency=line["base_currency"],
            fx_rate=Decimal(line["fx_rate"]),
            debit=numbers.parse_decimal(line.get("debit")) or Decimal("0"),
            credit=numbers.parse_decimal(line.get("credit")) or Decimal("0"),
            debit_base=Decimal(line["debit_base"]), credit_base=Decimal(line["credit_base"]),
            cost_center_code=line.get("cost_center_code"), unit_number=line.get("unit_number"),
            item_id=line.get("item_id"), supplier_id=line.get("supplier_id") or entry.supplier_id,
        ))
    _write_allocations(session, tenant, entry, lines)
    await session.flush()
    debit_base = sum((Decimal(line["debit_base"]) for line in lines), Decimal("0"))
    credit_base = sum((Decimal(line["credit_base"]) for line in lines), Decimal("0"))
    return {"ok": True, "entry_id": entry.id, "number": entry.number, "status": entry.status,
            "total_debit": str(entry.total_debit), "total_credit": str(entry.total_credit),
            "base_currency": (tenant.currency or "EGP").upper()[:3],
            "total_debit_base": str(numbers.money(debit_base)),
            "total_credit_base": str(numbers.money(credit_base))}


async def reverse_entry(session: AsyncSession, tenant: Tenant, entry: JournalEntry, *,
                        reversed_by: str | None, reason: str) -> JournalEntry:
    """Create the mirror entry. The original stays posted — history is never edited."""
    if entry.status != "posted":
        raise AccountingError(
            f"Only a posted entry can be reversed ({entry.number} is {entry.status}).",
            code="not_posted",
        )
    if not reason.strip():
        raise AccountingError("A reversal needs a written reason.", code="reason_required")
    if entry.reversed_by:
        raise AccountingError(f"Entry {entry.number} is already reversed.", code="already_reversed")

    # The mirror carries the original's currency, rate and base amounts (swapped), so it cancels the
    # posted entry in the base currency even if the rate has moved since. A legacy line with no stored
    # rate is read back from its journal_line row, which the migration backfilled.
    posted = {row.line_no: row for row in (await session.execute(
        select(JournalLine).where(JournalLine.entry_id == entry.id)
    )).scalars().all()}
    mirrored = []
    for line in (entry.lines or []):
        row = {**line, "debit": line.get("credit", "0"), "credit": line.get("debit", "0")}
        original = posted.get(int(line.get("line_no") or 0))
        if original is not None:
            row.update({
                "currency": original.currency, "base_currency": original.base_currency,
                "fx_rate": str(original.fx_rate),
                "debit_base": str(original.credit_base), "credit_base": str(original.debit_base),
            })
        else:
            row.update({"debit_base": line.get("credit_base"),
                        "credit_base": line.get("debit_base")})
        mirrored.append(row)
    reversal = await create_entry(
        session, tenant, entry_date=datetime.now(UTC), currency=entry.currency,
        memo=f"Reversal of {entry.number}", memo_ar=f"عكس القيد {entry.number}",
        lines=mirrored, source_type="reversal", source_id=entry.id, po_id=entry.po_id,
        invoice_id=entry.invoice_id, receipt_id=entry.receipt_id, supplier_id=entry.supplier_id,
        match_snapshot={"reversal_of": entry.number}, created_by=reversed_by,
    )
    reversal.reversal_of = entry.id
    reversal.reversal_reason = reason.strip()[:2000]
    await session.flush()
    await post_entry(session, tenant, reversal, posted_by=reversed_by, allow_own_draft=True)
    entry.status = "reversed"
    entry.reversed_by = reversal.id
    await session.flush()
    await notify(session, tenant_id=tenant.id, user_id=entry.created_by, kind="journal_reversed",
                 title=f"Journal entry {entry.number} reversed",
                 title_ar=f"تم عكس القيد {entry.number}",
                 body=reason[:300], link="/accounting/journal", severity="warning")
    return reversal


