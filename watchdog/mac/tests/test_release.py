import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release


@unittest.skipUnless(sys.platform == "darwin", "requires codesign, APFS and macOS")
class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.workspace.cleanup)
        cls.base = Path(cls.workspace.name).resolve()
        cls.secret = cls.base / "private"
        cls.key = cls.base / "test.pem"
        release.run("openssl", "genrsa", "-out", cls.secret, "3072")
        release.run("openssl", "rsa", "-in", cls.secret, "-pubout", "-out", cls.key)
        cls.client = cls.base / "fixture"
        release.run("xcrun", "clang", "-framework", "AppKit", Path(__file__).with_name("client.m"),
                    "-o", cls.client)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=self.base))
        key = patch.object(release, "PUBLIC_KEY", release.digest(self.key))
        key.start()
        self.addCleanup(key.stop)
        # The test roots, identifiers and processes are never the real applications.
        apps = patch.dict(release.APPS, {k: (k + ".app", "cn.siyu.qa." + k, "runner") for k in release.APPS})
        apps.start()
        self.addCleanup(apps.stop)

    def create(self, name, *, build=2, expires=180, idle=0):
        control = release.Upgrade(name, self.home, self.key)
        control.offer.mkdir(parents=True)
        for n, app in ((1, control.app), (build, control.staged)):
            binary = app / "Contents/MacOS/runner"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(self.client.read_bytes())
            binary.chmod(0o755)
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
                "CFBundleExecutable":"runner", "CFBundleIdentifier":release.APPS[name][1],
                "CFBundleShortVersionString":"1.0.0", "CFBundleVersion":str(n),
                "LSUIElement":True, "CFBundlePackageType":"APPL"}))
            release.run("codesign", "-fs", "-", app)
        archive = control.offer / ("MacActivate-" + name + "-1.0.0.zip")
        req = {"schema":1,"commit":"f"*40,"device":release.hardware(),"previous":release.tree(control.app),
               "next":release.tree(control.staged),"channel":name,"expires":time.time()+expires,
               "idlePid":idle, "idleAt":time.time()}
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("activate.json", json.dumps(req))
        doc = control.offer / "release.json"
        doc.write_text(json.dumps({"schema":1,"product":"siyu-watchdog","version":"1.0.0","commit":req["commit"],
            "filename":archive.name,"bytes":archive.stat().st_size,"sha256":release.digest(archive)}))
        release.run("openssl", "dgst", "-sha256", "-sign", self.secret, "-out", control.offer/"release.sig", doc)
        return control, req

    def test_independent_upgrades_and_user_quit(self):
        a, x = self.create("listing")
        b, y = self.create("workstation")
        self.assertEqual(a.execute("check", 13, True), 15)
        self.assertEqual(b.execute("check", 0, False), 11)
        self.assertEqual(b.execute("install", 0, False), 13)
        self.assertEqual(release.tree(b.app), y["next"])
        self.assertEqual(release.tree(a.app), x["previous"])
        self.assertEqual(a.execute("install", 0, True), 12)
        with patch.object(release, "current", return_value=[201]):
            self.assertEqual(a.execute("confirm", 201, True), 13)
        self.assertEqual(release.tree(a.app), x["next"])

    def test_rollback_and_interrupted_switch(self):
        a, x = self.create("workstation")
        self.assertEqual(a.execute("install", 0, True), 12)
        self.assertEqual(a.execute("recover", 0, True), 12)
        self.assertEqual(a.execute("undo", 0, True), 14)
        self.assertEqual(release.tree(a.app), x["previous"])
        b, y = self.create("listing")
        with patch.object(release, "swap", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            b.execute("install", 0, True)
        self.assertEqual(b.execute("recover", 0, True), 14)
        self.assertEqual(release.tree(b.app), y["previous"])

    def test_stale_missing_concurrent_wrong_channel(self):
        a, x = self.create("listing", expires=-1)
        with self.assertRaises(ValueError):
            a.execute("install", 0, True)
        with self.assertRaises(ValueError):
            release.ticket(a.offer, self.key, "workstation")
        b, y = self.create("workstation")
        with patch.object(release, "current", return_value=[2]), self.assertRaises(ValueError):
            b.execute("install", 0, True)
        (b.offer/"release.json").unlink()
        with self.assertRaises(FileNotFoundError):
            b.execute("check", 0, False)
        self.assertEqual(release.tree(b.app), y["previous"])

    def test_signature_and_content(self):
        a, x = self.create("listing")
        (a.staged / "unexpected").write_text("tampered")
        with self.assertRaises((subprocess.CalledProcessError, ValueError)):
            a.execute("install", 0, True)
        b, y = self.create("workstation")
        (b.offer / "release.sig").write_bytes(b"x")
        with self.assertRaises(subprocess.CalledProcessError):
            b.execute("check", 0, True)
        self.assertEqual(release.tree(a.app), x["previous"])
        self.assertEqual(release.tree(b.app), y["previous"])

    def test_downgrade_refused(self):
        a, x = self.create("listing", build=0)
        with self.assertRaises(ValueError):
            a.execute("install", 0, True)
        self.assertEqual(release.tree(a.app), x["previous"])


if __name__ == "__main__":
    unittest.main()
