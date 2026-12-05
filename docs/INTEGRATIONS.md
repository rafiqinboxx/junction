# Integration acceptance checklist

## Account-free behavior

Manual task/project/note/focus controls use Python/SQLite and work in local mode. No Oppi, n8n, CLI sign-in, API key or Google account is needed. The demo is a fictional fixture with blocked external boundaries. Arbitrary language understanding is not an offline language model.

## Codex and Google — requires your accounts

Run `tools/preflight.py`; it checks dependency presence/version without logging in or changing authentication. CLI compatibility was inherited from 0.159.0. Account-level availability, supported connector IDs, schemas and automatic write review must be tested on the target account.

1. Sign in normally using your own ChatGPT account; keep authentication in Codex’s own store.
2. Connect Gmail and Calendar in that account. Verify an actual read from the same CLI/runtime that runs Junction.
3. Start connected mode; inspect Source details and a fresh Plan my day result. Do not equate process exit success with complete source coverage.
4. Confirm deferred mail IDs and failed reads do not advance successful freshness timestamps. Gmail discovery is bounded; attachments and all-account historical coverage are not claimed.
5. If you intentionally test Calendar writes, use a private self-only non-recurring event and verify exact provider IDs/times before and after. Never run calendar-test without explicit current authorization. Recurring writes remain blocked.
6. Review local traces privately for unexpected operations; do not publish mailbox content, URLs or receipts.

Native connector permissions may exceed the operations Junction intends to use. This prototype is not an OAuth scope-isolation gateway. Mandatory provider/platform approvals are not supplied by the repository.

## Reader — requires your browser account

At port 8787, load the unpacked extension and grant optional permissions. Pair a fresh installation; do not copy keys or browser profiles. Verify one current personal chat and a visible project chat, source identity, latest rendered boundary and honest coverage labels. Test failure with the browser offline. Full history and Memory remain unsupported/partial. The current extension’s target port is fixed.

## Reminders

The standalone desktop server does not start a delivery scheduler. Delivery requires `src/server.py`, configured WhatsApp transport and the optional n8n reminders workflow. Calendar polling is about once a minute; n8n checks outgoing reminders every 15 seconds. Default automatic lead time is 30 minutes for eligible timed primary-calendar events. Delivery is not hard real time.

A timeout/5xx/missing provider acceptance remains uncertain and must not be blindly resent. Test restart, duplicate ingress, rescheduling/cancellation and provider readback on a separate account. Outside the service window, the configured exact template must be approved; otherwise the outbox blocks. This release claims no clean-account Meta delivery acceptance.

## Source privacy

Local state contains task text, notes, source excerpts and follow-up context. Connected runs additionally save private trace files under `results/`. OS file permissions are used; application-level encryption and multi-user separation are absent. Keep the service behind loopback/SSH. Do not expose the Python HTTP service directly to the public internet.
