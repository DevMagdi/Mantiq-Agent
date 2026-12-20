/**
 * Permission names used by the UI.
 *
 * They mirror `backend/app/core/rbac.py`; a typo here would silently hide a screen, so the
 * strings live in one place and are only referenced through this map.
 */
export const PERM = {
  // requisitions & sourcing
  prRead: "pr:read",
  prCreate: "pr:create",
  rfqRead: "rfq:read",
  rfqCreate: "rfq:create",
  rfqSend: "rfq:send",
  //: Requesting approval posts to /rfqs/{id}/request-approval, which requires `rfq:update` as well
  //: as `comparison:read`. A role can read the comparison and still not be allowed to start the chain.
  rfqUpdate: "rfq:update",
  supplierRead: "supplier:read",
  supplierUpdate: "supplier:update",
  comparisonRead: "comparison:read",
  //: Recording an offer a buyer took by phone is the same act as confirming the numbers a parser
  //: read, so it is the same authority: the API route requires `offer:verify`.
  offerVerify: "offer:verify",
  negotiationDraft: "negotiation:draft",
  // governance
  approvalRead: "approval:read",
  approvalDecide: "approval:decide",
  auditRead: "audit:read",
  // commitment control
  budgetRead: "budget:read",
  budgetWrite: "budget:write",
  budgetOverride: "budget:override",
  // post-award
  poRead: "po:read",
  poUpdate: "po:update",
  // The shipment status only: the warehouse moves the delivery on without the right to edit the
  // order it is delivering against.
  shipmentUpdate: "shipment:update",
  poCancel: "po:cancel",
  poExport: "po:export",
  receiptCreate: "receipt:create",
  receiptConfirm: "receipt:confirm",
  invoiceCreate: "invoice:create",
  invoiceApprove: "invoice:approve",
  paymentRecord: "payment:record",
  ledgerRead: "ledger:read",
  // accounting & analytics (phase 2)
  accountingRead: "accounting:read",
  accountingWrite: "accounting:write",
  accountingPost: "accounting:post",
  accountingReverse: "accounting:reverse",
  costRead: "cost:read",
  costWrite: "cost:write",
  auditPackageRead: "audit_package:read",
  auditPackageReview: "audit_package:review",
  // channels & voice (phase 3)
  channelRead: "channel:read",
  channelWrite: "channel:write",
  inboxRead: "inbox:read",
  inboxReply: "inbox:reply",
  assistantUse: "assistant:use",
  voiceCall: "voice:call",
  // reporting & admin
  reportRead: "report:read",
  settingsRead: "settings:read",
  settingsUpdate: "settings:update",
  adminUsers: "admin:users",
  adminRoles: "admin:roles",
  adminLimits: "admin:limits",
  adminIntegrations: "admin:integrations",
  adminApiKeys: "admin:api_keys",
  adminLlm: "admin:llm",
  adminBilling: "admin:billing",
} as const;

