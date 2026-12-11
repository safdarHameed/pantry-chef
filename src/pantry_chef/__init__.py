"""Pantry Chef: cook for everyone at the table with what you have, on Relate by Neo4j."""

import sys


def main() -> None:
    from .cli import main as _main

    sys.exit(_main())
