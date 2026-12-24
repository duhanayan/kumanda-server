import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import kumanda_hang  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class HangRecorderTest(unittest.TestCase):
    def test_frozen_process_writes_stacks_and_next_start_reports_them(self):
        with tempfile.TemporaryDirectory() as d:
            # A child that holds the interpreter (no other Python thread can run) for 3 s, like the real freeze.
            code = textwrap.dedent(f"""
                import sys, time
                sys.path.insert(0, {ROOT!r})
                import kumanda_hang
                kumanda_hang.start({d!r}, timeout=1, beat=0.2)
                time.sleep(0.5)
                sys.setswitchinterval(100)

                def stuck_in_ready_check():
                    end = time.monotonic() + 3
                    while time.monotonic() < end:
                        pass

                stuck_in_ready_check()
            """)
            subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
            with open(os.path.join(d, kumanda_hang.FILE), encoding="utf-8") as f:
                self.assertIn("stuck_in_ready_check", f.read())

            detail = kumanda_hang.collect(d, "9.9.9")
            self.assertIn("stuck_in_ready_check", detail)
            with open(os.path.join(d, "crash.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertTrue(log.startswith("--- League Remote 9.9.9 ("), log[:80])
            last = [x for x in log.strip().splitlines() if x.strip()][-1]
            self.assertRegex(last, r"^(Hang|HangOrSleep): League Remote stopped responding")
            # moved, not copied: the next start reports nothing
            self.assertIsNone(kumanda_hang.collect(d, "9.9.9"))

    def test_healthy_process_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            code = textwrap.dedent(f"""
                import sys, time
                sys.path.insert(0, {ROOT!r})
                import kumanda_hang
                kumanda_hang.start({d!r}, timeout=1, beat=0.2)
                time.sleep(2.5)
                kumanda_hang.stop()
            """)
            subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
            self.assertIsNone(kumanda_hang.collect(d))
            self.assertFalse(os.path.exists(os.path.join(d, "crash.log")))


class StartupFolderTest(unittest.TestCase):
    """The app start must look for the record in the folder the watchdog writes to, and leave it alone while another
    copy of the app is running."""

    def source(self):
        with open(os.path.join(ROOT, "kumanda_desktop.py"), encoding="utf-8") as f:
            return f.read()

    def test_collects_from_the_folder_the_server_uses(self):
        import kumanda_paths
        with tempfile.TemporaryDirectory() as here, mock.patch.dict(os.environ, clear=False) as env:
            env.pop("KUMANDA_DATA_DIR", None)
            # From source the server keeps its data next to the code, not in the user folder.
            data_dir = kumanda_paths.resolve_data_dir(here, frozen=False)
            self.assertEqual(data_dir, here)
            with open(os.path.join(data_dir, kumanda_hang.FILE), "w", encoding="utf-8") as f:
                f.write("Thread 0x1 (most recent call first):\n  File \"x.py\", line 1 in f\n")
            import kumanda_desktop
            detail = kumanda_desktop.collect_freeze(data_dir)
            self.assertIn("stopped responding", detail)
            with open(os.path.join(data_dir, "crash.log"), encoding="utf-8") as f:
                self.assertIn("froze", f.read())

    def test_start_resolves_the_folder_like_the_server_and_checks_for_a_running_copy_first(self):
        src = self.source()
        main = src[src.index("def main("):]
        resolve = main.index("kumanda_paths.resolve_data_dir(")
        signal = main.index("kumanda_tray.signal_running(data_dir)")
        collect = main.index("collect_freeze(data_dir)")
        imported = main.index("import server\n")
        self.assertLess(resolve, signal)
        self.assertLess(signal, collect)
        self.assertLess(collect, imported)  # telemetry reads crash.log when server.py is imported
        self.assertNotIn("kumanda_paths.user_data_dir()", main)


if __name__ == "__main__":
    unittest.main()
