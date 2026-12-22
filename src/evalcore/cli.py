"""`evalcore …`"""

import argparse
import contextlib
import errno
import os
import signal
import socket
import sys
import webbrowser
from pathlib import Path

from evalcore.handrun import install, registry
from evalcore.store import Store

HOST, PORT = "127.0.0.1", 8300
REPOSITORY = Path(__file__).parents[2]
TOOL_ENV = REPOSITORY / ".eval-env"  # programs that agents may use, such as dbt; scripts/setup.sh makes it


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
    return Path(os.environ.get("EVALCORE_DATA") or REPOSITORY / "data").absolute()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evalcore")
    areas = parser.add_subparsers(required=True)
    serve = areas.add_parser("serve", help="open the web pages and run what is queued")
    serve.add_argument("--port", type=int, default=PORT)
    serve.add_argument("--data", type=Path, help="the data folder, instead of the usual one")
    serve.add_argument("--no-open", action="store_true", help="don't open a browser")
    serve.set_defaults(run=_serve)
    handrun = areas.add_parser("handrun", help="log your own Claude Code sessions")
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


def _serve(args: argparse.Namespace) -> None:
    """Pages and worker in this one process, until Ctrl-C or another signal to end. No agent may outlive it."""
    import uvicorn  # these load slowly, and the other commands don't need them

    from evalcore import background, grading, jobs, runner, runqueue, web

    with _listen(args.port) as listening:
        store = Store(args.data or data_dir())
        agent = runner.ClaudeCodeRunner(tool_env=TOOL_ENV if TOOL_ENV.is_dir() else None)
        worker = jobs.Worker(store, agent, grading.grade_run)
        address = f"http://{HOST}:{listening.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(web.create_app(store, worker), log_level="warning", lifespan="off"))
        for how in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(how) is not signal.SIG_IGN:  # `nohup` wants it to go on
                signal.signal(how, server.handle_exit)
        print(f"Agent folders are at {address}\nData: {store.dir}\nStop with Ctrl-C.")
        print(_waiting(runqueue.waiting(store)), end="", flush=True)
        worker.start()
        try:
            if not args.no_open:
                webbrowser.open(address)  # it waits, because the port already listens
            server.run(sockets=[listening])
        finally:
            with contextlib.suppress(OSError):  # the terminal may be closed
                print("Stopping. Runs that are going on go back into the queue.", flush=True)
            background.stop()
            worker.stop()


def _waiting(tries: int) -> str:
    """They use the subscription, so nobody should be surprised by them."""
    if not tries:
        return ""
    return "1 try is waiting and will be run.\n" if tries == 1 else f"{tries} tries are waiting and will be run.\n"


def _listen(port: int) -> socket.socket:
    """Only this computer can connect."""
    listening = socket.socket()
    listening.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # a stopped server holds its port for a while
    try:
        listening.bind((HOST, port))
        listening.listen()
    except OSError as error:
        listening.close()
        if error.errno == errno.EADDRINUSE:
            raise ValueError(f"Port {port} is taken. Choose another one with --port.") from error
        raise
    except OverflowError as error:
        listening.close()
        raise ValueError(f"There is no port {port}. Choose one from 1 to 65535.") from error
    return listening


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
