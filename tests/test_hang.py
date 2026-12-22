import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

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


if __name__ == "__main__":
    unittest.main()
