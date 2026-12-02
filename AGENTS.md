# SUNO-ARCHIVE engineering contract

- Offline-first; Python 3.11+, uv, SQLite, standard library, FFmpeg tools.
- Never commit real music, account identifiers, private links, credentials, vault databases or research evidence. Synthetic fixtures only.
- No network access, provider integrations, downloads or allocation-consuming operations in ARCHIVE-001.
- Never modify source media, overwrite a content-addressed object, or infer track identity from a title, codec or digest alone.
- Verify SHA-256 of bytes, not merely extensions or filenames. Container metadata is not proof of original fidelity, rights or full decoder validity.
- Preserve historical evidence; distinguish executed tests, inference, and unresolved limitations.
- Run `uv lock --check --offline` and `uv run --locked --offline python -m unittest discover -s tests -v` before review. Python alone: `python -m unittest discover -s tests -v`.
- No automatic merges, releases, provider fallback, or destructive repair. Owner review and green CI precede release.

## ARCHIVE-002

- Provider collection is owner-authorized, read-only through an existing authenticated official MCP host. Inspect actual tool contracts; do not guess argument or cursor names.
- Do not call audio-download, visuals-download, mutation or credit-consuming tools. No raw OAuth tokens, URLs, raw cursors, account IDs or private catalogue artifacts in Git.
- The local bridge schema is not the official wire schema. Fail on incomplete pagination or duplicate IDs; no automatic title-based linking.
- Preserve immutable snapshots. Reconciliation is scoped to the selected snapshot and explicit owner-asserted links, not a proof of ownership, rights or complete recovery.
