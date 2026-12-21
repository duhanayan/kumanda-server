"""Data folder choice, migration of the old code and code renewal."""
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_paths as kp  # noqa: E402


class UserDataDirTest(unittest.TestCase):
    def test_platforms(self):
        self.assertEqual(kp.user_data_dir("darwin", {}, "/Users/a"),
                         "/Users/a/Library/Application Support/League Remote")
        self.assertEqual(kp.user_data_dir("win32", {"APPDATA": r"C:\Users\a\AppData\Roaming"}, r"C:\Users\a"),
                         r"C:\Users\a\AppData\Roaming\League Remote")
        self.assertEqual(kp.user_data_dir("linux", {}, "/home/a"), "/home/a/.local/share/league-remote")
        self.assertEqual(kp.user_data_dir("linux", {"XDG_DATA_HOME": "/x"}, "/home/a"), "/x/league-remote")

    def test_legacy_platforms(self):
        # The folders of versions before 1.7.3 (moved to the new name at the first packaged start).
        self.assertEqual(kp.user_data_dir("darwin", {}, "/Users/a", legacy=True),
                         "/Users/a/Library/Application Support/Kumanda")
        self.assertEqual(kp.user_data_dir("win32", {"APPDATA": r"C:\Users\a\AppData\Roaming"}, r"C:\Users\a",
                                          legacy=True), r"C:\Users\a\AppData\Roaming\Kumanda")
        self.assertEqual(kp.user_data_dir("linux", {}, "/home/a", legacy=True), "/home/a/.local/share/kumanda")


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        self.user = kp.user_data_dir("darwin", {}, self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def resolve(self, frozen, env=None):
        return kp.resolve_data_dir(self.repo, frozen=frozen, env=env or {}, platform="darwin", home=self.home)

    def write(self, d, name, text):
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "w") as f:
            f.write(text)

    def read(self, d, name):
        with open(os.path.join(d, name)) as f:
            return f.read()

    def test_source_uses_repo_and_mirrors_key(self):
        self.write(self.repo, kp.KEY_NAME, "OLDKEY12")
        self.write(self.repo, kp.AUTO_NAME, '{"enabled": true}')
        self.assertEqual(self.resolve(frozen=False), self.repo)
        self.assertEqual(self.read(self.user, kp.KEY_NAME), "OLDKEY12")
        self.assertEqual(self.read(self.user, kp.AUTO_NAME), '{"enabled": true}')
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.user, kp.KEY_NAME)).st_mode), 0o600)

    def test_source_without_key_does_not_create_user_dir(self):
        self.assertEqual(self.resolve(frozen=False), self.repo)
        self.assertFalse(os.path.exists(self.user))

    def test_migration_never_overwrites(self):
        self.write(self.repo, kp.KEY_NAME, "REPOKEY1")
        self.write(self.user, kp.KEY_NAME, "USERKEY1")
        self.resolve(frozen=False)
        self.assertEqual(self.read(self.user, kp.KEY_NAME), "USERKEY1")

    def test_frozen_uses_user_dir(self):
        self.assertEqual(self.resolve(frozen=True), self.user)
        self.assertTrue(os.path.isdir(self.user))

    def test_frozen_migrates_from_legacy_dir(self):
        self.write(self.repo, kp.KEY_NAME, "LEGACY12")
        d = self.resolve(frozen=True, env={"KUMANDA_LEGACY_DIR": self.repo})
        self.assertEqual(d, self.user)
        self.assertEqual(kp.load_or_create_key(os.path.join(d, kp.KEY_NAME)), "LEGACY12")

    def test_override(self):
        o = os.path.join(self.tmp.name, "override")
        self.write(self.repo, kp.KEY_NAME, "REPOKEY1")
        self.assertEqual(self.resolve(frozen=True, env={"KUMANDA_DATA_DIR": o}), o)
        self.assertEqual(self.resolve(frozen=False, env={"KUMANDA_DATA_DIR": o}), o)
        self.assertFalse(os.path.exists(self.user))


class KeyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "sub", kp.KEY_NAME)

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_then_reuse(self):
        k = kp.load_or_create_key(self.path)
        self.assertGreaterEqual(len(k), 8)
        self.assertEqual(kp.load_or_create_key(self.path), k)

    def test_empty_file_gets_new_key(self):
        os.makedirs(os.path.dirname(self.path))
        open(self.path, "w").close()
        self.assertTrue(kp.load_or_create_key(self.path))

    def test_rotate(self):
        old = kp.load_or_create_key(self.path)
        new = kp.rotate_key(self.path, old)
        self.assertNotEqual(new, old)
        self.assertEqual(kp.load_or_create_key(self.path), new)
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()


class MoveLegacyDirTest(unittest.TestCase):
    """The pre-1.7.3 "Kumanda" data folder moves to "League Remote" with the pairing in it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.new = kp.user_data_dir("darwin", {}, self.home)
        self.old = kp.user_data_dir("darwin", {}, self.home, legacy=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, folder, name, text):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "w") as f:
            f.write(text)

    def read(self, folder, name):
        with open(os.path.join(folder, name)) as f:
            return f.read()

    def test_only_the_old_folder_is_renamed_as_a_whole(self):
        self.write(self.old, kp.KEY_NAME, "oldkey")
        self.write(os.path.join(self.old, "webview"), "x", "1")
        self.assertEqual(kp.move_legacy_dir(self.new, self.old, alive=lambda d: False), self.new)
        self.assertFalse(os.path.exists(self.old))
        self.assertEqual(self.read(self.new, kp.KEY_NAME), "oldkey")
        self.assertEqual(self.read(os.path.join(self.new, "webview"), "x"), "1")

    def test_both_exist_new_wins_and_gets_missing_pairing_files(self):
        self.write(self.old, kp.KEY_NAME, "oldkey")
        self.write(self.old, "push_devices.json", "[1]")
        self.write(self.old, "desktop.json", '{"autostart": false}')
        self.write(self.new, "desktop.json", '{"autostart": true}')
        self.assertEqual(kp.move_legacy_dir(self.new, self.old, alive=lambda d: False), self.new)
        self.assertEqual(self.read(self.new, kp.KEY_NAME), "oldkey")
        self.assertEqual(self.read(self.new, "push_devices.json"), "[1]")
        self.assertEqual(self.read(self.new, "desktop.json"), '{"autostart": true}', "never overwritten")
        self.assertTrue(os.path.isdir(self.old), "the old folder is left as it is")

    def test_old_app_still_running_keeps_the_old_folder(self):
        self.write(self.old, kp.KEY_NAME, "oldkey")
        self.assertEqual(kp.move_legacy_dir(self.new, self.old, alive=lambda d: True), self.old)
        self.assertFalse(os.path.exists(self.new))

    def test_rename_failure_uses_the_old_folder_and_retries_later(self):
        self.write(self.old, kp.KEY_NAME, "oldkey")

        def locked(a, b):
            raise PermissionError("in use")

        self.assertEqual(kp.move_legacy_dir(self.new, self.old, rename=locked, alive=lambda d: False), self.old)
        self.assertEqual(kp.move_legacy_dir(self.new, self.old, alive=lambda d: False), self.new)

    def test_no_old_folder(self):
        self.assertEqual(kp.move_legacy_dir(self.new, self.old), self.new)
        self.assertFalse(os.path.exists(self.new), "nothing is created here")

    def test_resolve_moves_for_the_packaged_app(self):
        self.write(self.old, kp.KEY_NAME, "oldkey")
        d = kp.resolve_data_dir(os.path.join(self.tmp.name, "repo"), frozen=True, env={}, platform="darwin",
                                home=self.home)
        self.assertEqual(d, self.new)
        self.assertEqual(self.read(d, kp.KEY_NAME), "oldkey")
        self.assertFalse(os.path.exists(self.old))

    def test_resolve_from_source_and_override_never_move(self):
        self.write(self.old, kp.KEY_NAME, "oldkey")
        repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(repo)
        self.assertEqual(kp.resolve_data_dir(repo, frozen=False, env={}, platform="darwin", home=self.home), repo)
        override = os.path.join(self.tmp.name, "override")
        self.assertEqual(kp.resolve_data_dir(repo, frozen=True, env={"KUMANDA_DATA_DIR": override},
                                             platform="darwin", home=self.home), override)
        self.assertTrue(os.path.isdir(self.old))

    def test_instance_alive_only_connects(self):
        import socket
        self.assertFalse(kp.instance_alive(self.old))
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        self.write(self.old, "desktop-instance.json", json.dumps({"port": srv.getsockname()[1], "token": "t"}))
        self.assertTrue(kp.instance_alive(self.old))
        srv.close()
        self.assertFalse(kp.instance_alive(self.old))


class SourceRunLegacyTest(unittest.TestCase):
    def test_source_run_does_not_seed_the_new_folder_next_to_an_old_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, repo = os.path.join(tmp, "home"), os.path.join(tmp, "repo")
            os.makedirs(repo)
            with open(os.path.join(repo, kp.KEY_NAME), "w") as f:
                f.write("repokey")
            old = kp.user_data_dir("darwin", {}, home, legacy=True)
            os.makedirs(old)
            kp.resolve_data_dir(repo, frozen=False, env={}, platform="darwin", home=home)
            self.assertFalse(os.path.exists(kp.user_data_dir("darwin", {}, home)))
            os.rmdir(old)
            kp.resolve_data_dir(repo, frozen=False, env={}, platform="darwin", home=home)
            self.assertTrue(os.path.isfile(os.path.join(kp.user_data_dir("darwin", {}, home), kp.KEY_NAME)))
