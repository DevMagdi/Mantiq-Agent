"""The one tenant-scoped lookup every RFQ route shares.

`_tenant_rfq` was written once in a 1,235-line module that held five different jobs. The split gives
each job its own file; the lookup they all need lives here so none of them imports another.
"""
from __future__ import annotations

from app.api.deps import Context, tenant_row
from app.db.models.entities import RFQ


async def _tenant_rfq(ctx: Context, rfq_id: str) -> RFQ:
    return await tenant_row(ctx.session, RFQ, rfq_id, tenant_id=ctx.tenant_id,
                            message="RFQ not found.")
