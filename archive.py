"""Source-checkout entry point; no installation or network required."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from suno_archive.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
