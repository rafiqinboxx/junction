# Release verification — 5 December 2026

The release was copied into a newly created directory whose path contains spaces. Verification used a fresh empty HOME, an explicit dependency PATH without Codex, and no authentication or provider credentials. Raw test logs and working databases are not part of this distribution.

## Source regression

| Check | Result |
| --- | --- |
| Python regression suite | **524 passed**, no skipped tests in the complete run |
| JavaScript/UI/reader/workflow suite | **73 passed**, zero failed/skipped |
| Python syntax | All selected Python files parsed |
| Static source/privacy selection | Passed; no flagged secret pattern, non-example email, private home path or excluded artifact type |
| Standalone n8n imports | Valid JSON/connections, reproducible generated definitions, placeholder credentials, inactive imports, no shared data tables, sender retry restrictions |
| n8n JavaScript | Code nodes compile; native/raw Meta envelopes and delivery receipts normalize correctly in isolated tests |

Runtime used for these checks: macOS, Python **3.9.6**, SQLite **3.51.0**, Node **24.22.3**. Python 3.9 is the minimum stated runtime. Linux/Docker configuration uses Node 22 but was not built/executed here. JavaScript tests include VM/fixture checks; they are not 73 full browser scenarios.

## Local setup from a fresh directory

The exact README foreground commands for local mode, example profile and fictional demo were also run successfully from that fresh directory on port 8798, without Codex or connected accounts. The launcher creates its own missing parent directories. The acceptance checker exercises:

- New empty local workspace and the current HTML/JS/CSS, approved favicon/icon and three font weights.
- Manual project/task/note creation and local focus start/pause/extend.
- Request-ID retry deduplication for focus extension.
- Process restart with the same disposable storage; tasks, notes and extended duration persist.
- Fictional demo: Avery, five fictional tasks, a simulated suggestion and a simulated event.
- Disabled reader bootstrap/pairing and an external-action request that produces no provider write/receipt.
- Process-wide guard rejection of direct outbound sockets and subprocess launch.

The test runner starts only release-copy subprocesses and temporary HTTP ports/storage, then shuts them down. No existing local server, VPS service, database, account configuration or n8n workflow is updated.

## Browser observation

A new Edge tab at a separate demo port rendered the fictional Overview, Avery greeting, five tasks, two projects, active focus controls, simulated event and visible external-actions-disabled notice. The browser loaded the three licensed TTF weights and approved icons from that server.

Further interaction/visual inspection was interrupted by concurrent browser activity and a computer-use timeout. The verification tab and temporary demo server were closed. No screenshot is distributed and full visual/responsive/accessibility acceptance is **not claimed**. The final simulated-suggestion fixture was subsequently checked through HTTP and the application projection; it was not re-observed in Edge.

## Privacy and licensing checks

- Selected source, prompts, tests, examples and assets were screened for known original owner/infrastructure identifiers, account IDs, addresses, private URLs, long identifiers and secret-like values. No known original private identifiers remain in the selected tree. Identifying fixtures were replaced consistently with fictional values.
- No existing database, private report, execution record, recovery archive, credential, browser profile or paired key is distributed. Synthetic fixtures and credential placeholders are intentional. The static scanner is a review aid, not proof against every possible secret format.
- Original selected workspace files retained their pre-assembly SHA-256 values; no installation/deployment command was run against the existing installation.
- Approved supplied logo assets retain their original bytes and checksums.
- Font metadata identifies Adobe Source Sans 3 at weights 400/500/600. Full bundled OFL text matches upstream after whitespace normalization. Font binaries were not modified. See `FONT_AUDIT.json` and `THIRD_PARTY_NOTICES.md`.
- Restricted OpenAI Sans WOFF2 assets are absent. The owner adopted the project MIT license on 6 December 2026 with attribution to Syed Rafiq Ahmed, separate from the fonts’ OFL license.

## Integrations requiring clean-account verification

| Integration | What this release establishes | Still required |
| --- | --- | --- |
| Codex / model Talk | Source and fixture contracts retained; core works without it | Own sign-in, CLI flags/app-server compatibility, account access and actual interpretation |
| Gmail | Coverage/pagination/deferred-ID regression checks | Own connector availability, actual read, freshness and grounded suggestion |
| Calendar | Host validation and readback/scope regression checks | Own connector reads and intentionally authorized non-recurring write/readback; recurring mutations remain blocked |
| Edge reader | Source and reader fixture tests | Fresh permission grant, pairing, current ChatGPT markup/account behavior and bounded coverage |
| WhatsApp / n8n | Inactive standalone imports, isolated routing/formatting/retry checks | Actual import/credential binding, inbound signature/webhook setup, own-number routing, sends/receipts and restart acceptance |
| Reminders | Durable scheduler/outbox and template-gate fixtures | Own Meta approval and actual in-window/outside-window delivery, cancellation/rescheduling acceptance |
| VPS / Docker | Private-loopback templates and explicit new volumes | Docker build/startup, Linux runtime, volume permissions, login and connector availability; Docker is unavailable on the verification Mac |
| Mac app launcher | Source retained; supplied icon selected | Fresh native build/signing and service setup; not the portable quick-start path |

The 5 December preparation checks did not perform connected-account tests, Meta approval queries, message sends, Calendar mutations, VPS deployment or GitHub publication. Publication and fresh-clone verification are tracked separately below.


## Public repository verification — 6 December 2026

Published as [rafiqinboxx/junction](https://github.com/rafiqinboxx/junction), a **single-user, self-hosted preview**, under the adopted MIT license attributed to Syed Rafiq Ahmed.

A fresh public clone of application commit `85b319039b5b3d0594fcf8ae1db31f61efac65d5` matched the full 188-file inventory. With a new empty HOME and no Codex executable on the test PATH, it passed all 524 Python tests, 73 JavaScript tests, privacy/static selection checks, preflight and `tools/verify_local.py` core/demo acceptance. No connected accounts were used. This section and the refreshed inventory are documentation-only follow-up changes.

The fictional demo from that clone also ran in Safari. Five actual-interface screenshots were saved separately for the portfolio: Overview, all-open tasks, projects, a successful deterministic local Talk task creation, and the inline focus extension form. The five-minute extension was then submitted successfully in the disposable session. Screens use fictional Avery/project records; source and Calendar fixtures remain explicitly simulated. No live integration receipts were fabricated. Cropping removed browser chrome only; native interface pixels and logo were retained.

These observations do not establish exhaustive responsive/accessibility coverage, Docker/Linux startup, native launcher installation, account connector compatibility or Meta delivery. Those limitations remain listed above. The running installation and real data were not updated.
