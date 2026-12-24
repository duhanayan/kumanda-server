"""League Remote - moves an install from its old name (Kumanda, before 1.7.3) to League Remote.

How an older install gets here: desktops before 1.7.3 update only from Kumanda-*.zip and check its layout, so every
release also carries that zip in the old layout with the new code inside (see kumanda_update). After such an update
the new code starts as Kumanda.exe or from Kumanda.app, and this module finishes the move.

Windows (running as ...\\Kumanda.exe; the old-layout zip put League Remote.exe next to it):
  1. Firewall. Rules name the program path, so League Remote.exe would be blocked where Kumanda.exe was allowed, and
     the phone could no longer connect. If Kumanda.exe has an allow rule, the move waits for the user: the window's
     firewall banner explains it and its Allow button (one UAC approval) adds the rule for League Remote.exe and
     removes the old ones; then the move starts. Until then the app keeps working as Kumanda.exe and keeps updating
     (kumanda_update picks the old-layout zip for it). Without an allow rule for Kumanda.exe (firewall off, never
     allowed, or blocked anyway) nothing is lost, and the move starts at once.
  2. The move. A small script waits for this process to quit, renames the folder when it is called "Kumanda" (a zip
     install; never the installer's folder, whose path the uninstaller remembers, and never over an existing folder),
     deletes Kumanda.exe and Kumanda.exe.config and starts League Remote.exe with the same arguments. If the rename
     fails the exe starts from the old folder; the app never stays closed.
  3. The new process (finish): points Start menu, desktop, startup and taskbar shortcuts that open the old exe at the
     new one, fixes the uninstaller's icon and deletes leftovers. The old "Kumanda" start-at-login value is replaced
     by kumanda_tray.
macOS (the bundle is called Kumanda.app): the script waits, renames the bundle to League Remote.app in the same folder
and opens it. If a League Remote.app is already there with at least this version, the old bundle is removed and that
one opens. Not writable (e.g. /Applications for a standard user): the app stays as it is. kumanda_tray replaces the old
LaunchAgent.
The data folder (Kumanda -> League Remote) is moved by kumanda_paths at start.

A marker file (rename.json in the data folder) carries the old paths to the new process.
Uses only the Python standard library (Windows parts import winreg / run PowerShell only on Windows).
"""

import json
import ntpath
import os
import posixpath
import plistlib
import subprocess
import sys

import kumanda_paths as names
import kumanda_update as update

MARKER = "rename.json"
INNO_APP_ID = "{6F1D3C2A-9B4E-4E7A-A5C1-3D8B2F0E7C41}"  # packaging/windows/installer.iss AppId
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall" + "\\" + INNO_APP_ID + "_is1"
FINISH_TRIES = 5  # starts that may retry the finishing steps before the marker is dropped

ENV_OLD_DIR = "KUMANDA_RENAME_OLD_DIR"
ENV_NEW_DIR = "KUMANDA_RENAME_NEW_DIR"
ENV_ARGS = "KUMANDA_RENAME_ARGS"
ENV_OLD_EXE = "KUMANDA_RENAME_OLD_EXE"
ENV_NEW_EXE = "KUMANDA_RENAME_NEW_EXE"


# ---------------------------------------------------------------------------
# Plans (pure: tested on every platform)
# ---------------------------------------------------------------------------
def _join(base, *parts):
    """ntpath.join that keeps forward slashes when [base] uses them (Windows accepts both; tests on macOS/Linux run
    with POSIX temp folders)."""
    path = ntpath.join(base, *parts)
    return path.replace("\\", "/") if "/" in base and "\\" not in base else path


def windows_plan(executable, exists=os.path.exists):
    """What to move on Windows, or None (not the old exe, or the new exe is not next to it).

    {"oldExe", "oldDir", "newDir", "newExe", "programs"}: newDir is the folder after the rename (the same folder unless
    it is a zip install called "Kumanda"); programs are the exe paths the firewall rule must cover (League Remote.exe
    in the old folder and in the new one, in case the folder rename fails)."""
    executable = str(executable or "")
    if not update.is_legacy_exe(executable):
        return None
    old_dir = ntpath.dirname(executable)
    if not old_dir or not exists(_join(old_dir, names.WIN_EXE)):
        return None
    new_dir = old_dir
    parent, base = ntpath.split(old_dir.rstrip("\\/"))
    if (base.lower() == names.LEGACY_APP_NAME.lower() and parent
            and not exists(_join(old_dir, "unins000.exe"))
            and not exists(_join(parent, names.APP_NAME))):
        new_dir = _join(parent, names.APP_NAME)
    programs = [_join(old_dir, names.WIN_EXE)]
    if new_dir != old_dir:
        programs.append(_join(new_dir, names.WIN_EXE))
    return {"oldExe": executable, "oldDir": old_dir, "newDir": new_dir,
            "newExe": _join(new_dir, names.WIN_EXE), "programs": programs}


def mac_plan(executable, current, exists=os.path.exists, writable=None, read_version=None):
    """What to move on macOS, or None. {"oldBundle", "newBundle", "mode"}: mode "rename" (move the bundle to the new
    name) or "replace" (a League Remote.app of at least [current] is already there: remove the old bundle)."""
    writable = writable or (lambda p: os.access(p, os.W_OK))
    read_version = read_version or bundle_version
    bundle = update.mac_bundle_path(executable)
    if not bundle or posixpath.basename(bundle) != names.LEGACY_MAC_BUNDLE:
        return None
    parent = posixpath.dirname(bundle)
    if not writable(parent) or not writable(bundle):
        return None
    target = posixpath.join(parent, names.MAC_BUNDLE)
    if exists(target):
        theirs, ours = update.parse_version(read_version(target)), update.parse_version(current)
        if theirs is None or ours is None or theirs < ours:
            return None  # an older or unknown copy is in the way: leave both as they are
        return {"oldBundle": bundle, "newBundle": target, "mode": "replace"}
    return {"oldBundle": bundle, "newBundle": target, "mode": "rename"}


def bundle_version(bundle):
    try:
        with open(posixpath.join(bundle, "Contents", "Info.plist"), "rb") as f:
            return str(plistlib.load(f).get("CFBundleShortVersionString") or "")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ""


# ---------------------------------------------------------------------------
# Scripts
# ---------------------------------------------------------------------------
def _wait_for(pid):
    return (f"try {{ $process = [System.Diagnostics.Process]::GetProcessById({int(pid)}) }} "
            "catch [System.ArgumentException] { exit 0 } catch { exit 1 }; "
            "try { if ($process.WaitForExit(60000)) { exit 0 }; exit 1 } catch { exit 1 }")


def win_script(pid):
    """Batch script for the move (ASCII only: the paths and arguments come from the environment, see win_env).

    Waits for [pid]; if it does not quit within a minute, the old app is still running and nothing is touched.
    Renames the folder (a few tries: WebView2 helpers may hold a file for a moment), deletes the old exe and its
    .config and starts League Remote.exe from wherever it ended up."""
    return "\r\n".join([
        "@echo off",
        f'"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -NonInteractive -Command '
        f'"{_wait_for(pid)}"',
        "if errorlevel 1 goto end",
        f'set "KUMANDA_RENAME_DIR=%{ENV_OLD_DIR}%"',
        f'if /i "%{ENV_NEW_DIR}%"=="%{ENV_OLD_DIR}%" goto moved',
        "set /a KUMANDA_RENAME_TRIES=0",
        ":try_move",
        f'move "%{ENV_OLD_DIR}%" "%{ENV_NEW_DIR}%" >NUL 2>&1 && (set "KUMANDA_RENAME_DIR=%{ENV_NEW_DIR}%" & goto moved)',
        "set /a KUMANDA_RENAME_TRIES+=1",
        "if %KUMANDA_RENAME_TRIES% geq 6 goto moved",
        "ping -n 2 127.0.0.1 >NUL",
        "goto try_move",
        ":moved",
        f'del /f /q "%KUMANDA_RENAME_DIR%\\{names.LEGACY_WIN_EXE}" >NUL 2>&1',
        f'del /f /q "%KUMANDA_RENAME_DIR%\\{names.LEGACY_WIN_EXE}.config" >NUL 2>&1',
        f'start "" "%KUMANDA_RENAME_DIR%\\{names.WIN_EXE}" %{ENV_ARGS}%',
        ":end",
        'del "%~f0"',
        "",
    ])


def win_env(plan, args=()):
    return {ENV_OLD_DIR: plan["oldDir"], ENV_NEW_DIR: plan["newDir"],
            ENV_ARGS: " ".join(update.win_quote(a) for a in args)}


def mac_script(pid, plan, args=(), env=None):
    """Shell script for the move: wait, rename (or remove the old copy), open the new bundle."""
    q = update.sh_quote
    old, new = plan["oldBundle"], plan["newBundle"]
    env_part = "".join(f" --env {q(f'{k}={v}')}" for k, v in sorted((env or {}).items()))
    args_part = (" --args " + " ".join(q(a) for a in args)) if args else ""
    if plan["mode"] == "replace":
        move = [f"rm -rf {q(old)}", f"app={q(new)}"]
    else:
        move = [f"if [ ! -e {q(new)} ] && mv {q(old)} {q(new)}; then app={q(new)}; else app={q(old)}; fi"]
    return "\n".join([
        "#!/bin/sh",
        f"while kill -0 {int(pid)} 2>/dev/null; do sleep 0.5; done",
        *move,
        'xattr -dr com.apple.quarantine "$app" 2>/dev/null',
        f'open -n "$app"{env_part}{args_part}',
        'rm -f "$0"',
        "",
    ])


# ---------------------------------------------------------------------------
# Running it
# ---------------------------------------------------------------------------
def read_marker(data_dir):
    try:
        with open(os.path.join(data_dir, MARKER), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_marker(data_dir, data):
    path = os.path.join(data_dir, MARKER)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _remove(path):
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def start_move(plan, data_dir, argv, platform=None, log=print, popen=subprocess.Popen):
    """Writes the marker and starts the move script; the caller must quit right after. True if the script started."""
    platform = platform or sys.platform
    args = update.relaunch_args(argv, "--background" in argv)
    write_marker(data_dir, {**plan, "platform": platform, "tries": 0})
    if platform == "darwin":
        script = os.path.join(data_dir, "rename.sh")
        env = {k: os.environ[k] for k in update.RELAUNCH_ENV if os.environ.get(k)}
        with open(script, "w", encoding="utf-8") as f:
            f.write(mac_script(os.getpid(), plan, args, env))
        popen(["/bin/sh", script], start_new_session=True, stdin=subprocess.DEVNULL, cwd=data_dir,
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    else:
        script = os.path.join(data_dir, "rename.cmd")
        with open(script, "w", encoding="ascii", newline="") as f:
            f.write(win_script(os.getpid()))
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # cwd outside the install folder: a process sitting in it would keep the folder from being renamed.
        popen(["cmd.exe", "/d", "/c", script], creationflags=flags, close_fds=True, cwd=data_dir,
              env={**os.environ, **win_env(plan, args)},
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log(f"  rename: moving to {names.APP_NAME}, the app will restart")
    _count("rename.started")
    return True


class Rename:
    """The move for this process. at_start() decides; on Windows with a firewall allow rule for Kumanda.exe the move
    waits (pending) until approve() is called after the firewall fix."""

    def __init__(self, data_dir, argv, current, executable=None, platform=None, frozen=None, firewall=None,
                 log=print, popen=subprocess.Popen):
        self.data_dir = data_dir
        self.argv = list(argv)
        self.current = current
        self.executable = executable or sys.executable
        self.platform = platform or sys.platform
        self.frozen = names.is_frozen() if frozen is None else frozen
        self.firewall = firewall
        self.log = log
        self.popen = popen
        self.plan = None
        self.pending = False

    def make_plan(self):
        if not self.frozen:
            return None
        if self.platform.startswith("win"):
            return windows_plan(self.executable)
        if self.platform == "darwin":
            return mac_plan(self.executable, self.current)
        return None

    def at_start(self):
        """"restart": the move script runs, quit now. "pending": waiting for the firewall approval. None: nothing."""
        try:
            self.plan = self.make_plan()
            if self.plan is None:
                return None
            if self.platform.startswith("win") and self.firewall is not None and self.firewall.has_allow_rule():
                self.pending = True
                self.firewall.rename_pending(self.plan["programs"], remove=[self.plan["oldExe"]])
                self.log("  rename: waiting for the firewall approval in the window")
                _count("rename.pending")
                return "pending"
            start_move(self.plan, self.data_dir, self.argv, self.platform, self.log, self.popen)
            return "restart"
        except Exception as e:  # noqa: BLE001 - the move is optional; the app keeps running under the old name
            self.log(f"  rename: not started ({type(e).__name__}: {e})")
            _report(e, "start")
            return None

    def approved(self):
        """The firewall now allows League Remote.exe: start the move. True if the caller must quit now."""
        if not self.pending or self.plan is None:
            return False
        try:
            self.pending = False
            return start_move(self.plan, self.data_dir, self.argv, self.platform, self.log, self.popen)
        except Exception as e:  # noqa: BLE001
            self.log(f"  rename: not started ({type(e).__name__}: {e})")
            _report(e, "approved")
            return False


# ---------------------------------------------------------------------------
# Finishing (the first starts under the new name)
# ---------------------------------------------------------------------------
_SHORTCUTS_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$old = $env:KUMANDA_RENAME_OLD_EXE
$new = $env:KUMANDA_RENAME_NEW_EXE
$sh = New-Object -ComObject WScript.Shell
$dirs = @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'),
  [Environment]::GetFolderPath('Startup'), "$env:APPDATA\Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar")
$n = 0
foreach ($d in $dirs) {
  if (-not $d -or -not (Test-Path -LiteralPath $d)) { continue }
  Get-ChildItem -LiteralPath $d -Filter *.lnk -Recurse | ForEach-Object {
    $l = $sh.CreateShortcut($_.FullName)
    if ($l.TargetPath -and [Environment]::ExpandEnvironmentVariables($l.TargetPath) -ieq $old) {
      $l.TargetPath = $new
      $l.WorkingDirectory = Split-Path -Parent $new
      $l.IconLocation = "$new,0"
      $l.Save()
      $n++
    }
  }
}
$n
"""


def _long_path(path):
    """Windows: the long form of [path] (an 8.3 name like RUNNER~1 differs from what a shortcut stores). The missing
    tail of a deleted file is kept as given."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def _retarget_shortcuts(old_exe, new_exe):
    old_exe, new_exe = _long_path(old_exe), _long_path(new_exe)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SHORTCUTS_PS],
                         capture_output=True, text=True, timeout=60, creationflags=flags,
                         env={**os.environ, ENV_OLD_EXE: old_exe, ENV_NEW_EXE: new_exe})
    return int((out.stdout or "0").strip().splitlines()[-1] or 0) if out.returncode == 0 else -1


def _same_dir(a, b):
    norm = lambda p: ntpath.normcase(ntpath.normpath(str(p or ""))).rstrip("\\")  # noqa: E731
    return bool(a) and norm(a) == norm(b)


def _fix_uninstall_icon(new_dir, new_exe):
    """The installer's uninstall entry shows Kumanda.exe's icon, which is gone; point it at the new exe."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            location = winreg.QueryValueEx(k, "InstallLocation")[0]
            if not _same_dir(location, new_dir):
                return False
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, new_exe)
            return True
    except OSError:
        return False


def finish(data_dir, executable=None, platform=None, frozen=None, log=print, shortcuts=None, uninstall_icon=None):
    """At start under the new name: the steps the old process could not do. Returns what was done (for tests and the
    log), or None when there is nothing to finish."""
    platform = platform or sys.platform
    frozen = names.is_frozen() if frozen is None else frozen
    executable = executable or sys.executable
    if not frozen or not platform.startswith("win") or update.is_legacy_exe(executable):
        if frozen and platform == "darwin" and read_marker(data_dir) is not None:
            _remove(os.path.join(data_dir, MARKER))
            _remove(os.path.join(data_dir, "rename.sh"))
            _count("rename.done")
        return None
    done = {}
    here = ntpath.dirname(executable)
    # Leftovers of the old exe next to this one (the script could not delete them, or a copy came back).
    done["leftovers"] = all(_remove(_join(here, n)) for n in (names.LEGACY_WIN_EXE, names.LEGACY_WIN_EXE + ".config")
                            if os.path.exists(_join(here, n)))
    marker = read_marker(data_dir)
    if marker is None:
        return done
    shortcuts = shortcuts or _retarget_shortcuts
    uninstall_icon = uninstall_icon or _fix_uninstall_icon
    try:
        done["shortcuts"] = shortcuts(str(marker.get("oldExe") or ""), executable)
    except Exception as e:  # noqa: BLE001
        done["shortcuts"] = -1
        _report(e, "shortcuts")
    try:
        done["uninstallIcon"] = uninstall_icon(here, executable)
    except Exception as e:  # noqa: BLE001
        done["uninstallIcon"] = False
        _report(e, "uninstall_icon")
    ok = done["shortcuts"] >= 0 and done["leftovers"]
    tries = int(marker.get("tries") or 0) + 1
    if ok or tries >= FINISH_TRIES:
        _remove(os.path.join(data_dir, MARKER))
        _remove(os.path.join(data_dir, "rename.cmd"))
        _count("rename.done" if ok else "rename.gave_up")
    else:
        write_marker(data_dir, {**marker, "tries": tries})
    log(f"  rename: finished {done}")
    return done


def _count(name):
    try:
        import kumanda_telemetry
        kumanda_telemetry.count(name)
    except Exception:  # noqa: BLE001
        pass


def _report(exc, step):
    # Kind "updater": the report server only accepts the kinds in telemetry/src/schema.ts (ERROR_KINDS) and rejects
    # the whole post, other reports included, for an unknown one. The step name says it was the move to the new name.
    try:
        import kumanda_telemetry
        kumanda_telemetry.exception("updater", exc, context={"step": f"rename_{step}"})
    except Exception:  # noqa: BLE001
        pass
