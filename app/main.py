"""NORYX application entrypoint."""

from __future__ import annotations

import signal
import sys

from app.bootstrap import create_runtime


def main() -> int:
    runtime = create_runtime(sys.argv)

    def _sigint_handler(_signum: int, _frame: object) -> None:
        runtime.controller.requestShutdown()

    signal.signal(signal.SIGINT, _sigint_handler)
    return runtime.app.exec()


if __name__ == "__main__":
    sys.exit(main())
