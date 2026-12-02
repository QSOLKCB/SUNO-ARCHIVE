# Sovereignty Trials — v0.9.0 candidate

## Qualification contract

No provider operations are authorized. No actual owner vault is a test input. Run from the source checkout:

    uv lock --check --offline
    uv run --locked --offline python -m unittest discover -s tests -v
    uv run --locked --offline python scripts/sovereignty_trials.py

The script prints a machine-readable SOVEREIGNTY_TRIALS receipt with exact checkout HEAD/tree, versions, dataset and timings. The CI job executes this on Python 3.13 in addition to the Python 3.11/3.13 regression matrix. CI provisioning may use the network before trials; that is not isolation evidence.

If a workload fails, the command exits nonzero. Its receipt identifies the failed stage and the directory containing the synthetic fixtures, partial metrics in `receipt.json`, and `traceback.txt`. CI attaches this directory to the failed run as a compressed artifact. Successful runs clean up their fixtures.

## Data and scalability

    uv run --locked --offline python scripts/sovereignty_trials.py --generate /private/new-synthetic-directory --recordings 1000 --albums 10 --editions 2 --representations 2 --metadata-only --seed 7

The generator requires a new directory outside Git and produces deterministic fixture identities, timestamps, relationships and tiny synthetic WAV bytes. Metadata-only fixtures reuse one tiny original per representation, not representative GB-scale audio. Direct SQL fixture construction is not import throughput. Change --duplicate-every, --conflicts, --missing, --acquisition-states, --representations, --editions to exercise controlled variations; intentional missing objects fail verification. No generated datasets committed. Scale workloads measure 100/1,000/10,000 records, search, pagination, release inspection, reconciliation, verification, backup, verification of backup, restore, small release export, database growth, physical/logical object bytes. Peak RSS is cumulative process-level Linux observation, not per-operation measurement. No universal performance threshold.

Mixed endurance: exactly 1,000 attempted operations: 100 actual local import calls (20 distinct inputs, repeat-source dedup), 400 assertions, 340 catalogue queries, 30 release creations, 30 assignments, 10 expected duplicate-position rejections, 50 reconciliations, 32 vault verifications, 3 exports, 3 backups, 2 restorations. Report counts and final integrity. This is not 1,000 backup or restoration cycles. The fault lane injects media change/deletion, extra file, symlink, traversal manifest, corrupt receipt, broken FK and invalid schema; latter three rehash outer manifests to exercise relational validation. Existing unit tests cover interrupted publication and backup, stale plans, unsafe entries, malformed capabilities, rights conflicts, and no-clobber.

## Rehearsal and isolation

Reference album is constructed through actual local preservation services, with two WAV originals, cover/lyrics/rights evidence, ISRC/UPC, distribution history and receipts. Verify, create independent backup and reference package, delete only the disposable original, restore to a new location, verify original hashes and payload manifests, and inspect restored release through loopback HTTP. Browser acceptance is separate. The ordinary rehearsal never claims OS network isolation.

The harness attempts a fresh Linux user/network namespace with loopback as the only interface and no default routes, clean HOME and allowlisted environment, no credentials. On ephemeral GitHub runners only, a permitted sudo/unshare fallback may set up that namespace and drops privileges before fixture work. It does not change host networking or owner configuration. The child must verify its network namespace differs from the parent, interfaces are exactly loopback, no IPv4/IPv6 default routes, clean home and no inherited credential variables. If unavailable, ENVIRONMENT_BLOCKED with actual reason; do not promote the ordinary rehearsal to CREATOR_INDEPENDENCE_SYNTHETIC_PASS. A passing synthetic isolated rehearsal is not owner acceptance, legal clearance, distributor acceptance, or proof against a privileged hostile OS.

## Recovery discipline

Schema 7 adds checksummed local recovery notes and an assertion supersession index. Backups with schema 5/6 remain restorable; migrate explicitly afterward. recovery-report distinguishes observed state and effective disposition. abandon-local ATTEMPT --reason TEXT --owner-confirmed-stopped only records a stopped owner-handoff annotation; it blocks later publication and does not delete/reset the original attempt or authorize retries. Do not abandon a running process; stop it first. Ambiguous provider operations remain blocked, actual credit delta unknown unless an observed receipt says otherwise. Synthetic adapter remains unqualified; no live acquisition.

## Audit scope and owner acceptance

Internal code and regression review are not independent Astra or Daybreak sign-off. Give both reviewers the exact candidate SHA/tree and the receipt from CI; reproduce each finding, distinguish tested from inferred. Challenge SQLite reservation boundaries, schema compatibility, backup manifest mutation, symlink races (trusted local filesystem boundary), no-clobber publication, HTTP host/origin/CSRF, media route/range, secret exclusion, stale plans, receipt and recovery replay. No automatic repair. No generic shell/uploads or network operations. Long full-verification/export requests can block the single-threaded console; local account trust boundary remains. Backup includes the entire private catalogue; arbitrary owner metadata may contain secrets. Verify after restore and never distribute backup files.

Owner checklist before v1.0.0:
1. Review and merge dependency PRs in order; verify final exact main head, rerun matrix and trials.
2. Make two independent backups (separate devices), verify each and record snapshot IDs.
3. Disconnect network and provider credentials; restore to a new directory on another device where practical. Never delete the real original to test recovery.
4. Verify restored vault, inspect real album, reconstruct package, compare manifests to reference and check actual playback/artwork/lyrics/credits in browser.
5. Review unresolved rights, identifier gaps, original format and distributor requirements; no implied clearance.
6. Independent adversarial review and owner acceptance explicitly recorded. Only then consider v1.0.0. Keep previous backups and logs private.

ARCHIVE-010 rehearsal uses a synthetic completed browser-classified WAV and locally constructed generic ZIP, with explicit provider identity assertions. It checks handoff provenance and original ZIP bytes after restoring the disposable source vault in addition to original media hashes, package manifest identity and console HTTP inspection. The original mixed/adversarial lanes continue exercising legacy preservation. No historical private reference digest or actual official ZIP enters the fixtures.
