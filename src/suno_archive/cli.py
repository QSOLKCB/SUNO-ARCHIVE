"""JSON CLI with explicit vault paths and nonzero failure status."""
import argparse
import json
import sqlite3
import sys

from . import __version__
from .vault import Vault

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
    args = parser.parse_args(argv)
    try:
        vault = Vault(args.vault)
        if args.command == "init":
            vault.initialize()
            result = {"initialized": True, "vault": str(vault.root)}
        elif args.command == "import":
            result = vault.import_file(args.source, track_id=args.track, title=args.title)
        elif args.command == "list":
            result = vault.catalogue()
            for row in result:
                row["metadata"] = json.loads(row["metadata"])
        else:
            result = vault.verify()
        print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
        return 1 if args.command == "verify" and not result["ok"] else 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1
