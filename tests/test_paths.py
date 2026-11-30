"""Veri klasörü seçimi, eski kodun taşınması ve kod yenileme."""
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_paths as kp  # noqa: E402


class UserDataDirTest(unittest.TestCase):
    def test_platforms(self):
        self.assertEqual(kp.user_data_dir("darwin", {}, "/Users/a"), "/Users/a/Library/Application Support/Kumanda")
        self.assertEqual(kp.user_data_dir("win32", {"APPDATA": r"C:\Users\a\AppData\Roaming"}, r"C:\Users\a"),
                         os.path.join(r"C:\Users\a\AppData\Roaming", "Kumanda"))
        self.assertEqual(kp.user_data_dir("linux", {}, "/home/a"), "/home/a/.local/share/kumanda")
        self.assertEqual(kp.user_data_dir("linux", {"XDG_DATA_HOME": "/x"}, "/home/a"), "/x/kumanda")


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
