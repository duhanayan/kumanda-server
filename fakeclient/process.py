"""Starts the fake client as its own process, so that the desktop's real discovery code finds it.

    with FakeProcess() as fake:         # waits until it listens
        fake.port, fake.token           # what discovery should find
        fake.control("POST", "match_found", {"delay": 2})

How the desktop finds a client, and how this satisfies it:

- macOS and Linux: it reads `ps -A -o args=` and takes the line that contains `LeagueClientUx` and `--app-port=`.
  The fake is started as `python -m fakeclient run --ux-name=LeagueClientUx --app-port=N
  --remoting-auth-token=T`, so its own arguments are that line.
- Windows: it lists processes by image name (`LeagueClientUx.exe`) and reads the `lockfile` next to that
  executable; the pid in the lockfile must be a running League process. So the fake must BE a process named
  LeagueClientUx.exe: `windows_client_folder` copies the Python interpreter under that name into a new folder,
  together with the interpreter's DLLs, and adds a `pyvenv.cfg` that points at the real installation (the same
  mechanism a virtual environment uses), so the copy finds the standard library. Installed packages
  (cryptography) are reached through PYTHONPATH. The fake writes the lockfile itself (`--lockfile`), with its
  own pid. Nothing is installed and nothing outside the temporary folder is touched. A PyInstaller build would
  also work, but needs PyInstaller on the runner and a build step of a minute; a copy takes milliseconds.

A computer that runs the real desktop app at the same time will also see this process as a League client for as
long as it runs: keep such runs short and the fake in phase None (tests/test_fakeclient_process.py does).
"""

import base64
import glob
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE_NAME = "LeagueClientUx.exe"


def windows_client_folder(folder):
    """Makes `folder`/LeagueClientUx.exe: a copy of the running Python interpreter that works from there.
    Returns the path of the executable."""
    base_exe = getattr(sys, "_base_executable", None) or sys.executable
    base_dir = os.path.dirname(os.path.abspath(base_exe))
    exe = os.path.join(folder, EXE_NAME)
    shutil.copy2(base_exe, exe)
    for pattern in ("python*.dll", "vcruntime*.dll"):
        for dll in glob.glob(os.path.join(base_dir, pattern)):
            shutil.copy2(dll, folder)
    with open(os.path.join(folder, "pyvenv.cfg"), "w", encoding="utf-8") as f:
        f.write(f"home = {base_dir}\ninclude-system-site-packages = false\n"
                f"version = {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}\n")
    return exe


class FakeProcess:
    def __init__(self, mode="real", rate=1.0, live=True, extra_args=(), startup_timeout=60.0):
        self.mode, self.rate, self.live = mode, rate, live
        self.extra_args = list(extra_args)
        self.startup_timeout = startup_timeout
        self.port = self.token = self.live_port = self.pid = None
        self.folder = None      # Windows: the folder with LeagueClientUx.exe and the lockfile
        self.proc = None
        self._tmp = None
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False
        self._ctx.verify_mode = ssl.CERT_NONE

    def start(self):
        # realpath: on Windows the temporary folder may come in its short form (RUNNER~1), the process list has the
        # long one.
        self._tmp = os.path.realpath(tempfile.mkdtemp(prefix="fakeclient-"))
        ready = os.path.join(self._tmp, "ready.json")
        token = secrets.token_hex(12)
        env = dict(os.environ)
        # The copy of the interpreter (Windows) has no site-packages of its own.
        env["PYTHONPATH"] = os.pathsep.join([ROOT] + [p for p in sys.path if p and os.path.isdir(p)])
        exe = sys.executable
        # The port must be in the arguments (that is where the desktop reads it), so it is chosen here.
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        args = ["-m", "fakeclient", "run", "--ux-name=LeagueClientUx", f"--app-port={port}",
                f"--remoting-auth-token={token}", f"--mode={self.mode}", f"--rate={self.rate}",
                f"--ready-file={ready}"]
        args.append("--no-live" if not self.live else "--live-port=0")
        if sys.platform.startswith("win"):
            self.folder = os.path.join(self._tmp, "League of Legends")
            os.makedirs(self.folder)
            exe = windows_client_folder(self.folder)
            args.append(f"--lockfile={self.folder}")
        # Its output goes to a file, not a pipe: nobody reads a pipe while it runs, and a full pipe would block it.
        # If it has not reported ready after a while it writes where every thread is (see __main__), so a slow or
        # stuck start on a build machine can be told apart.
        env["FAKECLIENT_START_TRACE"] = str(max(5, int(self.startup_timeout * 0.6)))
        self._err_path = os.path.join(self._tmp, "stderr.txt")
        with open(self._err_path, "wb") as err_file:
            self.proc = subprocess.Popen([exe] + args + self.extra_args, cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
                                         stderr=err_file)
        started = time.monotonic()
        deadline = started + self.startup_timeout
        while not os.path.exists(ready):
            code = self.proc.poll()
            if code is not None or time.monotonic() > deadline:
                waited = time.monotonic() - started
                output = self._stderr_text()
                self.stop()
                how = f"ended with exit code {code}" if code is not None else f"was not ready after {waited:.0f} s"
                raise RuntimeError(f"the fake client did not start ({how}). Its output:\n{output}")
            time.sleep(0.02)
        with open(ready, encoding="utf-8") as f:
            info = json.load(f)
        self.port, self.token, self.live_port, self.pid = info["port"], info["token"], info["livePort"], info["pid"]
        return self

    def request(self, method, path, body=None, timeout=10):
        """(status, data) of a request to the fake (client API or control API)."""
        data = json.dumps(body).encode() if body is not None else None
        auth = "Basic " + base64.b64encode(f"riot:{self.token}".encode()).decode()
        req = urllib.request.Request(f"https://127.0.0.1:{self.port}{path}", data=data, method=method,
                                     headers={"Authorization": auth, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ctx) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            with e:
                raw = e.read()
            return e.code, json.loads(raw) if raw else None

    def control(self, method, name, args=None):
        status, data = self.request(method, f"/__fake/{name}", args if method == "POST" else None)
        if status != 200:
            raise RuntimeError(f"control {name}: {status} {data}")
        return data["result"] if method == "POST" else data

    def _stderr_text(self):
        try:
            with open(self._err_path, encoding="utf-8", errors="replace") as f:
                return f.read()[-6000:]
        except (OSError, AttributeError, TypeError):
            return ""

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            try:
                if self.port:
                    self.request("POST", "/__fake/shutdown", {}, timeout=2)
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001 - it must end either way
                proc.kill()
                proc.wait(timeout=5)
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
