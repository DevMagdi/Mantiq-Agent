"""Accounting: chart of accounts & dimensions."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import (
    CostCenter,
    GLAccount,
    JournalLine,
    Tenant,
)

from .base import (
    AccountingError,
)


# ------------------------------------------------------------------ chart of accounts & dimensions
async def list_accounts(session: AsyncSession, tenant_id: str, *, kind: str | None = None,
                        active_only: bool = True) -> list[GLAccount]:
    query = select(GLAccount).where(GLAccount.tenant_id == tenant_id)
    if kind:
        query = query.where(GLAccount.kind == kind)
    if active_only:
        query = query.where(GLAccount.is_active.is_(True))
    return list((await session.execute(query.order_by(GLAccount.code))).scalars().all())


async def account_map(session: AsyncSession, tenant_id: str) -> dict[str, GLAccount]:
    return {row.code: row for row in await list_accounts(session, tenant_id, active_only=False)}


async def ensure_account(session: AsyncSession, tenant: Tenant, *, code: str, name: str, name_ar: str,
                         kind: str, normal_balance: str, is_control: bool = False,
                         created_by: str | None = None) -> GLAccount:
    """Idempotent: used by bootstrap and by the API when a tenant adds an account."""
    existing = (await session.execute(
        select(GLAccount).where(GLAccount.tenant_id == tenant.id, GLAccount.code == code)
    )).scalar_one_or_none()
    if existing:
        existing.name, existing.name_ar = name, name_ar
        existing.kind, existing.normal_balance = kind, normal_balance
        return existing
    account = GLAccount(tenant_id=tenant.id, code=code, name=name, name_ar=name_ar, kind=kind,
                        normal_balance=normal_balance, is_control=is_control, is_active=True,
                        created_by=created_by)
    session.add(account)
    await session.flush()
    return account


async def create_account(session: AsyncSession, tenant: Tenant, *, code: str, name: str, name_ar: str,
                         kind: str, normal_balance: str | None = None, parent_code: str | None = None,
                         is_control: bool = False, description: str = "",
                         created_by: str | None = None) -> GLAccount:
    code = code.strip()[:20]
    if not code or not name.strip():
        raise AccountingError("An account needs a code and a name.", code="invalid_account")
    if kind not in {"asset", "liability", "equity", "revenue", "expense"}:
        raise AccountingError("kind must be asset, liability, equity, revenue or expense.",
                              code="invalid_account_kind")
    existing = (await session.execute(
        select(GLAccount).where(GLAccount.tenant_id == tenant.id, GLAccount.code == code)
    )).scalar_one_or_none()
    if existing:
        raise AccountingError(f"Account {code} already exists.", code="duplicate_account")
    normal = normal_balance or ("debit" if kind in {"asset", "expense"} else "credit")
    if normal not in {"debit", "credit"}:
        raise AccountingError("normal_balance must be debit or credit.", code="invalid_normal_balance")
    account = GLAccount(tenant_id=tenant.id, code=code, name=name.strip()[:160], name_ar=name_ar.strip()[:160],
                        kind=kind, normal_balance=normal, parent_code=parent_code, is_control=is_control,
                        description=description[:2000], created_by=created_by)
    session.add(account)
    await session.flush()
    return account


async def update_account(session: AsyncSession, tenant: Tenant, account: GLAccount, *,
                         name: str | None = None, name_ar: str | None = None, is_active: bool | None = None,
                         description: str | None = None) -> GLAccount:
    if name is not None:
        account.name = name.strip()[:160]
    if name_ar is not None:
        account.name_ar = name_ar.strip()[:160]
    if description is not None:
        account.description = description[:2000]
    if is_active is not None:
        if not is_active:
            # Deactivating an account that carries balances would orphan them: refuse.
            used = (await session.execute(
                select(func.count()).select_from(JournalLine).where(
                    JournalLine.tenant_id == tenant.id, JournalLine.account_code == account.code)
            )).scalar_one()
            if used:
                raise AccountingError(
                    f"Account {account.code} has {used} posted line(s); deactivate it only after a "
                    "closing entry moves the balance.", code="account_in_use")
        account.is_active = is_active
    await session.flush()
    return account


async def list_cost_centers(session: AsyncSession, tenant_id: str, *, active_only: bool = True) -> list[CostCenter]:
    query = select(CostCenter).where(CostCenter.tenant_id == tenant_id)
    if active_only:
        query = query.where(CostCenter.is_active.is_(True))
    return list((await session.execute(query.order_by(CostCenter.code))).scalars().all())


async def ensure_cost_center(session: AsyncSession, tenant: Tenant, *, code: str, name: str, name_ar: str,
                             plant_id: str | None = None, description: str = "",
                             created_by: str | None = None) -> CostCenter:
    existing = (await session.execute(
        select(CostCenter).where(CostCenter.tenant_id == tenant.id, CostCenter.code == code)
    )).scalar_one_or_none()
    if existing:
        return existing
    center = CostCenter(tenant_id=tenant.id, code=code, name=name, name_ar=name_ar, plant_id=plant_id,
                        is_active=True, description=description[:2000], created_by=created_by)
    session.add(center)
    await session.flush()
    return center


async def create_cost_center(session: AsyncSession, tenant: Tenant, *, code: str, name: str, name_ar: str = "",
                             plant_id: str | None = None, description: str = "",
                             created_by: str | None = None) -> CostCenter:
    code = code.strip()[:20]
    if not code or not name.strip():
        raise AccountingError("A cost centre needs a code and a name.", code="invalid_cost_center")
    existing = (await session.execute(
        select(CostCenter).where(CostCenter.tenant_id == tenant.id, CostCenter.code == code)
    )).scalar_one_or_none()
    if existing:
        raise AccountingError(f"Cost centre {code} already exists.", code="duplicate_cost_center")
    return await ensure_cost_center(session, tenant, code=code, name=name.strip()[:160],
                                    name_ar=name_ar.strip()[:160], plant_id=plant_id,
                                    description=description, created_by=created_by)


async def update_cost_center(session: AsyncSession, center: CostCenter, *, name: str | None = None,
                             name_ar: str | None = None, is_active: bool | None = None,
                             description: str | None = None, manager_id: str | None = None) -> CostCenter:
    if name is not None:
        center.name = name.strip()[:160]
    if name_ar is not None:
        center.name_ar = name_ar.strip()[:160]
    if description is not None:
        center.description = description[:2000]
    if manager_id is not None:
        center.manager_id = manager_id
    if is_active is not None:
        center.is_active = is_active
    await session.flush()
    return center


