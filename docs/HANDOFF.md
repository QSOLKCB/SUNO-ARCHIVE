# ARCHIVE-010 — Completed artifact handoff

The archive accepts completed local originals; it does not acquire from Suno, inspect browser profiles, access cookies, persist signed URLs, authenticate to MCP, or consume allocations. SUNO-WEB-009 informs this boundary: owner-operated official downloads and existing authorized recordings are primary; an authenticated external host historically demonstrated one official MP3 transaction, not generalized entitlement or native WAV delivery. Unattended website extraction and standalone OAuth remain unqualified. Official bulk ZIP is DOCUMENTED_BUT_NOT_REPRODUCED: owner reported the documented multiple-selection mechanism was unavailable. Local ZIPs are generic, not official exports.

## Start (Linux/POSIX)

Back up an existing vault before migrating explicitly to schema 8. Use a dedicated private import directory outside Git and the vault, not a browser profile, home directory or mixed secret-bearing folder. Preserve only completed authorized artifacts. Every apply checks a freshly copied snapshot against its plan hash; a plan does not prove provider identity or permission.

    uv run --locked --offline python archive.py --vault /private/vault migrate
    uv run --locked --offline python archive.py --vault /private/vault handoff-plan /private/inbox
    uv run --locked --offline python archive.py --vault /private/vault handoff-apply /private/inbox PLAN_SHA /private/declaration.json --owner-authorized
    uv run --locked --offline python archive.py --vault /private/vault handoff-list
    uv run --locked --offline python archive.py --vault /private/vault handoff-list --run RUN_UUID --offset 0

The plan includes ordinal, name, source kind, SHA-256, size, ZIP parent and CRC, duplicates, omitted directory entries. Directory intake is non-recursive; it accepts MP3/WAV/M4A/MP4 and supported inert TXT/PNG/JPG/JPEG/PDF/JSON/MD/CSV sidecars. Subdirectories and unsupported ordinary files are reported as omitted. Symlinks and special files fail. The extension selects a validation profile, never identity. Apply validates all audio before committing the entire supported bundle; unsupported ZIP members reject the entire ZIP, rather than silently omit them. No source file moves or writes.

Minimal declaration:

    {"source":"authorized_local"}

Other source classifications: official_browser (owner-reported), generic_zip (locally constructed or unknown origin), owner_declared_official_zip (owner report only, not qualified), mcp_host (sanitized external-host receipt). Use separate bundles for different acquisition events. Unknown acquisition time, permissions and allocation default to null/unknown. Example:

    {"source":"official_browser","acquired_at":"2026-01-01T00:00:00Z",
     "download_permission":"allowed","channel_permission":"allowed",
     "claims":{"0":{"resource_id":"00000000-0000-4000-8000-000000000001",
                    "requested_format":"wav"}}}

Every audio item defaults to quarantine: original bytes are preserved in the existing audio object store with a receipt reference, but no track/import/provider link. Generic sidecars and original ZIPs use the existing evidence store. No source hash, filename or metadata implies canonical identity, rights, current download permission or upstream master fidelity. Claims map audio ordinals, not inferred IDs. An explicit provider binding additionally names an existing inventory snapshot and song. An explicit local binding creates a new local track or associates an unlinked existing track. These are owner assertions, not independent authentication. Distinct events get distinct receipts despite deduplicated bytes.

## Explicit reconciliation

A binding may be included inside an audio claim (field binding) or supplied later as a standalone JSON file to:

    uv run --locked --offline python archive.py --vault /private/vault handoff-bind ITEM_UUID /private/binding.json --owner-authorized

Accepted binding shapes:

    {"mode":"local","track_id":null}
    {"mode":"provider","snapshot_id":"SNAPSHOT_SHA256","song_id":"00000000-0000-4000-8000-000000000001"}
    {"mode":"evidence","subject_kind":"track","subject_id":"TRACK_UUID","role":"lyrics","sensitive":true}

Use actual local IDs in private input. Provider binding validates the selected snapshot, enforces a declared-resource match when present and reuses an existing explicit provider track. An existing provider-linked track requires provider binding, not local shortcut. A later inventory link must agree with every declared resource on the local track. Sidecar attachment is explicit after intake; the original ZIP remains private evidence. A binding is append-only and one-time per receipt; no automatic merges or reassignments. Unknown rights remain unknown and can be recorded independently in the provenance ledger. Album sequencing, credits, artwork and release preparation use existing workflows.

## Optional authenticated host handoff

Keep authentication and transfer entirely in the external authorized host. Only a completed single MP3 or WAV plus sanitized local JSON is accepted. Host receipt schema is a local contract, not a provider response. Required fields: schema=1, resource_id (canonical UUID), requested_format (mp3/wav), sha256 (64 lowercase hex), size (integer), http_status=200. Include it under host_receipt with source=mcp_host. Hash and size must match the actual staged file and the requested/observed representation; host PASS claims are not trusted or accepted. Any conflicting declared resource or binding fails. This is HOST_REPORTED, not cryptographically signed or independently authenticated by the archive.

Optional allocation object: before, after (integers or null), observed_at_before, observed_at_after (timezone-aware timestamp or null), confirmed (boolean or null), attribution (host_reported/owner_reported/unknown), unit (download_credit, default), confounded (boolean or null). The receipt records before-minus-after only when both counts are known; no causal inference and no automatic assumption of zero. No raw response, URLs, cookies, account IDs, headers or token fields are accepted.

## ZIP and native-media profile (local engineering policy)

Classic single-disk ZIP, no trailing archive comment, no ZIP64/data descriptors/prefixes, stored or deflated entries only, 2 GiB compressed file, 4 MiB central directory, 2,000 entries, 512 MiB/member (sidecars 64 MiB), 4 GiB expanded aggregate, 200:1 ratio, 1,024 UTF-8 name bytes, eight path components, 300-second expansion deadline. The EOCD and actual central records are bounded before opening ZipFile; compare local and central fields and contiguous extents. Reject traversal, symlinks, special files, empty members, encryption, unsupported flags, duplicate/casefold/Unicode and file/directory collisions. No extractall, no nested expansion, no archive-supplied destination paths. Each entry streams to a generated private filename, with observed length/CRC and SHA-256. Preserve original ZIP bytes separately from member bytes. Directory intake limit: 500 entries, 2 GiB aggregate. These deliberately restrictive defaults may reject valid archives. Do not silently loosen limits or infer official format incompatibility from a local rejection.

Audio is structurally checked (strict MP3 frames/ID3, RIFF extents, non-fragmented ISO BMFF top-level boxes) and probed/decoded with FFmpeg. M4A may contain Opus or another actual codec; MP4 requires one audio and one moving video stream. No source conversion. Probe/decode use isolated exec worker with address-space, CPU, file-size, FD and wall-time limits, bounded output, file-only protocol whitelist, restricted demuxers, disabled external MOV data references, one decoder thread, clean environment and inherited file descriptor; actual versions/codec/duration recorded. This is resource isolation, not a complete hostile-code OS sandbox. Native containers can contain opaque tags/cover bytes; no secret-free certification of arbitrary content. No automatic rendering of active evidence. Unsupported/truncated media fails before publication.

## Publication and failure recovery

Snapshot source components using no-follow directory/file descriptors, reject nonregular sources, check stable metadata and hash exact bytes. Use private staging and generated names; free-space checks include a conservative 16 MiB reserve but cannot promise against concurrent exhaustion. SQLite writer reservation serializes publication; each object/evidence path uses held directory descriptors, no-clobber hard link and hash/size check even for duplicates, file/directory fsync before catalogue commit. Receipt bundle, imports, and initial bindings commit together. An ordinary failure marks the durable claim failed when possible; abrupt interruption or database unavailability may leave in_flight and/or orphan bytes. Verify, inspect handoff-list, preserve evidence, and only reconcile manually against a known snapshot. Never overwrite corrupted existing content. Retain failed runs; a deliberate new local intake creates a new receipt. No provider replay.

Filesystem assumptions: private local Linux filesystem controlled by cooperating archive writers, not shared or hostile same-UID processes; held descriptors reject symlinks but cannot fully prevent concurrent directory renames by privileged/external writers. Decoder sandbox, real power-cut/disk-exhaustion experiments, and independent race audit remain separate release evidence. Hashes establish consistency, not cryptographic origin or legal clearance. Legacy import/batch commands retain their historical probe-only contract; use handoff for strict full decode and receipt capture.

## Workbench

Start serve with --import-root /private/inbox and optionally --enable-edits. Use Handoff panel; select direct child filename or blank for root, inspect plan, choose source, permissions and optional claims/host receipt, confirm. Read receipt history and unresolved counts. Explicitly bind unresolved audio or attach a sidecar; no generic file browser or upload. Existing reconciliation per snapshot measures only explicitly bound verified bytes. No external network calls or credits. Private handoff names and receipts are not automatically included in distributor packages.
