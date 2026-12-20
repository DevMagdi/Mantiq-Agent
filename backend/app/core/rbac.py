"""Single source of truth for the RBAC permission matrix (FR-AUTH-1..3).

Enforced in one dependency layer (`require`) and mirrored in the UI. The matrix is
materialised into `role` / `role_permission` by migration 0012 and re-syncable at runtime.
"""
from __future__ import annotations

from dataclasses import dataclass

# Role codes are stable API values (never translated).
ROLES: dict[str, dict[str, str]] = {
    "superadmin": {"name": "Platform SuperAdmin", "name_ar": "مدير المنصة"},
    # The administrator sits above every layer: full permission, approvals included, so a chain never
    # stalls waiting for a second person.
    "admin": {"name": "Administrator", "name_ar": "مدير النظام"},
    "procurement_manager": {"name": "Procurement Manager", "name_ar": "مدير المشتريات"},
    # Buying and requesting are one job here: the person who raises the need is the person who buys
    # it. One role, one screen.
    "buyer": {"name": "Buyer / Requester", "name_ar": "المشتري / طالب الشراء"},
    "finance_approver": {"name": "Finance Approver", "name_ar": "معتمد مالي"},
    "warehouse": {"name": "Warehouse / Stores", "name_ar": "أمين المخزن"},
    # The books and the audit gate are one job too: the controller posts, reconciles and reviews the
    # evidence for the same transactions.
    "controller": {"name": "Financial Controller & Internal Audit",
                   "name_ar": "مدير الحسابات والمراجعة الداخلية"},
}

ALL_PERMISSIONS: dict[str, str] = {
    "pr:read": "View purchase requests",
    "pr:create": "Create purchase requests",
    "pr:update": "Edit purchase requests",
    "pr:verify": "Confirm extracted / normalized request data",
    "rfq:read": "View RFQs",
    "rfq:create": "Create RFQs",
    "rfq:update": "Edit RFQs",
    "rfq:send": "Send RFQs to suppliers",
    "rfq:cancel": "Cancel RFQs",
    "supplier:read": "View suppliers",
    "supplier:create": "Create suppliers",
    "supplier:update": "Edit suppliers",
    "supplier:import": "Import supplier lists",
    "supplier:discovery": "Run autonomous supplier discovery",
    "supplier:approve": "Approve discovered suppliers / override blocks",
    "offer:read": "View offers",
    "offer:verify": "Verify extracted offer fields",
    "negotiation:read": "View negotiation threads",
    "negotiation:policy": "Configure negotiation policy",
    "negotiation:draft": "Draft negotiation messages",
    "negotiation:send": "Send negotiation messages",
    "negotiation:auto": "Enable semi-auto / auto negotiation",
    "comparison:read": "View comparison and recommendations",
    "approval:read": "View approval inbox",
    "approval:decide": "Approve / reject / split award",
    "approval:delegate": "Delegate approvals",
    "po:update": "Move a purchase order through delivery and close it",
    #: Shipment status only. The warehouse keeps the delivery moving without gaining the right to
    #: edit the order it is delivering against: `po:update` also covers closing the order and its
    #: own fields, which is not the storekeeper's job.
    "shipment:update": "Mark a shipment as shipped and keep its shipment status current",
    "po:cancel": "Cancel an issued purchase order (the authority that approved the award, or above)",
    "po:export": "Export / push purchase orders",
    "po:read": "View purchase orders, receipts and invoices",
    #: The money on a purchase order. Separate from `cost:read` on purpose: that one belongs to the
    #: accounting module and is stripped from every caller when the module is switched off, so
    #: gating the order's amount on it hid the figures from the manager and the approvers on every
    #: pilot deployment. Who may see money is a permission decision, not a side effect of a module.
    "po:amounts": "See the amount, unit price and line total on purchase orders",
    "receipt:create": "Record the physical goods receipt at the warehouse",
    "receipt:confirm": "Confirm received items match the original need",
    "invoice:create": "Record a supplier invoice against a purchase order",
    "invoice:approve": "Approve a three-way matched invoice for payment",
    "eta:file_as_issuer": ("Declare this tenant the issuer of an ETA document built from a supplier "
                           "invoice, with a recorded justification"),
    "payment:record": "Record a payment that was executed outside the platform",
    "ledger:read": "View supplier balances and the payment ledger",
    "accounting:read": "View the chart of accounts, journal entries and accounting reports",
    "accounting:write": "Draft journal entries and cost allocations (no posting)",
    "accounting:post": "Post a balanced journal entry to the ledger",
    "accounting:reverse": "Reverse a posted journal entry",
    "budget:read": "View spending envelopes, their derived state and the ledger",
    "budget:write": "Create and maintain spending envelopes",
    "budget:override": "Grant a document permission to exceed a budget cap, with a reason",
    "cost:read": "View cost centre and product cost reports",
    "cost:write": "Maintain cost centres and analytical dimensions",
    "audit_package:read": "View the auditor document package for a purchase order",
    "audit_package:review": "Record the auditor's review decision on a document package",
    "report:read": "View analytics and reports",
    "comment:create": "Comment and mention colleagues",
    "channel:read": "View channel preferences and communication status",
    "channel:write": "Set supplier channel preferences and RFQ channel overrides",
    "inbox:read": "Read the unified conversation inbox",
    "inbox:reply": "Reply to a supplier from the unified inbox",
    "assistant:use": "Ask the internal voice assistant (read-only, RBAC-scoped)",
    "voice:call": "Start an outbound AI voice call to a supplier",
    "audit:read": "View audit trail and agent activity",
    "admin:users": "Manage users",
    "admin:roles": "Manage roles and permissions",
    "admin:limits": "Manage approval limits",
    "admin:templates": "Manage message templates",
    "admin:integrations": "Manage integrations",
    "admin:api_keys": "Manage API keys",
    "admin:billing": "Manage subscription and billing",
    "admin:llm": "Configure the LLM provider",
    "settings:read": "View tenant settings",
    "settings:update": "Update tenant settings",
    "platform:tenants": "Operate all tenants (vendor only)",
    "platform:impersonate": "Impersonate tenant users (audited, time-boxed)",
}

#: What the merged buyer / requester holds: the need, its status, and the delivery he signs for.
#: Deliberately absent: `supplier:read`, `offer:read`, `comparison:read`, `cost:read` and
#: `ledger:read`. Who we buy from, and for how much, is not this role's business — and the API is
#: what enforces that, not the screen.
BUYER_REQUESTER = {
    "pr:read", "pr:create", "pr:update", "pr:verify", "po:read", "receipt:confirm",
    "comment:create", "settings:read",
    # The assistant answers "where is my request?" without exposing anything else.
    "assistant:use",
}

#: Permissions that only exist to drive the (optional) accounting module. When the deployment switch
#: `ACCOUNTING_ENABLED` is off they are stripped from every caller's effective set, so no menu, button
#: or API response can depend on them — without touching the RBAC matrix itself.
ACCOUNTING_PERMISSIONS: frozenset[str] = frozenset({
    "accounting:read", "accounting:write", "accounting:post", "accounting:reverse",
    "cost:read", "cost:write", "ledger:read", "audit_package:read", "audit_package:review",
})


def visible_permissions(permissions: set[str] | frozenset[str]) -> set[str]:
    """Drop the accounting permissions when the module is switched off for this deployment."""
    from app.core.config import settings

    if settings.accounting_enabled:
        return set(permissions)
    return {p for p in permissions if p not in ACCOUNTING_PERMISSIONS}


ROLE_PERMISSIONS: dict[str, set[str]] = {
    "superadmin": set(ALL_PERMISSIONS),
    # Everything the tenant has, approvals included: the administrator can act on any document, so no
    # process waits on a second approver. Only the platform operator permissions stay out.
    "admin": set(ALL_PERMISSIONS) - {"platform:tenants", "platform:impersonate"},
    "procurement_manager": {
        "pr:read", "pr:create", "pr:update", "pr:verify", "rfq:read", "rfq:create", "rfq:update",
        "rfq:send", "rfq:cancel", "supplier:read", "supplier:create", "supplier:update",
        "supplier:import", "supplier:discovery", "supplier:approve", "offer:read", "offer:verify",
        "negotiation:read", "negotiation:policy", "negotiation:draft", "negotiation:send",
        "negotiation:auto", "comparison:read", "approval:read", "approval:decide",
        "approval:delegate", "po:update", "shipment:update", "po:cancel", "po:read",
        "po:export", "po:amounts",
        "receipt:create", "receipt:confirm", "invoice:create", "invoice:approve", "ledger:read",
        "budget:read", "budget:write", "budget:override",
        "accounting:read", "accounting:write", "cost:read", "cost:write", "audit_package:read",
        "report:read", "comment:create", "audit:read", "admin:templates", "settings:read",
        "channel:read", "channel:write", "inbox:read", "inbox:reply", "assistant:use", "voice:call",
    },
    # The buyer is the requester: he raises the need, follows it and signs for the delivery. He does
    # not see suppliers, offers, comparisons or prices.
    "buyer": BUYER_REQUESTER,
    "finance_approver": {
        "pr:read", "rfq:read", "offer:read", "comparison:read", "approval:read", "approval:decide",
        "approval:delegate", "po:read", "po:amounts", "po:cancel", "supplier:read", "invoice:create", "invoice:approve",
        "payment:record", "ledger:read", "accounting:read", "accounting:write", "cost:read",
        "budget:read", "audit_package:read", "report:read", "comment:create", "audit:read",
        "settings:read", "assistant:use",
    },
    # The books and the audit gate in one role: drafts, posts, reverses, records payments and reviews
    # the document package. No supplier directory, and never the authority to award a purchase.
    "controller": {
        "pr:read", "rfq:read", "po:read", "po:amounts", "po:cancel", "invoice:create", "invoice:approve",
        "payment:record", "ledger:read", "accounting:read", "accounting:write", "accounting:post",
        "accounting:reverse", "budget:read", "budget:write", "budget:override",
        "cost:read", "cost:write", "audit_package:read", "audit_package:review",
        "approval:read", "approval:decide",
        "report:read", "comment:create", "audit:read", "settings:read", "assistant:use",
        "inbox:read", "channel:read",
    },
    # Receiving is the whole job: what arrived, in what condition, against which order. No prices, no
    # supplier directory, no spend report.
    "warehouse": {
        "po:read", "shipment:update", "receipt:create", "comment:create", "settings:read",
        "assistant:use",
    },
}


def permissions_for(roles: list[str] | tuple[str, ...], is_superadmin: bool = False) -> set[str]:
    perms: set[str] = set()
    if is_superadmin:
        perms |= ROLE_PERMISSIONS["superadmin"]
    for role in roles or []:
        perms |= ROLE_PERMISSIONS.get(role, set())
    return perms


def has_permission(roles: list[str] | tuple[str, ...], permission: str, is_superadmin: bool = False) -> bool:
    return permission in permissions_for(roles, is_superadmin)


@dataclass(frozen=True)
class RoleDef:
    code: str
    name: str
    name_ar: str


def role_definitions() -> list[RoleDef]:
    return [RoleDef(code=c, name=v["name"], name_ar=v["name_ar"]) for c, v in ROLES.items()]
