"""Local photo library service."""
import json
import io
import hashlib
import hmac
import mimetypes
import os
import secrets
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()
BASE = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get('PHOTO_ALBUM_DATA', BASE / 'data')).resolve()
DATA.mkdir(parents=True, exist_ok=True)
PREVIEWS = DATA / 'previews'
PREVIEWS.mkdir(exist_ok=True)
CONFIG = DATA / 'config.json'
DB = DATA / 'library.sqlite3'
HIDDEN_AUTH = DATA / 'hidden_auth.json'
hidden_sessions = {}
hidden_attempts = []
EXTENSIONS = {'.jpg', '.jpeg', '.png', '.heic', '.heif'}
app = FastAPI(title='Local Photo Library')
app.add_middleware(CORSMiddleware, allow_origins=['http://localhost:5173', 'http://127.0.0.1:5173'], allow_methods=['*'], allow_headers=['*'])
state = {'running': False, 'processed': 0, 'total': 0, 'errors': [], 'unsupported': 0, 'message': 'Not scanned yet'}
lock = threading.Lock()

def connect():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c

with closing(connect()) as c:
    c.execute('''CREATE TABLE IF NOT EXISTS photos (
        id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, filename TEXT NOT NULL,
        size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, taken_at TEXT,
        date_source TEXT NOT NULL, width INTEGER, height INTEGER, available INTEGER NOT NULL DEFAULT 1)''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_photos_date ON photos(available, taken_at DESC, id DESC)')
    c.execute('CREATE TABLE IF NOT EXISTS hidden_origins (hidden_name TEXT PRIMARY KEY, library_root TEXT NOT NULL, original_path TEXT NOT NULL)')
    c.commit()

def root_path():
    if not CONFIG.exists():
        return None
    try:
        return Path(json.loads(CONFIG.read_text(encoding='utf-8'))['folder'])
    except (ValueError, KeyError, OSError):
        return None

def storage_folder(root, name):
    """Keep moved photos in the application data folder, never a symlink."""
    path = DATA / name
    if path.is_symlink() or (path.exists() and (not path.is_dir() or path.resolve() != path.absolute())):
        raise HTTPException(400, f'{path} must be a regular directory')
    return path

def format_timestamp(value):
    try:
        return datetime.fromtimestamp(value).isoformat(timespec='seconds')
    except (ValueError, OverflowError, OSError, TypeError):
        return None

def photo_info(path, stat):
    with Image.open(path) as image:
        exif = image.getexif()
        exif_ifd = exif.get_ifd(0x8769) if exif else {}
        raw = exif_ifd.get(36867) or exif.get(36867) or exif_ifd.get(36868) or exif.get(36868)
        date = None
        if raw:
            try:
                date = datetime.strptime(str(raw)[:19], '%Y:%m:%d %H:%M:%S').isoformat()
            except ValueError:
                pass
        source = 'capture' if date else None
        # Windows exposes creation time as st_ctime. On Unix it is metadata-change time,
        # so use birth time only when the filesystem actually provides it.
        if not date:
            created = stat.st_ctime if os.name == 'nt' else getattr(stat, 'st_birthtime', None)
            date = format_timestamp(created)
            source = 'file creation' if date else None
        if not date:
            date = format_timestamp(stat.st_mtime)
            source = 'file modified' if date else 'unknown'
        return date, source, image.width, image.height

def scan(root):
    global state
    errors, files, unsupported, complete = [], [], 0, True
    def walk_error(error):
        nonlocal complete
        complete = False
        errors.append(str(error))
    try:
        for folder, dirs, names in os.walk(root, onerror=walk_error, followlinks=False):
            excluded = {DATA / 'recycle_bin', DATA / 'deleted_photos'}
            dirs[:] = [d for d in dirs if not (Path(folder) / d).is_symlink() and not (Path(folder) / d).resolve().is_relative_to(DATA) and (Path(folder) / d).resolve() not in excluded]
            for name in names:
                path = Path(folder) / name
                if path.is_symlink():
                    continue
                if path.suffix.lower() in EXTENSIONS:
                    files.append(path)
                else:
                    unsupported += 1
        state.update(total=len(files), unsupported=unsupported, message='Indexing photos')
        with closing(connect()) as c:
            seen = []
            for path in files:
                try:
                    stat = path.stat()
                    rel = str(path.relative_to(root))
                    seen.append(rel)
                    old = c.execute('SELECT id,size,mtime_ns FROM photos WHERE path=?', (rel,)).fetchone()
                    if old and old['size'] == stat.st_size and old['mtime_ns'] == stat.st_mtime_ns:
                        c.execute('UPDATE photos SET available=1 WHERE id=?', (old['id'],))
                    else:
                        date, source, width, height = photo_info(path, stat)
                        c.execute('''INSERT INTO photos(path,filename,size,mtime_ns,taken_at,date_source,width,height,available)
                            VALUES(?,?,?,?,?,?,?,?,1) ON CONFLICT(path) DO UPDATE SET filename=excluded.filename,
                            size=excluded.size,mtime_ns=excluded.mtime_ns,taken_at=excluded.taken_at,
                            date_source=excluded.date_source,width=excluded.width,height=excluded.height,available=1''',
                            (rel,path.name,stat.st_size,stat.st_mtime_ns,date,source,width,height))
                        photo_id = c.execute('SELECT id FROM photos WHERE path=?', (rel,)).fetchone()['id']
                        for variant in ('thumb', 'preview'):
                            (PREVIEWS / f'{photo_id}-{variant}.jpg').unlink(missing_ok=True)
                    c.commit()
                    row = c.execute('SELECT * FROM photos WHERE path=?', (rel,)).fetchone()
                    make_preview(row, 'thumb', root)
                except (OSError, ValueError, UnidentifiedImageError) as exc:
                    errors.append(f'{path.name}: {exc}')
                state['processed'] += 1
            # Never mark files missing after an incomplete scan or a disconnected drive.
            if complete and root.is_dir():
                c.execute('CREATE TEMP TABLE seen(path TEXT PRIMARY KEY)')
                c.executemany('INSERT OR IGNORE INTO seen VALUES(?)', ((p,) for p in seen))
                c.execute('UPDATE photos SET available=0 WHERE path NOT IN (SELECT path FROM seen)')
                c.commit()
        state['message'] = 'Scan complete' if complete and root.is_dir() else 'Scan incomplete; existing index retained'
    except Exception as exc:
        errors.append(str(exc))
        state['message'] = 'Scan failed; existing index retained'
    finally:
        state.update(running=False, errors=errors)

def make_preview(row, variant, root=None):
    target = PREVIEWS / f"{row['id']}-{variant}.jpg"
    if not target.exists():
        root = root or root_path()
        source = resolve_photo(row, root)
        with Image.open(source) as image:
            image = ImageOps.exif_transpose(image)
            image.thumbnail((320, 320) if variant == 'thumb' else (1920, 1920))
            if image.mode != 'RGB':
                if 'A' in image.getbands():
                    bg = Image.new('RGB', image.size, 'white')
                    bg.paste(image, mask=image.getchannel('A'))
                    image = bg
                else:
                    image = image.convert('RGB')
            temp = target.with_suffix(f'.{threading.get_ident()}.tmp')
            image.save(temp, 'JPEG', quality=82 if variant == 'thumb' else 88, optimize=True)
            os.replace(temp, target)
    return target

def resolve_photo(row, root=None):
    root = root or root_path()
    if not root or not root.is_dir():
        raise HTTPException(503, 'Photo drive is unavailable')
    path = (root / row['path']).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise HTTPException(404, 'Photo is unavailable')
    return path

def get_photo(photo_id):
    with closing(connect()) as c:
        row = c.execute('SELECT * FROM photos WHERE id=? AND available=1', (photo_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'Photo not found')
    return row

@app.get('/api/status')
def status():
    root = root_path()
    with closing(connect()) as c:
        count = c.execute('SELECT count(*) FROM photos WHERE available=1').fetchone()[0]
    return {**state, 'folder': str(root) if root else '', 'drive_available': bool(root and root.is_dir()), 'count': count,
            'recycle_folder': 'recycle_bin' if root else '',
            'deleted_folder': 'deleted_photos' if root else ''}

@app.post('/api/config')
def configure(payload: dict):
    folder = payload.get('folder', '')
    if not isinstance(folder, str) or not folder.strip():
        raise HTTPException(400, 'Enter a folder path')
    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        raise HTTPException(400, 'Folder does not exist or is not accessible')
    if DATA == root or DATA.is_relative_to(root) or root.is_relative_to(DATA):
        raise HTTPException(400, 'Choose a folder that does not contain the application data folder')
    if any(root.is_relative_to(storage_folder(root, name)) for name in ('recycle_bin', 'deleted_photos')):
        raise HTTPException(400, 'Choose a folder outside recycle_bin and deleted_photos')
    with lock:
        if state['running']:
            raise HTTPException(409, 'Wait for the current scan to finish')
        previous = root_path()
        if previous and previous.resolve() != root:
            with closing(connect()) as c:
                c.execute('DELETE FROM photos')
                c.commit()
            for file in PREVIEWS.glob('*.jpg'):
                file.unlink(missing_ok=True)
        CONFIG.write_text(json.dumps({'folder': str(root)}), encoding='utf-8')
    return {'folder': str(root)}

@app.post('/api/scan')
def start_scan():
    root = root_path()
    if not root or not root.is_dir():
        raise HTTPException(400, 'Configure an available photo folder first')
    with lock:
        if state['running']:
            raise HTTPException(409, 'Scan already running')
        state.update(running=True, processed=0, total=0, errors=[], unsupported=0, message='Finding photos')
        threading.Thread(target=scan, args=(root,), daemon=True).start()
    return {'started': True}

@app.get('/api/photos')
def photos(offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)):
    with closing(connect()) as c:
        rows = c.execute('SELECT id,filename,taken_at,date_source,width,height FROM photos WHERE available=1 ORDER BY taken_at IS NULL, taken_at DESC, id DESC LIMIT ? OFFSET ?', (limit, offset)).fetchall()
    return [dict(row) for row in rows]

@app.get('/api/jump')
def jump(date: str):
    try:
        datetime.strptime(date, '%Y-%m')
    except ValueError:
        raise HTTPException(400, 'Use a year and month')
    with closing(connect()) as c:
        offset = c.execute('SELECT count(*) FROM photos WHERE available=1 AND taken_at >= ?', (date + '-32',)).fetchone()[0]
    return {'offset': offset}

@app.get('/api/photos/{photo_id}/{variant}')
def photo_file(photo_id: int, variant: str):
    row = get_photo(photo_id)
    if variant == 'original':
        return FileResponse(resolve_photo(row), filename=row['filename'], media_type=mimetypes.guess_type(row['filename'])[0] or 'application/octet-stream')
    if variant not in ('thumb', 'preview'):
        raise HTTPException(404, 'Unknown photo variant')
    try:
        return FileResponse(make_preview(row, variant), media_type='image/jpeg', headers={'Cache-Control': 'no-cache'})
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        raise HTTPException(404, f'Unable to generate preview: {exc}') from exc

def checked_root():
    root = root_path()
    if not root or not root.is_dir():
        raise HTTPException(503, 'Photo drive is unavailable')
    return root

def recycle_path(root, filename):
    if not filename or Path(filename).name != filename or filename in ('.', '..') or '/' in filename or '\\' in filename:
        raise HTTPException(400, 'Invalid filename')
    path = storage_folder(root, 'recycle_bin') / filename
    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in EXTENSIONS:
        raise HTTPException(404, 'Recycled photo not found')
    return path

def move_without_overwrite(source, folder, preferred_name=None, before_remove=None):
    """Copy to an exclusively created name; remove source only after a complete copy."""
    folder.mkdir(exist_ok=True)
    preferred = Path(preferred_name or source.name)
    for number in range(100000):
        name = preferred.name if number == 0 else f'{preferred.stem} ({number}){preferred.suffix}'
        dest = folder / name
        try:
            out = dest.open('xb')
        except FileExistsError:
            continue
        try:
            with out, source.open('rb') as inp:
                before = os.fstat(inp.fileno())
                shutil.copyfileobj(inp, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
                after = os.fstat(inp.fileno())
                if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                    raise OSError('Source changed while copying; no file was moved')
            shutil.copystat(source, dest)
            if before_remove:
                before_remove(dest)
            source.unlink()
            return dest
        except Exception:
            dest.unlink(missing_ok=True)
            raise
    raise OSError('Could not find an available filename')

def move_library_photos(payload, folder_name):
    ids = payload.get('ids')
    if not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids):
        raise HTTPException(400, 'Choose at least one photo')
    root = checked_root()
    moved, errors = [], []
    with lock:
        if state['running']:
            raise HTTPException(409, 'Wait for the scan to finish before moving photos')
        destination = storage_folder(root, folder_name)
        for photo_id in dict.fromkeys(ids):
            try:
                row = get_photo(photo_id)
                path = resolve_photo(row, root)
                recorded = []
                def remember_origin(target):
                    with closing(connect()) as c:
                        c.execute('INSERT INTO hidden_origins(hidden_name,library_root,original_path) VALUES(?,?,?)', (target.name, str(root), row['path']))
                        c.commit()
                    recorded.append(target.name)
                try:
                    target = move_without_overwrite(path, destination, before_remove=remember_origin if folder_name == 'hidden' else None)
                except Exception:
                    if recorded and path.exists():
                        with closing(connect()) as c:
                            c.execute('DELETE FROM hidden_origins WHERE hidden_name=?', (recorded[0],))
                            c.commit()
                    raise
                with closing(connect()) as c:
                    c.execute('UPDATE photos SET available=0 WHERE id=?', (photo_id,))
                    c.commit()
                if folder_name == 'hidden':
                    for variant in ('thumb', 'preview'):
                        (PREVIEWS / f'{photo_id}-{variant}.jpg').unlink(missing_ok=True)
                moved.append({'id': photo_id, 'filename': target.name})
            except (HTTPException, OSError, sqlite3.Error) as exc:
                errors.append({'id': photo_id, 'message': str(exc.detail if isinstance(exc, HTTPException) else exc)})
    return {'moved': moved, 'errors': errors, 'destination': str(destination)}

@app.post('/api/photos/recycle')
def recycle_photos(payload: dict):
    return move_library_photos(payload, 'recycle_bin')

def list_storage(name):
    root = checked_root()
    folder = storage_folder(root, name)
    if not folder.exists():
        return []
    result = []
    for path in folder.iterdir():
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in EXTENSIONS:
            continue
        try:
            stat = path.stat()
            date, source, width, height = photo_info(path, stat)
            result.append({'id': path.name, 'filename': path.name, 'taken_at': date, 'date_source': source, 'width': width, 'height': height})
        except (OSError, ValueError, UnidentifiedImageError):
            continue
    return sorted(result, key=lambda p: p['taken_at'] or '', reverse=True)

@app.get('/api/recycle')
def recycle_list():
    return list_storage('recycle_bin')

def storage_file(folder, name, variant):
    root = checked_root()
    if not name or Path(name).name != name or name in ('.', '..') or '/' in name or '\\' in name:
        raise HTTPException(400, 'Invalid filename')
    path = storage_folder(root, folder) / name
    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in EXTENSIONS:
        raise HTTPException(404, 'Photo not found')
    if variant == 'original':
        return FileResponse(path, filename=path.name, media_type=mimetypes.guess_type(path.name)[0] or 'application/octet-stream', headers={'Cache-Control': 'no-store'})
    if variant not in ('thumb', 'preview'):
        raise HTTPException(404, 'Unknown photo variant')
    try:
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert('RGB')
            image.thumbnail((320, 320) if variant == 'thumb' else (1920, 1920))
            buffer = io.BytesIO()
            image.save(buffer, 'JPEG', quality=82)
        buffer.seek(0)
        return StreamingResponse(buffer, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        raise HTTPException(404, f'Unable to read photo: {exc}') from exc

@app.get('/api/recycle/file')
def recycle_file(name: str, variant: str = 'thumb'):
    return storage_file('recycle_bin', name, variant)

def require_hidden(request: Request):
    token = request.cookies.get('hidden_session', '')
    expiry = hidden_sessions.get(token, 0)
    if not token or expiry <= time.time():
        hidden_sessions.pop(token, None)
        raise HTTPException(401, 'Unlock the hidden album first')

@app.get('/api/hidden/status')
def hidden_status():
    return {'configured': HIDDEN_AUTH.exists()}

@app.post('/api/hidden/unlock')
def unlock_hidden(payload: dict, response: Response):
    password = payload.get('password')
    if not isinstance(password, str) or len(password) < 8 or len(password) > 256:
        raise HTTPException(400, 'Password must contain 8 to 256 characters')
    with lock:
        now = time.time()
        hidden_attempts[:] = [attempt for attempt in hidden_attempts if now - attempt < 60]
        if len(hidden_attempts) >= 5:
            raise HTTPException(429, 'Too many attempts. Try again in a minute.')
        if not HIDDEN_AUTH.exists():
            if payload.get('create') is not True:
                raise HTTPException(400, 'Set up a password first')
            salt = secrets.token_bytes(16)
            digest = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=16384, r=8, p=1).hex()
            with HIDDEN_AUTH.open('x', encoding='utf-8') as f:
                json.dump({'salt': salt.hex(), 'digest': digest}, f)
        else:
            data = json.loads(HIDDEN_AUTH.read_text(encoding='utf-8'))
            digest = hashlib.scrypt(password.encode('utf-8'), salt=bytes.fromhex(data['salt']), n=16384, r=8, p=1).hex()
            if not hmac.compare_digest(digest, data['digest']):
                hidden_attempts.append(now)
                raise HTTPException(401, 'Incorrect password')
        hidden_attempts.clear()
        hidden_sessions.clear()  # Only the most recently unlocked session remains valid.
        token = secrets.token_urlsafe(32)
        hidden_sessions[token] = now + 15 * 60
    response.set_cookie('hidden_session', token, httponly=True, samesite='strict', max_age=15 * 60, path='/')
    return {'unlocked': True}

@app.post('/api/hidden/lock')
def lock_hidden(request: Request, response: Response):
    hidden_sessions.pop(request.cookies.get('hidden_session', ''), None)
    response.delete_cookie('hidden_session', path='/')
    return {'locked': True}

@app.post('/api/photos/hide')
def hide_photos(payload: dict, request: Request):
    require_hidden(request)
    return move_library_photos(payload, 'hidden')

@app.get('/api/hidden')
def hidden_list(request: Request):
    require_hidden(request)
    return list_storage('hidden')

@app.get('/api/hidden/file')
def hidden_file(request: Request, name: str, variant: str = 'thumb'):
    require_hidden(request)
    return storage_file('hidden', name, variant)

@app.post('/api/hidden/unhide')
def unhide_photos(payload: dict, request: Request):
    require_hidden(request)
    names = payload.get('names')
    if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
        raise HTTPException(400, 'Choose at least one photo')
    moved, errors = [], []
    with lock:
        if state['running']:
            raise HTTPException(409, 'Wait for the scan to finish before unhiding photos')
        for name in dict.fromkeys(names):
            try:
                if not name or Path(name).name != name or name in ('.', '..') or '/' in name or '\\' in name:
                    raise HTTPException(400, 'Invalid filename')
                source = storage_folder(None, 'hidden') / name
                if source.is_symlink() or not source.is_file():
                    raise HTTPException(404, 'Hidden photo not found')
                with closing(connect()) as c:
                    record = c.execute('SELECT * FROM hidden_origins WHERE hidden_name=?', (name,)).fetchone()
                if not record:
                    raise HTTPException(409, 'Original location was not recorded for this photo; restore it manually from the hidden folder')
                root = Path(record['library_root'])
                original = (root / record['original_path']).resolve()
                if not root.is_dir() or not original.is_relative_to(root.resolve()) or not original.parent.is_dir():
                    raise HTTPException(409, 'Original folder is unavailable; reconnect the drive or restore the folder')
                target = move_without_overwrite(source, original.parent, original.name)
                with closing(connect()) as c:
                    c.execute('DELETE FROM hidden_origins WHERE hidden_name=?', (name,))
                    current = root_path()
                    if current and current.resolve() == root.resolve():
                        stat = target.stat()
                        date, date_source, width, height = photo_info(target, stat)
                        rel = str(target.relative_to(root.resolve()))
                        c.execute('''INSERT INTO photos(path,filename,size,mtime_ns,taken_at,date_source,width,height,available)
                            VALUES(?,?,?,?,?,?,?,?,1) ON CONFLICT(path) DO UPDATE SET filename=excluded.filename,
                            size=excluded.size,mtime_ns=excluded.mtime_ns,taken_at=excluded.taken_at,
                            date_source=excluded.date_source,width=excluded.width,height=excluded.height,available=1''',
                            (rel,target.name,stat.st_size,stat.st_mtime_ns,date,date_source,width,height))
                    c.commit()
                moved.append({'name': name, 'filename': target.name})
            except (HTTPException, OSError, sqlite3.Error, ValueError) as exc:
                errors.append({'name': name, 'message': str(exc.detail if isinstance(exc, HTTPException) else exc)})
    return {'moved': moved, 'errors': errors}

@app.post('/api/recycle/delete')
def archive_recycled(payload: dict):
    names = payload.get('names')
    if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
        raise HTTPException(400, 'Choose at least one photo')
    root = checked_root()
    moved, errors = [], []
    with lock:
        destination = storage_folder(root, 'deleted_photos')
        for name in dict.fromkeys(names):
            try:
                target = move_without_overwrite(recycle_path(root, name), destination)
                moved.append({'name': name, 'filename': target.name})
            except (HTTPException, OSError) as exc:
                errors.append({'name': name, 'message': str(exc.detail if isinstance(exc, HTTPException) else exc)})
    return {'moved': moved, 'errors': errors, 'destination': str(destination)}
