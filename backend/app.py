"""Local photo library service."""

import json
import io
import importlib.util
import hashlib
import hmac
import mimetypes
import math
import os
import secrets
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener
from backend.geography import nearest_place
from backend import video

register_heif_opener()
BASE = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("PHOTO_ALBUM_DATA", BASE / "data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
PREVIEWS = DATA / "previews"
PREVIEWS.mkdir(exist_ok=True)
CONFIG = DATA / "config.json"
DB = DATA / "library.sqlite3"
HIDDEN_AUTH = DATA / "hidden_auth.json"
hidden_sessions = {}
hidden_attempts = []
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
EXTENSIONS = PHOTO_EXTENSIONS | video.VIDEO_EXTENSIONS
app = FastAPI(title="Local Photo Library")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)
state = {
    "running": False,
    "processed": 0,
    "total": 0,
    "errors": [],
    "unsupported": 0,
    "message": "Not scanned yet",
}
lock = threading.Lock()
scan_cancel = threading.Event()
scan_pause = threading.Event()


class ScanStopped(Exception):
    pass


def check_scan_stopped():
    if scan_cancel.is_set():
        raise ScanStopped()


def check_scan_control():
    check_scan_stopped()
    if scan_pause.is_set():
        state.update(paused=True, pause_requested=False)
        while scan_pause.is_set():
            if scan_cancel.wait(0.1):
                raise ScanStopped()
        state.update(paused=False, pause_requested=False)
    check_scan_stopped()


def connect():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


with closing(connect()) as c:
    c.execute("""CREATE TABLE IF NOT EXISTS photos (
        id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, filename TEXT NOT NULL,
        size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, taken_at TEXT,
        date_source TEXT NOT NULL, width INTEGER, height INTEGER, available INTEGER NOT NULL DEFAULT 1)""")
    columns = {row["name"] for row in c.execute("PRAGMA table_info(photos)")}
    for name, definition in [
        ("latitude", "REAL"),
        ("longitude", "REAL"),
        ("location_indexed", "INTEGER NOT NULL DEFAULT 0"),
        ("place_name", "TEXT"),
        ("place_indexed", "INTEGER NOT NULL DEFAULT 0"),
        ("source_root", "TEXT"),
        ("relative_path", "TEXT"),
        ("media_type", "TEXT NOT NULL DEFAULT 'photo'"),
        ("duration", "REAL"),
        ("video_codec", "TEXT"),
        ("audio_codec", "TEXT"),
    ]:
        if name not in columns:
            c.execute(f"ALTER TABLE photos ADD COLUMN {name} {definition}")
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_photos_date ON photos(available, taken_at DESC, id DESC)"
    )
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_photos_source_path ON photos(source_root,relative_path)"
    )
    c.execute(
        "CREATE TABLE IF NOT EXISTS hidden_origins (hidden_name TEXT PRIMARY KEY, library_root TEXT NOT NULL, original_path TEXT NOT NULL)"
    )
    c.execute(
        "CREATE TABLE IF NOT EXISTS issues (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, category TEXT NOT NULL, message TEXT NOT NULL, dismissed INTEGER NOT NULL DEFAULT 0)"
    )
    c.execute("CREATE TABLE IF NOT EXISTS scan_resume (id INTEGER PRIMARY KEY CHECK(id=1), roots TEXT NOT NULL, media TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS scan_undo (photo_id INTEGER PRIMARY KEY, original TEXT)")
    # An interrupted scan's committed progress is the baseline for the next run.
    c.execute("DELETE FROM scan_undo")
    c.commit()


def record_issues(category, messages, dismissed=False):
    if not messages:
        return
    with closing(connect()) as c:
        c.executemany(
            "INSERT INTO issues(created_at, category, message, dismissed) VALUES(?,?,?,?)",
            [
                (
                    datetime.now().astimezone().isoformat(),
                    category,
                    str(message),
                    int(dismissed),
                )
                for message in messages
            ],
        )
        c.commit()


@app.get("/api/issues")
def list_issues():
    with closing(connect()) as c:
        return [
            dict(row)
            for row in c.execute(
                "SELECT id, created_at, category, message, dismissed FROM issues ORDER BY created_at DESC, id DESC"
            )
        ]


@app.post("/api/issues")
def create_issue(payload: dict):
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > 10000:
        raise HTTPException(400, "Invalid issue message")
    record_issues("Application", [message.strip()], dismissed=True)
    return {"recorded": True}


@app.post("/api/issues/{issue_id}/dismiss")
def dismiss_issue(issue_id: int):
    with closing(connect()) as c:
        c.execute("UPDATE issues SET dismissed=1 WHERE id=?", (issue_id,))
        c.commit()
    return {"dismissed": True}


@app.post("/api/issues/dismiss-all")
def dismiss_all_issues():
    with closing(connect()) as c:
        c.execute("UPDATE issues SET dismissed=1 WHERE dismissed=0")
        c.commit()
    return {"dismissed": True}


def configured_roots():
    if not CONFIG.exists():
        return []
    try:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        folders = config.get("folders") or (
            [config["folder"]] if config.get("folder") else []
        )
        return [Path(folder) for folder in folders]
    except (ValueError, KeyError, OSError, TypeError):
        return []


def root_path():
    roots = configured_roots()
    return next((root for root in roots if root.is_dir()), roots[0] if roots else None)


def migrate_legacy_sources():
    roots = configured_roots()
    if roots:
        with closing(connect()) as c:
            c.execute(
                "UPDATE photos SET source_root=?,relative_path=path WHERE source_root IS NULL",
                (str(roots[0]),),
            )
            c.commit()


def indexed_key(root, relative):
    source = os.path.normcase(str(root.resolve())).encode("utf-8")
    return f"source:{hashlib.sha256(source).hexdigest()}:{relative}"


migrate_legacy_sources()


def storage_folder(root, name):
    """Keep moved photos in the application data folder, never a symlink."""
    path = DATA / name
    if path.is_symlink() or (
        path.exists() and (not path.is_dir() or path.resolve() != path.absolute())
    ):
        raise HTTPException(400, f"{path} must be a regular directory")
    return path


def format_timestamp(value):
    try:
        return datetime.fromtimestamp(value).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError, TypeError):
        return None


def photo_place(latitude, longitude):
    if latitude is None or longitude is None:
        return None, 1
    if importlib.util.find_spec("geonamescache") is None:
        return None, 0
    return nearest_place(latitude, longitude), 1


def photo_info(path, stat):
    with Image.open(path) as image:
        exif = image.getexif()
        exif_ifd = exif.get_ifd(0x8769) if exif else {}
        raw = (
            exif_ifd.get(36867)
            or exif.get(36867)
            or exif_ifd.get(36868)
            or exif.get(36868)
        )
        date = None
        if raw:
            try:
                date = datetime.strptime(str(raw)[:19], "%Y:%m:%d %H:%M:%S").isoformat()
            except ValueError:
                pass
        source = "capture" if date else None
        # Windows exposes creation time as st_ctime. On Unix it is metadata-change time,
        # so use birth time only when the filesystem actually provides it.
        if not date:
            created = (
                stat.st_ctime
                if os.name == "nt"
                else getattr(stat, "st_birthtime", None)
            )
            date = format_timestamp(created)
            source = "file creation" if date else None
        if not date:
            date = format_timestamp(stat.st_mtime)
            source = "file modified" if date else "unknown"
        latitude = longitude = None
        try:
            gps = exif.get_ifd(0x8825) if 0x8825 in exif else {}

            def coordinate(values, reference, positive, negative, limit):
                if isinstance(reference, bytes):
                    reference = reference.decode("ascii")
                reference = str(reference).strip().upper()
                if reference not in (positive, negative) or len(values) != 3:
                    raise ValueError("Invalid GPS coordinate")
                degrees, minutes, seconds = (float(value) for value in values)
                if (
                    not all(math.isfinite(v) for v in (degrees, minutes, seconds))
                    or degrees < 0
                    or not 0 <= minutes < 60
                    or not 0 <= seconds < 60
                ):
                    raise ValueError("Invalid GPS coordinate")
                result = degrees + minutes / 60 + seconds / 3600
                if result > limit:
                    raise ValueError("Invalid GPS coordinate")
                return -result if reference == negative else result

            if all(key in gps for key in (1, 2, 3, 4)):
                latitude = coordinate(gps[2], gps[1], "N", "S", 90)
                longitude = coordinate(gps[4], gps[3], "E", "W", 180)
        except (TypeError, ValueError, ZeroDivisionError, KeyError, OverflowError):
            latitude = longitude = None
        return date, source, image.width, image.height, latitude, longitude


def media_info(path, stat):
    if video.is_video(path):
        info = video.inspect(path, stat, format_timestamp)
        return (
            info["date"],
            info["source"],
            info["width"],
            info["height"],
            info["latitude"],
            info["longitude"],
            "video",
            info["duration"],
            info["video_codec"],
            info["audio_codec"],
        )
    return (*photo_info(path, stat), "photo", None, None, None)


def scan(roots, media="all"):
    if isinstance(roots, (str, Path)):
        roots = [Path(roots)]
    roots = [Path(root) for root in roots]
    errors, files, unsupported = [], [], 0
    complete = {str(root): True for root in roots}
    try:
        for root in roots:
            check_scan_control()
            if not root.is_dir():
                complete[str(root)] = False
                errors.append(f"{root}: folder or drive is unavailable")
                continue

            def walk_error(error, source=root):
                complete[str(source)] = False
                errors.append(str(error))

            for folder, dirs, names in os.walk(
                root, onerror=walk_error, followlinks=False
            ):
                check_scan_control()
                state["current_file"] = Path(folder).name or str(root)
                dirs[:] = [
                    d
                    for d in dirs
                    if not (Path(folder) / d).is_symlink()
                    and not (Path(folder) / d).resolve().is_relative_to(DATA)
                ]
                for name in names:
                    check_scan_control()
                    state["current_file"] = name
                    if name.startswith("._"):
                        continue
                    path = Path(folder) / name
                    if path.is_symlink():
                        continue
                    if path.suffix.lower() in EXTENSIONS:
                        kind = "video" if video.is_video(path) else "photo"
                        if media == "all" or media == kind:
                            files.append((root, path))
                            state["discovered"] = len(files)
                    else:
                        unsupported += 1
        state.update(
            scan_phase="indexing",
            current_file="",
            total=len(files),
            unsupported=unsupported,
            message={
                "all": "Indexing photos and videos",
                "photo": "Indexing photos",
                "video": "Indexing videos",
            }[media],
        )
        def prepare_file(item):
            root, path = item
            try:
                stat = path.stat()
                rel = str(path.relative_to(root))
                with closing(connect()) as lookup:
                    old = lookup.execute("SELECT size,mtime_ns,location_indexed,place_indexed FROM photos WHERE source_root=? AND relative_path=?", (str(root), rel)).fetchone()
                unchanged = old and old["size"] == stat.st_size and old["mtime_ns"] == stat.st_mtime_ns
                needs_metadata = not unchanged or not old["location_indexed"]
                return stat, media_info(path, stat) if needs_metadata else None, None
            except Exception as exc:
                return None, None, exc

        def prepared_files():
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="media-scan") as pool:
                for start in range(0, len(files), 2):
                    check_scan_control()
                    batch = files[start:start + 2]
                    state["current_file"] = batch[0][1].name
                    prepared = list(pool.map(prepare_file, batch))
                    for item, result in zip(batch, prepared):
                        yield *item, result

        with closing(connect()) as c:
            seen = []
            try:
                for root, path, prepared in prepared_files():
                    check_scan_control()
                    state["current_file"] = path.name
                    try:
                        stat, prepared_metadata, preparation_error = prepared
                        if preparation_error:
                            raise preparation_error
                        latest_stat = path.stat()
                        if stat.st_size != latest_stat.st_size or stat.st_mtime_ns != latest_stat.st_mtime_ns:
                            stat, prepared_metadata = latest_stat, None
                        rel = str(path.relative_to(root))
                        seen.append((str(root), rel))
                        old = c.execute(
                            "SELECT * FROM photos WHERE source_root=? AND relative_path=?",
                            (str(root), rel),
                        ).fetchone()
                        unchanged = (
                            old
                            and old["size"] == stat.st_size
                            and old["mtime_ns"] == stat.st_mtime_ns
                        )
                        if old and not (unchanged and old["location_indexed"] and old["place_indexed"] and old["available"]):
                            c.execute("INSERT OR IGNORE INTO scan_undo(photo_id,original) VALUES(?,?)", (old["id"], json.dumps(dict(old))))
                        if (
                            unchanged
                            and old["location_indexed"]
                            and old["place_indexed"]
                        ):
                            if not old["available"]:
                                c.execute(
                                    "UPDATE photos SET available=1 WHERE id=?", (old["id"],)
                                )
                        elif unchanged and old["location_indexed"]:
                            place, place_indexed = photo_place(
                                old["latitude"], old["longitude"]
                            )
                            c.execute(
                                "UPDATE photos SET place_name=?,place_indexed=?,available=1 WHERE id=?",
                                (place, place_indexed, old["id"]),
                            )
                        elif unchanged:
                            _, _, _, _, latitude, longitude, _, _, _, _ = prepared_metadata or media_info(path, stat)
                            place, place_indexed = photo_place(latitude, longitude)
                            c.execute(
                                "UPDATE photos SET latitude=?,longitude=?,location_indexed=1,place_name=?,place_indexed=?,available=1 WHERE id=?",
                                (latitude, longitude, place, place_indexed, old["id"]),
                            )
                        else:
                            (
                                date,
                                source,
                                width,
                                height,
                                latitude,
                                longitude,
                                media_type,
                                duration,
                                video_codec,
                                audio_codec,
                            ) = prepared_metadata or media_info(path, stat)
                            place, place_indexed = photo_place(latitude, longitude)
                            values = (
                                path.name,
                                stat.st_size,
                                stat.st_mtime_ns,
                                date,
                                source,
                                width,
                                height,
                                latitude,
                                longitude,
                                place,
                                place_indexed,
                                media_type,
                                duration,
                                video_codec,
                                audio_codec,
                            )
                            if old:
                                c.execute(
                                    """UPDATE photos SET filename=?,size=?,mtime_ns=?,taken_at=?,date_source=?,width=?,height=?,latitude=?,longitude=?,location_indexed=1,place_name=?,place_indexed=?,media_type=?,duration=?,video_codec=?,audio_codec=?,available=1 WHERE id=?""",
                                    values + (old["id"],),
                                )
                                photo_id = old["id"]
                            else:
                                cursor = c.execute(
                                    """INSERT INTO photos(path,source_root,relative_path,filename,size,mtime_ns,taken_at,date_source,width,height,latitude,longitude,location_indexed,place_name,place_indexed,media_type,duration,video_codec,audio_codec,available) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,1)""",
                                    (indexed_key(root, rel), str(root), rel) + values,
                                )
                                photo_id = cursor.lastrowid
                                c.execute("INSERT INTO scan_undo(photo_id,original) VALUES(?,NULL)", (photo_id,))
                            for variant in ("thumb", "preview"):
                                (PREVIEWS / f"{photo_id}-{variant}.jpg").unlink(
                                    missing_ok=True
                                )
                        row = c.execute(
                            "SELECT * FROM photos WHERE source_root=? AND relative_path=?",
                            (str(root), rel),
                        ).fetchone()
                        # Commit each indexed item before potentially slow thumbnail generation.
                        c.commit()
                        make_preview(row, "thumb", root)
                    except sqlite3.Error:
                        raise
                    except Exception as exc:
                        c.rollback()
                        complete[str(root)] = False
                        errors.append(f"{path}: {exc}")
                    state["processed"] += 1
                while True:
                    check_scan_control()
                    with lock:
                        check_scan_stopped()
                        if scan_pause.is_set():
                            continue
                        state.update(
                            scan_phase="finalizing",
                            current_file="",
                            message="Finishing scan",
                        )
                        break
            except ScanStopped:
                if state.get("cancel_mode") == "discard":
                    c.rollback()
                    undo = c.execute("SELECT photo_id,original FROM scan_undo").fetchall()
                    columns = [r[1] for r in c.execute("PRAGMA table_info(photos)") if r[1] != "id"]
                    for entry in undo:
                        if entry["original"] is None:
                            c.execute("DELETE FROM photos WHERE id=?", (entry["photo_id"],))
                        else:
                            original = json.loads(entry["original"])
                            c.execute("UPDATE photos SET " + ",".join(f"{name}=?" for name in columns) + " WHERE id=?", [original[name] for name in columns] + [entry["photo_id"]])
                    c.execute("DELETE FROM scan_undo")
                    c.execute("DELETE FROM scan_resume")
                    for entry in undo:
                        for variant in ("thumb", "preview"):
                            (PREVIEWS / f"{entry['photo_id']}-{variant}.jpg").unlink(missing_ok=True)
                    c.commit()
                else:
                    c.commit()
                    c.execute("DELETE FROM scan_undo")
                    c.commit()
                raise
            c.execute(
                "CREATE TEMP TABLE seen(source_root TEXT,relative_path TEXT,PRIMARY KEY(source_root,relative_path))"
            )
            c.executemany("INSERT OR IGNORE INTO seen VALUES(?,?)", seen)
            for root in roots:
                if complete[str(root)] and root.is_dir():
                    c.execute(
                        """UPDATE photos SET available=0 WHERE source_root=? AND (?='all' OR media_type=?) AND NOT EXISTS
                        (SELECT 1 FROM seen WHERE seen.source_root=photos.source_root AND seen.relative_path=photos.relative_path)""",
                        (str(root), media, media),
                    )
            c.execute("DELETE FROM scan_undo")
            c.execute("DELETE FROM scan_resume")
            c.commit()
        state["message"] = (
            "Scan complete"
            if all(complete.values())
            else "Some folders could not be scanned; their indexes were retained"
        )
    except ScanStopped:
        state["message"] = (
            "Scan stopped; scan changes discarded"
            if state.get("cancel_mode") == "discard"
            else "Scan stopped; indexed items kept"
        )
    except Exception as exc:
        errors.append(str(exc))
        state["message"] = "Scan failed; indexed progress retained. Resume to continue."
    finally:
        try:
            record_issues("Library scan", errors)
        finally:
            elapsed = time.monotonic() - state.get("started_monotonic", time.monotonic())
            state.update(
                running=False, errors=errors, scan_phase="idle", current_file="", paused=False, pause_requested=False, elapsed_seconds=elapsed
            )


def make_preview(row, variant, root=None):
    target = PREVIEWS / f"{row['id']}-{variant}.jpg"
    if not target.exists():
        root = root or root_path()
        source = resolve_photo(row, root)
        with (
            video.poster(source) if video.is_video(source) else Image.open(source)
        ) as image:
            if variant == "thumb" and image.format == "JPEG":
                image.draft("RGB", (320, 320))
            image = ImageOps.exif_transpose(image)
            image.thumbnail((320, 320) if variant == "thumb" else (1920, 1920))
            if image.mode != "RGB":
                if "A" in image.getbands():
                    bg = Image.new("RGB", image.size, "white")
                    bg.paste(image, mask=image.getchannel("A"))
                    image = bg
                else:
                    image = image.convert("RGB")
            temp = target.with_suffix(f".{threading.get_ident()}.tmp")
            image.save(
                temp, "JPEG", quality=82 if variant == "thumb" else 88, optimize=True
            )
            os.replace(temp, target)
    return target


def resolve_photo(row, root=None):
    keys = row.keys()
    root = (
        Path(row["source_root"])
        if "source_root" in keys and row["source_root"]
        else (root or root_path())
    )
    if not root or not root.is_dir():
        raise HTTPException(503, "Photo drive is unavailable")
    relative = (
        row["relative_path"]
        if "relative_path" in keys and row["relative_path"]
        else row["path"]
    )
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise HTTPException(404, "Photo is unavailable")
    return path


def photo_with_location(row):
    item = dict(row)
    root = item.pop("source_root", None) or root_path()
    relative = item.pop("relative_path", None)
    legacy_path = item.pop("path", None)
    relative = relative or legacy_path
    item["file_location"] = str(Path(root) / relative) if root and relative else None
    return item


def get_photo(photo_id):
    with closing(connect()) as c:
        row = c.execute(
            "SELECT * FROM photos WHERE id=? AND available=1", (photo_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "Photo not found")
    return row


@app.get("/api/status")
def status():
    roots = configured_roots()
    root = root_path()
    with closing(connect()) as c:
        counts = c.execute("""SELECT COUNT(*) AS count,
            COUNT(CASE WHEN media_type='photo' THEN 1 END) AS photo_count,
            COUNT(CASE WHEN media_type='video' THEN 1 END) AS video_count,
            COUNT(CASE WHEN location_indexed=0 THEN 1 END) AS location_pending,
            COUNT(CASE WHEN place_indexed=0 THEN 1 END) AS place_pending,
            COUNT(CASE WHEN media_type='photo' AND (location_indexed=0 OR place_indexed=0) THEN 1 END) AS photo_location_pending,
            COUNT(CASE WHEN media_type='video' AND (location_indexed=0 OR place_indexed=0) THEN 1 END) AS video_location_pending
            FROM photos WHERE available=1""").fetchone()
        pending_issues = [
            dict(row)
            for row in c.execute(
                "SELECT id, created_at, category, message, dismissed FROM issues WHERE dismissed=0 ORDER BY created_at DESC, id DESC LIMIT 1"
            )
        ]
        pending_issue_count = c.execute("SELECT count(*) FROM issues WHERE dismissed=0").fetchone()[0]
        resume = c.execute("SELECT roots,media FROM scan_resume WHERE id=1").fetchone()
    return {
        **state,
        "folder": str(roots[0]) if roots else "",
        "folders": [str(r) for r in roots],
        "unavailable_folders": [str(r) for r in roots if not r.is_dir()],
        "drive_available": any(r.is_dir() for r in roots),
        "count": counts["count"],
        "photo_count": counts["photo_count"],
        "video_count": counts["video_count"],
        "scan_filter_version": 1,
        "pending_issues": pending_issues,
        "pending_issue_count": pending_issue_count,
        "elapsed_seconds": max(0, time.monotonic() - state["started_monotonic"]) if state.get("running") and state.get("started_monotonic") is not None else state.get("elapsed_seconds", 0),
        "resume_media": resume["media"] if resume and json.loads(resume["roots"]) == [str(r) for r in roots] else None,
        "location_pending": counts["location_pending"],
        "place_pending": counts["place_pending"],
        "photo_location_pending": counts["photo_location_pending"],
        "video_location_pending": counts["video_location_pending"],
        "place_lookup_available": importlib.util.find_spec("geonamescache") is not None,
        "recycle_folder": "recycle_bin" if root else "",
        "deleted_folder": "deleted_photos" if root else "",
    }


@app.post("/api/config")
def configure(payload: dict):
    folders = payload.get("folders")
    if folders is None:
        folders = [payload.get("folder", "")]
    if (
        not isinstance(folders, list)
        or not folders
        or any(not isinstance(f, str) or not f.strip() for f in folders)
    ):
        raise HTTPException(400, "Choose at least one folder")
    previous = configured_roots()
    roots = []
    for folder in folders:
        root = Path(folder).expanduser().resolve()
        if not root.is_dir() and root not in previous:
            raise HTTPException(400, f"Folder is not accessible: {root}")
        if root.is_relative_to(DATA):
            raise HTTPException(
                400, "Choose folders outside the application data folder"
            )
        if any(
            root == other or root.is_relative_to(other) or other.is_relative_to(root)
            for other in roots
        ):
            raise HTTPException(
                400, "Choose distinct folders that do not contain one another"
            )
        roots.append(root)
    with lock:
        if state["running"] or state.get("face_running"):
            raise HTTPException(409, "Wait for the current scan to finish")
        with closing(connect()) as c:
            for old in previous:
                if old not in roots:
                    c.execute(
                        "UPDATE photos SET available=0 WHERE source_root=?", (str(old),)
                    )
            c.commit()
        CONFIG.write_text(
            json.dumps(
                {"folder": str(roots[0]), "folders": [str(root) for root in roots]}
            ),
            encoding="utf-8",
        )
    return {"folder": str(roots[0]), "folders": [str(root) for root in roots]}


@app.get("/api/folders")
def browse_folders(path: str = ""):
    if not path:
        if os.name == "nt":
            import ctypes

            mask = ctypes.windll.kernel32.GetLogicalDrives()
            drives = [f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i)]
            return {
                "path": "",
                "parent": None,
                "folders": [{"name": drive, "path": drive} for drive in drives],
            }
        return {"path": "", "parent": None, "folders": [{"name": "/", "path": "/"}]}
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise HTTPException(404, "Folder is unavailable")
    try:
        entries = []
        with os.scandir(folder) as contents:
            for entry in contents:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        entries.append(
                            {"name": entry.name, "path": str(folder / entry.name)}
                        )
                except OSError:
                    continue
        entries.sort(key=lambda entry: entry["name"].casefold())
    except OSError as exc:
        raise HTTPException(403, f"Cannot read folder: {exc}") from exc
    parent = str(folder.parent) if folder.parent != folder else ""
    return {"path": str(folder), "parent": parent, "folders": entries}


@app.post("/api/scan")
def start_scan(media: Literal["all", "photo", "video"] = "all"):
    roots = configured_roots()
    if not roots or not any(root.is_dir() for root in roots):
        raise HTTPException(400, "Configure an available photo folder first")
    with lock:
        if state["running"] or state.get("face_running"):
            raise HTTPException(409, "Scan already running")
        with closing(connect()) as c:
            c.execute("DELETE FROM scan_undo")
            c.execute("INSERT OR REPLACE INTO scan_resume(id,roots,media) VALUES(1,?,?)", (json.dumps([str(r) for r in roots]), media))
            c.commit()
        scan_cancel.clear()
        scan_pause.clear()
        state.update(
            running=True,
            processed=0,
            total=0,
            discovered=0,
            current_file="",
            scan_phase="finding",
            cancel_mode=None,
            paused=False,
            pause_requested=False,
            started_monotonic=time.monotonic(),
            elapsed_seconds=0,
            errors=[],
            unsupported=0,
            message={
                "all": "Finding photos and videos",
                "photo": "Finding photos",
                "video": "Finding videos",
            }[media],
        )
        threading.Thread(target=scan, args=(roots, media), daemon=True).start()
    return {"started": True, "media": media}


@app.post("/api/scan/pause")
def pause_scan():
    with lock:
        if not state["running"] or state.get("scan_phase") == "finalizing" or scan_cancel.is_set():
            raise HTTPException(409, "The scan cannot be paused now")
        scan_pause.set()
        state["pause_requested"] = True
    return {"pause_requested": True}


@app.post("/api/scan/resume")
def resume_scan():
    with lock:
        if not state["running"] or not scan_pause.is_set() or scan_cancel.is_set():
            raise HTTPException(409, "The scan is not paused")
        scan_pause.clear()
        state.update(paused=False, pause_requested=False)
    return {"resumed": True}


@app.post("/api/scan/stop")
def stop_scan(mode: Literal["keep", "discard"] = "keep"):
    with lock:
        if not state["running"] or state.get("scan_phase") == "finalizing":
            raise HTTPException(409, "The scan has already finished or is finishing")
        if scan_cancel.is_set():
            raise HTTPException(409, "The scan is already stopping")
        state.update(cancel_mode=mode, message="Stopping scan")
        scan_cancel.set()
    return {"stopping": True, "mode": mode}


DateGroup = Literal["All", "Day", "Week", "Month", "Year"]
MediaFilter = Literal["all", "photo", "video"]
PhotoSort = Literal["date_desc", "date_asc", "location", "size_desc", "size_asc"]


def photo_order(sort, group):
    orders = {
        "date_desc": "taken_at IS NULL, taken_at DESC, id DESC",
        "date_asc": "taken_at IS NULL, taken_at ASC, id ASC",
        "location": "CASE WHEN latitude IS NULL OR longitude IS NULL THEN 2 WHEN place_name IS NULL THEN 1 ELSE 0 END, place_name COLLATE NOCASE, taken_at DESC, id DESC",
        "size_desc": "size DESC, id DESC",
        "size_asc": "size ASC, id ASC",
    }
    if sort in ("location", "size_desc", "size_asc") and group != "All":
        buckets = {
            "Day": "substr(taken_at,1,10)",
            "Week": "date(substr(taken_at,1,10), '-' || ((CAST(strftime('%w', substr(taken_at,1,10)) AS INTEGER)+6)%7) || ' days')",
            "Month": "substr(taken_at,1,7)",
            "Year": "substr(taken_at,1,4)",
        }
        return f"taken_at IS NULL, {buckets[group]} DESC, " + orders[sort]
    return orders[sort]


@app.get("/api/photos")
def photos(
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    sort: PhotoSort = "date_desc",
    group: DateGroup = "All",
    media: MediaFilter = "all",
):
    with closing(connect()) as c:
        rows = c.execute(
            f"""SELECT id,filename,taken_at,date_source,width,height,latitude,longitude,place_name,media_type,duration,size,source_root,relative_path,path
            FROM photos WHERE available=1 AND (?='all' OR media_type=?) ORDER BY {photo_order(sort, group)} LIMIT ? OFFSET ?""",
            (media, media, limit, offset),
        ).fetchall()
    return [photo_with_location(row) for row in rows]


@app.get("/api/jump")
def jump(
    date: str,
    sort: PhotoSort = "date_desc",
    group: DateGroup = "All",
    media: MediaFilter = "all",
):
    try:
        datetime.strptime(date, "%Y-%m")
    except ValueError:
        raise HTTPException(400, "Use a year and month")
    with closing(connect()) as c:
        row = c.execute(
            f"""SELECT position FROM (SELECT taken_at, ROW_NUMBER() OVER (ORDER BY {photo_order(sort, group)})-1 AS position
            FROM photos WHERE available=1 AND (?='all' OR media_type=?))
            WHERE substr(taken_at,1,7)=? ORDER BY position LIMIT 1""",
            (media, media, date),
        ).fetchone()
        return {"offset": row["position"] if row else 0, "found": bool(row)}


@app.get("/api/photos/{photo_id}/{variant}")
def photo_file(photo_id: int, variant: str):
    row = get_photo(photo_id)
    if variant == "original":
        return FileResponse(
            resolve_photo(row),
            filename=row["filename"],
            media_type=mimetypes.guess_type(row["filename"])[0]
            or "application/octet-stream",
        )
    if variant not in ("thumb", "preview"):
        raise HTTPException(404, "Unknown photo variant")
    try:
        return FileResponse(
            make_preview(row, variant),
            media_type="image/jpeg",
            headers={"Cache-Control": "no-cache"},
        )
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        raise HTTPException(404, f"Unable to generate preview: {exc}") from exc


def library_video(photo_id):
    row = get_photo(photo_id)
    if row["media_type"] != "video":
        raise HTTPException(400, "This item is not a video")
    return resolve_photo(row), row["video_codec"], row["audio_codec"]


def video_action(path, codec, audio, action, compatible=False):
    try:
        if action == "prepare":
            return video.prepare(path, DATA, codec, audio, compatible)
        if action == "status":
            return video.status(path, DATA, codec, audio, compatible)
        playable = video.playable_path(path, DATA, codec, audio, compatible)
        if not playable:
            raise HTTPException(409, "Video playback copy is not ready")
        return FileResponse(
            playable, media_type="video/mp4", headers={"Cache-Control": "no-store"}
        )
    except OSError as exc:
        raise HTTPException(503, f"Video is unavailable: {exc}") from exc


@app.post("/api/videos/{photo_id}/prepare")
def prepare_library_video(photo_id: int, compatible: bool = False):
    return video_action(*library_video(photo_id), "prepare", compatible)


@app.get("/api/videos/{photo_id}/status")
def library_video_status(photo_id: int, compatible: bool = False):
    return video_action(*library_video(photo_id), "status", compatible)


@app.get("/api/videos/{photo_id}/stream")
def stream_library_video(photo_id: int, compatible: bool = False):
    return video_action(*library_video(photo_id), "stream", compatible)


def checked_root():
    root = root_path()
    if not root or not root.is_dir():
        raise HTTPException(503, "Photo drive is unavailable")
    return root


def recycle_path(root, filename):
    if (
        not filename
        or Path(filename).name != filename
        or filename in (".", "..")
        or "/" in filename
        or "\\" in filename
    ):
        raise HTTPException(400, "Invalid filename")
    path = storage_folder(root, "recycle_bin") / filename
    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in EXTENSIONS:
        raise HTTPException(404, "Recycled photo not found")
    return path


def move_without_overwrite(source, folder, preferred_name=None, before_remove=None):
    """Copy to an exclusively created name; remove source only after a complete copy."""
    folder.mkdir(exist_ok=True)
    preferred = Path(preferred_name or source.name)
    for number in range(100000):
        name = (
            preferred.name
            if number == 0
            else f"{preferred.stem} ({number}){preferred.suffix}"
        )
        dest = folder / name
        try:
            out = dest.open("xb")
        except FileExistsError:
            continue
        try:
            with out, source.open("rb") as inp:
                before = os.fstat(inp.fileno())
                shutil.copyfileobj(inp, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
                after = os.fstat(inp.fileno())
                if (
                    before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                ):
                    raise OSError("Source changed while copying; no file was moved")
            shutil.copystat(source, dest)
            if before_remove:
                before_remove(dest)
            source.unlink()
            return dest
        except Exception:
            dest.unlink(missing_ok=True)
            raise
    raise OSError("Could not find an available filename")


def move_library_photos(payload, folder_name):
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids):
        raise HTTPException(400, "Choose at least one photo")
    root = checked_root()
    moved, errors = [], []
    with lock:
        if state["running"] or state.get("face_running"):
            raise HTTPException(409, "Wait for the scan to finish before moving photos")
        destination = storage_folder(root, folder_name)
        for photo_id in dict.fromkeys(ids):
            try:
                row = get_photo(photo_id)
                path = resolve_photo(row, root)
                photo_root = Path(row["source_root"]) if row["source_root"] else root
                relative_path = row["relative_path"] or row["path"]
                recorded = []

                def remember_origin(target):
                    with closing(connect()) as c:
                        c.execute(
                            "INSERT INTO hidden_origins(hidden_name,library_root,original_path) VALUES(?,?,?)",
                            (target.name, str(photo_root), relative_path),
                        )
                        c.commit()
                    recorded.append(target.name)

                try:
                    target = move_without_overwrite(
                        path,
                        destination,
                        before_remove=remember_origin
                        if folder_name == "hidden"
                        else None,
                    )
                except Exception:
                    if recorded and path.exists():
                        with closing(connect()) as c:
                            c.execute(
                                "DELETE FROM hidden_origins WHERE hidden_name=?",
                                (recorded[0],),
                            )
                            c.commit()
                    raise
                with closing(connect()) as c:
                    c.execute("UPDATE photos SET available=0 WHERE id=?", (photo_id,))
                    c.execute(
                        "DELETE FROM person_order WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                        (photo_id,),
                    )
                    c.execute(
                        "DELETE FROM person_covers WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                        (photo_id,),
                    )
                    c.execute(
                        "DELETE FROM ignored_faces WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                        (photo_id,),
                    )
                    c.execute(
                        "DELETE FROM face_separations WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?) OR other_face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                        (photo_id, photo_id),
                    )
                    c.execute(
                        "DELETE FROM manual_face_groups WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                        (photo_id,),
                    )
                    c.execute(
                        "DELETE FROM detected_faces WHERE photo_id=?", (photo_id,)
                    )
                    c.execute(
                        "DELETE FROM face_scan_results WHERE photo_id=?", (photo_id,)
                    )
                    c.commit()
                if folder_name == "hidden":
                    for variant in ("thumb", "preview"):
                        (PREVIEWS / f"{photo_id}-{variant}.jpg").unlink(missing_ok=True)
                moved.append({"id": photo_id, "filename": target.name})
            except (HTTPException, OSError, sqlite3.Error) as exc:
                errors.append(
                    {
                        "id": photo_id,
                        "message": str(
                            exc.detail if isinstance(exc, HTTPException) else exc
                        ),
                    }
                )
    return {"moved": moved, "errors": errors, "destination": str(destination)}


@app.post("/api/photos/recycle")
def recycle_photos(payload: dict):
    return move_library_photos(payload, "recycle_bin")


def list_storage(name):
    root = checked_root()
    folder = storage_folder(root, name)
    if not folder.exists():
        return []
    result = []
    for path in folder.iterdir():
        if (
            path.is_symlink()
            or not path.is_file()
            or path.suffix.lower() not in EXTENSIONS
        ):
            continue
        try:
            stat = path.stat()
            (
                date,
                source,
                width,
                height,
                latitude,
                longitude,
                media_type,
                duration,
                _,
                _,
            ) = media_info(path, stat)
            result.append(
                {
                    "id": path.name,
                    "filename": path.name,
                    "taken_at": date,
                    "date_source": source,
                    "width": width,
                    "height": height,
                    "latitude": latitude,
                    "longitude": longitude,
                    "media_type": media_type,
                    "duration": duration,
                    "file_location": str(path),
                }
            )
        except (OSError, ValueError, UnidentifiedImageError):
            continue
    return sorted(result, key=lambda p: p["taken_at"] or "", reverse=True)


@app.get("/api/recycle")
def recycle_list():
    return list_storage("recycle_bin")


def storage_file(folder, name, variant):
    root = checked_root()
    if (
        not name
        or Path(name).name != name
        or name in (".", "..")
        or "/" in name
        or "\\" in name
    ):
        raise HTTPException(400, "Invalid filename")
    path = storage_folder(root, folder) / name
    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in EXTENSIONS:
        raise HTTPException(404, "Photo not found")
    if variant == "original":
        return FileResponse(
            path,
            filename=path.name,
            media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            headers={"Cache-Control": "no-store"},
        )
    if variant not in ("thumb", "preview"):
        raise HTTPException(404, "Unknown photo variant")
    try:
        with video.poster(path) if video.is_video(path) else Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((320, 320) if variant == "thumb" else (1920, 1920))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=82)
        buffer.seek(0)
        return StreamingResponse(
            buffer, media_type="image/jpeg", headers={"Cache-Control": "no-store"}
        )
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        raise HTTPException(404, f"Unable to read photo: {exc}") from exc


def stored_video(folder, name, request):
    if folder == "hidden":
        require_hidden(request)
    directory = storage_folder(
        checked_root(), "recycle_bin" if folder == "recycle" else "hidden"
    )
    if (
        not name
        or Path(name).name != name
        or name in (".", "..")
        or "/" in name
        or "\\" in name
    ):
        raise HTTPException(400, "Invalid filename")
    path = directory / name
    if path.is_symlink() or not path.is_file() or not video.is_video(path):
        raise HTTPException(404, "Video not found")
    info = video.inspect(path, path.stat(), format_timestamp)
    return path, info["video_codec"], info["audio_codec"]


@app.post("/api/storage/{folder}/video/prepare")
def prepare_stored_video(
    folder: Literal["hidden", "recycle"],
    request: Request,
    name: str,
    compatible: bool = False,
):
    return video_action(*stored_video(folder, name, request), "prepare", compatible)


@app.get("/api/storage/{folder}/video/status")
def stored_video_status(
    folder: Literal["hidden", "recycle"],
    request: Request,
    name: str,
    compatible: bool = False,
):
    return video_action(*stored_video(folder, name, request), "status", compatible)


@app.get("/api/storage/{folder}/video/stream")
def stream_stored_video(
    folder: Literal["hidden", "recycle"],
    request: Request,
    name: str,
    compatible: bool = False,
):
    return video_action(*stored_video(folder, name, request), "stream", compatible)


@app.get("/api/recycle/file")
def recycle_file(name: str, variant: str = "thumb"):
    return storage_file("recycle_bin", name, variant)


def require_hidden(request: Request):
    token = request.cookies.get("hidden_session", "")
    expiry = hidden_sessions.get(token, 0)
    if not token or expiry <= time.time():
        hidden_sessions.pop(token, None)
        raise HTTPException(401, "Unlock the hidden album first")


@app.get("/api/hidden/status")
def hidden_status():
    return {"configured": HIDDEN_AUTH.exists()}


@app.post("/api/hidden/unlock")
def unlock_hidden(payload: dict, response: Response, request: Request):
    password = payload.get("password")
    if not isinstance(password, str) or len(password) < 8 or len(password) > 256:
        raise HTTPException(400, "Password must contain 8 to 256 characters")
    with lock:
        now = time.time()
        hidden_attempts[:] = [
            attempt for attempt in hidden_attempts if now - attempt < 60
        ]
        if len(hidden_attempts) >= 5:
            raise HTTPException(429, "Too many attempts. Try again in a minute.")
        if not HIDDEN_AUTH.exists():
            if payload.get("create") is not True:
                raise HTTPException(400, "Set up a password first")
            salt = secrets.token_bytes(16)
            digest = hashlib.scrypt(
                password.encode("utf-8"), salt=salt, n=16384, r=8, p=1
            ).hex()
            with HIDDEN_AUTH.open("x", encoding="utf-8") as f:
                json.dump({"salt": salt.hex(), "digest": digest}, f)
        else:
            data = json.loads(HIDDEN_AUTH.read_text(encoding="utf-8"))
            digest = hashlib.scrypt(
                password.encode("utf-8"),
                salt=bytes.fromhex(data["salt"]),
                n=16384,
                r=8,
                p=1,
            ).hex()
            if not hmac.compare_digest(digest, data["digest"]):
                hidden_attempts.append(now)
                raise HTTPException(401, "Incorrect password")
        hidden_attempts.clear()
        hidden_sessions.clear()  # Only the most recently unlocked session remains valid.
        token = secrets.token_urlsafe(32)
        hidden_sessions[token] = now + 15 * 60
    response.set_cookie(
        "hidden_session",
        token,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        max_age=15 * 60,
        path="/",
    )
    return {"unlocked": True}


@app.post("/api/hidden/lock")
def lock_hidden(request: Request, response: Response):
    hidden_sessions.pop(request.cookies.get("hidden_session", ""), None)
    response.delete_cookie("hidden_session", path="/")
    return {"locked": True}


@app.post("/api/photos/hide")
def hide_photos(payload: dict, request: Request):
    require_hidden(request)
    return move_library_photos(payload, "hidden")


@app.get("/api/hidden")
def hidden_list(request: Request):
    require_hidden(request)
    return list_storage("hidden")


@app.get("/api/hidden/file")
def hidden_file(request: Request, name: str, variant: str = "thumb"):
    require_hidden(request)
    return storage_file("hidden", name, variant)


@app.post("/api/hidden/unhide")
def unhide_photos(payload: dict, request: Request):
    require_hidden(request)
    names = payload.get("names")
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(n, str) for n in names)
    ):
        raise HTTPException(400, "Choose at least one photo")
    moved, errors = [], []
    with lock:
        if state["running"] or state.get("face_running"):
            raise HTTPException(
                409, "Wait for the scan to finish before unhiding photos"
            )
        for name in dict.fromkeys(names):
            try:
                if (
                    not name
                    or Path(name).name != name
                    or name in (".", "..")
                    or "/" in name
                    or "\\" in name
                ):
                    raise HTTPException(400, "Invalid filename")
                source = storage_folder(None, "hidden") / name
                if source.is_symlink() or not source.is_file():
                    raise HTTPException(404, "Hidden photo not found")
                with closing(connect()) as c:
                    record = c.execute(
                        "SELECT * FROM hidden_origins WHERE hidden_name=?", (name,)
                    ).fetchone()
                if not record:
                    raise HTTPException(
                        409,
                        "Original location was not recorded for this photo; restore it manually from the hidden folder",
                    )
                root = Path(record["library_root"])
                original = (root / record["original_path"]).resolve()
                if (
                    not root.is_dir()
                    or not original.is_relative_to(root.resolve())
                    or not original.parent.is_dir()
                ):
                    raise HTTPException(
                        409,
                        "Original folder is unavailable; reconnect the drive or restore the folder",
                    )
                target = move_without_overwrite(source, original.parent, original.name)
                with closing(connect()) as c:
                    c.execute("DELETE FROM hidden_origins WHERE hidden_name=?", (name,))
                    if root.resolve() in [r.resolve() for r in configured_roots()]:
                        stat = target.stat()
                        (
                            date,
                            date_source,
                            width,
                            height,
                            latitude,
                            longitude,
                            media_type,
                            duration,
                            video_codec,
                            audio_codec,
                        ) = media_info(target, stat)
                        place, place_indexed = photo_place(latitude, longitude)
                        rel = str(target.relative_to(root.resolve()))
                        values = (
                            target.name,
                            stat.st_size,
                            stat.st_mtime_ns,
                            date,
                            date_source,
                            width,
                            height,
                            latitude,
                            longitude,
                            place,
                            place_indexed,
                            media_type,
                            duration,
                            video_codec,
                            audio_codec,
                        )
                        old = c.execute(
                            "SELECT id FROM photos WHERE source_root=? AND relative_path=?",
                            (str(root), rel),
                        ).fetchone()
                        if old:
                            c.execute(
                                """UPDATE photos SET filename=?,size=?,mtime_ns=?,taken_at=?,date_source=?,width=?,height=?,latitude=?,longitude=?,location_indexed=1,place_name=?,place_indexed=?,media_type=?,duration=?,video_codec=?,audio_codec=?,available=1 WHERE id=?""",
                                values + (old["id"],),
                            )
                        else:
                            c.execute(
                                """INSERT INTO photos(path,source_root,relative_path,filename,size,mtime_ns,taken_at,date_source,width,height,latitude,longitude,location_indexed,place_name,place_indexed,media_type,duration,video_codec,audio_codec,available) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,1)""",
                                (indexed_key(root, rel), str(root), rel) + values,
                            )
                    c.commit()
                moved.append({"name": name, "filename": target.name})
            except (HTTPException, OSError, sqlite3.Error, ValueError) as exc:
                errors.append(
                    {
                        "name": name,
                        "message": str(
                            exc.detail if isinstance(exc, HTTPException) else exc
                        ),
                    }
                )
    return {"moved": moved, "errors": errors}


@app.post("/api/recycle/delete")
def archive_recycled(payload: dict):
    names = payload.get("names")
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(n, str) for n in names)
    ):
        raise HTTPException(400, "Choose at least one photo")
    root = checked_root()
    moved, errors = [], []
    with lock:
        destination = storage_folder(root, "deleted_photos")
        for name in dict.fromkeys(names):
            try:
                target = move_without_overwrite(recycle_path(root, name), destination)
                moved.append({"name": name, "filename": target.name})
            except (HTTPException, OSError) as exc:
                errors.append(
                    {
                        "name": name,
                        "message": str(
                            exc.detail if isinstance(exc, HTTPException) else exc
                        ),
                    }
                )
    return {"moved": moved, "errors": errors, "destination": str(destination)}


# Register face-search routes after the library helpers are defined.
from backend import faces

faces.install(app, globals())

# The production build can be served over the same HTTPS origin as the API.
from fastapi.staticfiles import StaticFiles

frontend_dist = BASE / "frontend" / "dist"
if frontend_dist.is_dir():
    app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
