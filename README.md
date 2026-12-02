# SUNO-ARCHIVE

**Creator Sovereignty and Digital Preservation**

## v0.1.0 candidate — ARCHIVE-001: The Independent Vault

Preserve your own authorized local audio files without depending on the original platform. SUNO-ARCHIVE is provider-neutral: Suno, other services, DAWs and historical releases can all supply local files. No network client, account connection, download allocation or third-party service is used.

### Requirements

- Linux/POSIX (initial tested target: Linux); Python 3.11+
- FFmpeg's `ffprobe` on PATH for imports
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

Tests generate synthetic WAV audio locally. See [ROADMAP.md](ROADMAP.md) for later phases. Official MCP access, provider identity, rights records, full decoder validation, artwork/lyrics, backup automation, release reconstruction and GUI are not yet implemented.

Software licence: see [LICENSE](LICENSE). No affiliation with Suno is implied.
