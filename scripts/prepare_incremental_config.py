"""Write a minimal non-secret config for a dedicated incremental test schema."""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from eduagent.config import EduAgentConfig


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if not re.fullmatch(r"eduagent_inc_[a-z0-9_]{1,48}",args.schema):
        parser.error("--schema must match eduagent_inc_<unique_suffix>")
    # Validate exactly the strict runtime model; the DSN remains process-only.
    cfg=EduAgentConfig.model_validate({"storage":{"enabled":True,
        "dsn_env":"EDUAGENT_INCREMENTAL_TEST_DSN","schema":args.schema,
        "connect_timeout_seconds":5,"allow_schema_create":False},
        "ai":{"provider":"ollama","mode":"local","base_url":"http://127.0.0.1:11434",
            "models":{"default":"qwen3.5:4b"},"cloud_enabled":False,"allow_fallback":False}})
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(
        "storage:\n"
        "  enabled: true\n"
        "  dsn_env: EDUAGENT_INCREMENTAL_TEST_DSN\n"
        f"  schema: {cfg.storage.schema_name}\n"
        "  connect_timeout_seconds: 5\n"
        "  allow_schema_create: false\n"
        "ai:\n"
        "  provider: ollama\n"
        "  mode: local\n"
        "  base_url: http://127.0.0.1:11434\n"
        "  models:\n"
        "    default: qwen3.5:4b\n"
        "  cloud_enabled: false\n"
        "  allow_fallback: false\n",encoding="utf-8")
    print(f"Wrote isolated incremental config: {args.output}")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
