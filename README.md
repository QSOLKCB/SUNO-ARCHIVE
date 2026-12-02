# SUNO-ARCHIVE

**Creator Sovereignty and Digital Preservation**

## v1.0.0 release candidate — ARCHIVE-010: Declaration of Independence

ARCHIVE-001 and ARCHIVE-002 remain the offline vault and observatory. ARCHIVE-003 adds deterministic acquisition plans, durable attempts, strict local preservation and hashed receipts.

Preserve your own authorized local audio files without depending on the original platform. SUNO-ARCHIVE is provider-neutral: Suno, other services, DAWs and historical releases can all supply local files. The archive executable has no network client or download operations. An independently authenticated official MCP host can collect read-only catalogue metadata for local import.

### Requirements

- Linux/POSIX (initial tested target: Linux); Python 3.11+
- FFmpeg's `ffprobe` on PATH for imports; both `ffmpeg` and `ffprobe` for preservation
- uv recommended, not required; zero Python package dependencies

Run from the source checkout. uv may create its local virtual environment on first run; use an already installed Python interpreter for offline execution.

```sh
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" init
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" import "$HOME/Music/example.wav"
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" list
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" verify
```

Without uv, substitute `python3 archive.py`. Use `import --track UUID another-format.mp3` to associate a different representation with an existing track; `--title` supplies a new track title. Each import takes one file; use shell loops for batches. JSON output contains local provenance and may be sensitive.

### Vault layout

```
QSOL-VAULT/
  catalogue.sqlite3
  objects/sha256/ab/abcdef... (full SHA-256 filename)
  staging/
```

An object is exact original bytes, not a song. Byte-identical imports share storage; distinct source paths normally create distinct local tracks. Repeating the same source path and digest is idempotent. Explicit track association supports multiple encodings; titles, hashes and embedded tags never establish provider identity or rights. SQLite preserves local track UUIDs, source path, timestamps, object length and raw ffprobe stream/container metadata. No media conversion is performed.

The vault must be outside Git. Use a private, user-controlled local filesystem that supports hard links, SQLite locking and directory fsync; do not share it with untrusted writers or place it on network filesystems. Keep independent backups. A pre-existing empty directory must have appropriate permissions. Only import files you are authorized to preserve. The existing repository licence applies to software, not imported media.

### Integrity and failure semantics

Imports stage and hash original bytes, inspect staged media, publish by no-clobber hard link and sync before committing SQLite. Source files are never changed. A failed database commit or interrupted import can leave an orphan or staging residue; verification reports these without deleting anything. A valid orphan can be adopted by explicitly reimporting the same bytes. Missing or corrupt catalogued objects fail closed; restore from a known-good backup rather than silently replacing them.

`verify` checks SQLite integrity and foreign keys, object lengths and SHA-256, missing/unsafe paths, orphan entries and staging residue. It exits nonzero on failures. It takes a write reservation to avoid racing imports but performs no catalogue mutations or repairs. Stop archive processes before copying the full vault for backup. Verification establishes consistency with the catalogue, not authenticity against a malicious writer who can change both database and objects.

ffprobe is a metadata/stream-recognition gate, not a full decoder or fidelity check. Local media are treated as potentially malformed; probe time is bounded and network protocols and playlist demuxers are disabled. Use updated FFmpeg and trusted local files; this is not a hostile-media sandbox. Concurrent external edits to the vault and power-loss recovery across all filesystems are not supported guarantees.

### Tests

```sh
uv lock --check --offline
uv run --locked --offline python -m unittest discover -s tests -v
```

Tests generate synthetic WAV audio locally. See [ROADMAP.md](ROADMAP.md) for later phases. Standalone OAuth/MCP transport, automatic provider identity discovery, and full decoder validation for general imports are not yet implemented.

Software licence: see [LICENSE](LICENSE). No affiliation with Suno is implied.

### Catalogue observatory

Back up an existing vault before the explicit, additive migration (new vaults start at schema 8):

```sh
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" migrate
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" inventory-import "$HOME/suno-inventory.json"
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" inventory-list
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" link SNAPSHOT_SHA256 SONG_UUID LOCAL_TRACK_UUID
uv run --locked --offline python archive.py --vault "$HOME/Music/QSOL-VAULT" reconcile SNAPSHOT_SHA256
```

See [the authenticated host handoff](docs/MCP-INVENTORY.md) for exact local format, collection instructions, limits and semantics. Snapshot imports are immutable and idempotent. A link is an explicit owner assertion, not automatic identity proof. Reconciliation rehashes each referenced object once and reports missing or corrupt media separately from unlinked tracks. A zero-item snapshot has undefined percentage. The denominator is the selected observed inventory, not all music ever generated. No downloads or account mutations are implemented; live collection and standalone OAuth are not validated in this phase.

### Preservation engine

See [ARCHIVE-003](docs/PRESERVATION.md) for the local workflow, state machine, security boundary and current evidence limitations. After backing up an existing vault, run `migrate`. The `plan` command is read-only and performs no provider operations. `preserve-file` preserves an owner-authorized local native MP3 or WAV with a matching SHA-256 and length, strict structural checks and full audio decoding. It atomically records media, identity association and a hashed receipt; `receipts` lists persistent attempts and receipts. Original media is never transcoded.

There is no live acquisition command. The normalized response and pinned delivery boundary are exercised only via trusted synthetic adapters. Standalone OAuth, live transfer, actual credit accounting, safe resumption and recovery of ambiguous attempts require separate evidence and owner authorization.

### Provenance ledger

Back up then migrate to schema 4. Use `assert`, `attach-evidence`, `release-create`, `release-track`, `identifier`, `distribution-event`, `dossier` and `release-show`. See [ledger guide](docs/LEDGER.md). Assertions are evidence, not legal determinations. Live acquisition remains disabled.

### Release reconstruction

Use `release-preflight RELEASE`, `release-export RELEASE DESTINATION --mode private --owner-authorized`, and `package-verify DESTINATION`. See [Foundry guide](docs/FOUNDRY.md). Packages are deterministic, no-clobber and offline; no claim of distribution clearance.

### Creator's Console

Run `uv run --locked --offline python archive.py --vault /private/vault serve` then open `http://127.0.0.1:8765`. Read-only by default; `--export-root /private/exports` enables confirmed package export only. See [console guide](docs/CONSOLE.md). No live acquisition.

### Phoenix backup and recovery

Migrate to schema 5 after making an independent quiescent copy of older vaults. Use `backup-create DEST --owner-authorized`, `backup-verify BACKUP`, `backup-inspect BACKUP`, `backup-compare BEFORE AFTER` and `--vault NEW_DEST restore BACKUP --owner-authorized`. See [Phoenix manual](docs/PHOENIX.md). No overwrite or automatic repair. Backup contains the private catalogue and must be protected.

### Studio Workbench

Migrate to schema 6 after backup. `batch-plan DIRECTORY`, `batch-apply DIRECTORY PLAN_SHA DECISIONS.json --owner-authorized`, and `batch-history` provide durable local import results. Enable console edits with `--enable-edits`, restrict import to `--import-root`, and backup creation to `--backup-root`. See [Workbench guide](docs/WORKBENCH.md). No live acquisition.

### Sovereignty Trials

Schema 7 adds append-only offline recovery annotations. `recovery-report` and `abandon-local ATTEMPT --reason TEXT --owner-confirmed-stopped` never authorize a retry. Run `uv run --locked --offline python scripts/sovereignty_trials.py` for disposable synthetic trials; see [Trials and release gates](docs/TRIALS.md). v1.0.0 release remains reserved for independent review and actual owner acceptance.

### Acquisition-independent handoff

Back up then migrate to schema 8. Use `handoff-plan SOURCE`, `handoff-apply SOURCE PLAN_SHA DECLARATION.json --owner-authorized`, `handoff-list` and `handoff-bind ITEM BINDING.json --owner-authorized`. Native MP3/WAV/M4A/MP4 and bounded generic ZIP input; authorized unresolved bytes stay private until explicit reconciliation. See [handoff guide](docs/HANDOFF.md) and [release candidate checklist](docs/RELEASE-CANDIDATE.md). Official ZIP interoperability: DOCUMENTED_BUT_NOT_REPRODUCED. Owner acceptance and independent review pending; no live acquisition, unattended website extraction or standalone OAuth.
