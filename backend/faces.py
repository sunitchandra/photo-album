"""Opt-in, local face indexing and exemplar-based photo search."""

import io
import os
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException, Query
from fastapi.responses import StreamingResponse
from PIL import Image, ImageOps

from backend.download_face_models import MODELS

progress = {
    "running": False,
    "processed": 0,
    "total": 0,
    "errors": [],
    "message": "Not scanned yet",
}


face_pause = threading.Event()

def check_face_pause():
    if face_pause.is_set():
        progress.update(paused=True, pause_requested=False)
        while face_pause.is_set():
            time.sleep(0.1)
        progress.update(paused=False, pause_requested=False)

def install(app, lib):
    connect, data, state, lock = lib["connect"], lib["DATA"], lib["state"], lib["lock"]
    with closing(connect()) as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS face_scan_results (photo_id INTEGER PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL)"
        )
        c.execute("""CREATE TABLE IF NOT EXISTS detected_faces (
          id INTEGER PRIMARY KEY AUTOINCREMENT, photo_id INTEGER NOT NULL,
          x REAL NOT NULL, y REAL NOT NULL, w REAL NOT NULL, h REAL NOT NULL, embedding BLOB NOT NULL, label TEXT)""")
        if "label" not in {
            row["name"] for row in c.execute("PRAGMA table_info(detected_faces)")
        }:
            c.execute("ALTER TABLE detected_faces ADD COLUMN label TEXT")
        if "frame_time" not in {
            row["name"] for row in c.execute("PRAGMA table_info(detected_faces)")
        }:
            c.execute("ALTER TABLE detected_faces ADD COLUMN frame_time REAL")
        c.execute(
            "CREATE INDEX IF NOT EXISTS face_photo_idx ON detected_faces(photo_id)"
        )
        c.execute(
            "CREATE TABLE IF NOT EXISTS manual_face_groups (face_id INTEGER PRIMARY KEY, group_id TEXT NOT NULL)"
        )
        c.execute(
            "CREATE TABLE IF NOT EXISTS face_separations (face_id INTEGER NOT NULL, other_face_id INTEGER NOT NULL, PRIMARY KEY(face_id,other_face_id))"
        )
        c.execute(
            "CREATE TABLE IF NOT EXISTS ignored_faces (face_id INTEGER PRIMARY KEY)"
        )
        c.execute(
            "CREATE TABLE IF NOT EXISTS person_covers (face_id INTEGER PRIMARY KEY, cover_face_id INTEGER NOT NULL, updated_at INTEGER NOT NULL)"
        )
        c.execute(
            "CREATE TABLE IF NOT EXISTS person_order (face_id INTEGER PRIMARY KEY, priority INTEGER NOT NULL, updated_at INTEGER NOT NULL)"
        )
        c.commit()

    def models():
        paths = [data / "models" / name for name in MODELS]
        if not all(p.is_file() for p in paths):
            raise HTTPException(
                503,
                "Face models are missing. Run the model download step in the README.",
            )
        try:
            import cv2
            import numpy as np
        except ImportError as exc:
            raise HTTPException(
                503, "OpenCV is missing. Install the updated backend requirements."
            ) from exc
        return paths, cv2, np

    def worker(root, paths, cv2, np):
        errors = []
        previous_threads = cv2.getNumThreads() if hasattr(cv2, "getNumThreads") else None
        try:
            if previous_threads is not None:
                cv2.setNumThreads(max(1, min(4, (os.cpu_count() or 2) // 2)))
            local = threading.local()
            def extract(row):
                try:
                    if not hasattr(local, "detector"):
                        local.detector = cv2.FaceDetectorYN.create(str(paths[0]), "", (320, 320), 0.85, 0.3, 5000)
                        local.recognizer = cv2.FaceRecognizerSF.create(str(paths[1]), "")
                    detector, recognizer = local.detector, local.recognizer
                    path = lib["resolve_photo"](row, root)
                    found = []
                    if row["media_type"] == "video":
                        frames = lib["video"].face_frames(path, row["duration"])
                    else:
                        with Image.open(path) as original:
                            frames = [(None, ImageOps.exif_transpose(original).convert("RGB"))]
                    for frame_time, img in frames:
                        with img:
                            img.thumbnail((1600, 1600))
                            width, height = img.size
                            bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
                        if width < 32 or height < 32:
                            continue
                        detector.setInputSize((width, height))
                        _, detections = detector.detect(bgr)
                        if detections is not None:
                            for face in detections:
                                aligned = recognizer.alignCrop(bgr, face)
                                vector = recognizer.feature(aligned).reshape(-1).astype(np.float32)
                                norm = np.linalg.norm(vector)
                                if norm:
                                    x, y, w, h = [float(n) for n in face[:4]]
                                    found.append((row["id"], x / width, y / height, w / width, h / height, (vector / norm).tobytes(), frame_time))
                    return found, None
                except Exception as exc:
                    return None, str(exc)

            with closing(connect()) as c:
                rows = c.execute("""SELECT p.* FROM photos p LEFT JOIN face_scan_results s ON s.photo_id=p.id
                    WHERE p.available=1 AND (s.photo_id IS NULL OR s.size!=p.size OR s.mtime_ns!=p.mtime_ns)
                    ORDER BY p.taken_at DESC, p.id DESC""").fetchall()
                progress.update(total=len(rows), message="Scanning photos and videos for faces")
                with ThreadPoolExecutor(max_workers=2, thread_name_prefix="face-scan") as executor:
                  for start in range(0, len(rows), 2):
                    check_face_pause()
                    batch = rows[start:start + 2]
                    results = list(executor.map(extract, batch))
                    for row, (found, failure) in zip(batch, results):
                      try:
                        if failure is not None:
                            raise ValueError(failure)
                        c.execute(
                            "DELETE FROM person_order WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                            (row["id"],),
                        )
                        c.execute(
                            "DELETE FROM person_covers WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                            (row["id"],),
                        )
                        c.execute(
                            "DELETE FROM ignored_faces WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                            (row["id"],),
                        )
                        c.execute(
                            "DELETE FROM face_separations WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?) OR other_face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                            (row["id"], row["id"]),
                        )
                        c.execute(
                            "DELETE FROM manual_face_groups WHERE face_id IN (SELECT id FROM detected_faces WHERE photo_id=?)",
                            (row["id"],),
                        )
                        c.execute(
                            "DELETE FROM detected_faces WHERE photo_id=?", (row["id"],)
                        )
                        c.executemany(
                            "INSERT INTO detected_faces(photo_id,x,y,w,h,embedding,frame_time) VALUES(?,?,?,?,?,?,?)",
                            found,
                        )
                        c.execute(
                            "INSERT OR REPLACE INTO face_scan_results VALUES(?,?,?)",
                            (row["id"], row["size"], row["mtime_ns"]),
                        )
                        c.commit()
                      except Exception as exc:
                        c.rollback()
                        errors.append(f"{row['filename']}: {exc}")
                      progress["processed"] += 1
            progress["message"] = "Face scan complete"
        except Exception as exc:
            errors.append(str(exc))
            progress["message"] = "Face scan failed"
        finally:
            try:
                if previous_threads is not None:
                    cv2.setNumThreads(previous_threads)
                lib["record_issues"]("People scan", errors)
            finally:
                progress.update(running=False, errors=errors, paused=False, pause_requested=False, elapsed_seconds=time.monotonic()-progress.get("started_monotonic", time.monotonic()))
                state["face_running"] = False

    @app.get("/api/faces/status")
    def face_status():
        with closing(connect()) as c:
            count = c.execute("""SELECT count(*) FROM detected_faces f JOIN photos p ON p.id=f.photo_id
                JOIN face_scan_results s ON s.photo_id=p.id AND s.size=p.size AND s.mtime_ns=p.mtime_ns
                WHERE p.available=1 AND NOT EXISTS (SELECT 1 FROM ignored_faces ignored WHERE ignored.face_id=f.id)""").fetchone()[
                0
            ]
        return {
            **progress,
            "count": count,
            "models_ready": all((data / "models" / name).is_file() for name in MODELS),
            "elapsed_seconds": max(0,time.monotonic()-progress["started_monotonic"]) if progress.get("running") and progress.get("started_monotonic") is not None else progress.get("elapsed_seconds",0),
        }

    @app.post("/api/faces/scan")
    def start_face_scan():
        root = lib["checked_root"]()
        paths, cv2, np = models()
        with lock:
            if state["running"] or state.get("face_running"):
                raise HTTPException(409, "Wait for the current scan to finish")
            state["face_running"] = True
            face_pause.clear()
            progress.update(
                paused=False, pause_requested=False, started_monotonic=time.monotonic(), elapsed_seconds=0,
                running=True,
                processed=0,
                total=0,
                errors=[],
                message="Preparing face scan",
            )
            threading.Thread(
                target=worker, args=(root, paths, cv2, np), daemon=True
            ).start()
        return {"started": True}

    @app.post("/api/faces/scan/pause")
    def pause_face_scan():
        with lock:
            if not progress["running"]:
                raise HTTPException(409, "Face scan is not running")
            face_pause.set()
            progress["pause_requested"] = True
        return {"pause_requested": True}

    @app.post("/api/faces/scan/resume")
    def resume_face_scan():
        with lock:
            if not progress["running"] or not face_pause.is_set():
                raise HTTPException(409, "Face scan is not paused")
            face_pause.clear()
            progress.update(paused=False, pause_requested=False)
        return {"resumed": True}

    def group_faces():
        """Group similar detections without merging two faces from the same photo."""
        _, _, np = models()
        with closing(connect()) as c:
            rows = c.execute("""SELECT f.id, f.photo_id, f.frame_time, f.label, f.embedding, m.group_id, cover.cover_face_id, cover.updated_at AS cover_updated, ordering.priority, ordering.updated_at AS order_updated FROM detected_faces f JOIN photos p ON p.id=f.photo_id
                JOIN face_scan_results s ON s.photo_id=p.id AND s.size=p.size AND s.mtime_ns=p.mtime_ns
                LEFT JOIN manual_face_groups m ON m.face_id=f.id
                LEFT JOIN person_covers cover ON cover.face_id=f.id
                LEFT JOIN person_order ordering ON ordering.face_id=f.id
                WHERE p.available=1 AND NOT EXISTS (SELECT 1 FROM ignored_faces ignored WHERE ignored.face_id=f.id)
                ORDER BY CASE WHEN m.group_id IS NULL THEN 1 ELSE 0 END,
                CASE WHEN f.label IS NULL OR f.label='' THEN 1 ELSE 0 END,
                p.taken_at DESC, f.id DESC""").fetchall()
            excluded = {}
            for a, b in c.execute("SELECT face_id,other_face_id FROM face_separations"):
                excluded.setdefault(a, set()).add(b)
                excluded.setdefault(b, set()).add(a)
            rejected_by_source = {}
            for (
                rejected,
                source,
                embedding,
            ) in c.execute("""SELECT s.face_id,s.other_face_id,f.embedding
                FROM face_separations s JOIN detected_faces f ON f.id=s.face_id"""):
                rejected_by_source.setdefault(source, {})[rejected] = np.frombuffer(
                    embedding, dtype=np.float32
                )
        groups = []
        for row in rows:
            vector = np.frombuffer(row["embedding"], dtype=np.float32)
            if vector.size == 0:
                continue
            label = (row["label"] or "").strip()
            row_rejections = rejected_by_source.get(row["id"], {})
            best, best_score = None, 0.363
            for group in groups:
                if (row["photo_id"], row["frame_time"]) in group[
                    "photo_frames"
                ] or vector.shape != group["centroid"].shape:
                    continue
                if excluded.get(row["id"], set()).intersection(group["members"]):
                    continue
                if (
                    label
                    and group["label"]
                    and label.casefold() != group["label"].casefold()
                ):
                    continue
                # Explicitly confirmed groups take precedence over inferred matches.
                if (
                    row["group_id"]
                    and group["manual_keys"]
                    and row["group_id"] not in group["manual_keys"]
                ):
                    continue
                confirmed = bool(
                    row["group_id"] and row["group_id"] in group["manual_keys"]
                )
                if not confirmed:
                    if any(
                        v.shape == vector.shape and float(np.dot(vector, v)) >= 0.55
                        for v in group["rejected"].values()
                    ):
                        continue
                    if any(
                        v.shape == example.shape and float(np.dot(v, example)) >= 0.55
                        for v in row_rejections.values()
                        for example in group["examples"]
                    ):
                        continue
                score = float(np.dot(vector, group["centroid"]))
                # A strong match to any example helps when the person's pose or age varies.
                exemplar_score = max(
                    float(np.dot(vector, example)) for example in group["examples"]
                )
                if exemplar_score >= 0.40:
                    score = max(score, exemplar_score)
                if score >= best_score:
                    best, best_score = group, score
            if best is None:
                groups.append(
                    {
                        "id": row["id"],
                        "photo_id": row["photo_id"],
                        "label": label or None,
                        "members": [row["id"]],
                        "photo_ids": {row["photo_id"]},
                        "photo_frames": {(row["photo_id"], row["frame_time"])},
                        "sum": vector.copy(),
                        "centroid": vector.copy(),
                        "examples": [vector.copy()],
                        "manual_keys": {row["group_id"]} if row["group_id"] else set(),
                        "rejected": dict(row_rejections),
                        "order_candidates": [(row["order_updated"], row["priority"])]
                        if row["priority"] is not None
                        else [],
                        "cover_candidates": [
                            (row["cover_updated"], row["cover_face_id"])
                        ]
                        if row["cover_face_id"] is not None
                        else [],
                    }
                )
            else:
                best["members"].append(row["id"])
                best["photo_ids"].add(row["photo_id"])
                best["photo_frames"].add((row["photo_id"], row["frame_time"]))
                if row["group_id"]:
                    best["manual_keys"].add(row["group_id"])
                if row["cover_face_id"] is not None:
                    best["cover_candidates"].append(
                        (row["cover_updated"], row["cover_face_id"])
                    )
                if row["priority"] is not None:
                    best["order_candidates"].append(
                        (row["order_updated"], row["priority"])
                    )
                best["rejected"].update(row_rejections)
                if len(best["examples"]) < 32:
                    best["examples"].append(vector.copy())
                if label and not best["label"]:
                    best["label"] = label
                best["sum"] += vector
                norm = np.linalg.norm(best["sum"])
                if norm:
                    best["centroid"] = best["sum"] / norm
        # Apply explicit user merges after automatic grouping, including cases
        # that have no strong similarity or appear together in the same photo.
        merged = []
        for group in groups:
            matches = [
                other
                for other in merged
                if group["manual_keys"] & other["manual_keys"]
                and not any(
                    excluded.get(member, set()).intersection(other["members"])
                    for member in group["members"]
                )
            ]
            if not matches:
                merged.append(group)
                continue
            target = matches[0]
            for item in [group, *matches[1:]]:
                target["members"].extend(item["members"])
                target["photo_ids"].update(item["photo_ids"])
                target["photo_frames"].update(item["photo_frames"])
                target["manual_keys"].update(item["manual_keys"])
                target["cover_candidates"].extend(item["cover_candidates"])
                target["order_candidates"].extend(item["order_candidates"])
                target["rejected"].update(item["rejected"])
                if not target["label"]:
                    target["label"] = item["label"]
                if item is not group:
                    merged.remove(item)
        for group in merged:
            valid = [
                (stamp, face_id)
                for stamp, face_id in group["cover_candidates"]
                if face_id in group["members"]
            ]
            group["thumbnail_id"] = max(valid)[1] if valid else group["id"]
            if group["order_candidates"]:
                latest = max(stamp for stamp, _ in group["order_candidates"])
                group["priority"] = min(
                    rank for stamp, rank in group["order_candidates"] if stamp == latest
                )
            else:
                group["priority"] = None
        merged.sort(
            key=lambda group: (
                group["priority"] is None,
                group["priority"] if group["priority"] is not None else 0,
            )
        )
        return merged

    @app.get("/api/faces")
    def list_faces(offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)):
        groups = group_faces()
        return {
            "items": [
                {key: group[key] for key in ("id", "photo_id", "label", "thumbnail_id")}
                for group in groups[offset : offset + limit]
            ],
            "total": len(groups),
        }

    def find_group(face_id):
        for group in group_faces():
            if face_id in group["members"]:
                return group
        raise HTTPException(404, "Face no longer available")

    @app.post("/api/faces/order")
    def order_person(payload: dict):
        face_id, direction = payload.get("id"), payload.get("direction")
        if type(face_id) is not int or direction not in ("up", "down"):
            raise HTTPException(400, "Choose a person and an ordering direction")
        with lock:
            if state["running"] or state.get("face_running"):
                raise HTTPException(409, "Wait for the current scan to finish")
            groups = group_faces()
            index = next(
                (i for i, group in enumerate(groups) if face_id in group["members"]),
                None,
            )
            if index is None:
                raise HTTPException(404, "Person no longer available")
            other = index + (-1 if direction == "up" else 1)
            if other < 0 or other >= len(groups):
                return {"moved": False}
            groups[index], groups[other] = groups[other], groups[index]
            updated = time.time_ns()
            with closing(connect()) as c:
                for rank, group in enumerate(groups):
                    c.executemany(
                        "INSERT OR REPLACE INTO person_order(face_id,priority,updated_at) VALUES(?,?,?)",
                        [(member, rank, updated) for member in group["members"]],
                    )
                c.commit()
        return {"moved": True}

    def face_row(face_id, ignored=False):
        with closing(connect()) as c:
            condition = "EXISTS" if ignored else "NOT EXISTS"
            row = c.execute(
                """SELECT f.*,p.path,p.filename,p.source_root,p.relative_path,p.media_type FROM detected_faces f JOIN photos p ON p.id=f.photo_id
                JOIN face_scan_results s ON s.photo_id=p.id AND s.size=p.size AND s.mtime_ns=p.mtime_ns
                WHERE f.id=? AND p.available=1 AND """
                + condition
                + """ (SELECT 1 FROM ignored_faces ignored WHERE ignored.face_id=f.id)""",
                (face_id,),
            ).fetchone()
        if not row:
            raise HTTPException(404, "Face no longer available")
        return row

    @app.get("/api/faces/ignored")
    def ignored_list(
        offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)
    ):
        with closing(connect()) as c:
            rows = c.execute(
                """SELECT f.id,f.photo_id,p.filename FROM ignored_faces i
                JOIN detected_faces f ON f.id=i.face_id JOIN photos p ON p.id=f.photo_id
                JOIN face_scan_results s ON s.photo_id=p.id AND s.size=p.size AND s.mtime_ns=p.mtime_ns
                WHERE p.available=1 ORDER BY p.taken_at DESC,f.id DESC LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
            total = c.execute("""SELECT count(*) FROM ignored_faces i
                JOIN detected_faces f ON f.id=i.face_id JOIN photos p ON p.id=f.photo_id
                JOIN face_scan_results s ON s.photo_id=p.id AND s.size=p.size AND s.mtime_ns=p.mtime_ns
                WHERE p.available=1""").fetchone()[0]
        return {"items": [dict(row) for row in rows], "total": total}

    @app.post("/api/faces/ignored/{face_id}/restore")
    def restore_ignored(face_id: int, payload: dict):
        target_id = payload.get("target_id")
        if target_id is not None and type(target_id) is not int:
            raise HTTPException(400, "Choose a valid person")
        with lock:
            if state["running"] or state.get("face_running"):
                raise HTTPException(409, "Wait for the current scan to finish")
            face_row(face_id, ignored=True)
            target = find_group(target_id) if target_id is not None else None
            with closing(connect()) as c:
                c.execute("DELETE FROM ignored_faces WHERE face_id=?", (face_id,))
                if target:
                    c.execute(
                        "CREATE TEMP TABLE restore_target (id INTEGER PRIMARY KEY)"
                    )
                    c.executemany(
                        "INSERT INTO restore_target VALUES (?)",
                        [(i,) for i in target["members"]],
                    )
                    c.execute(
                        """DELETE FROM face_separations WHERE
                        (face_id=? AND other_face_id IN (SELECT id FROM restore_target)) OR
                        (other_face_id=? AND face_id IN (SELECT id FROM restore_target))""",
                        (face_id, face_id),
                    )
                    token = uuid.uuid4().hex
                    for key in target["manual_keys"]:
                        c.execute(
                            "UPDATE manual_face_groups SET group_id=? WHERE group_id=?",
                            (token, key),
                        )
                    c.executemany(
                        "INSERT OR REPLACE INTO manual_face_groups(face_id,group_id) VALUES(?,?)",
                        [(i, token) for i in set(target["members"]) | {face_id}],
                    )
                    c.execute(
                        "UPDATE detected_faces SET label=? WHERE id=?",
                        (target["label"], face_id),
                    )
                c.commit()
        return {"id": face_id, "assigned": target is not None}

    @app.put("/api/faces/{face_id}/label")
    def rename_face(face_id: int, payload: dict):
        group = find_group(face_id)
        label = payload.get("label")
        if not isinstance(label, str) or len(label.strip()) > 80:
            raise HTTPException(400, "Name must be at most 80 characters")
        with closing(connect()) as c:
            c.executemany(
                "UPDATE detected_faces SET label=? WHERE id=?",
                [(label.strip() or None, member) for member in group["members"]],
            )
            c.commit()
        return {"label": label.strip()}

    @app.put("/api/faces/{face_id}/cover")
    def set_person_cover(face_id: int, payload: dict):
        photo_id = payload.get("photo_id")
        if type(photo_id) is not int:
            raise HTTPException(400, "Choose a photo")
        with lock:
            if state["running"] or state.get("face_running"):
                raise HTTPException(409, "Wait for the current scan to finish")
            group = find_group(face_id)
            if photo_id not in group["photo_ids"]:
                raise HTTPException(400, "Choose a photo belonging to this person")
            with closing(connect()) as c:
                candidates = c.execute(
                    "SELECT id FROM detected_faces WHERE photo_id=? ORDER BY id",
                    (photo_id,),
                ).fetchall()
                cover_id = next(
                    (row["id"] for row in candidates if row["id"] in group["members"]),
                    None,
                )
                if cover_id is None:
                    raise HTTPException(404, "Detected face no longer available")
                updated = time.time_ns()
                c.executemany(
                    "INSERT OR REPLACE INTO person_covers(face_id,cover_face_id,updated_at) VALUES(?,?,?)",
                    [(member, cover_id, updated) for member in group["members"]],
                )
                c.commit()
        return {"thumbnail_id": cover_id}

    @app.post("/api/faces/merge")
    def merge_people(payload: dict):
        ids = payload.get("ids")
        if ids is None:
            ids = [payload.get("first"), payload.get("second")]
        if (
            not isinstance(ids, list)
            or len(ids) < 2
            or any(type(i) is not int for i in ids)
        ):
            raise HTTPException(400, "Choose at least two people to merge")
        ids = list(dict.fromkeys(ids))
        if len(ids) < 2:
            raise HTTPException(400, "Choose at least two different people")
        with lock:
            if state["running"] or state.get("face_running"):
                raise HTTPException(
                    409, "Wait for the current scan to finish before merging"
                )
            groups = group_faces()
            selected = []
            for face_id in ids:
                group = next((g for g in groups if face_id in g["members"]), None)
                if group is None:
                    raise HTTPException(404, "One of the people is no longer available")
                if any(group is existing for existing in selected):
                    raise HTTPException(
                        409,
                        "Some selected faces are already grouped. Refresh and try again.",
                    )
                selected.append(group)
            names = {group["label"].casefold() for group in selected if group["label"]}
            if len(names) > 1:
                raise HTTPException(
                    409,
                    "These people have different names. Rename them to match before merging.",
                )
            name = next((group["label"] for group in selected if group["label"]), None)
            token = uuid.uuid4().hex
            members = {member for group in selected for member in group["members"]}
            old_keys = {key for group in selected for key in group["manual_keys"]}
            with closing(connect()) as c:
                c.execute("CREATE TEMP TABLE merge_members (id INTEGER PRIMARY KEY)")
                c.executemany(
                    "INSERT INTO merge_members VALUES (?)",
                    [(member,) for member in members],
                )
                c.execute(
                    "DELETE FROM face_separations WHERE face_id IN (SELECT id FROM merge_members) AND other_face_id IN (SELECT id FROM merge_members)"
                )
                for old_key in old_keys:
                    c.execute(
                        "UPDATE manual_face_groups SET group_id=? WHERE group_id=?",
                        (token, old_key),
                    )
                c.executemany(
                    "INSERT OR REPLACE INTO manual_face_groups(face_id,group_id) VALUES(?,?)",
                    [(member, token) for member in members],
                )
                if name:
                    c.executemany(
                        "UPDATE detected_faces SET label=? WHERE id=?",
                        [(name, member) for member in members],
                    )
                c.commit()
        return {"id": ids[0], "label": name, "merged": len(selected)}

    @app.post("/api/faces/{face_id}/correct")
    def correct_matches(face_id: int, payload: dict):
        photo_ids = payload.get("photo_ids")
        target_id = payload.get("target_id")
        if (
            not isinstance(photo_ids, list)
            or not photo_ids
            or any(type(i) is not int for i in photo_ids)
        ):
            raise HTTPException(400, "Select at least one photo")
        if target_id is not None and type(target_id) is not int:
            raise HTTPException(400, "Choose a valid destination person")
        with lock:
            if state["running"] or state.get("face_running"):
                raise HTTPException(
                    409, "Wait for the current scan to finish before correcting matches"
                )
            groups = group_faces()
            source = next((g for g in groups if face_id in g["members"]), None)
            target = (
                next((g for g in groups if target_id in g["members"]), None)
                if target_id is not None
                else None
            )
            if source is None or (target_id is not None and target is None):
                raise HTTPException(
                    404, "A person is no longer available; refresh and try again"
                )
            if target is source:
                raise HTTPException(400, "Choose a different person")
            if not set(photo_ids).issubset(source["photo_ids"]):
                raise HTTPException(
                    409,
                    "A selected photo is no longer in this group; refresh and try again",
                )
            with closing(connect()) as c:
                c.execute(
                    "CREATE TEMP TABLE correction_photos (id INTEGER PRIMARY KEY)"
                )
                c.executemany(
                    "INSERT OR IGNORE INTO correction_photos VALUES (?)",
                    [(i,) for i in photo_ids],
                )
                photo_faces = {
                    row[0]
                    for row in c.execute(
                        "SELECT id FROM detected_faces WHERE photo_id IN (SELECT id FROM correction_photos)"
                    )
                }
                removed = set(source["members"]) & photo_faces
                remaining = set(source["members"]) - removed
                if not removed:
                    raise HTTPException(
                        409, "No matching faces were found in those photos"
                    )
                c.execute("CREATE TEMP TABLE corrected_faces (id INTEGER PRIMARY KEY)")
                c.execute("CREATE TEMP TABLE remaining_faces (id INTEGER PRIMARY KEY)")
                c.executemany(
                    "INSERT INTO corrected_faces VALUES (?)", [(i,) for i in removed]
                )
                c.executemany(
                    "INSERT INTO remaining_faces VALUES (?)", [(i,) for i in remaining]
                )
                c.execute(
                    "INSERT OR IGNORE INTO face_separations SELECT c.id,r.id FROM corrected_faces c CROSS JOIN remaining_faces r"
                )
                c.execute(
                    "DELETE FROM manual_face_groups WHERE face_id IN (SELECT id FROM corrected_faces)"
                )
                c.execute(
                    "DELETE FROM person_order WHERE face_id IN (SELECT id FROM corrected_faces)"
                )
                c.execute(
                    "DELETE FROM person_covers WHERE face_id IN (SELECT id FROM corrected_faces)"
                )
                c.execute(
                    "UPDATE detected_faces SET label=NULL WHERE id IN (SELECT id FROM corrected_faces)"
                )
                if target:
                    c.execute(
                        "DELETE FROM ignored_faces WHERE face_id IN (SELECT id FROM corrected_faces)"
                    )
                    c.execute("CREATE TEMP TABLE target_faces (id INTEGER PRIMARY KEY)")
                    c.executemany(
                        "INSERT INTO target_faces VALUES (?)",
                        [(i,) for i in target["members"]],
                    )
                    c.execute("""DELETE FROM face_separations WHERE
                      (face_id IN (SELECT id FROM corrected_faces) AND other_face_id IN (SELECT id FROM target_faces)) OR
                      (other_face_id IN (SELECT id FROM corrected_faces) AND face_id IN (SELECT id FROM target_faces))""")
                    token = uuid.uuid4().hex
                    for key in target["manual_keys"]:
                        c.execute(
                            "UPDATE manual_face_groups SET group_id=? WHERE group_id=?",
                            (token, key),
                        )
                    c.executemany(
                        "INSERT OR REPLACE INTO manual_face_groups(face_id,group_id) VALUES(?,?)",
                        [(i, token) for i in removed | set(target["members"])],
                    )
                    if target["label"]:
                        c.execute(
                            "UPDATE detected_faces SET label=? WHERE id IN (SELECT id FROM corrected_faces)",
                            (target["label"],),
                        )
                else:
                    # Removing a false match is feedback, not a request to create
                    # a new person in the People view.
                    c.execute(
                        "INSERT OR IGNORE INTO ignored_faces SELECT id FROM corrected_faces"
                    )
                c.commit()
            return {
                "corrected": len(removed),
                "source_id": next(iter(remaining), None),
                "assigned": target_id is not None,
            }

    def render_face(row):
        try:
            source = lib["resolve_photo"](row)
            with (
                lib["video"].poster(source, row["frame_time"])
                if row["media_type"] == "video"
                else Image.open(source)
            ) as img:
                img = ImageOps.exif_transpose(img).convert("RGB")
                w, h = img.size
                x, y, fw, fh = row["x"] * w, row["y"] * h, row["w"] * w, row["h"] * h
                padding = max(fw, fh) * 0.3
                img = img.crop(
                    (
                        max(0, int(x - padding)),
                        max(0, int(y - padding)),
                        min(w, int(x + fw + padding)),
                        min(h, int(y + fh + padding)),
                    )
                )
                img.thumbnail((200, 200))
                output = io.BytesIO()
                img.save(output, "JPEG", quality=82)
            output.seek(0)
            return StreamingResponse(
                output, media_type="image/jpeg", headers={"Cache-Control": "no-store"}
            )
        except (OSError, ValueError) as exc:
            raise HTTPException(404, f"Face preview unavailable: {exc}") from exc

    @app.get("/api/faces/{face_id}/thumbnail")
    def face_thumbnail(face_id: int):
        return render_face(face_row(face_id))

    @app.get("/api/faces/ignored/{face_id}/thumbnail")
    def ignored_thumbnail(face_id: int):
        return render_face(face_row(face_id, ignored=True))

    @app.get("/api/faces/{face_id}/matches")
    def matching_photos(face_id: int):
        group = find_group(face_id)
        with closing(connect()) as c:
            rows = c.execute("""SELECT id,filename,taken_at,date_source,width,height,latitude,longitude,place_name,media_type,duration,source_root,relative_path,path FROM photos
                WHERE available=1 ORDER BY taken_at DESC,id DESC""").fetchall()
        return [
            lib["photo_with_location"](row)
            for row in rows
            if row["id"] in group["photo_ids"]
        ]
