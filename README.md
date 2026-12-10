# Local Photo Library

A local photo and video browser. Originals stay in their folders until you explicitly choose to move them. The SQLite index and previews are stored in `data/` (or the directory specified by `PHOTO_ALBUM_DATA`). The server exposes the configured library without authentication: only use it on a trusted local network and do not expose it to the internet.

## Features

- Browse JPEG, PNG, HEIC, and HEIF photos by day, week, month, or year, with a month jump.
- Browse MP4, MOV, M4V, AVI, MKV, and WebM videos alongside photos, with thumbnails, duration, playback and seeking.
- Browse and select multiple photo folders and drives on the server, without typing paths.
- Filter the library to photos, videos, or both; sort by date, location, or original file size.
- View photos full-screen, swipe between them, zoom, and download originals.
- Share original photos and videos through supported devices' share menus over trusted HTTPS, with download as a fallback.
- Index photos in the background with thumbnails, capture dates, and file-date fallbacks; rescan for changes.
- Switch between light and dark themes.
- Select individual or multiple photos and move them to a recycle bin, then to deleted photos after confirmation.
- Hide photos in a password-protected album and return supported photos to their original folders.
- Find photos by selecting a detected face, including photos with multiple people, and optionally name the selected face.
- Browse from a phone or computer on the same local network.

## Setup on Windows

Install Python 3.10 or newer and Node.js 20.19+ or 22.12+. In PowerShell from this folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements.txt
cd frontend
npm install
cd ..
```

In one terminal run the backend:

```powershell
.\.venv\Scripts\python -m uvicorn backend.app:app --host 0.0.0.0 --port 8000
```

In another terminal run the frontend:

```powershell
cd frontend
npm run dev
```

Open `http://localhost:5173` on the computer. On your phone, use `http://<computer-local-IP>:5173` on the same Wi-Fi. Windows Firewall may need to permit inbound connections to the frontend port on the private network. In settings, select **Browse folders**, open a drive and folder on the computer hosting the backend, and choose **Add this folder**. Repeat for additional folders, then select **Save and scan**. Selected folders cannot overlap. Use the scan button after adding files.

The first scan creates thumbnails and can take time. Capture dates are preferred; otherwise the file creation date is used when available, then the modified date. Timestamps can change when files are copied. Removing a folder hides its photos while preserving the originals and their index; re-add and scan it to show them again. If a drive is disconnected, its index is retained and the app reports the unavailable folder. Unsupported files are counted and unreadable files are recorded in Issues.

Library and face scans show elapsed wall-clock time, including pauses. Each uses up to two workers for media metadata or face detection; thumbnail generation and database updates remain serialized. Performance depends on file formats, drive speed, and the computer. Library scans save progress as each item is indexed. Use **Pause scan** to pause after the current item and **Resume scan** to continue the same scan. If the server stops or the scan is interrupted, use **Resume scan** after restarting: the app checks the folders again and skips reprocessing unchanged indexed items. **Stop and keep indexed items** keeps completed changes; **Stop and discard scan** rolls back changes made since the current scan or resume began. Neither option deletes originals. Cancellation may take longer if the current file or drive is slow. macOS metadata files beginning with `._` are skipped.

Open **Issues** in the header to review recorded scan and application errors, newest first. New scan issues appear as dismissible notices; dismissing a notice keeps it in the history. Issue history is stored locally in `data/library.sqlite3` (or in `PHOTO_ALBUM_DATA` when configured), and may include file paths. Errors that occur while the backend is unreachable cannot be saved in the history.

Use **Show** in the library to display photos, videos, or both. **Sort by** offers newest or oldest date, location, and largest or smallest original file size. With location sorting, **All** groups by place; the other date controls group by date and then place. With size sorting, **All** sorts the whole filtered library by size; the date controls sort by size within each date group. **Jump to** finds the first matching item in the chosen month in the current ordering; when sorted by location or size, other items from that month can appear elsewhere. Location names use an offline GeoNames dataset and are approximate: the nearest listed place may not be the exact location, and photos far from a listed place appear under **Location not identified**. Photos without usable GPS metadata appear under **No location available**. Coordinates can be viewed in the photo viewer. After upgrading an existing library, install the updated backend requirements, restart, and use the scan button once to find names for already-indexed locations; this does not change the originals. GPS coordinates are processed locally and are not sent to a web service.

Place data is from [GeoNames](https://www.geonames.org/) via [geonamescache](https://github.com/yaph/geonamescache), under the [GeoNames attribution license](https://www.geonames.org/export/). The dataset contains populated places, not addresses, landmarks, or neighborhood boundaries.

## Video playback and sharing

Scan the library to index videos. Videos appear alongside photos and can be selected, hidden, restored, or moved to the recycle bin using the same controls. Video capture dates and GPS coordinates are read from available container metadata; when unavailable, the existing file-date fallback applies. Live Photos are not yet paired as a single item.

Browser-compatible MP4 videos may play directly. Other formats are converted locally in the background to an H.264/AAC MP4 on first playback; the original is kept. Conversion can take time and disk space. Playback copies are stored in `data/video-cache` and are not automatically deleted. If the browser cannot play a direct video, the app attempts a compatible copy. Support still depends on the source codec and the device.

Open any photo or video and select the share icon. On a supported browser over a trusted HTTPS connection, choose **Prepare file**, then **Share file** to open the device's share menu. Preparing loads the original file on the device and can take time or considerable memory for large videos. The shared original may contain GPS metadata. If file sharing or the format is unsupported, use **Download** instead. Share targets are controlled by the device and browser; individual apps may not accept every file type.

### Local HTTPS for phone sharing

The development URL using a local IP and plain HTTP is not a secure browser context, so native sharing will generally be unavailable there. To use HTTPS without exposing the app to the internet:

1. Install the updated backend requirements in the same Python environment used to run the server.
2. Find the computer's local Wi-Fi IP address with `ipconfig`. Replace `192.168.1.20` below with that address:

   ```powershell
   .\.venv\Scripts\python backend\create_https_cert.py --host 192.168.1.20
   cd frontend
   npm run build
   cd ..
   ```

3. Transfer **only** `data/tls/local-ca.crt` to your personal phone through a trusted method and install it. On iPhone, manually installed root certificates also need TLS trust enabled under **Settings → General → About → Certificate Trust Settings**. See [Apple's instructions](https://support.apple.com/en-us/102390). Android certificate setup and browser support vary by device.
4. Stop the existing backend using port 8000, then start the built app and API together:

   ```powershell
   .\.venv\Scripts\python -m uvicorn backend.app:app --host 0.0.0.0 --port 8000 --ssl-keyfile data\tls\server.key --ssl-certfile data\tls\server.crt
   ```

5. On the same Wi-Fi, open `https://192.168.1.20:8000` on the phone, using the same address supplied to the certificate script. If the address changes, run the script again with the new address and restart the server. If `PHOTO_ALBUM_DATA` is set, the TLS files live under that data directory instead.

Keep `data/tls/local-ca.key` and `data/tls/server.key` private and never transfer them to the phone. Trust the local CA only on devices you control; a trusted CA can authenticate certificates signed with its private key. HTTPS encrypts the connection but does not add general app authentication. Do not expose the server to the internet.

## Moving photos

Use **Select** to choose one or more photos, or use the delete control in the viewer. After confirmation, the application moves the original files to `data/recycle_bin` in the project folder. Open **Recycle bin** to browse those files; deleting from there asks for confirmation and moves them to `data/deleted_photos`. If `PHOTO_ALBUM_DATA` is set, both folders are created under that data directory instead. Existing filenames are never overwritten; a number is added to the moved filename when necessary. Both folders are excluded from library scans. The account running the server needs permission to create and write to these folders. These moves do not change your independent backup drive.

## Face search

After installing the backend requirements, download the face models once, using the same Python environment and `PHOTO_ALBUM_DATA` setting as the server:

```powershell
.\.venv\Scripts\python backend\download_face_models.py
```

The downloader obtains the OpenCV Zoo YuNet and SFace model files, verifies their SHA-256 checksums, and stores them in `data/models`. It does not upload photos. If you use a different virtual environment, substitute its Python executable in this command and when installing requirements. Restart the backend after updating its dependencies.

Open **People**, choose **Scan new or changed photos**, and select a person to see matching photos and videos. During a face scan, use **Pause face scan** and **Resume face scan**; pausing waits for the current batch of up to two items. Completed face results are saved per item, so after a server restart a new face scan skips unchanged results. Use **Show** in that person's results to filter to photos, videos, or both. The app groups similar detected faces together; a group photo or sampled video is included for each person detected in it. Optionally enter and save a name. To change it later, open the person, edit the name, and choose **Update name**. Clear the field and save to remove a name.

To change a person's picture in People, open that person, choose **Choose People photo**, and select one of their photos. The app uses the detected face from that photo as the picture. If the photo is later removed from the person's group or becomes unavailable, another detected face is used automatically.

To order people by priority, choose **Arrange people** in People and use the up and down arrows, then choose **Done arranging**. The order is saved in the local database.

If the same person appears more than once, choose **Merge duplicates** in People, select two or more entries, choose **Merge selected**, and confirm. You can also open one entry and choose **Merge with another** to start with that entry selected. If entries have different names, edit them to match before merging. Manual merges and names are stored in the local database. Merges involving a photo that is later changed, hidden, or removed may need to be repeated after rescanning.

If a person's results include an incorrect photo or video, open that person, select the relevant media filter, choose **Select incorrect photos** or **Select incorrect videos**, and select one or more items. Choose **Remove from person** or **Assign to another**. Removing excludes the incorrect face detections from People instead of creating new person entries. If you know the correct person, choose **Assign to another** instead. Neither action moves or deletes the original file. Corrections are saved locally and apply to the detected faces in the selected items that belong to the current group. If an original file is changed and its faces are re-indexed, the correction may need to be repeated.

To recover a removed face, open **People → Removed faces**. Preview its photo, then choose **Restore to People** to show it again or **Assign to person** to add it to an existing person. Removed faces whose original photos are unavailable, hidden, or recycled cannot be reviewed until those photos return to the library.

For newly scanned photos, saved merges and assignments provide confirmed examples; similar faces that were previously removed from a person also act as counterexamples for that person. This changes how the app groups faces, not the underlying model weights. It reduces repeat mistakes but cannot guarantee correct grouping; review new matches and correct them when needed.

Scanning is opt-in, runs locally in the background, and can take time. First use the library's scan control after adding or changing files. It scans only the media type selected in **Show**, or both when **Photos & videos** is selected. Then, in People, choose **Scan new or changed photos** to index faces in the indexed photos and videos. This incremental scan skips unchanged files; it is not a full reset. Videos are sampled at up to 12 points, so a person appearing between sampled frames can be missed. Recognition can miss people, show the same person in more than one group, or group different people together, particularly with small, obscured, or low-quality faces. Hidden and recycled photos are excluded. Face features and names are stored locally in `data/library.sqlite3`; they are sensitive personal data, so include the database in your backup and protect filesystem and local network access. The app does not provide general user authentication.

The models are provided by [OpenCV Zoo](https://github.com/opencv/opencv_zoo): [YuNet detection](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) is MIT licensed, and [SFace recognition](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) is Apache 2.0 licensed.

## Hidden photos

Select photos and choose **Hide selected**, or use the hide icon in the viewer. The first time, create an album password of at least eight characters, then confirm the move. Originals move to `data/hidden` (or `hidden` inside `PHOTO_ALBUM_DATA`) and disappear from the library. Open **Hidden** and enter the password to view the album. Leaving the album locks it; a session also expires after 15 minutes or when the server restarts. Keep a backup of the data directory and remember the password; there is no password recovery in the app.

To unhide, open the hidden album, select one or more photos, and choose **Unhide selected**, or use the unhide icon in the viewer. The application returns each photo to its recorded original folder, adding a number if the original filename is occupied. The original folder must be accessible. Photos hidden before the unhide feature was introduced have no recorded original location and must be moved manually from `data/hidden` to the intended folder; scan the library afterward. Back up `data/library.sqlite3` as well as `data/hidden` to preserve the recorded locations.

The password itself is not stored: `data/hidden_auth.json` contains a salted scrypt hash. To reset or change the password using filesystem access, stop the backend, rename that one file (for example, `hidden_auth.json.old`), restart the backend, and open **Hidden** to set a new password. Do not remove the database or `hidden` folder. If `PHOTO_ALBUM_DATA` is set, use the authentication file in that directory instead. Anyone with filesystem access can perform this reset; it does not provide protection from a person who can access the computer's files.

The password protects access through this app, but it does not encrypt the photos: anyone with filesystem access can open the hidden folder. The local site currently uses HTTP, so the password and photos are not encrypted in transit. Use only a trusted local network, and do not expose the app to the internet. The application itself does not require a login, so set the hidden password before others can access it.

## Backups

Maintain a separate copy of the original library on your secondary drive. The application does not perform backup or synchronization.
