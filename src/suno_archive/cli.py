"""JSON CLI with explicit vault paths and nonzero failure status."""
import argparse
import json
import sqlite3
import sys

from . import __version__
from .vault import Vault
from . import observatory, preservation, ledger, foundry, console, phoenix, workbench, recovery, handoff

def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline creator archive")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--vault", required=True, help="external vault directory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    imp = commands.add_parser("import", help="preserve one local audio-bearing file")
    imp.add_argument("source")
    imp.add_argument("--track", help="explicit existing local track UUID")
    imp.add_argument("--title", help="title for new track")
    commands.add_parser("list")
    commands.add_parser("verify")
    commands.add_parser("migrate", help="upgrade an existing vault to schema v8")
    inv = commands.add_parser("inventory-import", help="import a normalized read-only MCP inventory")
    inv.add_argument("source")
    commands.add_parser("inventory-list", help="list preserved inventory snapshots")
    link = commands.add_parser("link", help="assert a provider song/local track association")
    link.add_argument("snapshot")
    link.add_argument("song")
    link.add_argument("track")
    rec = commands.add_parser("reconcile", help="measure local byte coverage of one snapshot")
    rec.add_argument("snapshot")
    plan = commands.add_parser("plan", help="offline deterministic acquisition plan")
    plan.add_argument("snapshot")
    plan.add_argument("--format", choices=preservation.FORMATS, required=True)
    plan.add_argument("--entitlements", help="optional local JSON mapping song UUID to evidence label")
    preserve = commands.add_parser("preserve-file", help="preserve an authorized local original")
    preserve.add_argument("snapshot")
    preserve.add_argument("song")
    preserve.add_argument("source")
    preserve.add_argument("--format", choices=preservation.FORMATS, required=True)
    preserve.add_argument("--plan-id", required=True)
    preserve.add_argument("--sha256", required=True)
    preserve.add_argument("--size", type=int, required=True)
    preserve.add_argument("--entitlement", choices=preservation.ENTITLEMENTS, default="unknown")
    preserve.add_argument("--owner-authorized", action="store_true")
    commands.add_parser("receipts", help="list durable acquisition states and receipts")
    ledger.add_commands(commands)
    foundry.add_commands(commands)
    phoenix.add_commands(commands)
    workbench.add_commands(commands)
    recovery.add_commands(commands)
    handoff.add_commands(commands)
    web = commands.add_parser("serve", help="loopback-only local Creator's Console")
    web.add_argument("--port", type=int, default=8765)
    web.add_argument("--export-root", help="explicitly enable package exports to this existing private directory")
    web.add_argument("--enable-edits",action="store_true")
    web.add_argument("--import-root")
    web.add_argument("--backup-root")
    args = parser.parse_args(argv)
    try:
        vault = Vault(args.vault)
        if args.command == "serve":
            console.serve(vault, args.port, args.export_root, enable_edits=args.enable_edits,
                          import_root=args.import_root, backup_root=args.backup_root)
            return 0
        if args.command == "init":
            vault.initialize()
            result = {"initialized": True, "vault": str(vault.root)}
        elif args.command == "import":
            result = vault.import_file(args.source, track_id=args.track, title=args.title)
        elif args.command == "list":
            result = vault.catalogue()
            for row in result:
                row["metadata"] = json.loads(row["metadata"])
        elif args.command == "migrate":
            result = observatory.migrate(vault)
        elif args.command == "inventory-import":
            result = observatory.import_inventory(vault, args.source)
        elif args.command == "inventory-list":
            result = observatory.snapshots(vault)
        elif args.command == "link":
            result = observatory.link(vault, args.snapshot, args.song, args.track)
        elif args.command == "reconcile":
            result = observatory.reconcile(vault, args.snapshot)
        elif args.command == "plan":
            hints = observatory.load_inventory(args.entitlements) if args.entitlements else None
            result = preservation.plan(vault, args.snapshot, args.format, entitlements=hints)
        elif args.command == "preserve-file":
            selected = preservation.plan_one(vault, args.snapshot, args.song, args.format,
                                             entitlement=args.entitlement)
            if selected["plan_id"] != args.plan_id:
                raise ValueError("stale or unknown plan id")
            result = preservation.preserve_file(vault, selected, args.source, args.sha256,
                                                args.size, approved=args.owner_authorized)
        elif args.command == "receipts":
            result = preservation.receipts(vault)
        elif args.command in handoff.COMMANDS:
            result = handoff.dispatch(vault, args)
        elif args.command in recovery.COMMANDS:
            result = recovery.dispatch(vault, args)
        elif args.command in workbench.COMMANDS:
            result = workbench.dispatch(vault, args)
        elif args.command in phoenix.COMMANDS:
            result = phoenix.dispatch(vault, args)
        elif args.command in foundry.COMMANDS:
            result = foundry.dispatch(vault, args)
        elif args.command in ledger.COMMANDS:
            result = ledger.dispatch(vault, args)
        else:
            result = vault.verify()
        print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
        return 1 if args.command in ("verify", "package-verify", "backup-verify") and not result["ok"] else 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1
