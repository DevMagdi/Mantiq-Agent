"""the fabricated provider ids stop reading as delivered

Revision ID: 0044_honest_delivery_backfill
Revises: 0043_eta_profile
Create Date: 2026-12-18 00:00:00

Until now the fake email adapter answered `ok=True` and the RFQ path recorded every invitation as
sent, with a provider id the adapter invented. Those rows are not evidence of anything, and no receipt
can ever correct them because the id matches nothing.

WHERE THE SHAPES COME FROM. The list below was taken from the code that wrote them, not from the
symptom: `app.adapters.base.fake_id(prefix, *parts)` returns `f"{prefix}_{sha256(parts)[:16]}"`, and at
`0044`'s parent the outbound call sites are `email` (adapters/email.py:26), `smtp`
(adapters/email.py:109, the fallback when a message had no `Message-ID`), and `wa`/`wat`/`wad`/`wai`
(adapters/whatsapp.py:113-133 for text, template, document and interactive). `FakeSmsProvider` invents
`SM{seq:06d}` (adapters/twilio.py:341). The inbound prefixes (`in`, `wain`, `media`) are deliberately
absent: they belong to received messages, which this migration does not touch. The `call`/`rec`
prefixes belong to voice calls, which live on `voice_call` and not on a message row. A grep for
`fake_id(` and for `provider_message_id=` across `app/adapters` at this revision is the whole audit;
if a provider is ever added, its fake belongs in this list before it can reach a demo.

WHAT IT DOES. The message becomes `not_sent` / `not_configured` with its `sent_at` and the invented id
cleared, the channel events that announced those messages become `not_sent`, and an invitation whose
only outbound messages were those rows loses its `sent_at`, so the RFQ board and the channel panel stop
showing a green tick for a message nobody received. A message with a real id is untouched, and so is a
row a real transport rejected (`failed`), which is a fact rather than a claim.

WHY THE TRAIL IS REWRITTEN RATHER THAN PRESERVED. A thread's event log said `sent` for these messages
too. The claim was fabricated by the fake transport, not observed, so keeping it would leave the same
lie in a different table; and appending a correction beside it would leave two rows saying opposite
things about one message, which is worse for a reader than one row saying the true thing. Nobody acted
on the original row, so nothing downstream depends on it staying.

TWO LIMITS A READER SHOULD KNOW, stated rather than hidden.

*Row-level security.* `channel_message` and `channel_event` are FORCE ROW LEVEL SECURITY and these
UPDATEs carry no tenant binding, so they take effect only when the migrating role bypasses the policies
— in the demo the migrate service runs as the bootstrap superuser, so they apply. A deployment that
migrated as a least-privilege owner would update nothing and still report success, which is a silent
no-op. Migration `0039_supplier_sanctions_not_configured` has exactly the same shape, so this is the
repo's convention rather than something new here. The robust version is a loop over `tenant` that sets
`app.tenant_id` (or `SET LOCAL ROLE`) per tenant before each statement; it is not done here because
nothing in this chain does it yet, and doing it in one migration only would hide the gap in the others.

*The last green tick.* An invitation with a `sent_at` and no outbound message rows keeps it: the
invitation statement requires an outbound row to exist, and `services/channels.py` still falls back to
`invitation.sent_at`. That only happens when the message rows were deleted or the invitation was
stamped without one, so a carried-forward database can still show Sent for a message that has no row
behind it. Correcting that means deciding what a stamped invitation without a message means, which is a
product question rather than a backfill.

The demo checklist already names a fresh seed as a required step; this exists for a database carried
forward instead of reseeded, so the correction is a migration rather than a hope.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044_honest_delivery_backfill"
down_revision: str | None = "0043_eta_profile"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: `fake_id` prefixes on outbound messages, from the call sites listed in the docstring. A real id never
#: has this shape: a mail id is `<...@domain>` and Meta's start `wamid.`, neither of which contains
#: `<prefix>_`.
FAKE_PREFIXES = ("email", "smtp", "wa", "wat", "wad", "wai")

#: Clear the claim on every message a fake adapter stamped. `provider_message_id` is emptied too:
#: keeping it would leave an id in the record that no provider ever issued.
MESSAGE_SQL = """
UPDATE channel_message
   SET status = 'not_sent',
       delivery_status = 'not_configured',
       sent_at = NULL,
       provider_message_id = ''
 WHERE provider_message_id LIKE '{prefix}!_%' ESCAPE '!'
"""

#: The event rows that announced those messages said `sent` as well. They are rewritten before the
#: message loses the id they are keyed on, and they are corrected rather than annotated: see the
#: docstring for why one true row beats two contradictory ones.
EVENT_SQL = """
UPDATE channel_event
   SET kind = 'not_sent'
 WHERE kind IN ('sent', 'failed')
   AND message_id IN (SELECT id FROM channel_message
                       WHERE provider_message_id LIKE '{prefix}!_%' ESCAPE '!')
"""

#: `FakeSmsProvider`'s invented id: SM followed by six digits, which no carrier uses.
SMS_SQL = """
UPDATE channel_message
   SET status = 'not_sent',
       delivery_status = 'not_configured',
       sent_at = NULL,
       provider_message_id = ''
 WHERE channel = 'sms'
   AND provider_message_id LIKE 'SM%'
   AND length(provider_message_id) = 8
"""

EVENT_SMS_SQL = """
UPDATE channel_event
   SET kind = 'not_sent'
 WHERE kind IN ('sent', 'failed')
   AND message_id IN (SELECT id FROM channel_message
                       WHERE channel = 'sms'
                         AND provider_message_id LIKE 'SM%'
                         AND length(provider_message_id) = 8)
"""

#: An invitation that has outbound messages, none of which a transport accepted, was never sent.
INVITATION_SQL = """
UPDATE rfq_supplier
   SET sent_at = NULL
 WHERE sent_at IS NOT NULL
   AND EXISTS (SELECT 1 FROM channel_message m
                WHERE m.rfq_id = rfq_supplier.rfq_id
                  AND m.supplier_id = rfq_supplier.supplier_id
                  AND m.direction = 'outbound')
   AND NOT EXISTS (SELECT 1 FROM channel_message m
                    WHERE m.rfq_id = rfq_supplier.rfq_id
                      AND m.supplier_id = rfq_supplier.supplier_id
                      AND m.direction = 'outbound'
                      AND m.delivery_status IN ('sent', 'delivered', 'read'))
"""


def statements() -> list[sa.TextClause]:
    """The statements `upgrade()` runs, in order, so a test can run exactly the same SQL."""
    # The event rows are keyed on the message id, so they are corrected before the message update
    # clears the id the pattern matches on.
    out: list[sa.TextClause] = []
    for prefix in FAKE_PREFIXES:
        out.append(sa.text(EVENT_SQL.format(prefix=prefix)))
        out.append(sa.text(MESSAGE_SQL.format(prefix=prefix)))
    out.extend([sa.text(EVENT_SMS_SQL), sa.text(SMS_SQL), sa.text(INVITATION_SQL)])
    return out


def upgrade() -> None:
    bind = op.get_bind()
    for statement in statements():
        bind.execute(statement)


def downgrade() -> None:
    # The old state cannot be restored: the invented ids and the timestamps are gone on purpose, and
    # putting them back would restore a claim with no message behind it.
    pass
