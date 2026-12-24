"""Command line of the fake League client.

    python -m fakeclient run [--app-port=N] [--remoting-auth-token=T] [--live-port=2999] [--mode=real|fixed]
                             [--rate=1.0] [--lockfile=FOLDER] [--ready-file=PATH]
    python -m fakeclient routes        prints the endpoint table (Markdown) of the README

`run` serves the simulated client until it is stopped (Ctrl+C, or POST /__fake/shutdown). Its options have the
names of the real client's own process arguments on purpose: the desktop app finds the client by reading the
arguments of the process whose command line contains `LeagueClientUx`, and takes `--app-port=` and
`--remoting-auth-token=` from them. `fakeclient.process` starts it that way for tests.
"""

import argparse
import json
import os
import signal
import sys

from fakeclient import httpd, live, world


def run(argv):
    ap = argparse.ArgumentParser(prog="python -m fakeclient run", description="Serves a simulated League client.")
    ap.add_argument("--app-port", type=int, default=0, help="port of the client API (0: a free one)")
    ap.add_argument("--remoting-auth-token", default=None, help="password of the client API (default: random)")
    ap.add_argument("--live-port", type=int, default=live.DEFAULT_PORT, help="port of the in-game data service "
                    "(default 2999, where the desktop looks for it; 0: a free one. Do not leave 2999 on a computer "
                    "where a real game may run)")
    ap.add_argument("--no-live", action="store_true", help="no in-game data service")
    ap.add_argument("--mode", choices=world.MODES, default="real", help="real: the real client's quirks; "
                    "fixed: leaving a custom champion select works")
    ap.add_argument("--rate", type=float, default=1.0, help="clock speed: world seconds per real second")
    ap.add_argument("--lockfile", default=None, metavar="FOLDER", help="write the client's `lockfile` into this "
                    "folder (Windows: the desktop reads it next to LeagueClientUx.exe)")
    ap.add_argument("--ready-file", default=None, help="write {port, token, livePort, pid} here once listening")
    ap.add_argument("--ux-name", default="LeagueClientUx", help="only there to appear in the process arguments, "
                    "like on the real client")
    args = ap.parse_args(argv)

    # Set by fakeclient.process: if the start takes this long, write where every thread is to stderr (once).
    trace_after = os.environ.get("FAKECLIENT_START_TRACE")
    if trace_after:
        import faulthandler
        faulthandler.dump_traceback_later(float(trace_after), exit=False)

    fake = httpd.FakeClient(port=args.app_port, token=args.remoting_auth_token,
                            live_port=None if args.no_live else args.live_port, mode=args.mode, rate=args.rate)
    fake.start()
    lockfile = os.path.join(args.lockfile, "lockfile") if args.lockfile else None
    try:
        if lockfile:
            with open(lockfile, "w", encoding="utf-8") as f:
                f.write(fake.lockfile_text())
        info = {"port": fake.port, "token": fake.token, "livePort": fake.live_port, "pid": os.getpid()}
        if args.ready_file:
            tmp = args.ready_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(info, f)
            os.replace(tmp, args.ready_file)
        if trace_after:
            faulthandler.cancel_dump_traceback_later()
        # The password is not printed: it is in the process arguments or the ready file for whoever may know it.
        print(f"fake League client: https://127.0.0.1:{fake.port} (mode {args.mode}, in-game data port "
              f"{fake.live_port}, pid {os.getpid()})", flush=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, lambda *_: fake.stopped.set())
            except (ValueError, OSError):
                pass
        while not fake.stopped.wait(0.5):
            pass
    finally:
        if not fake.stopped.is_set() or fake._server is not None:
            fake.stop()
        if lockfile:
            try:
                os.remove(lockfile)
            except OSError:
                pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["routes"]:
        print(world.routes_markdown())
        return 0
    if argv[:1] == ["run"]:
        run(argv[1:])
        return 0
    print(__doc__.strip())
    return 2


if __name__ == "__main__":
    sys.exit(main())
