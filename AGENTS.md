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

## ARCHIVE-003

- Live delivery and standalone OAuth/MCP remain unqualified. No live download calls or credit consumption without separate owner approval; no unofficial fallback.
- Plan first; explicit owner attestation for local handoff, explicit initial approval for synthetic tests, exact separate credit approval before confirmation. Durable in-flight state before any adapter invocation; never retry ambiguous calls.
- No real account tokens, signed URLs, raw responses, media or owner research in Git or acquisition receipts. Never log adapter exception text.
- Strict normalized capability binding, finite expiry, HTTPS and exact observed host, public-only DNS answers, pinned peer/TLS host checks, reject redirects, bounded framing and byte verification. These are synthetic boundary checks, not live TLS/DNS evidence.
- Archive original bytes with strict MP3/RIFF structure and complete audio decode; no conversion, no lossless fidelity claim. Preserve distinct identities and acquisition provenance.
- Network and sandbox profile recognition are not proof of connectivity or enforcement. Do not modify the owner's Codex configuration.

## ARCHIVE-004

- Never infer legal rights. Preserve assertion classifications, conflicts and explicit corrections. Keep evidence bytes inert; no active document rendering. No live provider operations or real owner data.

## ARCHIVE-005

- Never overwrite package destinations or alter originals. Export only selected release assets; private evidence opt-in. No transcode or automatic distribution clearance. Verify packages independently. Keep arbitrary sensitive metadata in the local ledger.

## ARCHIVE-006

- Loopback only, exact Host, same-origin mutation and CSRF token, read-only default. No generic filesystem, uploads, provider calls or active document rendering. No CDN or frontend dependencies. Explicit export root and confirmation.

## ARCHIVE-007A

- Backups preserve the complete private catalogue and referenced objects under a coherent SQLite reservation. Do not include orphan/staging data, silently repair, overwrite, or restore into the source. Refuse incomplete traversal. Verification is consistency, not signed authenticity. Never commit backups or real vault data.

## ARCHIVE-007B

- Dry run before batch writes; explicit selected-item decisions and expected hashes. Preserve per-item in-flight and terminal outcomes; no automatic retry. Edit through ledger assertions, not replacement rows. Strict configured roots, read-only by default, CSRF and explicit confirmation.

## ARCHIVE-007C

- Run trials only in disposable synthetic directories. Report actual metrics, failure counts, exact HEAD and isolation observations. Never equate socket mocking with OS network isolation. Offline recovery notes cannot authorize a provider retry. Retain all failed attempt evidence. No live provider operations; no automatic merge/tag.

## ARCHIVE-010

- Completed local files only. Strict source/receipt allowlists, no authentication or signed URLs. Separate permission, identity, byte validation and allocation. Preserve unresolved audio outside track/provider projections until explicit binding. Generic ZIP is not proof of official ZIP compatibility; reject unsafe structures and never recursively extract. Preserve every acquisition receipt independently of byte deduplication. Owner acceptance and independent review remain mandatory; do not merge/tag.
