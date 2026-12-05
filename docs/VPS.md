# Optional private Linux VPS

Docker/Compose and SSH are required. These are reviewable deployment templates; a fresh container build/login and clean-account integration run have not been completed for this release. Use a dedicated directory and new volumes. Never mount another installation’s database or credential store.

## Basic local controls

```sh
docker compose -f deploy/vps/compose.yaml build
docker compose -f deploy/vps/compose.yaml up -d
```

This Linux-only host-network configuration uses the app’s default loopback bind. Access it through SSH:

```sh
ssh -N -L 8798:127.0.0.1:8787 your-user@your-vps.example
```

Open http://127.0.0.1:8798. No public proxy is configured. Existing data is retained in named volumes. Stop with `docker compose -f deploy/vps/compose.yaml down`; omit `-v` to retain data.

For connected mode, first perform normal `codex login --device-auth` inside this new container, connect your own Google services and verify standalone CLI availability. Then set the service command to:

```yaml
command: ["python3", "-B", "tools/run.py", "--connected", "--data-dir", "/app/.local/data"]
```

Keep the normal Codex home in its dedicated volume. Do not copy authentication from another user or machine. No unattended VPS ChatGPT page reader is supplied. Fresh browser context still requires a paired desktop reader and tunnel (local port 8787 for that extension).

## WhatsApp backend

Use `whatsapp.compose.yaml` **instead of** the basic compose configuration. They are alternative stacks and must not compete for port 8787 or a database writer.

1. Create `deploy/vps/private/settings.json` from `examples/backend.settings.json`, replacing every placeholder with your own values. Use mode 0700 for the directory and 0600 for settings. Generate a new service token, for example `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`; store it only privately and in the matching n8n Header Auth credential.
2. Keep `oppi_enabled:false` and `default_handler:"junction"`. Set `reminders_enabled:true` only when configuring reminder delivery. This path does not require Oppi.
3. Build/start with `docker compose -f deploy/vps/whatsapp.compose.yaml up -d --build`. Authenticate Codex in this stack’s new volume; verify connectors as described above.
4. Join your independently configured n8n container to the `junction-private` network, where `http://junction:8789` is reachable. Configure the n8n imports per their README. Nothing in this template provisions or restarts an existing n8n installation.
5. Only n8n needs public webhook access through your own TLS endpoint. Junction ports remain published on VPS loopback. The internal transport checks the private service token and sender/phone pair.

The Python HTTP server is single-owner infrastructure, not a public authentication gateway. `server.py` listens on container interfaces so n8n can reach it; Docker controls publication. Keep the private network restricted. Back up SQLite consistently using its backup API, not a live file copy. Do not run two app writers against one database.

Legacy `launcher/` sources are retained for development. Their app builder expects an installed Mac LaunchAgent and is not a fresh VPS installer. Use explicit SSH commands here; no service installer is invoked by the local quick start.
