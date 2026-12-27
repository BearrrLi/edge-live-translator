"""Download/check a faster-whisper model for the portable bootstrap."""
from __future__ import annotations

import argparse
import os
import sys

# Keep downloads simple over restricted/corporate networks (no Xet CAS).
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "300")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--cache-dir", required=True)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()

    try:
        from faster_whisper.utils import download_model
    except Exception as exc:
        print(f"cannot import faster_whisper: {exc}", file=sys.stderr)
        return 2

    endpoint = os.environ.get("HF_ENDPOINT") or "default"
    if args.check_only:
        try:
            path = download_model(args.model, cache_dir=args.cache_dir, local_files_only=True)
            print(f"MODEL_LOCAL {path}")
            return 0
        except Exception as exc:
            print(f"model not local: {type(exc).__name__}")
            return 1

    try:
        path = download_model(args.model, cache_dir=args.cache_dir, local_files_only=True)
        print(f"MODEL_LOCAL {path}")
        return 0
    except Exception:
        pass
    try:
        path = download_model(args.model, cache_dir=args.cache_dir)
        print(f"MODEL_DOWNLOADED endpoint={endpoint} path={path}")
        return 0
    except Exception as exc:
        print(f"model download failed via {endpoint}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
