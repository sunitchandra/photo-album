"""Regression checks using an isolated library and application data directory."""
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import types
from unittest import mock
from pathlib import Path

from PIL import Image

TEMP = tempfile.TemporaryDirectory()
BASE = Path(TEMP.name)
os.environ["PHOTO_ALBUM_DATA"] = str(BASE / "data")
from backend import app  # noqa: E402


class ScanRecoveryTest(unittest.TestCase):
    def test_media_metadata_runs_in_parallel_and_reports_time(self):
        root = BASE / "parallel-media"
        root.mkdir()
        for index in range(2):
            Image.new("RGB", (12, 12)).save(root / f"{index}.jpg")
        app.configure({"folder": str(root)})
        original_info, original_preview = app.media_info, app.make_preview
        barrier, release = threading.Barrier(2), threading.Event()
        observed = []

        def media_info(path, stat):
            observed.append(threading.get_ident())
            barrier.wait(timeout=15)
            if not release.wait(15):
                raise TimeoutError("test did not release metadata workers")
            return original_info(path, stat)

        try:
            app.media_info = media_info
            app.make_preview = lambda *args: None
            app.start_scan("photo")
            deadline = time.monotonic() + 20
            while len(observed) < 2 and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertEqual(len(set(observed)), 2)
            before = app.status()["elapsed_seconds"]
            time.sleep(.1)
            self.assertGreater(app.status()["elapsed_seconds"], before)
            release.set()
            deadline = time.monotonic() + 20
            while app.state["running"] and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse(app.state["running"])
            self.assertEqual(app.status()["count"], 2)
            self.assertFalse(app.state["errors"])
        finally:
            release.set()
            app.media_info, app.make_preview = original_info, original_preview

    def test_face_scan_parallel_pause_and_resume(self):
        root = BASE / "face-library"
        root.mkdir()
        app.configure({"folder": str(root)})
        for index in range(4):
            path = root / f"face-{index}.jpg"
            Image.new("RGB", (64, 64)).save(path)
        original_preview_for_tests = app.make_preview
        app.make_preview = lambda *args: None
        app.start_scan("photo")
        deadline = time.monotonic() + 30
        while app.state["running"] and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertFalse(app.state["running"])

        from backend.download_face_models import MODELS
        model_dir = app.DATA / "models"
        model_dir.mkdir(exist_ok=True)
        for name in MODELS:
            (model_dir / name).touch()
        barrier = threading.Barrier(2)
        release = threading.Event()
        observed = []

        class Detector:
            def setInputSize(self, size):
                pass

            def detect(self, image):
                observed.append(threading.get_ident())
                if len(observed) <= 2:
                    barrier.wait(timeout=15)
                    if not release.wait(15):
                        raise TimeoutError("test did not release detector")
                return None, None

        fake_cv2 = types.SimpleNamespace(
            FaceDetectorYN=types.SimpleNamespace(create=lambda *args: Detector()),
            FaceRecognizerSF=types.SimpleNamespace(create=lambda *args: object()),
            COLOR_RGB2BGR=1,
            cvtColor=lambda image, mode: image,
        )
        routes = {route.path: route.endpoint for route in app.app.routes if hasattr(route, "endpoint")}
        try:
            with mock.patch.dict("sys.modules", {"cv2": fake_cv2}):
                routes["/api/faces/scan"]()
                deadline = time.monotonic() + 20
                while len(observed) < 2 and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(len(set(observed)), 2)
                routes["/api/faces/scan/pause"]()
                release.set()
                from backend import faces
                deadline = time.monotonic() + 20
                while not faces.progress.get("paused") and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(faces.progress.get("paused"))
                self.assertEqual(faces.progress["processed"], 2)
                before = routes["/api/faces/status"]()["elapsed_seconds"]
                time.sleep(.1)
                self.assertGreater(routes["/api/faces/status"]()["elapsed_seconds"], before)
                routes["/api/faces/scan/resume"]()
                deadline = time.monotonic() + 20
                while faces.progress["running"] and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertFalse(faces.progress["running"])
                self.assertEqual(faces.progress["processed"], 4)
                self.assertFalse(faces.progress["errors"])
        finally:
            release.set()
            from backend import faces
            faces.face_pause.clear()
            app.make_preview = original_preview_for_tests

    def test_pause_resume_and_stop_while_paused(self):
        root = BASE / "pause-library"
        root.mkdir()
        for index in range(3):
            Image.new("RGB", (12, 12)).save(root / f"{index}.jpg")
        app.configure({"folder": str(root)})
        entered, release = threading.Event(), threading.Event()
        seen = []
        original_preview = app.make_preview

        def preview(row, *args):
            seen.append(row["filename"])
            if len(seen) == 1:
                entered.set()
                if not release.wait(15):
                    raise TimeoutError("preview was not released")

        def wait_for(predicate):
            deadline = time.monotonic() + 15
            while not predicate() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(predicate())

        try:
            app.make_preview = preview
            app.start_scan("photo")
            self.assertTrue(entered.wait(15))
            app.pause_scan()
            release.set()
            wait_for(lambda: app.state.get("paused"))
            self.assertEqual(app.state["processed"], 1)
            time.sleep(0.3)
            self.assertEqual(app.state["processed"], 1)
            app.resume_scan()
            wait_for(lambda: not app.state["running"])
            self.assertEqual(len(seen), 3)
            self.assertEqual(app.status()["count"], 3)

            seen.clear()
            entered.clear()
            release.clear()
            app.start_scan("photo")
            self.assertTrue(entered.wait(15))
            app.pause_scan()
            release.set()
            wait_for(lambda: app.state.get("paused"))
            app.stop_scan("keep")
            wait_for(lambda: not app.state["running"])
            self.assertEqual(app.status()["count"], 3)
        finally:
            release.set()
            app.make_preview = original_preview

    def test_interruption_resume_and_discard(self):
        root = BASE / "library"
        root.mkdir()
        for index in range(3):
            Image.new("RGB", (12, 12), (index * 40, 0, 0)).save(root / f"{index}.jpg")
        (root / "._0.jpg").write_bytes(b"metadata, not an image")
        app.configure({"folder": str(root)})

        def wait():
            deadline = time.monotonic() + 30
            while app.state["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(app.state["running"])

        calls = []

        def fail_during_preview(row, *args):
            calls.append(row["filename"])
            if len(calls) == 2:
                raise sqlite3.OperationalError("simulated interruption")

        original_preview = app.make_preview
        try:
            app.make_preview = fail_during_preview
            app.start_scan("photo")
            wait()
            status = app.status()
            self.assertEqual((status["count"], status["total"], status["resume_media"]), (2, 3, "photo"))
            self.assertFalse(any("._0.jpg" in error for error in status["errors"]))

            app.make_preview = lambda *args: None
            app.start_scan("photo")
            wait()
            self.assertEqual(app.status()["count"], 3)
            self.assertIsNone(app.status()["resume_media"])

            Image.new("RGB", (12, 12)).save(root / "new.jpg")
            entered, release = threading.Event(), threading.Event()

            def block_preview(row, *args):
                if row["filename"] == "new.jpg":
                    entered.set()
                    if not release.wait(15):
                        raise TimeoutError("test did not release preview")

            app.make_preview = block_preview
            app.start_scan("photo")
            self.assertTrue(entered.wait(15))
            app.create_issue({"message": "write during scan"})
            self.assertEqual(app.status()["count"], 4)
            app.stop_scan("discard")
            release.set()
            wait()
            self.assertEqual(app.status()["count"], 3)
            self.assertTrue((root / "new.jpg").exists())
        finally:
            app.make_preview = original_preview


if __name__ == "__main__":
    unittest.main()
