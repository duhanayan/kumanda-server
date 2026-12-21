"""Moving an install from the old name (Kumanda, before 1.7.3) to League Remote: plans, scripts, the start decision
and the finishing steps. The scripts also run for real where the platform allows (sh on macOS/Linux, cmd on Windows)."""

import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_rename as kr  # noqa: E402


def exists_in(paths):
    paths = {p.lower() for p in paths}
    return lambda p: p.lower() in paths


class WindowsPlanTest(unittest.TestCase):
    def test_installer_folder_keeps_its_place(self):
        d = r"C:\Users\a\AppData\Local\Programs\League Remote"
        plan = kr.windows_plan(d + r"\Kumanda.exe", exists_in([d + r"\League Remote.exe", d + r"\unins000.exe"]))
        self.assertEqual(plan["oldDir"], d)
        self.assertEqual(plan["newDir"], d)
        self.assertEqual(plan["newExe"], d + r"\League Remote.exe")
        self.assertEqual(plan["programs"], [d + r"\League Remote.exe"])
        self.assertEqual(plan["oldExe"], d + r"\Kumanda.exe")

    def test_zip_folder_called_kumanda_is_renamed(self):
        d = r"C:\Users\Şükrü\Downloads\Kumanda"
        plan = kr.windows_plan(d + r"\Kumanda.exe", exists_in([d + r"\League Remote.exe"]))
        self.assertEqual(plan["newDir"], r"C:\Users\Şükrü\Downloads\League Remote")
        self.assertEqual(plan["newExe"], r"C:\Users\Şükrü\Downloads\League Remote\League Remote.exe")
        # The firewall rule covers both places, in case the folder rename fails and the exe starts from the old one.
        self.assertEqual(plan["programs"], [d + r"\League Remote.exe",
                                            r"C:\Users\Şükrü\Downloads\League Remote\League Remote.exe"])

    def test_no_rename_over_an_existing_folder_or_an_installer_folder(self):
        d = r"D:\Games\Kumanda"
        taken = kr.windows_plan(d + r"\Kumanda.exe", exists_in([d + r"\League Remote.exe", r"D:\Games\League Remote"]))
        self.assertEqual(taken["newDir"], d)
        installed = kr.windows_plan(d + r"\Kumanda.exe", exists_in([d + r"\League Remote.exe", d + r"\unins000.exe"]))
        self.assertEqual(installed["newDir"], d)

    def test_other_folder_names_stay(self):
        d = r"D:\Tools\LoL remote"
        self.assertEqual(kr.windows_plan(d + r"\Kumanda.exe", exists_in([d + r"\League Remote.exe"]))["newDir"], d)

    def test_nothing_to_do(self):
        d = r"C:\x\League Remote"
        self.assertIsNone(kr.windows_plan(d + r"\League Remote.exe", exists_in([d + r"\League Remote.exe"])))
        # The old exe without the new one next to it (an old-layout folder that was never updated): no move.
        self.assertIsNone(kr.windows_plan(r"C:\x\Kumanda\Kumanda.exe", exists_in([])))
        self.assertIsNone(kr.windows_plan("", exists_in([])))
        self.assertIsNone(kr.windows_plan(None, exists_in([])))

    def test_case_of_the_exe_name_does_not_matter(self):
        d = r"C:\x\Kumanda"
        self.assertIsNotNone(kr.windows_plan(d + r"\KUMANDA.EXE", exists_in([d + r"\League Remote.exe"])))


class MacPlanTest(unittest.TestCase):
    EXE = "/Applications/Kumanda.app/Contents/MacOS/Kumanda"

    def plan(self, exe=EXE, current="1.7.3", there=(), writable=True, theirs=""):
        with mock.patch.object(kr.update.os.path, "realpath", side_effect=lambda p: p):
            return kr.mac_plan(exe, current, exists=exists_in(there), writable=lambda p: writable,
                               read_version=lambda p: theirs)

    def test_rename(self):
        self.assertEqual(self.plan(), {"oldBundle": "/Applications/Kumanda.app",
                                       "newBundle": "/Applications/League Remote.app", "mode": "rename"})
        # The bridge bundle after an update keeps its executable name; a new-layout bundle inside Kumanda.app too.
        self.assertEqual(self.plan("/Applications/Kumanda.app/Contents/MacOS/League Remote")["mode"], "rename")

    def test_new_copy_already_there(self):
        there = ["/Applications/League Remote.app"]
        self.assertEqual(self.plan(there=there, theirs="1.7.3")["mode"], "replace")
        self.assertEqual(self.plan(there=there, theirs="1.9.1")["mode"], "replace")
        self.assertIsNone(self.plan(there=there, theirs="1.7.2"), "never remove ours for an older copy")
        self.assertIsNone(self.plan(there=there, theirs=""), "unknown version: leave both")

    def test_nothing_to_do(self):
        self.assertIsNone(self.plan("/Applications/League Remote.app/Contents/MacOS/League Remote"))
        self.assertIsNone(self.plan("/usr/local/bin/python3"))
        self.assertIsNone(self.plan(writable=False), "e.g. /Applications for a standard user")

    def test_bundle_version_reads_the_info_plist(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bundle = os.path.join(tmp, "League Remote.app")
        os.makedirs(os.path.join(bundle, "Contents"))
        with open(os.path.join(bundle, "Contents", "Info.plist"), "wb") as f:
            plistlib.dump({"CFBundleShortVersionString": "1.7.3"}, f)
        self.assertEqual(kr.bundle_version(bundle), "1.7.3")
        self.assertEqual(kr.bundle_version(os.path.join(tmp, "missing.app")), "")


class WindowsScriptTest(unittest.TestCase):
    def test_script_is_ascii_and_ordered(self):
        s = kr.win_script(4321)
        s.encode("ascii")
        self.assertIn("GetProcessById(4321)", s)
        lines = s.split("\r\n")
        wait = next(i for i, ln in enumerate(lines) if "powershell.exe" in ln)
        self.assertEqual(lines[wait + 1], "if errorlevel 1 goto end", "the old app still runs: touch nothing")
        move = next(i for i, ln in enumerate(lines) if ln.startswith("move "))
        delete = next(i for i, ln in enumerate(lines) if ln.startswith("del /f /q") and "Kumanda.exe\"" in ln)
        start = next(i for i, ln in enumerate(lines) if ln.startswith('start ""'))
        self.assertLess(wait, move)
        self.assertLess(move, delete)
        self.assertLess(delete, start)
        self.assertIn('"%KUMANDA_RENAME_DIR%\\League Remote.exe" %KUMANDA_RENAME_ARGS%', lines[start])
        self.assertIn('del /f /q "%KUMANDA_RENAME_DIR%\\Kumanda.exe.config"', s)
        self.assertIn("geq 6", s, "a few tries for the folder rename")
        self.assertNotIn("rmdir", s.lower(), "never deletes folders")

    def test_environment_carries_unicode_paths_and_quoted_args(self):
        plan = {"oldDir": r"C:\Users\Öykü\Kumanda", "newDir": r"C:\Users\Öykü\League Remote"}
        env = kr.win_env(plan, ["--background", "--port", "9 9"])
        self.assertEqual(env["KUMANDA_RENAME_OLD_DIR"], plan["oldDir"])
        self.assertEqual(env["KUMANDA_RENAME_NEW_DIR"], plan["newDir"])
        self.assertEqual(env["KUMANDA_RENAME_ARGS"], '--background --port "9 9"')

    @unittest.skipUnless(sys.platform == "win32", "runs cmd.exe")
    def test_script_runs_for_real(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        old = os.path.join(tmp, "Kumanda")
        os.makedirs(os.path.join(old, "_internal"))
        for name in ("Kumanda.exe", "Kumanda.exe.config"):
            open(os.path.join(old, name), "w").close()
        # Valid XML: Windows reads <exe>.config when starting an exe and refuses to start it if the file is broken.
        with open(os.path.join(old, "League Remote.exe.config"), "w") as f:
            f.write('<?xml version="1.0" encoding="utf-8"?>\n<configuration />\n')
        # League Remote.exe: a copy of cmd.exe, so "starting" it just writes a marker file.
        shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), os.path.join(old, "League Remote.exe"))
        marker = os.path.join(tmp, "started")  # made by "League Remote.exe" (cmd) with mkdir: no quotes or > needed
        script = os.path.join(tmp, "rename.cmd")
        with open(script, "w", encoding="ascii", newline="") as f:
            f.write(kr.win_script(999999))  # no such process: the wait ends at once
        plan = {"oldDir": old, "newDir": os.path.join(tmp, "League Remote")}
        env = {**os.environ, **kr.win_env(plan, [])}
        self.assertNotIn(" ", marker, "the runner's temp folder has no spaces")
        env["KUMANDA_RENAME_ARGS"] = f"/d /c mkdir {marker}"
        subprocess.run(["cmd.exe", "/d", "/c", script], env=env, cwd=tmp, timeout=60, check=False)
        for _ in range(50):
            if os.path.exists(marker):
                break
            time.sleep(0.2)
        new = os.path.join(tmp, "League Remote")
        self.assertTrue(os.path.isdir(new))
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(os.path.join(new, "Kumanda.exe")))
        self.assertFalse(os.path.exists(os.path.join(new, "Kumanda.exe.config")))
        self.assertTrue(os.path.exists(os.path.join(new, "League Remote.exe.config")))
        self.assertTrue(os.path.isdir(os.path.join(new, "_internal")))
        self.assertTrue(os.path.exists(marker), "League Remote.exe was started")
        self.assertFalse(os.path.exists(script), "the script deletes itself")


@unittest.skipIf(sys.platform == "win32", "POSIX shell")
class MacScriptTest(unittest.TestCase):
    """Runs the real script with a fake `open` on PATH (records what would be opened)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.apps = os.path.join(self.tmp, "Apps")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.opened = os.path.join(self.tmp, "opened.txt")
        fake = os.path.join(self.bin, "open")
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{self.opened}"\n')
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)

    def bundle(self, name, version="1.7.3"):
        path = os.path.join(self.apps, name)
        os.makedirs(os.path.join(path, "Contents", "MacOS"))
        with open(os.path.join(path, "Contents", "Info.plist"), "wb") as f:
            plistlib.dump({"CFBundleShortVersionString": version}, f)
        return path

    def run_script(self, plan, args=(), env=None):
        dead = subprocess.Popen(["true"])
        dead.wait()
        script = os.path.join(self.tmp, "rename.sh")
        with open(script, "w") as f:
            f.write(kr.mac_script(dead.pid, plan, args, env))
        subprocess.run(["/bin/sh", script], env={**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"]},
                       check=True, timeout=30)
        self.assertFalse(os.path.exists(script), "the script deletes itself")
        with open(self.opened) as f:
            return f.read().splitlines()

    def test_rename_and_open(self):
        old = self.bundle("Kumanda.app")
        new = os.path.join(self.apps, "League Remote.app")
        opened = self.run_script({"oldBundle": old, "newBundle": new, "mode": "rename"}, ["--background"],
                                 {"PORT": "9000"})
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isdir(os.path.join(new, "Contents")))
        self.assertEqual(opened, ["-n", new, "--env", "PORT=9000", "--args", "--background"])

    def test_target_appeared_meanwhile_opens_the_old_one(self):
        old = self.bundle("Kumanda.app")
        new = self.bundle("League Remote.app", "1.7.0")
        opened = self.run_script({"oldBundle": old, "newBundle": new, "mode": "rename"})
        self.assertTrue(os.path.isdir(old), "never moved onto an existing bundle")
        self.assertEqual(opened, ["-n", old])

    def test_replace_removes_the_old_copy(self):
        old = self.bundle("Kumanda.app")
        new = self.bundle("League Remote.app", "1.9.0")
        opened = self.run_script({"oldBundle": old, "newBundle": new, "mode": "replace"})
        self.assertFalse(os.path.exists(old))
        self.assertEqual(opened, ["-n", new])

    def test_names_with_quotes_and_spaces(self):
        self.apps = os.path.join(self.tmp, "My 'Apps'")
        old = self.bundle("Kumanda.app")
        new = os.path.join(self.apps, "League Remote.app")
        self.assertEqual(self.run_script({"oldBundle": old, "newBundle": new, "mode": "rename"}), ["-n", new])
        self.assertTrue(os.path.isdir(new))


class FakeFirewall:
    def __init__(self, allowed):
        self.allowed = allowed
        self.pending = None

    def has_allow_rule(self):
        return self.allowed

    def rename_pending(self, programs, remove=()):
        self.pending = (list(programs), list(remove))


class StartTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        self.install = os.path.join(self.data, "Kumanda")
        os.makedirs(self.install)
        for name in ("Kumanda.exe", "League Remote.exe"):
            open(os.path.join(self.install, name), "w").close()
        self.popen = mock.Mock()

    def rename(self, firewall=None, exe=None, frozen=True):
        return kr.Rename(self.data, ["--background"], "1.7.3", executable=exe or os.path.join(self.install, "Kumanda.exe"),
                         platform="win32", frozen=frozen, firewall=firewall, log=lambda *_: None, popen=self.popen)

    def test_without_an_old_allow_rule_the_move_starts_at_once(self):
        r = self.rename(FakeFirewall(False))
        self.assertEqual(r.at_start(), "restart")
        self.assertEqual(self.popen.call_count, 1)
        cmd, kw = self.popen.call_args.args[0], self.popen.call_args.kwargs
        self.assertEqual(cmd[:3], ["cmd.exe", "/d", "/c"])
        self.assertEqual(kw["cwd"], self.data, "never inside the install folder")
        self.assertEqual(kw["env"]["KUMANDA_RENAME_ARGS"], "--background")
        marker = kr.read_marker(self.data)
        self.assertEqual(marker["oldExe"], os.path.join(self.install, "Kumanda.exe"))
        self.assertEqual(marker["tries"], 0)
        with open(os.path.join(self.data, "rename.cmd"), "rb") as f:
            f.read().decode("ascii")

    def test_with_an_old_allow_rule_it_waits_for_the_approval(self):
        firewall = FakeFirewall(True)
        r = self.rename(firewall)
        self.assertEqual(r.at_start(), "pending")
        self.assertEqual(self.popen.call_count, 0, "nothing moves before the user approves")
        self.assertIsNone(kr.read_marker(self.data))
        programs, remove = firewall.pending
        self.assertIn(os.path.join(self.data, "League Remote", "League Remote.exe"), programs)
        self.assertEqual(remove, [os.path.join(self.install, "Kumanda.exe")])
        self.assertTrue(r.approved())
        self.assertEqual(self.popen.call_count, 1)
        self.assertFalse(r.approved(), "only once")

    def test_no_firewall_support_moves_at_once(self):
        self.assertEqual(self.rename(None).at_start(), "restart")

    def test_nothing_for_new_name_or_source_runs(self):
        self.assertIsNone(self.rename(exe=os.path.join(self.install, "League Remote.exe")).at_start())
        self.assertIsNone(self.rename(frozen=False).at_start())
        self.assertEqual(self.popen.call_count, 0)

    def test_a_failure_keeps_the_app_running(self):
        self.popen.side_effect = OSError("no cmd")
        self.assertIsNone(self.rename(FakeFirewall(False)).at_start())

    def test_mac_start(self):
        r = kr.Rename(self.data, [], "1.7.3", executable="/Applications/Kumanda.app/Contents/MacOS/Kumanda",
                      platform="darwin", frozen=True, log=lambda *_: None, popen=self.popen)
        with mock.patch.object(kr, "mac_plan", return_value={"oldBundle": "/A/Kumanda.app",
                                                             "newBundle": "/A/League Remote.app", "mode": "rename"}):
            self.assertEqual(r.at_start(), "restart")
        self.assertEqual(self.popen.call_args.args[0][0], "/bin/sh")
        with open(os.path.join(self.data, "rename.sh")) as f:
            self.assertIn("mv '/A/Kumanda.app' '/A/League Remote.app'", f.read())


class FinishTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        self.install = os.path.join(self.data, "League Remote")
        os.makedirs(self.install)
        self.exe = os.path.join(self.install, "League Remote.exe")
        open(self.exe, "w").close()
        self.calls = []

    def finish(self, shortcuts=0, icon=True, **kw):
        def fake_shortcuts(old, new):
            self.calls.append(("shortcuts", old, new))
            if isinstance(shortcuts, Exception):
                raise shortcuts
            return shortcuts

        def fake_icon(folder, exe):
            self.calls.append(("icon", folder, exe))
            return icon

        return kr.finish(self.data, executable=kw.pop("exe", self.exe), platform=kw.pop("platform", "win32"),
                         frozen=kw.pop("frozen", True), log=lambda *_: None, shortcuts=fake_shortcuts,
                         uninstall_icon=fake_icon)

    def test_with_marker_shortcuts_icon_and_leftovers(self):
        kr.write_marker(self.data, {"oldExe": r"C:\Old\Kumanda\Kumanda.exe", "tries": 0})
        for name in ("Kumanda.exe", "Kumanda.exe.config"):
            open(os.path.join(self.install, name), "w").close()
        done = self.finish(shortcuts=2)
        self.assertEqual(done, {"leftovers": True, "shortcuts": 2, "uninstallIcon": True})
        self.assertIn(("shortcuts", r"C:\Old\Kumanda\Kumanda.exe", self.exe), self.calls)
        self.assertIn(("icon", self.install, self.exe), self.calls)
        self.assertFalse(os.path.exists(os.path.join(self.install, "Kumanda.exe")))
        self.assertFalse(os.path.exists(os.path.join(self.install, "Kumanda.exe.config")))
        self.assertIsNone(kr.read_marker(self.data), "done: the marker goes")

    def test_without_marker_only_leftovers(self):
        open(os.path.join(self.install, "Kumanda.exe"), "w").close()
        self.assertEqual(self.finish(), {"leftovers": True})
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.install, "Kumanda.exe")))

    def test_failed_shortcuts_retry_then_give_up(self):
        kr.write_marker(self.data, {"oldExe": "x", "tries": 0})
        for i in range(1, kr.FINISH_TRIES):
            self.finish(shortcuts=RuntimeError("powershell"))
            self.assertEqual(kr.read_marker(self.data)["tries"], i)
        self.finish(shortcuts=-1)
        self.assertIsNone(kr.read_marker(self.data), "after FINISH_TRIES starts the marker is dropped")

    def test_not_for_the_old_exe_or_source(self):
        kr.write_marker(self.data, {"oldExe": "x"})
        self.assertIsNone(self.finish(exe=os.path.join(self.install, "Kumanda.exe")))
        self.assertIsNone(self.finish(frozen=False))
        self.assertEqual(self.calls, [])
        self.assertIsNotNone(kr.read_marker(self.data), "kept for the start under the new name")

    def test_mac_drops_the_marker(self):
        kr.write_marker(self.data, {"oldBundle": "/A/Kumanda.app"})
        self.assertIsNone(self.finish(platform="darwin", exe="/A/League Remote.app/Contents/MacOS/League Remote"))
        self.assertIsNone(kr.read_marker(self.data))

    def test_same_dir(self):
        self.assertTrue(kr._same_dir("C:\\Users\\A\\League Remote\\", "c:\\users\\a\\league remote"))
        self.assertFalse(kr._same_dir("", "C:\\x"))
        self.assertFalse(kr._same_dir("C:\\x\\Kumanda", "C:\\x\\League Remote"))

    def test_marker_survives_garbage(self):
        with open(os.path.join(self.data, kr.MARKER), "w") as f:
            f.write("{bad")
        self.assertIsNone(kr.read_marker(self.data))
        with open(os.path.join(self.data, kr.MARKER), "w") as f:
            json.dump([1], f)
        self.assertIsNone(kr.read_marker(self.data))


class ShortcutScriptTest(unittest.TestCase):
    def test_powershell_reads_paths_from_the_environment(self):
        s = kr._SHORTCUTS_PS
        self.assertIn("$env:KUMANDA_RENAME_OLD_EXE", s)
        self.assertIn("$env:KUMANDA_RENAME_NEW_EXE", s)
        for folder in ("'Programs'", "'Desktop'", "'Startup'", "User Pinned\\TaskBar"):
            self.assertIn(folder, s)
        self.assertIn("-ieq $old", s, "case-insensitive path match")

    @unittest.skipUnless(sys.platform == "win32", "needs WScript.Shell")
    def test_retargets_a_real_shortcut(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        # The runner's temp folder is an 8.3 path (C:\\Users\\RUNNER~1\\...); shortcuts store the long one.
        old, new = os.path.join(tmp, "Kumanda.exe"), os.path.join(tmp, "League Remote.exe")
        for p in (old, new):
            open(p, "w").close()
        desktop = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                                 capture_output=True, text=True).stdout.strip()
        lnk = os.path.join(desktop, "league-remote-test-shortcut.lnk")
        self.addCleanup(lambda: os.path.exists(lnk) and os.remove(lnk))
        subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                        f"$l=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}'); $l.TargetPath='{old}'; $l.Save()"],
                       check=True)
        self.assertGreaterEqual(kr._retarget_shortcuts(old, new), 1)
        target = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                                 f"(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}').TargetPath"],
                                capture_output=True, text=True).stdout.strip()
        self.assertEqual(target.lower(), os.path.realpath(new).lower())


if __name__ == "__main__":
    unittest.main()
