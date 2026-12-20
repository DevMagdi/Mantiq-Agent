"""Admin, analytics, audit, notifications, billing, platform and public endpoints.

One package per bounded context instead of one 977-line module. The router is assembled here, in the
order the sections appeared in the original file, so no path moved and no path can start matching a
different route: `tests/test_api_route_table.py` pins the whole table.

* `analytics`   - dashboard, KPIs, spend, trends, forecast, savings, workbook export
* `audit`       - the append-only audit trail, its chain verification, and the agent activity feed
* `notifications` - the notification centre and comments
* `settings`    - tenant settings, API keys, integrations, the per-tenant LLM provider
* `billing`     - usage metering, plans and invoices
* `retention`   - retention policies and data-erasure requests
* `platform`    - the vendor SuperAdmin's cross-tenant operations
* `meta`        - capabilities, onboarding and the public configuration surface
* `public`      - the no-login supplier form and portal
"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.admin import (
    analytics,
    audit,
    billing,
    meta,
    notifications,
    platform,
    public,
    retention,
    settings,
)

router = APIRouter(tags=["admin"])
router.include_router(analytics.router)
router.include_router(audit.router)
router.include_router(notifications.router)
router.include_router(settings.router)
router.include_router(billing.router)
router.include_router(retention.router)
router.include_router(platform.router)
router.include_router(meta.router)
router.include_router(public.router)
