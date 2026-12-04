#!/usr/bin/env python3
"""Set the LLM base_url and model in clipfinish.toml (in place).

Used by the GitHub Actions workflow so the Web UI can send the endpoint
and model id per run (plain text) instead of only from env secrets.
Only the two lines under the [llm] section change; everything else in
the file is preserved byte for byte, including comments.

Usage:
    python3 tools/set_llm.py --base-url https://token.sensenova.ai/v1 \
        --model sensenova-6.8-flash-lite [--config clipfinish.toml]
"""
import argparse
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--config", default="clipfinish.toml")
    args = ap.parse_args()

    path = Path(args.config)
    lines = path.read_text().splitlines(keepends=True)
    section = None
    changed = {"base_url": False, "model": False}
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
        if section == "llm":
            for key, value in (("base_url", args.base_url), ("model", args.model)):
                if stripped.startswith(key) and "=" in stripped:
                    indent = line[: len(line) - len(line.lstrip())]
                    out.append(f'{indent}{key} = "{value}"\n')
                    changed[key] = True
                    break
            else:
                out.append(line)
        else:
            out.append(line)
    if not all(changed.values()):
        missing = [k for k, v in changed.items() if not v]
        print(f"ERROR: could not find {missing} under [llm] in {path}", file=sys.stderr)
        return 1
    path.write_text("".join(out))
    print(f"LLM set in {path}: {args.base_url} / {args.model}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
