"""The `axon` entry point. Tab commands start without the daemon's dependencies."""

import sys

TAB_COMMANDS = ("deliver", "waiting", "rex-hook", "register-pi", "sweep", "whoami")


def cli(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in TAB_COMMANDS:
        from . import tabs

        return tabs.main(args)
    from .main import cli as daemon_cli

    return daemon_cli(argv)


if __name__ == "__main__":
    sys.exit(cli())
