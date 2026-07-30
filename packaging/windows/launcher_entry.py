from __future__ import annotations

import sys


def main() -> int:
    arguments = sys.argv[1:]
    if arguments[:1] == ["--internal-helper"]:
        from verified_rag.isolated_entrypoints import run_internal_helper

        if len(arguments) < 2:
            print("Missing internal helper name", file=sys.stderr)
            return 64
        return run_internal_helper(arguments[1], arguments[2:])

    from verified_rag.launcher import main as launcher_main

    return launcher_main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
