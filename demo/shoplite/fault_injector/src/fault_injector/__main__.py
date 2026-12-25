"""Entry point: `python -m fault_injector`."""

import sys

from fault_injector.cli import main

if __name__ == "__main__":
    sys.exit(main())
