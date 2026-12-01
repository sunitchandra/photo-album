# Local Photo Library — Release Plan

## Goal and scope control

Build a fast, responsive, mobile-friendly web application for browsing photos and, later, videos stored on a local drive. Run it on a local computer first and make it accessible to phones on the same Wi-Fi network. Raspberry Pi hosting comes after the application releases described here.

This document is the reference for the project. Work through the steps and completion criteria below. Do not add features, change the release scope, or change the technical direction without the user's explicit agreement. Implementation details may be chosen as needed to satisfy the agreed requirements.

## Release 1 — Photo library

1. **Prepare the project and sample library.** Set up a Python/FastAPI backend, a React/TypeScript frontend, and SQLite. Assemble a small representative copy of the photo backup, including multiple years, JPEG, PNG, HEIC, and photos with missing capture dates. Keep the original backup and a separate secondary backup safe.
2. **Configure the library.** Allow the app to point to a local drive folder. Treat original files as read-only; store the database and generated thumbnails separately.
3. **Index photos.** Scan supported photo formats in the background, extract metadata and orientation, and save an index. Show scan progress and report unsupported or unreadable files. On later scans, process new or changed files incrementally. Handle a disconnected drive without modifying or losing index data.
4. **Determine dates.** Use the photo's capture date when available. Otherwise, use the drive file's creation date where available, followed by its modified date. Record and display the date source. If no usable date exists, place the photo in an unknown-date group. File timestamps may change when copied or may not record the original storage date.
5. **Generate previews.** Create appropriately sized, orientation-correct thumbnails and browser-compatible previews, including for HEIC where supported by the processing setup. Keep original files available for download.
6. **Build the mobile interface.** Create a familiar photo-library experience with All, Day, Week, Month, and Year navigation, date-based grouping, and a way to jump through the timeline. Make it responsive on iPhone, Android, and desktop browsers.
7. **Build the photo viewer.** Open a photo full-screen, support swipe navigation and zoom, show basic available details, and offer an original-file download.
8. **Make browsing fast.** Load thumbnails lazily, render only the visible portion of large grids, serve a preview before a larger image, and allow browsing while background indexing continues. Test and tune using a realistic sample of the library on a phone.
9. **Host locally and verify.** Run the app on the local computer and access it from iPhone and Android devices on the same Wi-Fi. Keep it off the public internet. Authentication is deferred; anyone who can reach the service can access the library.

**Release 1 is complete when:** the sample library can be indexed without changing originals; capture dates and fallbacks are displayed as designed; the timeline and viewer work on the target phones; original downloads work; scanning and drive errors are visible; and browsing remains responsive during a realistic test. Record the test library size and devices used.

## Release 2 — Video playback and sharing

1. **Inspect video formats.** Test representative videos from the backup on iPhone and Android browsers and identify which need a compatible playback version.
2. **Index videos.** Extend scanning and the timeline to include videos, their dates, thumbnails, and duration, while keeping originals read-only and applying the agreed date fallback.
3. **Play videos.** Add playback in the media viewer, using originals where compatible and generated compatible versions when needed. Generate conversions in the background and manage their storage separately from originals.
4. **Add sharing.** Offer the phone's native share menu where the browser and connection support sharing files. Preserve original download as a fallback. Test sharing on the target devices; local HTTPS may be necessary.
5. **Verify performance and reliability.** Test playback, seeking, sharing, downloads, and browsing with a representative mixed library on both phone types. Check that background processing does not make the library unusable.

**Release 2 is complete when:** representative supported videos appear in the timeline and play on the target phones; sharing works where supported with download available as a fallback; originals remain unchanged; and performance and format limitations are documented.

## After these releases — deferred work

- **Live Photos:** identify and pair still images with their motion components where the backup preserves them, then play them in the browser. Native Live Photo export or sharing requires separate investigation.
- **Face search:** optional local face detection and grouping, naming people, and correcting or merging groups. Assess processing time and storage on the intended hardware.
- **Authentication:** add access controls before making the library available beyond the trusted local network.
- **Raspberry Pi:** package and configure the completed application for a Pi, including reliable drive connection, startup, local networking, and performance testing.
- **Additional library features:** favorites, albums, “On this day,” and expanded search are deferred until explicitly scheduled.

The secondary drive remains an independent backup. When the app later gains user-created data such as favorites or named faces, back up its database as well.
