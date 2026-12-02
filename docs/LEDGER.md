# Provenance ledger (schema 4)

Back up the vault with processes stopped, then run migrate. Existing v1–v3 catalogues are upgraded transactionally. All commands accept the usual --vault argument before the command. New release editions have separate IDs; use --parent-id for lineage. Release positions select an exact existing import, not an inferred master.

- release-create TITLE EDITION album ARTIST --publication-date YYYY-MM-DD
- release-track RELEASE IMPORT_ID DISC POSITION
- identifier track TRACK_ID ISRC USABC2600001
- identifier release RELEASE GTIN 012345678905
- attach-evidence release RELEASE artwork /private/cover.png --non-sensitive
- assert track TRACK_ID composer OWNER_ASSERTED /private/value.json
- assert track TRACK_ID rights DOCUMENT_SUPPORTED /private/rights.json --evidence-id ID
- distribution-event RELEASE published DISTRIBUTOR /private/details.json --occurred-at YYYY-MM-DD
- dossier track TRACK_ID
- release-show RELEASE
- verify

JSON values are stored as supplied, including null; rights use domain (composition, sound_recording, artwork, lyrics), claim, holders (list or null), licence, licence_version, attribution, commercial_use and distribution (allowed, denied, unknown, disputed), effective_date (ISO date or null). UNKNOWN never asserts a permission. Corrections use --supersedes ID; conflicting assertions remain visible. DOCUMENT_SUPPORTED requires an associated evidence link; this label is not legal verification. Evidence defaults sensitive. Distribution details are owner-supplied JSON (e.g. distributor_id/platform_id); do not enter credentials or signed URLs. Dossiers are private JSON; redirect output only outside Git. ISRC is canonical uppercase; UPC-A and EAN-13 normalize to 13 digits, preserving equivalence and preventing duplicate assignments.

Evidence is stored byte-for-byte in evidence/sha256/<prefix>/<digest>, separately from playable objects, deduplicated within the evidence store. There is no automatic interpretation of evidence bytes, no cross-store deduplication or automatic correction/deletion. Interrupted publication may leave detectable orphan bytes, never silent repair. Assertions are append-only through service APIs, checksummed against stored values, not signed or protected from a malicious database writer. Release ordering and identifier assignments are insert-only; editing workflows are deferred. No legal clearance or provider availability is inferred.
