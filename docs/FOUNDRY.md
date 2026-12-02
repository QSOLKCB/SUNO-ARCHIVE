# Release Reconstruction Foundry

Schema remains 4. Back up and migrate if needed. Run from source checkout:

    uv run --locked --offline python archive.py --vault /private/vault release-preflight RELEASE
    uv run --locked --offline python archive.py --vault /private/vault release-export RELEASE /private/export --mode private --owner-authorized
    uv run --locked --offline python archive.py --vault /private/vault package-verify /private/export

Destination must not exist; Linux renameat2 no-replace is required. Exports are generated from a reserved SQLite snapshot and exact original MP3/WAV bytes, verified by hash and complete audio decode. Artwork must have PNG/JPEG signature (not full image validation); lyrics must be UTF-8. Names use numeric positions and evidence IDs, never titles. SHA256SUMS covers substantive files; package ID is its SHA-256. No execution timestamps added. Verification checks file set, hashes and unsafe entries, not authenticity or distributor acceptance.

Private mode includes a restricted provenance index and rights assertions, distribution event types/dates and associated evidence references. Sensitive supporting files require explicit --include-evidence ID (repeatable). Distributor mode excludes that private index and document opt-ins, with a minimal metadata/credits and non-sensitive artwork/lyrics projection. Arbitrary notes, prompts, raw source references, raw metadata and distribution detail payloads stay in the vault dossier. Owner must review exported metadata and approved file bytes for secrets before sharing; no general secret detector can certify arbitrary text/media/documents. Private packages are not intended for public sharing.

Preflight separates missing media/artwork/metadata and noncontiguous positions from rights review and unverified distributor requirements. Missing identifiers/lyrics are warnings; unknown/disputed rights do not block private preservation. RELEASE_PACKAGE_COMPLETE describes the supported payload, not full recovery or commercial clearance. Full PRESERVATION_COMPLETE and CREATOR-INDEPENDENCE-001 are not claimed. No derivatives are implemented: conversion remains an explicitly deferred optional workflow. No network operations.
