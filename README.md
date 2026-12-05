# Junction

A single-user workspace for tasks, projects, notes, focus sessions and reviewed actions from conversations, email and Calendar. The browser interface is served by Python; no frontend build or Python package installation is required.

This is a **single-user, self-hosted preview**. Local controls work without accounts. Model-backed Talk, source discovery and external actions need your own connections. See [verification](docs/VERIFICATION.md) for what was actually tested.

## What is verified

| Area | Release status |
| --- | --- |
| Core tasks, projects, notes and focus | Verified from a fresh setup without connected accounts, including local persistence and focus extension retry safety |
| Optional Codex, Google, reader, VPS and WhatsApp/n8n integrations | Require the installer’s own accounts/configuration and further verification; source/fixture checks do not establish clean-account delivery or connectivity |
| Fictional demo | Real interface with fictional records and explicitly simulated integrations; external actions are disabled |

## Shortest local setup — no accounts

Requires **Python 3.9 or newer** on macOS or Linux. Python must include SQLite and timezone data. Windows is not supported by the current `fcntl`/process code.

From a downloaded/extracted copy of this repository:

```sh
python3 -B tools/run.py
```

Open **http://127.0.0.1:8787**. Stop with Ctrl+C. Data is created in `.local/data/` inside this copy. If port 8787 is occupied, leave the other service running and use:

```sh
python3 -B tools/run.py --port 8798
```

Use Add task, project forms, Notes and the focus controls. These actions are local. The default launcher disables model calls, source refreshes, reader pairing and outbound actions; a process-wide guard also blocks outbound sockets and child processes. Talk supports some deterministic local commands; broader language, planning and integration requests report unavailable until connected mode is explicitly selected.

Optional profile:

```sh
python3 -B tools/run.py --port 8798 --config examples/profile.json
```

Edit that example or create your own JSON with `display_name`. Junction currently uses Asia/Kolkata throughout; it does not automatically adopt another timezone. Data in `.local/` is private and ignored by Git. Nothing is installed into launchd or an existing application directory by these commands.

## Fictional demo and screenshots

```sh
python3 -B tools/run.py --demo --port 8798
```

The **real interface and local services** use a new temporary workspace for fictional Avery, Field Notes and Community Workshop. A visible notice labels integrations as simulated. Calendar and suggestion records are fixtures, with no provider links or connected accounts. External actions are disabled, including browser pairing. No reminder worker or WhatsApp transport starts. Ctrl+C removes the temporary workspace; starting again creates a new one.

Local editing, focus pause/resume/extend and notes work. Plan my day and simulated event management do not contact providers or fabricate successful receipts. This is an interactive fixture, not a live Google/Meta demonstration. See [capture plan](docs/DEMO.md).

## Optional ChatGPT / Codex and Google connections

Install the pinned compatibility version of [Codex CLI](https://github.com/openai/codex) using Node/npm:

```sh
npm install -g @openai/codex@0.159.0
codex login
codex login status
python3 -B tools/preflight.py
```

Use **your own ChatGPT sign-in**. The runner does not use an OpenAI API key. This release expects particular CLI flags and app-server methods; newer CLI versions need compatibility testing. Subscription/account access and connector availability are external requirements, not bundled entitlements.

When ready to allow your connections and background reads:

```sh
python3 -B tools/run.py --connected
```

Connect Gmail and Google Calendar in your own Codex/ChatGPT account. Verify they are available inside the standalone CLI process, not just the desktop app. An account may not expose the same connectors or schemas. `config/connectors.json` contains public catalog identifiers and verifier allowlists, not authentication.

Gmail is used for search/read and grounded suggestions, with bounded coverage and retained deferred IDs. Instructions and trace auditing do not prove a Gmail-only read OAuth scope. Calendar actions can write through the existing reviewed runner, followed by provider readback. Recurring-event mutations are blocked while series scope is unverified. Never assume a timed-out write did nothing; read the original IDs before retrying.

Do not use the historical `calendar-test` command as an installation check: it creates and moves a real event. Fresh-account read/write acceptance remains a separate intentional test. [Integration checklist](docs/INTEGRATIONS.md) describes the boundaries.

## Optional ChatGPT reader

1. Use port **8787** for the connected backend; the extension currently targets this address.
2. In Microsoft Edge, open `edge://extensions`, enable Developer mode and Load unpacked → this repository’s `edge-chat-context` directory.
3. Sign into your own ChatGPT account in Edge. Open the extension popup, grant its optional ChatGPT/loopback permissions and pair it to Junction.
4. Use Source details in Junction to inspect freshness and coverage. Reload the extension after source updates.

The experimental reader observes rendered messages in bounded recent personal/project conversations. It does not provide account-wide history, complete Projects, attachments or Memory. It may open an inactive reader tab. Browser markup changes, account challenges and sleeping/offline Macs can interrupt capture. It works only in explicitly connected mode. Browser sign-in is separate from Codex CLI sign-in.

## Optional VPS

See [VPS instructions](docs/VPS.md). The supplied Docker files preserve private loopback/SSH access and fresh volumes. Neither configuration publishes a public dashboard or supplies account credentials. The basic configuration needs no Oppi or n8n.

## Optional WhatsApp / n8n

See [standalone workflow setup](n8n/README.md). Inactive imports are provided for native inbound messages/receipts, replies and reminders. Use your own Meta assets, n8n credentials, service secret and recipient. A dedicated Junction number works without Oppi.

The adapted imports have static and isolated tests, but have **not** been imported and exercised on a clean n8n/Meta account. Template approval and outside-window delivery need account-level verification. Original Oppi-compatible builders remain source references; they are not part of basic setup.

## Verification

Python tests use only the standard library. Node 22 or newer is needed for JavaScript tests (this release was checked on Node 24.22.3); there are no npm runtime dependencies for the frontend.

```sh
PYTHONPATH=src:deploy/whatsapp:tests python3 -B -m unittest discover -s tests -p 'test_*.py'
node --test tests/*.test.cjs
python3 -B tools/check_release.py
python3 -B tools/verify_local.py
```

Tests and local HTTP acceptance use disposable storage. `verify_local.py` starts only this release’s local/demo subprocesses on free ports, uses isolated HOME, and removes its temporary files. It never calls connected mode or real providers. [Verification report](docs/VERIFICATION.md) separates source regression, fresh-directory acceptance and unverified integrations.

The complete [file inventory](FILE_INVENTORY.json) lists relative paths, sizes and SHA-256 checksums.

## Repository map

- `src/`: current Python application, Talk, source processing, Calendar, reminders and transport.
- `dashboard/`: current Studio interface plus retained compatibility assets; approved logo and licensed fonts.
- `edge-chat-context/`: opt-in read-only Edge extension.
- `tests/`: sanitized synthetic regression fixtures and release acceptance checks.
- `demo/`, `tools/`, `examples/`: isolated startup, fictional data and account-free configuration examples.
- `n8n/`, `deploy/`: optional standalone workflow imports and Docker setup.
- `assets/brand/`: supplied approved Junction logo assets, unchanged.
- `launcher/`: Mac launcher source. Developer reference only: the legacy builders expect an existing LaunchAgent and are not the portable setup path.

## Release scope and licensing

No credentials, existing database, browser profile, personal source content, raw execution evidence, private reports or recovery archives are distributed. New runs create private data and traces; do not commit those. Legacy Jarvis filenames/storage keys are retained for compatibility.

Junction is released under the [MIT License](LICENSE), copyright © 2026 Syed Rafiq Ahmed. Third-party fonts retain their own license. The original three WOFF2 assets were OpenAI Sans and prohibited redistribution; they are excluded. This copy uses existing Source Sans 3 assets under SIL OFL 1.1, so typography differs from the installed private version. Layout and application features were not redesigned. See [third-party notices](THIRD_PARTY_NOTICES.md) and [release changes](docs/RELEASE_CHANGES.md).
