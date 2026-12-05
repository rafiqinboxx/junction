# Release-copy changes

This tree is a separately assembled source release. It does not update or migrate any running installation. Original development reports, snapshots, databases, traces, generated account exports and recovery files were not copied.

The current application modules, Studio frontend, reader extension, relevant regression tests and Mac launcher sources are retained. The source uses legacy Jarvis identifiers for compatibility. The public tree intentionally is not a byte-for-byte copy of the private working directory.

## Packaging changes only

- Added a foreground launcher that defaults to a new local directory and blocks external boundaries unless `--connected` is explicitly selected. It installs no service and does not open an existing dataset automatically.
- Added a disposable fictional screenshot workspace. The real local services and interface run against runtime-created storage; all integration fixtures are labelled simulated, outbound activity is disabled, and no success receipts are fabricated for external actions.
- Replaced the hardcoded profile name/greeting with supplied profile data and made the storage label describe this installation. A small mode notice uses existing typography/styles; no layout redesign was introduced.
- Replaced the initial development note with an empty workspace.
- Replaced private/account-specific prompt and test examples with fictional names, addresses and synthetic IDs. Public connector catalog IDs remain unchanged. Historical test authorization is not treated as authorization for a new account.
- Removed the unused visual reference snapshot because it contained original project examples; the active frontend and compatibility assets remain.
- Excluded the restricted OpenAI Sans WOFF2 files. Existing, unmodified Source Sans 3 TTF files now supply weights 400/500/600, under their bundled OFL license. The font substitution changes text metrics but not the layout rules or feature set.
- Added standalone inactive n8n definitions without shared tables, and an `oppi_enabled:false` configuration path so standalone text stays in Junction. Existing shared-router behavior remains the default for compatibility tests; use the supplied standalone backend example for a dedicated installation.
- Added private-loopback Docker templates with new volumes and placeholder configuration. Old operator scripts, host-specific services, symlinks and source archives are excluded.
- The optional native Mac app builder now uses the approved supplied ICNS. It still expects a prior LaunchAgent and is retained as developer source, not the quick-start installer.
- Added README, configuration examples, MIT license, third-party/font notices, privacy/static checks, a reproducible file inventory and fresh-home local acceptance.

## Deliberate boundaries

There is no framework migration, database rewrite, new remote provider, multi-user login, redesigned interface or expansion of supported Calendar scope. Local mode is not an offline language model. The Python audit guard protects this application’s external call paths; it is not a sandbox for arbitrary hostile Python code. Calling low-level application entry points directly is intended for connected/developer use and does not imply the wrapper’s offline mode.

See `VERIFICATION.md` for the difference between account-free acceptance and integrations still awaiting clean-account testing. The owner adopted the MIT license on 6 December 2026; attribution is to Syed Rafiq Ahmed. Third-party font notices remain separate.
