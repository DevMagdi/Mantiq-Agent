"""Every role against every screen and every consequential action.

The grid below is written out by hand on purpose. A table derived from the matrix would agree with
whatever the matrix said; this one fails the moment a role gains a screen or an action nobody
decided to give it.

`Y` means the role holds the permission that route is guarded by (see `App.tsx` for the route, and
`app/api/v1/*.py` for the `require(...)` on the endpoint). `N` means the screen must not render and
the endpoint must answer 403.
"""
from __future__ import annotations

import pytest

from app.core import rbac

SCREEN_PERMISSION = {
    "dashboard": "report:read",
    "requests": "pr:read",
    "rfqs": "rfq:read",
    "approvals": "approval:read",
    "budgets": "budget:read",
    "purchase-orders": "po:read",
    "suppliers": "supplier:read",
    "accounting": "accounting:read",
    "analytics": "report:read",
    "audit": "audit:read",
    "activity": "audit:read",
    "inbox": "inbox:read",
    "admin": "admin:users",
}

#: role -> screen -> Y/N
GRID: dict[str, dict[str, str]] = {
    "admin": {screen: "Y" for screen in SCREEN_PERMISSION},
    "procurement_manager": {
        "dashboard": "Y", "requests": "Y", "rfqs": "Y", "approvals": "Y", "budgets": "Y",
        "purchase-orders": "Y", "suppliers": "Y", "accounting": "Y", "analytics": "Y",
        "audit": "Y", "activity": "Y", "inbox": "Y", "admin": "N",
    },
    "buyer": {
        "dashboard": "N", "requests": "Y", "rfqs": "N", "approvals": "N", "budgets": "N",
        "purchase-orders": "Y", "suppliers": "N", "accounting": "N", "analytics": "N",
        "audit": "N", "activity": "N", "inbox": "N", "admin": "N",
    },
    "finance_approver": {
        "dashboard": "Y", "requests": "Y", "rfqs": "Y", "approvals": "Y", "budgets": "Y",
        "purchase-orders": "Y", "suppliers": "Y", "accounting": "Y", "analytics": "Y",
        "audit": "Y", "activity": "Y", "inbox": "N", "admin": "N",
    },
    "warehouse": {
        "dashboard": "N", "requests": "N", "rfqs": "N", "approvals": "N", "budgets": "N",
        "purchase-orders": "Y", "suppliers": "N", "accounting": "N", "analytics": "N",
        "audit": "N", "activity": "N", "inbox": "N", "admin": "N",
    },
    "controller": {
        "dashboard": "Y", "requests": "Y", "rfqs": "Y", "approvals": "Y", "budgets": "Y",
        "purchase-orders": "Y", "suppliers": "N", "accounting": "Y", "analytics": "Y",
        "audit": "Y", "activity": "Y", "inbox": "Y", "admin": "N",
    },
}

#: action -> the roles that may perform it. Everything else must be refused by the API.
ACTIONS = {
    "approve a step": ("admin", "procurement_manager", "finance_approver", "controller"),
    "record a goods receipt": ("admin", "procurement_manager", "warehouse"),
    "confirm what arrived": ("admin", "procurement_manager", "buyer"),
    "post a journal entry": ("admin", "controller"),
    "record a payment": ("admin", "finance_approver", "controller"),
    "see the supplier directory": ("admin", "procurement_manager", "finance_approver"),
    "see what a purchase order costs": ("admin", "procurement_manager", "finance_approver", "controller"),
    "award an RFQ": ("admin", "procurement_manager"),
    "manage users": ("admin",),
}
ACTION_PERMISSION = {
    "approve a step": "approval:decide",
    "record a goods receipt": "receipt:create",
    "confirm what arrived": "receipt:confirm",
    "post a journal entry": "accounting:post",
    "record a payment": "payment:record",
    "see the supplier directory": "supplier:read",
    "see what a purchase order costs": "cost:read",
    "award an RFQ": "rfq:update",
    "manage users": "admin:users",
}

ALL_ROLES = sorted(GRID)


@pytest.mark.parametrize("role", ALL_ROLES)
def test_every_screen_cell(role: str):
    held = rbac.permissions_for([role])
    for screen, expected in GRID[role].items():
        permission = SCREEN_PERMISSION[screen]
        actual = "Y" if permission in held else "N"
        assert actual == expected, f"{role} / {screen}: expected {expected}, matrix says {actual}"


@pytest.mark.parametrize("action", sorted(ACTIONS))
def test_every_action_cell(action: str):
    permission = ACTION_PERMISSION[action]
    allowed = set(ACTIONS[action])
    for role in ALL_ROLES:
        holds = permission in rbac.permissions_for([role])
        assert holds == (role in allowed), (
            f"{role} / {action}: {'holds' if holds else 'lacks'} {permission}, "
            f"the decision is {'allowed' if role in allowed else 'refused'}"
        )


def test_every_role_in_the_grid_exists():
    assert set(GRID) == set(rbac.ROLES) - {"superadmin"}, "a role was added or removed without a grid"


def test_every_screen_permission_exists():
    for permission in SCREEN_PERMISSION.values():
        assert permission in rbac.ALL_PERMISSIONS, permission
