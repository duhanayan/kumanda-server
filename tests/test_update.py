"""Automatic updates: release selection, verification, install gate and swap scripts."""

import hashlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock
import zipfile

import kumanda_update as ku

DIGEST = "sha256:" + "ab" * 32


def release(tag="v1.4.1", **extra):
    assets = [
        {"name": "Kumanda-macos.zip", "digest": DIGEST, "size": 10,
         "browser_download_url": "https://github.com/x/releases/download/v1.4.1/Kumanda-macos.zip"},
        {"name": "Kumanda-windows.zip", "digest": DIGEST, "size": 20,
         "browser_download_url": "https://github.com/x/releases/download/v1.4.1/Kumanda-windows.zip"},
    ]
    return {"tag_name": tag, "draft": False, "prerelease": False, "assets": assets, **extra}


class VersionTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(ku.parse_version("v1.4.1"), (1, 4, 1))
        self.assertEqual(ku.parse_version("1.4"), (1, 4, 0))
        self.assertIsNone(ku.parse_version("v1.4.1-beta"))
        self.assertIsNone(ku.parse_version(""))
        self.assertGreater(ku.parse_version("1.10.0"), ku.parse_version("1.9.9"))


class PickUpdateTest(unittest.TestCase):
    def test_newer_release_for_each_platform(self):
        mac = ku.pick_update(release(), "1.4.0", "darwin")
        self.assertEqual(mac["version"], "1.4.1")
        self.assertTrue(mac["url"].endswith("Kumanda-macos.zip"))
        self.assertEqual(mac["sha256"], "ab" * 32)
        win = ku.pick_update(release(), "1.4.0", "win32")
        self.assertTrue(win["url"].endswith("Kumanda-windows.zip"))

    def test_same_or_older_is_ignored(self):
        self.assertIsNone(ku.pick_update(release("v1.4.0"), "1.4.0", "darwin"))
        self.assertIsNone(ku.pick_update(release("v1.3.9"), "1.4.0", "darwin"))

    def test_drafts_prereleases_and_unknown_platforms_are_ignored(self):
        self.assertIsNone(ku.pick_update(release(draft=True), "1.4.0", "darwin"))
        self.assertIsNone(ku.pick_update(release(prerelease=True), "1.4.0", "darwin"))
        self.assertIsNone(ku.pick_update(release(), "1.4.0", "linux"))

    def test_asset_without_sha256_digest_is_refused(self):
        r = release()
        for a in r["assets"]:
            a.pop("digest")
        self.assertIsNone(ku.pick_update(r, "1.4.0", "darwin"))
        r = release()
        r["assets"][0]["digest"] = "md5:abc"
        self.assertIsNone(ku.pick_update(r, "1.4.0", "darwin"))

    def test_non_https_url_is_refused(self):
        r = release()
        r["assets"][0]["browser_download_url"] = "http://example.com/Kumanda-macos.zip"
        self.assertIsNone(ku.pick_update(r, "1.4.0", "darwin"))


class GateTest(unittest.TestCase):
    def test_blocked_only_with_phone_in_pre_game_phases(self):
        for phase in ("Lobby", "Matchmaking", "ReadyCheck", "ChampSelect", "Unknown"):
            self.assertFalse(ku.can_install(phase, True), phase)
            self.assertTrue(ku.can_install(phase, False), phase)
        for phase in ("None", "InProgress", "EndOfGame", None):
            self.assertTrue(ku.can_install(phase, True), phase)

    def test_enabled_only_when_frozen(self):
        self.assertFalse(ku.enabled(False, {}))
        self.assertTrue(ku.enabled(True, {}))
        self.assertFalse(ku.enabled(True, {"KUMANDA_NO_UPDATE": "1"}))


class ScriptTest(unittest.TestCase):
    def test_mac_script_waits_swaps_and_reopens(self):
        s = ku.mac_script(123, "/Apps/Kumanda's.app", "/data/update/1.4.1/Kumanda.app",
                          ["--port", "8772", "--background"], {"KUMANDA_DATA_DIR": "/tmp/d"})
        self.assertIn("kill -0 123", s)
        self.assertIn("ditto '/data/update/1.4.1/Kumanda.app' '/Apps/Kumanda'\"'\"'s.app.new-update'", s)
        self.assertIn("open -n '/Apps/Kumanda'\"'\"'s.app' --env 'KUMANDA_DATA_DIR=/tmp/d' --args '--port' '8772' '--background'", s)
        self.assertTrue(ku.mac_script(1, "/A.app", "/B.app").rstrip().endswith('rm -f "$0"'))
        self.assertIn("open -n '/A.app'\n", ku.mac_script(1, "/A.app", "/B.app"))

    def test_relaunch_args_keep_flags_and_follow_window(self):
        self.assertEqual(ku.relaunch_args(["--port", "9000", "--background"], False), ["--port", "9000"])
        self.assertEqual(ku.relaunch_args(["--port", "9000"], True), ["--port", "9000", "--background"])

    def test_windows_script_waits_copies_and_restarts(self):
        s = ku.win_script(456)
        self.assertIn("GetProcessById(456)", s)
        self.assertIn("WaitForExit(60000)", s)
        self.assertNotIn("tasklist", s)
        self.assertIn('robocopy "%KUMANDA_UPDATE_STAGED%" "%KUMANDA_UPDATE_TARGET%" /E', s)
        self.assertIn('start "" "%KUMANDA_UPDATE_TARGET%\\Kumanda.exe" %KUMANDA_UPDATE_ARGS%', s)
        self.assertNotIn("/MIR", s)  # never delete files in the install folder
        self.assertIn("\r\n", s)
        env = ku.win_env(r"C:\Kumanda", r"C:\Data\update\1.4.1\Kumanda", ["--background", "--port", "9 9"])
        self.assertEqual(env["KUMANDA_UPDATE_TARGET"], r"C:\Kumanda")
        self.assertEqual(env["KUMANDA_UPDATE_STAGED"], r"C:\Data\update\1.4.1\Kumanda")
        self.assertEqual(env["KUMANDA_UPDATE_ARGS"], '--background --port "9 9"')

    def test_windows_script_is_ascii_for_a_non_ascii_user_folder(self):
        # cmd.exe reads the .cmd file in the OEM code page: a Turkish user name written into it would be garbled.
        target = r"C:\Users\Şükrü Çağlı\AppData\Local\Kumanda"
        staged = r"C:\Users\Şükrü Çağlı\AppData\Roaming\Kumanda\update\1.4.1\Kumanda"
        script = ku.win_script(456, target, staged, ["--data-dir", r"C:\Users\Öykü\d"])
        script.encode("ascii")  # raises if any non-ASCII character got into the file
        self.assertNotIn("Şükrü", script)
        env = ku.win_env(target, staged, ["--data-dir", r"C:\Users\Öykü\d"])
        self.assertEqual(env["KUMANDA_UPDATE_TARGET"], target)
        self.assertIn("Öykü", env["KUMANDA_UPDATE_ARGS"])

    def test_windows_script_restarts_the_app_on_any_failure(self):
        lines = ku.win_script(456).split("\r\n")
        # The wait failing (Kumanda did not quit) skips the copy but still restarts.
        wait_check = lines.index("if errorlevel 1 goto restart")
        robocopy = next(i for i, ln in enumerate(lines) if ln.startswith("robocopy"))
        label = lines.index(":restart")
        start = next(i for i, ln in enumerate(lines) if ln.startswith('start ""'))
        self.assertLess(wait_check, robocopy)
        self.assertLess(robocopy, label)
        self.assertLess(label, start)
        # No early exit anywhere: a failed robocopy falls through to the restart too.
        self.assertFalse([ln for ln in lines if "exit" in ln.lower() and "powershell" not in ln.lower()])

    def test_args_with_cmd_special_characters_are_quoted(self):
        self.assertEqual(ku.win_quote("a&b"), '"a&b"')
        self.assertEqual(ku.win_quote("plain"), "plain")
        self.assertEqual(ku.win_quote("100%"), '"100%"')

    def test_mac_bundle_path(self):
        self.assertEqual(ku.mac_bundle_path("/X/Kumanda.app/Contents/MacOS/Kumanda").rsplit("/", 1)[-1], "Kumanda.app")
        self.assertIsNone(ku.mac_bundle_path("/usr/bin/python3"))


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def windows_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Kumanda/Kumanda.exe", b"exe")
        z.writestr("Kumanda/_internal/x.pyd", b"x")
    return buf.getvalue()


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.install = os.path.join(self.tmp.name, "Kumanda")
        os.makedirs(os.path.join(self.install, "_internal"))
        open(os.path.join(self.install, "Kumanda.exe"), "wb").close()

    def tearDown(self):
        self.tmp.cleanup()

    def updater(self, payload, digest=None, **kw):
        rel = release()
        rel["assets"][1]["digest"] = "sha256:" + (digest or hashlib.sha256(payload).hexdigest())

        def opener(url):
            return FakeResponse(json.dumps(rel).encode() if url == ku.LATEST_URL else payload)

        data = os.path.join(self.tmp.name, "data")
        return ku.Updater("1.4.0", data, platform="win32", executable=os.path.join(self.install, "Kumanda.exe"),
                          opener=opener, log=lambda *_: None, **kw)

    def test_verified_download_is_unpacked_and_ready(self):
        u = self.updater(windows_zip())
        self.assertEqual(u.check(), "ready")
        self.assertEqual(u.status(), {"state": "ready", "version": "1.4.1", "progress": None, "requested": False})
        self.assertTrue(os.path.isfile(os.path.join(u.staged, "Kumanda.exe")))

    def test_a_second_check_does_not_run_while_one_is_running(self):
        calls = []
        u = self.updater(windows_zip())
        real = u.opener
        u.opener = lambda url: (calls.append(url), real(url))[1]
        with u._checking:  # the 2-hourly loop is in the middle of a check
            u.state = "checking"
            self.assertEqual(u.check(), "checking")
        self.assertEqual(calls, [], "the second check must not hit the network")
        self.assertEqual(u.check(), "ready")  # once the lock is released the regular check runs
        self.assertEqual(len(calls), 2)

    def test_download_reports_progress_when_the_size_is_known(self):
        payload = windows_zip() + b"\0" * (3 * 1024 * 1024)  # several 1 MiB chunks
        seen = []

        class Sized(FakeResponse):
            headers = {"Content-Length": str(len(payload))}

            def read(self, n=-1):
                seen.append((u.status()["state"], u.status()["progress"]))
                return super().read(n)

        rel = release()
        rel["assets"][1]["digest"] = "sha256:" + hashlib.sha256(payload).hexdigest()
        u = ku.Updater("1.4.0", os.path.join(self.tmp.name, "data"), platform="win32",
                       executable=os.path.join(self.install, "Kumanda.exe"), log=lambda *_: None,
                       opener=lambda url: FakeResponse(json.dumps(rel).encode()) if url == ku.LATEST_URL
                       else Sized(payload))
        u.check()
        states = [p for st, p in seen if st == "downloading"]
        self.assertEqual(states[0], 0)
        self.assertEqual(states, sorted(states), "ilerleme geri gitmemeli")
        self.assertEqual(states[-1], 100)
        self.assertIsNone(u.status()["progress"], "no percentage once the download is done")

    def test_download_without_a_size_has_no_percentage(self):
        u = self.updater(windows_zip())
        u.check()
        self.assertIsNone(u.progress)

    def test_phone_request_shows_the_window_once_per_request(self):
        shown = []
        u = self.updater(windows_zip(), on_requested=lambda: shown.append(1))
        u._requested_run = lambda: None  # no background download in this test
        self.assertTrue(u.request_check(now=1000.0))
        self.assertEqual(shown, [1])
        self.assertTrue(u.status()["requested"])

    def test_digest_mismatch_is_rejected(self):
        u = self.updater(windows_zip(), digest="00" * 32)
        self.assertEqual(u.check(), "error")
        self.assertIn("SHA-256", u.error)
        self.assertIsNone(u.staged)

    def test_unsafe_zip_paths_are_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../evil.exe", b"x")
        self.assertEqual(self.updater(buf.getvalue()).check(), "error")

    def test_install_waits_for_the_gate(self):
        quits = []
        u = self.updater(windows_zip(), phase_and_phone=lambda: ("ChampSelect", True), quit_app=lambda: quits.append(1))
        u.check()
        self.assertFalse(u.try_install())
        self.assertEqual(u.state, "ready")
        self.assertEqual(quits, [])

    def test_windows_install_passes_paths_through_the_environment(self):
        u = self.updater(windows_zip(), quit_app=lambda: None)
        u.check()
        with mock.patch.object(ku.subprocess, "Popen") as popen, \
                mock.patch.object(ku.subprocess, "CREATE_NEW_PROCESS_GROUP", 0, create=True), \
                mock.patch.object(ku.subprocess, "CREATE_NO_WINDOW", 0, create=True):
            self.assertTrue(u.try_install())
        env = popen.call_args.kwargs["env"]
        self.assertEqual(env["KUMANDA_UPDATE_TARGET"], self.install)
        self.assertEqual(env["KUMANDA_UPDATE_STAGED"], u.staged)
        with open(os.path.join(u.dir, "apply.cmd"), "rb") as f:
            f.read().decode("ascii")

    def test_installing_times_out_to_error(self):
        u = self.updater(windows_zip(), quit_app=lambda: None)  # quitting does nothing: the app keeps running
        u.check()
        with mock.patch.object(ku.subprocess, "Popen"), \
                mock.patch.object(ku.subprocess, "CREATE_NEW_PROCESS_GROUP", 0, create=True), \
                mock.patch.object(ku.subprocess, "CREATE_NO_WINDOW", 0, create=True):
            self.assertTrue(u.try_install())
        self.assertEqual(u.status()["state"], "installing")
        u._expire_install(now=u._installing_at + ku.INSTALL_TIMEOUT + 1)
        self.assertEqual(u.status()["state"], "error")

    def test_script_start_failure_is_not_left_installing(self):
        u = self.updater(windows_zip(), quit_app=lambda: None)
        u.check()
        with mock.patch.object(ku.subprocess, "Popen", side_effect=OSError("denied")), \
                mock.patch.object(ku.subprocess, "CREATE_NEW_PROCESS_GROUP", 0, create=True), \
                mock.patch.object(ku.subprocess, "CREATE_NO_WINDOW", 0, create=True):
            with self.assertRaises(OSError):
                u.try_install()
        self.assertEqual(u.state, "error")

    def test_start_clears_leftovers_of_an_earlier_update(self):
        u = self.updater(windows_zip())
        u.check()
        self.assertTrue(os.path.isdir(u.dir))
        u.start(first_delay=3600)
        u.stop()
        self.assertFalse(os.path.exists(u.dir))

    def test_not_writable_install_only_reports_available(self):
        u = self.updater(windows_zip())
        u.target = lambda: None
        self.assertEqual(u.check(), "available")
        self.assertEqual(u.status(), {"state": "available", "version": "1.4.1", "progress": None, "requested": False})


if __name__ == "__main__":
    unittest.main()
