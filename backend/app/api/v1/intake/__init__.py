"""Requirement intake and master data, one module per bounded context.

The requisition's own life (capture, clarifications, normalisation, submission) is separated from
the master data it refers to (plants, categories, taxonomy, suppliers) and from the two connectors
that feed or consume it (ERP import, supplier discovery). The router is assembled in the order the
sections appeared in the original module, so no path moved: `tests/test_api_route_table.py` pins the
whole table.

* `masters`         - plants, categories, UNSPSC taxonomy, unit conversions
* `requests`        - the requisition list and its detail
* `excel`           - Excel/CSV preview and confirm
* `capture`         - text, voice, scan and e-mail intake
* `clarifications`  - clarification answers, normalisation, submit, assignment
* `erp`             - test and import through the ERP connector
* `suppliers`       - the supplier registry, ratings, reviews, flags, certifications, import
* `discovery`       - autonomous supplier discovery and its approval queue
"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.intake import (
    capture,
    clarifications,
    discovery,
    erp,
    excel,
    masters,
    requests,
    suppliers,
)

router = APIRouter(tags=["intake"])
router.include_router(masters.router)
router.include_router(requests.router)
router.include_router(excel.router)
router.include_router(capture.router)
router.include_router(clarifications.router)
router.include_router(erp.router)
router.include_router(suppliers.router)
router.include_router(discovery.router)
