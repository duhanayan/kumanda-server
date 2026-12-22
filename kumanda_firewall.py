"""League Remote - Windows Firewall: may the phone connect to League Remote, and fix it with one UAC prompt.

The phone lists the computer from its network announcement, which goes out, so a firewall that blocks the incoming
connection shows up only as "Couldn't reach the computer". Windows asks about a new program once; a dismissed or
cancelled prompt leaves block rules that win over any allow rule, and the question is never asked again.

- `check()` reads, without administrator rights, the inbound rules for this exe through the firewall COM API
  (Get-NetFirewallRule needs administrator rights; path compared case-insensitive, %VARIABLES% expanded), the active network categories and
  which firewall profiles are on (one PowerShell call, English enum names, so not affected by the Windows language).
  Status: "ok", "blocked" (a block rule applies to an active network), "missing" (no allow rule for an active
  network yet) or "unknown" (not Windows, not a packaged build, or the check failed).
- `fix()` removes every rule for this exe (including the prompt's block rules) and adds one allow rule for all
  network profiles, in one elevated `cmd /c netsh ...` (UAC). The network's own setting (Private / Public) is left
  as the user has it. Returns "ok", "cancelled" (UAC declined) or "failed".
- Moving from Kumanda.exe to League Remote.exe (kumanda_rename): rules name the program path, so the new exe needs its
  own rule. `has_allow_rule()` tells whether Kumanda.exe had one; then `rename_pending()` makes the status "rename"
  (the window explains it) and the next `fix()` adds the allow rule for the new exe paths and removes every rule for
  the old one. `on_rename_allowed` is called after that fix succeeds (the app then moves and restarts).
"""

import json
import os
import subprocess
import sys
import threading
import time

RULE_NAME = "League Remote"
CHECK_EVERY = 120  # s
CATEGORY_PROFILE = {"Public": "Public", "Private": "Private", "DomainAuthenticated": "Domain"}

_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$exe = $env:KUMANDA_FW_EXE
# The firewall COM API, not Get-NetFirewallRule / Get-NetFirewallApplicationFilter: those answer "access denied"
# without administrator rights (the app never runs elevated), so the check never saw any rule. Paths are compared
# case-insensitive with %VARIABLES% expanded. Direction 1 = inbound; Action 1 = allow, 0 = block; Profiles is a
# bit mask (1 Domain, 2 Private, 4 Public, 0x7FFFFFFF all).
$pol = New-Object -ComObject HNetCfg.FwPolicy2
$rules = @($pol.Rules | Where-Object {
    $_.Direction -eq 1 -and $_.Enabled -and $_.ApplicationName -and
    [Environment]::ExpandEnvironmentVariables($_.ApplicationName) -ieq $exe } |
  ForEach-Object {
    $m = [int]$_.Profiles
    $p = if ($m -eq 0x7FFFFFFF) { 'Any' } else {
      (@(@{ b = 1; n = 'Domain' }, @{ b = 2; n = 'Private' }, @{ b = 4; n = 'Public' }) |
        Where-Object { $m -band $_.b } | ForEach-Object { $_.n }) -join ', ' }
    @{ a = $(if ($_.Action -eq 1) { 'Allow' } else { 'Block' }); p = $p } })
$cats = @(Get-NetConnectionProfile | ForEach-Object { [string]$_.NetworkCategory })
$on = @(Get-NetFirewallProfile | Where-Object { $_.Enabled -eq 'True' } | ForEach-Object { [string]$_.Name })
@{ rules = $rules; cats = $cats; on = $on } | ConvertTo-Json -Compress -Depth 3
"""


def evaluate(rules, categories, enabled_profiles):
    """Status from the rule list ({"a": "Allow"|"Block", "p": "Any"|"Private, Public"...}), the active networks'
    categories and the profiles with the firewall on."""
    on = {p.lower() for p in enabled_profiles}
    active = {CATEGORY_PROFILE.get(c, c).lower() for c in categories} & on
    if not active:
        return "ok"  # firewall off on the active network(s), or no network

    def covers(rule, prof):
        ps = {x.strip().lower() for x in str(rule.get("p") or "").split(",")}
        return "any" in ps or prof in ps

    if any(r.get("a") == "Block" and covers(r, p) for r in rules for p in active):
        return "blocked"
    if not all(any(r.get("a") == "Allow" and covers(r, p) for r in rules) for p in active):
        return "missing"
    return "ok"


def fix_command(exe, remove=()):
    """Parameters for `cmd.exe`: remove every rule for the exe(s) and for [remove], then add one allow rule for all
    profiles per exe. [exe]: one path or a list. cmd returns the last command's code, so the adds go last."""
    exes = [exe] if isinstance(exe, str) else list(exe)
    deletes = [f'netsh advfirewall firewall delete rule name=all program="{p}"' for p in [*exes, *remove]]
    adds = [f'netsh advfirewall firewall add rule name="{RULE_NAME}" dir=in action=allow program="{p}" enable=yes'
            f' profile=any' for p in exes]
    # "&&" between the adds: the result is "ok" only when every add worked.
    return "/c " + " & ".join(deletes) + " & " + " && ".join(adds)


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


class Firewall:
    def __init__(self, exe=None, supported=None, run=None, elevate=None, clock=time.monotonic, log=print):
        self.exe = exe or sys.executable
        self.supported = (sys.platform == "win32" and getattr(sys, "frozen", False)) if supported is None else supported
        self._run = run or self._powershell
        self._elevate = elevate or _elevate_cmd
        self._clock = clock
        self._log = log
        self._lock = threading.Lock()
        self._status = "unknown"
        self._checked = None
        self._fixing = False
        self.last_fix = None  # "ok" | "cancelled" | "failed"
        self._rename = None   # (new exe paths, old exe paths) while the move to League Remote.exe waits for approval
        self.on_rename_allowed = None  # called after the rename fix succeeded

    # --- reading ---
    def _powershell(self, exe=None):
        env = dict(os.environ, KUMANDA_FW_EXE=exe or self.exe)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS],
                             capture_output=True, text=True, timeout=45, env=env, creationflags=flags)
        return out.stdout

    def check(self):
        """Reads the rules now. Returns the status."""
        if not self.supported:
            return "unknown"
        try:
            data = json.loads(self._run() or "{}")
            status = evaluate([r for r in _as_list(data.get("rules")) if isinstance(r, dict)],
                              [str(c) for c in _as_list(data.get("cats"))],
                              [str(p) for p in _as_list(data.get("on"))])
        except Exception as e:  # noqa: BLE001 - PowerShell missing / timed out / odd output: unknown, not an error
            self._log(f"  firewall: check failed ({type(e).__name__})")
            status = "unknown"
        with self._lock:
            changed = status != self._status
            self._status, self._checked = status, self._clock()
        if changed:
            self._log(f"  firewall: {status}")
        return status

    def has_allow_rule(self, exe=None):
        """Does an enabled inbound allow rule exist for [exe] (default: this exe)? False when it can't be read."""
        if not self.supported:
            return False
        try:
            raw = self._run(exe) if exe else self._run()
            data = json.loads(raw or "{}")
            return any(isinstance(r, dict) and r.get("a") == "Allow" for r in _as_list(data.get("rules")))
        except Exception as e:  # noqa: BLE001
            self._log(f"  firewall: rule read failed ({type(e).__name__})")
            return False

    def rename_pending(self, programs, remove=()):
        """The move to League Remote.exe waits for a firewall fix that covers [programs] and drops [remove]."""
        with self._lock:
            self._rename = (list(programs), list(remove))

    def status(self):
        """Cached status (refreshed in the background when older than CHECK_EVERY)."""
        if self._rename is not None:
            return "rename"
        with self._lock:
            stale = self._checked is None or self._clock() - self._checked > CHECK_EVERY
            status = self._status
        if stale and self.supported and not self._fixing:
            with self._lock:
                self._checked = self._clock()  # one refresh at a time
            threading.Thread(target=self.check, name="firewall-check", daemon=True).start()
        return status

    def public(self):
        return {"status": self.status() if self.supported else "unknown", "fixing": self._fixing,
                "lastFix": self.last_fix}

    # --- fixing ---
    def fix(self):
        """One UAC prompt; blocks until the user answers and netsh finishes. Returns "ok" | "cancelled" | "failed"."""
        if not self.supported:
            return "failed"
        with self._lock:
            if self._fixing:
                return "failed"
            self._fixing = True
        rename = self._rename
        try:
            if rename is not None:
                # The rules are for the new exe, which is not running yet: no re-check of this exe's rules.
                result = self._elevate(fix_command(rename[0], remove=rename[1]))
            else:
                result = self._elevate(fix_command(self.exe))
                if result == "ok" and self.check() != "ok":
                    result = "failed"
        finally:
            self._fixing = False
        self.last_fix = result
        self._log(f"  firewall: fix {result}" + (" (rename)" if rename is not None else ""))
        if rename is not None and result == "ok":
            with self._lock:
                self._rename = None
            if self.on_rename_allowed is not None:
                self.on_rename_allowed()
        return result


def _elevate_cmd(params):
    """Runs `cmd.exe params` elevated (UAC) and waits. "ok" | "cancelled" | "failed"."""
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    see_mask_nocloseprocess, sw_hide, error_cancelled = 0x40, 0, 1223
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = see_mask_nocloseprocess
    info.lpVerb = "runas"
    info.lpFile = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
    info.lpParameters = params
    info.nShow = sw_hide
    shell32, kernel32 = ctypes.windll.shell32, ctypes.windll.kernel32
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return "cancelled" if kernel32.GetLastError() == error_cancelled else "failed"
    try:
        kernel32.WaitForSingleObject(info.hProcess, 60_000)
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        # cmd returns the last command's code: netsh add rule → 0 on success
        return "ok" if code.value == 0 else "failed"
    finally:
        kernel32.CloseHandle(info.hProcess)
