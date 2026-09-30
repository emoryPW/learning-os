"""Write the app's OpenAPI document: `python -m app.openapi_dump --out PATH` (used by the frontend type generator).

Builds the app against a throw-away data directory, so it never touches (or creates) real user data or tokens.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from .config import Config
from .main import create_app


def build_openapi() -> dict:
    with tempfile.TemporaryDirectory(prefix="learning-os-openapi-") as tmp:
        cfg = Config(data_dir=Path(tmp) / "data", static_dir=Path(tmp) / "no-static")
        return create_app(cfg).openapi()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dump the Learning OS OpenAPI schema as JSON.")
    parser.add_argument("--out", required=True, help="output file path, or '-' for stdout")
    args = parser.parse_args(argv)
    text = json.dumps(build_openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.out == "-":
        sys.stdout.write(text)
    else:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
