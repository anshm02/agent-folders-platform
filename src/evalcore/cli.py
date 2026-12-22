"""`evalcore …`"""

import argparse
import os
import sys
from pathlib import Path

from evalcore.handrun import install, registry
from evalcore.store import Store


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        args.run(args)
    except (ValueError, OSError) as error:
        print(f"evalcore: {error}", file=sys.stderr)
        return 1
    return 0


def data_dir() -> Path:
    """`data/` in the repository, unless EVALCORE_DATA names another folder."""
    return Path(os.environ.get("EVALCORE_DATA") or Path(__file__).parents[2] / "data").absolute()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evalcore")
    handrun = parser.add_subparsers(required=True).add_parser("handrun", help="log your own Claude Code sessions")
    commands = handrun.add_subparsers(required=True)
    for name, run, about in [
        ("install", _install, "add the hook to your Claude Code settings"),
        ("uninstall", _uninstall, "take it out again"),
        ("status", _status, "say whether it is installed"),
    ]:
        command = commands.add_parser(name, help=about)
        command.add_argument("--settings", type=Path, default=Path.home() / ".claude" / "settings.json")
        command.set_defaults(run=run)
    command = commands.add_parser("settings", help="write a separate file for `claude --settings`")
    command.add_argument("--out", type=Path, required=True)
    command.set_defaults(run=_write_settings)
    return parser


def _install(args: argparse.Namespace) -> None:
    if ".worktrees" in install.HOOK.parts:
        raise ValueError(
            f"Install from the main checkout. This one is under .worktrees/ and won't stay: {install.HOOK}"
        )
    registry.write(Store(data_dir()))  # for folders that were registered before
    install.install(args.settings, data_dir())
    print(f"Added the hook to {args.settings}. Sessions that use a registered folder are kept in {data_dir()}.")


def _uninstall(args: argparse.Namespace) -> None:
    install.uninstall(args.settings)
    print(f"The hook is not in {args.settings} any more.")


def _status(args: argparse.Namespace) -> None:
    print(install.status(args.settings, data_dir()))


def _write_settings(args: argparse.Namespace) -> None:
    registry.write(Store(data_dir()))
    install.write_settings(args.out, data_dir())
    print(f"Start a logged session with: claude --settings '{args.out}'")
