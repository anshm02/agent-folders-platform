"""`evalcore …`"""

import argparse
import contextlib
import errno
import os
import shlex
import signal
import socket
import sys
import webbrowser
from pathlib import Path

from evalcore import adding, cases, folders
from evalcore.handrun import install, registry
from evalcore.store import Store

HOST, PORT = "127.0.0.1", 8300
PROGRAM = "uv run evalcore"  # `evalcore` alone isn't on the PATH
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
    serve = areas.add_parser("serve", help="open the app and run what is queued")
    serve.add_argument("--port", type=int, default=PORT)
    _add_data(serve)
    serve.add_argument("--no-open", action="store_true", help="don't open a browser")
    serve.add_argument("--workbench", action="store_true", help="open the technical pages instead: runs, grader, versions")
    serve.set_defaults(run=_serve)
    _add_folder_commands(areas)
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


def _add_folder_commands(areas) -> None:
    commands = areas.add_parser("folder", help="the folders that are tested").add_subparsers(required=True)
    add = commands.add_parser("add", help="add a folder with a skill or an agent, or record its new version")
    add.add_argument("path", type=Path)
    add.add_argument("--title", help="what the pages call it")
    add.add_argument("--setup", type=Path, help="a YAML file with its stages, fake tools and variables")
    add.set_defaults(run=_add_folder)
    listing = commands.add_parser("list", help="show the folders that were added")
    listing.set_defaults(run=_list_folders)
    samples = areas.add_parser("samples", help="add the sample folders with their tests")
    samples.set_defaults(run=_add_samples)
    for command in (add, listing, samples):
        _add_data(command)


def _add_data(command: argparse.ArgumentParser) -> None:
    command.add_argument("--data", type=Path, help="the data folder, instead of the usual one")


def _add_folder(args: argparse.Namespace) -> None:
    source, data = folders.absolute(args.path), args.data or data_dir()
    adding.check_folder(source, data)  # before the store is opened, because that makes the data folder
    setup = adding.read_setup(args.setup) if args.setup else None
    store = Store(data)
    known = folders.find(store, source)
    folder = adding.add_folder(store, source, args.title, setup)
    version = folders.current_version(store, folder["id"])["number"]
    done = "was already added. Its live version is" if known else "was added as"
    print(f"{folder['name']} ({folder['id']}) {done} v{version}.\nSee it with: {_serve_command(args)}")


def _list_folders(args: argparse.Namespace) -> None:
    store = Store(args.data or data_dir())
    found = folders.list_all(store)
    if not found:
        print(f"There are no folders yet. Add one with: {PROGRAM} folder add <path>")
    for folder in found:
        version = folders.current_version(store, folder["id"])["number"]
        tests = adding.count_tests(len(cases.in_use(store, folder["id"])))
        print(f"{folder['id']} · {folder['name']} · v{version} · {tests} · {folder['path']}")


def _add_samples(args: argparse.Namespace) -> None:
    for line in adding.add_samples(Store(args.data or data_dir())):
        print(line)
    print(f"Read and approve the drafts with: {_serve_command(args)}")


def _serve_command(args: argparse.Namespace) -> str:
    return f"{PROGRAM} serve" + (f" --data {shlex.quote(str(args.data))}" if args.data else "")


def _serve(args: argparse.Namespace) -> None:
    """Pages and worker in this one process, until Ctrl-C or another signal to end. No agent may outlive it."""
    import uvicorn  # these load slowly, and the other commands don't need them

    from evalcore import background, grading, jobs, runner, runqueue, ui, web

    with _listen(args.port) as listening:
        store = Store(args.data or data_dir())
        agent = runner.ClaudeCodeRunner(tool_env=TOOL_ENV if TOOL_ENV.is_dir() else None)
        worker = jobs.Worker(store, agent, grading.grade_run)
        address = f"http://{HOST}:{listening.getsockname()[1]}"
        app = (web if args.workbench else ui).create_app(store, worker)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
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
