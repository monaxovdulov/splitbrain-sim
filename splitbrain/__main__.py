from __future__ import annotations

import argparse
import json
from pathlib import Path

from .orchestrator import Orchestrator
from .verify import verify_case


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="splitbrain")
    sub = parser.add_subparsers(dest="cmd", required=True)

    demo = sub.add_parser("demo", help="run the built-in simulation case")
    demo.add_argument("--dir", default="demo_case")
    demo.add_argument("--task", default="SIM-001")

    verify = sub.add_parser("verify", help="verify receipts in a case directory")
    verify.add_argument("--dir", default="demo_case")

    args = parser.parse_args(argv)

    if args.cmd == "demo":
        case_dir = Path(args.dir)
        orch = Orchestrator(case_dir)
        try:
            result = orch.run(args.task)
        finally:
            orch.close()
        verification = verify_case(case_dir)
        print(
            json.dumps(
                {"result": result, "verification": verification},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if verification["ok"] else 1

    if args.cmd == "verify":
        verification = verify_case(Path(args.dir))
        print(json.dumps(verification, ensure_ascii=False, indent=2))
        return 0 if verification["ok"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
