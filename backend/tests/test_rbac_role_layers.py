"""The role layers, as the API enforces them.

Mo's model, in one place: the buyer is the requester, the controller also holds the audit gate, and
the warehouse receives goods without ever seeing who we buy from or for how much. The administrator
sits above every layer with approval authority of its own, so a chain never waits for a second
person.

These are assertions about the matrix itself; `test_rbac_matrix_is_enforced.py` proves the matrix is
what the routes check, and `test_role_data_boundaries.py` proves the API withholds the data.
"""
from __future__ import annotations

from app.core import rbac

#: Roles that must never hold the supplier directory or a supplier's price.
NO_SUPPLIER_DIRECTORY = ("buyer", "warehouse", "controller")


def test_the_retired_roles_are_gone():
    assert "requester" not in rbac.ROLES, "the requester is the buyer: one role, one screen"
    assert "auditor" not in rbac.ROLES, "the auditor is the controller: one role, one screen"
    assert not ({"requester", "auditor"} & set(rbac.ROLE_PERMISSIONS))


def test_buyer_is_the_requester():
    buyer = rbac.permissions_for(["buyer"])
    # He raises the need and follows it.
    assert {"pr:read", "pr:create", "pr:update", "po:read"} <= buyer
    # And he signs for what the warehouse physically received.
    assert "receipt:confirm" in buyer
    # He does not source: no supplier, no offer, no comparison, no negotiation.
    for permission in ("supplier:read", "offer:read", "comparison:read",
                       "negotiation:read", "negotiation:send", "cost:read", "ledger:read",
                       # The RFQ detail names the invited suppliers and their offers.
                       "rfq:read"):
        assert permission not in buyer, f"the buyer / requester must not hold {permission}"


def test_controller_holds_the_books_and_the_audit_gate():
    controller = rbac.permissions_for(["controller"])
    assert {"accounting:post", "accounting:reverse", "payment:record", "ledger:read",
            "audit_package:read", "audit_package:review"} <= controller
    # The audit gate came with the merged role.
    assert "approval:decide" in controller


def test_warehouse_receives_without_money_or_suppliers():
    warehouse = rbac.permissions_for(["warehouse"])
    assert {"po:read", "receipt:create"} <= warehouse
    for permission in ("supplier:read", "cost:read", "ledger:read", "report:read",
                       "invoice:approve", "payment:record", "budget:read"):
        assert permission not in warehouse, f"the warehouse keeper must not hold {permission}"


def test_no_role_below_procurement_sees_the_supplier_directory():
    for role in NO_SUPPLIER_DIRECTORY:
        assert "supplier:read" not in rbac.permissions_for([role]), role


def test_the_administrator_approves_everything():
    admin = rbac.permissions_for(["admin"])
    assert {"approval:read", "approval:decide", "approval:delegate"} <= admin
    assert {"invoice:approve", "payment:record", "budget:override", "po:cancel"} <= admin
    # Everything a tenant can do, minus the platform operator's own permissions.
    assert admin == set(rbac.ALL_PERMISSIONS) - {"platform:tenants", "platform:impersonate"}


async def test_the_layers_are_ordered(manager):
    """Each layer sees at least what the layer below it sees, and no more of the supplier record."""
    manager = rbac.permissions_for(["procurement_manager"])
    buyer = rbac.permissions_for(["buyer"])
    warehouse = rbac.permissions_for(["warehouse"])
    assert "supplier:read" in manager and "cost:read" in manager
    for role in (buyer, warehouse):
        assert "supplier:read" not in role and "cost:read" not in role
    # Everything the warehouse may do, the buyer may do too - except the two acts that happen at the
    # door: recording the goods receipt, and saying the shipment left. Both are the warehouse's own,
    # and neither widens what it may do to the order itself.
    assert warehouse - buyer == {"receipt:create", "shipment:update"}
