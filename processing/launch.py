"""Docker entry point. New processing modules inherit monitoring automatically."""

import os
import runpy
import sys

from .job_logs import run_logged, task
from .opencode_runtime import runtime


def main(command):
    info = task(command)
    if info is None:
        # Interactive setup, credentials and diagnostics must never be logged.
        os.execvp(command[0], command)
    module = command[2]
    sys.argv = [module, *command[3:]]

    def execute():
        if module == "processing.cli":
            # The CLI has its own __main__ wrapper for direct invocations.
            from .cli import main as cli_main

            cli_main()
        else:
            runpy.run_module(module, run_name="__main__", alter_sys=True)

    with runtime(os.environ.get("RUSLEX_OPENCODE_MODE") or "standalone"):
        return run_logged(execute, info=info)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
