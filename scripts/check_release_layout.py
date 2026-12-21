#!/usr/bin/env python3
"""Checks built release zips against the updaters that will install them (CI, after packaging).

    python scripts/check_release_layout.py <platform: win32|darwin> <dist folder>

- Kumanda-<os>.zip must be accepted by the updater of desktop 1.7.2 (tests/fixtures/kumanda_update_1_7_2.py), which
  every install from before 1.7.3 runs, and on Windows must carry both Kumanda.exe (the old updater starts it) and
  League Remote.exe (the move goes to it).
- LeagueRemote-<os>.zip must be accepted by the current updater for a League Remote install, and must not carry the old
  exe or bundle.
- On Windows the current updater, run as a not-yet-moved Kumanda.exe, must accept Kumanda-windows.zip too.

Each check downloads nothing: the zip bytes are served to the real Updater code through its `opener`, with the digest
GitHub would publish. Exit code 1 on any failure.
"""

import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import kumanda_update as current  # noqa: E402


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def load_v172():
    path = os.path.join(ROOT, "tests", "fixtures", "kumanda_update_1_7_2.py")
    spec = importlib.util.spec_from_file_location("kumanda_update_1_7_2", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(module, platform, zip_path, executable, data_dir):
    """Runs module.Updater.check() with [zip_path] as the asset of a newer release. Returns the updater."""
    with open(zip_path, "rb") as f:
        payload = f.read()
    name = os.path.basename(zip_path)
    release = {"tag_name": "v99.0.0", "draft": False, "prerelease": False,
               "assets": [{"name": name, "size": len(payload),
                           "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
                           "browser_download_url": f"https://github.com/x/releases/download/v99.0.0/{name}"}]}

    def opener(url):
        return Response(json.dumps(release).encode() if url == module.LATEST_URL else payload)

    u = module.Updater("1.0.0", data_dir, platform=platform, executable=executable, opener=opener, log=print)
    u.check()
    return u


def fake_install(root, platform, exe_name):
    """A writable install the updater accepts as its target; returns the running executable's path."""
    if platform == "darwin":
        macos = os.path.join(root, exe_name + ".app", "Contents", "MacOS")
        os.makedirs(macos)
        exe = os.path.join(macos, exe_name)
    else:
        folder = os.path.join(root, "install")
        os.makedirs(os.path.join(folder, "_internal"))
        exe = os.path.join(folder, exe_name + ".exe")
    open(exe, "w").close()
    return exe


def main(platform, dist):
    os_name = "macos" if platform == "darwin" else "windows"
    legacy_zip = os.path.join(dist, f"Kumanda-{os_name}.zip")
    new_zip = os.path.join(dist, f"LeagueRemote-{os_name}.zip")
    failures = []

    def check(label, ok, detail=""):
        print(("OK   " if ok else "FAIL ") + label + (f": {detail}" if detail else ""))
        if not ok:
            failures.append(label)

    old = load_v172()
    with tempfile.TemporaryDirectory() as tmp:
        u = run(old, platform, legacy_zip, fake_install(os.path.join(tmp, "a"), platform, "Kumanda"),
                os.path.join(tmp, "a-data"))
        check(f"1.7.2 updater accepts {os.path.basename(legacy_zip)}", u.state == "ready", u.error or "")
        if u.state == "ready" and platform != "darwin":
            have = set(os.listdir(u.staged))
            check("old-layout zip carries Kumanda.exe and League Remote.exe",
                  {"Kumanda.exe", "League Remote.exe", "_internal"} <= have, sorted(have))
            check("old-layout zip carries both .exe.config files",
                  {"Kumanda.exe.config", "League Remote.exe.config"} <= have, sorted(have))

        u = run(current, platform, new_zip, fake_install(os.path.join(tmp, "b"), platform, "League Remote"),
                os.path.join(tmp, "b-data"))
        check(f"current updater accepts {os.path.basename(new_zip)}", u.state == "ready", u.error or "")
        if u.state == "ready":
            if platform == "darwin":
                check("new zip holds League Remote.app", os.path.basename(u.staged) == "League Remote.app", u.staged)
            else:
                have = set(os.listdir(u.staged))
                check("new zip has no Kumanda.exe", "Kumanda.exe" not in have, sorted(have))
                check("new zip carries League Remote.exe.config", "League Remote.exe.config" in have, sorted(have))

        if platform != "darwin":
            u = run(current, platform, legacy_zip, fake_install(os.path.join(tmp, "c"), platform, "Kumanda"),
                    os.path.join(tmp, "c-data"))
            check("current updater as Kumanda.exe accepts the old-layout zip", u.state == "ready", u.error or "")

    print("all release layout checks passed" if not failures else f"{len(failures)} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("win32", "darwin"):
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
