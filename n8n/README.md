# Optional standalone n8n workflows

These inactive imports are generated locally from reviewed source builders. They contain no original n8n exports, account credentials, shared Oppi tables, pinned payloads or execution history. Basic Junction does not require them or Oppi.

| Import | Purpose | Setup after import |
| --- | --- | --- |
| `inbound.json` | Native WhatsApp trigger → normalize message/receipt → authenticated backend `/route` | Your trigger credential and backend Header Auth credential |
| `replies.json` | 15-second timer → claim → send → record provider outcome | Your WhatsApp API and backend credentials |
| `reminders.json` | 15-second timer → claim → template approval gate if needed → final recheck/send → record outcome | Credentials plus your WABA ID in Read reminder approval |

## Requirements and configuration

1. Use your own n8n instance and dedicated Meta app/WhatsApp number. Follow the official [WhatsApp trigger](https://docs.n8n.io/integrations/builtin/trigger-nodes/n8n-nodes-base.whatsapptrigger/) and [credential setup](https://docs.n8n.io/integrations/builtin/credentials/whatsapp/) instructions. WhatsApp allows a single webhook per app; do not test against another live installation’s app.
2. Start Junction’s optional combined backend using the VPS guide and your private settings. Set `default_handler:"junction"`, `oppi_enabled:false`, your allowed sender and phone/business/app identifiers. Set `reminders_enabled:true` if using that import. The application’s existing allowlist remains single-owner.
3. Place n8n on the restricted `junction-private` Docker network, or replace `http://junction:8789` with an equivalent private backend address reachable from n8n. Do not publish transport to the internet.
4. Create an n8n **Header Auth** credential named as you choose, header `X-Junction-Service-Token`, value equal to the newly generated private backend token. Assign it to every backend HTTP node.
5. Assign your own WhatsApp API credential to send/template nodes and your own trigger credential to the inbound node. Replace every `REPLACE_*` reference using n8n’s credential selectors. Replace `REPLACE_WABA_ID` in Read reminder approval. Do not paste access tokens into node JSON.
6. Configure the native trigger’s messages subscription and your normal n8n TLS webhook. Ensure both messages and delivery statuses reach the backend. Recheck the imported node parameters against your installed n8n version before activation.
7. Keep workflows inactive until configuration has been reviewed. Enable inbound first, then replies and (optionally) reminders. One backend must own the dataset; avoid parallel timers/duplicate senders.

The standalone backend tracks inbound activity in its own `wa_sessions`; no shared Oppi activity table is used. Plain text, including `status`, stays in Junction when `oppi_enabled:false`. The original shared-router builders are retained under `deploy/whatsapp` for compatibility tests, but should not be run as an installer. Their placeholder table IDs deliberately cannot point to the original installation.

## Templates and send safety

In-window replies use ordinary text. For reminders outside the service window, create your own approved `junction_reminder_v1`, language `en_US`, with this exact body (the three variables are text, scheduled time and reason):

```text
*Junction 🧭*

*Reminder*
{{1}}

Scheduled: {{2}}
{{3}}

Reply to manage this reminder.
```

The reminder sender checks actual approval and exact body, then asks the backend to recheck the schedule and grant its single-use permit. Unapproved templates block delivery. Provider sends have automatic transport retries disabled. Timeouts, 5xx or missing acceptance IDs stay uncertain for review; do not blindly resend them. Meta determines template eligibility/category and may reject submissions.

The imports default to not retaining n8n execution payloads. Configure operational monitoring/retention privately as needed. The backend still persists its private delivery state in SQLite.

## Verification still required on your account

This release verifies JSON shape, connections, inactive state, placeholder references, absence of shared tables, executable normalization code and send-retry behavior. It does **not** claim clean n8n import/activation or Meta delivery success.

On a dedicated test account, verify incoming text, a deterministic local action, a quoted follow-up, duplicate ingress, sent/delivered receipts, uncertain outcomes and restart persistence. Verify an explicit reminder inside the service window, then a real approved-template reminder outside it. Test event cancellation/rescheduling without sending a stale alert. Connector-backed language/Calendar actions additionally require that account’s Codex/Google setup.

Regenerate imports with `python3 -B n8n/build.py`. Stable synthetic IDs make generated changes reviewable. No API key or network access is used by that command.
