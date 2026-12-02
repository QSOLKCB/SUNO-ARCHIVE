# ARCHIVE-003 — The Preservation Engine

## Scope and evidence

The owner reported official authenticated audio-download, MP3/WAV input, conditional confirmation and one previously downloaded composition with a delivery capability and zero observed credit delta. The official observed host is suno-data-uploads.s3.amazonaws.com. Actual media transfer and standalone OAuth/MCP remain unverified. The new restricted Codex profile was recognized, but outbound connectivity and domain enforcement are not validated. Nothing in this release changes Codex settings or calls Suno.

The executable remains offline. There is no live acquisition CLI, credential storage, unofficial fallback, or dependency on Codex/ChatGPT/yt-dlp. The synthetic adapter interface is a local contract, NOT the official wire schema: it requires explicit identity, requested format, expiry, exact length and optional source hash. If the actual service does not expose these, the live adapter must remain disabled until a safe alternative contract is established. A hash computed after transfer is not a provider-authenticated hash.

## Local use

Back up your entire existing vault with all processes stopped. Run migration once; v1/v2 upgrade to v3 in one transaction. Existing catalogue and originals remain intact.

```sh
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" migrate
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" plan SNAPSHOT_SHA --format mp3
sha256sum "$HOME/Music/authorized.mp3"
stat -c %s "$HOME/Music/authorized.mp3"
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" preserve-file SNAPSHOT_SHA SONG_UUID "$HOME/Music/authorized.mp3" --format mp3 --plan-id PLAN_SHA --sha256 MEDIA_SHA --size BYTE_COUNT --owner-authorized
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" receipts
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" verify
```

The owner attests the authorized source and exact canonical identity. The program cannot independently infer provenance from a local file. The receipt distinguishes owner handoff from synthetic acquisition and never claims a provider transfer or credit delta. The expected hash/length bind the staged original to the owner's measurements, not to an official master. Existing byte-identical media deduplicates; an independently identified song gets its own local track and provenance. Native format and codec are separate.

Plans are deterministic over the selected immutable inventory, current links/objects and prior attempts. Single-file preservation recomputes only the selected song's plan entry (while still verifying the inventory manifest); unrelated media are not rehashed. Acquisition event history uses an index on attempt ID and sequence. If testing an earlier schema-3 candidate, rerun migrate to add the index in place. Optional `--entitlements FILE` is a local JSON mapping from canonical UUID to an owner-asserted label: unknown, previously_downloaded, repeat_eligible, requires_new_credit, permission_denied. Labels do not authorize a request; previously downloaded is not proof of repeat entitlement. To preserve a file using a non-default label, pass the same `--entitlement` on the handoff command. Already archived means a linked object of the requested container with matching stored bytes, not necessarily a master or a new decoder test. Corruption blocks planning. No account requests, allocation spending or writes during planning. Plans are revalidated under a database write reservation before claiming.

## Transaction semantics

Synthetic-only Python entry points: synthetic_initial and synthetic_confirm, with trusted injected adapter, resolver, pinned transport and clock. Run only against synthetic vaults. The initial request omits confirm. A separate explicit approval of the exact persisted quote is required for one confirm:true invocation. State is committed before either operation; a raised adapter exception records ambiguous, and a process interruption leaves the in-flight state. Neither can be retried automatically or by repeating the same plan. Processing, denial and unknown entitlement stop; no polling is assumed. No universal free-repeat inference. Quoted cost and confirmation are distinct from observed allocation; observed_credit_delta is null. The local handoff uses no adapter.

The attempt key is song + format + evidence mode (Suno only). A failed or interrupted attempt is deliberately retained and blocks another attempt of the same mode; no automatic repair/reset or retry. The separate local owner handoff can preserve an authorized file without reissuing a provider operation. Future explicit recovery and reconciliation are needed for failed handoffs. Resumption/ranges are not supported yet. No signed capability is written to the database. Transfer temporary files are private; a process crash can leave a temporary file outside the vault. Remove only after independent inspection.

## Delivery boundary

- Strict normalized status/identity/format, finite future expiry; NaN/Infinity rejected.
- HTTPS, exact allowlisted host and default port, no userinfo/fragments, strict ASCII URL; all DNS answers must be public unicast. Reject private, loopback, link-local, multicast, reserved and transition addresses.
- Resolve once and pass pinned numeric IP plus TLS hostname and request target to the injected transport. Check returned peer and TLS hostname. Real transport must enforce numeric socket connection, verified TLS with SNI, timeouts, no proxies, no DNS re-resolution, and bounded headers/response; no such live transport is shipped. Synthetic checks are not proof of actual socket/TLS behavior.
- Only explicit media headers, no account Authorization or cookies. Reject all redirects (even same-host), unexpected status, range, encoding, invalid lengths and truncated/oversized body. Check expiry and exact byte count; compare provider digest if supplied. No automatic transfer retry. The real adapter must enforce total wall-clock deadline and bounded DNS, header and body reads, which are not established by this injected interface.
- Errors in synthetic adapter/transfer paths are reduced to enumerated states rather than persisting potentially sensitive exception strings.

## Publication and media validation

Strict RIFF/WAVE chunk extent or MPEG Layer III frame structure with optional ID3v2/ID3v1, plus ffprobe container and audio codec checks and ffmpeg complete audio decoding with fatal decoder errors and timeouts. ID3-only/truncated frames, inconsistent RIFF length, and wrong format are rejected. Restrictive subset: no RF64/free-format MP3/unknown trailing tags, one audio stream; cover-art payloads and metadata tags are not independently decoded/semantically validated. A passing file is not necessarily the original lossless master. Some valid files may be rejected; do not silently transcode to make them pass. Regular ARCHIVE-001 import retains its less strict probe-only semantics. FFmpeg remains a trusted local dependency, not a sandbox.

The vault stages exact bytes, checks expected length and SHA-256, validates staged media, rehashes it, then durably publishes by no-clobber hard link before a single SQLite transaction commits object, track, link, import, receipt and final event. On failure the database transaction rolls back; an orphan or staging residue may remain and verify reports it. No destructive repair. Verification checks receipt/plan hashes and relational/event projections as well as object hashes. Ledger/receipts are tamper-evident relative to their stored hashes, not signed external attestations.

## Release gate

Implemented: offline schema, plan, owner handoff, receipts, synthetic state machine and guarded delivery policy. CI exercises deterministic fixtures, not the official network. Independent review, live transport/entitlement/expiry contract, actual allocation observations, authorization and standalone OAuth validation remain required before enabling official acquisition. Do not confuse configuration recognition with validated network enforcement.
