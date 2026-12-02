# ARCHIVE-002 — authenticated host inventory bridge

This release deliberately separates the authenticated MCP host from the offline vault. The official Suno tool inventory previously exposed `library-list`; its actual argument, cursor and result schema must be inspected by the connected host. This repository does not implement a direct OAuth client, consume credits, send requests to Suno, or claim live-tested collection.

## Collect using the already authorized Codex host

Work outside any Git repository (for example in a private local directory). Use only the official Suno MCP connection authenticated by the owner. If not connected, use the supported host's official authentication process; never extract existing OAuth tokens. Grant read-only permission for inventory only.

Give the connected host this instruction:

> Inspect the actual official Suno MCP library-list tool contract before invoking it. Use only documented read-only library enumeration for my authorized account, following the real cursor or page contract until the documented terminal state. Do not use download, generation, publishing, deletion or any mutating or allocation-consuming tool. Never infer completeness from a short page unless the contract says so. Do not expose secrets, signed URLs, private share links, raw cursor tokens or account IDs. Record each successful page in the normalized local format below, consistently aliasing actual continuation tokens (or documented page positions) to p1, p2, etc. Keep the first request cursor null and the terminal next cursor null. If the contract is ambiguous, a page fails, a cursor repeats, IDs duplicate, or the limits are exceeded, stop and report the blocker; do not publish a complete-looking inventory. Use canonical song UUIDs from the actual tool responses, not titles or share tokens. Use title if present, otherwise null. Write the normalized inventory to an owner-controlled path outside Git with restrictive permissions. Do not include raw responses. Report count, scope, any filters and terminal evidence separately to the owner.

Do not claim the account was exhaustively enumerated if the host cannot establish scope, filtering or pagination semantics. The inventory is owner-supplied evidence, not signed provider attestation. Collection is not necessarily a consistent point-in-time provider snapshot if the library changes during pagination. The application validates the local cursor chain, not the underlying remote contract.

## Local handoff format

Schema 1 (not the wire-level MCP schema). All fields are required; unknown fields are rejected. Scope is a short owner-selected nonsecret label identifying the collection/filter (reuse only for the same logical scope). observed_at is an ISO timestamp with timezone supplied by the host. Use canonical lowercase nonzero UUIDs. Titles are plain text or null. Cursors are synthetic aliases, never real tokens.

```json
{
  "schema": 1,
  "provider": "suno",
  "scope": "my-library",
  "observed_at": "2026-01-01T00:00:00Z",
  "pages": [
    {
      "request_cursor": null,
      "next_cursor": "p1",
      "items": [{"id": "00000000-0000-4000-8000-000000000001", "title": "Synthetic A"}]
    },
    {
      "request_cursor": "p1",
      "next_cursor": null,
      "items": [{"id": "00000000-0000-4000-8000-000000000002", "title": null}]
    }
  ]
}
```

Limits: 32 MiB file, 1,000 pages, 100,000 items. A single terminal empty page is valid. Broken chains, repeated cursors, duplicate song IDs, unknown fields and noncanonical IDs fail before catalogue mutation. Snapshot SHA-256 hashes the deterministic sorted-key JSON representation (not RFC 8785 and not the source file bytes). The complete normalized manifest is stored privately in SQLite for integrity checks. Scope and timestamps are owner supplied.

## Local reconciliation

Import existing media using ARCHIVE-001, then explicitly link a local track UUID to a provider song UUID present in a selected snapshot. Check identity yourself before linking; titles and matching bytes are insufficient for provider identity. Links are one-to-one per provider and persist across snapshots. No implicit relinking, destructive unlinking or deletion; a mistaken link requires a future correction workflow.

Reconcile the selected snapshot. Statuses:
- unlinked: no owner-asserted association; local files may exist but are not identified.
- linked_no_media: no catalogue media for the linked track.
- linked_integrity_failed: one or more referenced objects missing, unsafe or hash-invalid.
- linked_verified: at least one local object and every referenced object passes byte checks.

Coverage is linked_verified / observed song count. Empty inventories have null percentage. It is not a guarantee of source fidelity, rights, every format, artwork, lyrics, or release reconstruction. Reconciliation does not repair anything and reports local unlinked tracks and previously linked provider songs outside this snapshot without deleting them. Use verify for the entire vault.

Never commit a real inventory. Keep the database and source handoff outside Git; both can contain sensitive track titles and IDs. No credentials, URLs or provider cursors are needed by this application.
