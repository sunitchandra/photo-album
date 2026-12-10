import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createRoot } from "react-dom/client";
import { useVirtualizer } from "@tanstack/react-virtual";
import "./style.css";
import PhotoStage from "./PhotoStage";

type Photo = {
  file_location?: string | null;
  id: number | string;
  filename: string;
  taken_at: string | null;
  date_source: string;
  width: number;
  height: number;
  latitude?: number | null;
  longitude?: number | null;
  place_name?: string | null;
  media_type?: "photo" | "video";
  duration?: number | null;
  size?: number;
};
type FolderListing = {
  path: string;
  parent: string | null;
  folders: { name: string; path: string }[];
};
type Issue = {
  id: number;
  created_at: string;
  category: string;
  message: string;
  dismissed: number;
};
type Status = {
  elapsed_seconds?: number;
  paused?: boolean;
  pause_requested?: boolean;
  cancel_mode?: "keep" | "discard" | null;
  scan_phase?: "finding" | "indexing" | "finalizing" | "idle";
  discovered?: number;
  current_file?: string;
  pending_issues?: Issue[];
  pending_issue_count?: number;
  resume_media?: MediaFilter | null;
  folder: string;
  folders: string[];
  unavailable_folders: string[];
  drive_available: boolean;
  count: number;
  photo_count: number;
  video_count: number;
  scan_filter_version?: number;
  running: boolean;
  processed: number;
  total: number;
  message: string;
  errors: string[];
  unsupported: number;
  recycle_folder: string;
  deleted_folder: string;
  location_pending: number;
  place_pending: number;
  photo_location_pending: number;
  video_location_pending: number;
  place_lookup_available: boolean;
};
type Face = {
  id: number;
  photo_id: number;
  label: string | null;
  thumbnail_id: number;
};
type IgnoredFace = { id: number; photo_id: number; filename: string };
type FaceStatus = {
  elapsed_seconds?: number;
  paused?: boolean;
  pause_requested?: boolean;
  running: boolean;
  processed: number;
  total: number;
  count: number;
  models_ready: boolean;
  message: string;
  errors: string[];
};
type Mode = "All" | "Day" | "Week" | "Month" | "Year";
type PhotoSort =
  | "date_desc"
  | "date_asc"
  | "location"
  | "size_desc"
  | "size_asc";
type MediaFilter = "all" | "photo" | "video";
type Row = { title: string; photos: Photo[] };
const elapsedLabel = (seconds = 0) => {
  const total = Math.max(0, Math.floor(seconds));
  return `${String(Math.floor(total / 3600)).padStart(2, "0")}:${String(Math.floor(total / 60) % 60).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
};
const api = "/api";
const sizeLabel = (size?: number) => {
  if (size == null) return "";
  if (size < 1024) return `${size} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = size / 1024,
    index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index++;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[index]}`;
};
const durationLabel = (seconds?: number | null) => {
  if (seconds == null) return "";
  const n = Math.max(0, Math.floor(seconds));
  const h = Math.floor(n / 3600),
    m = Math.floor(n / 60) % 60;
  return h
    ? `${h}:${String(m).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`
    : `${m}:${String(n % 60).padStart(2, "0")}`;
};
const dateOf = (p: Photo) => (p.taken_at ? new Date(p.taken_at) : null);
function label(p: Photo, mode: Mode, sort: PhotoSort) {
  if ((sort === "size_desc" || sort === "size_asc") && mode === "All")
    return sort === "size_desc" ? "Largest first" : "Smallest first";
  const location =
    p.latitude == null || p.longitude == null
      ? "No location available"
      : p.place_name
        ? `Near ${p.place_name}`
        : "Location not identified";
  if (sort === "location" && mode === "All") return location;
  const d = dateOf(p);
  if (!d || isNaN(d.getTime()))
    return sort === "location" ? `Unknown date · ${location}` : "Unknown date";
  const suffix = sort === "location" ? ` · ${location}` : "";
  if (mode === "Year") return String(d.getFullYear()) + suffix;
  if (mode === "Month" || mode === "All")
    return (
      d.toLocaleDateString(undefined, { month: "long", year: "numeric" }) +
      suffix
    );
  if (mode === "Week") {
    const start = new Date(d);
    start.setDate(d.getDate() - ((d.getDay() + 6) % 7));
    return `Week of ${start.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}${suffix}`;
  }
  return (
    d.toLocaleDateString(undefined, {
      weekday: "long",
      day: "numeric",
      month: "long",
      year: "numeric",
    }) + suffix
  );
}
async function request(path: string, options?: RequestInit) {
  const response = await fetch(api + path, options);
  if (!response.ok) {
    let message = "Request failed";
    try {
      message = (await response.json()).detail || message;
    } catch {}
    throw new Error(message);
  }
  return response.json();
}
function App() {
  const [photoSort, setPhotoSort] = useState<PhotoSort>("date_desc"),
    [mediaFilter, setMediaFilter] = useState<MediaFilter>("all"),
    [faceMediaFilter, setFaceMediaFilter] = useState<MediaFilter>("all"),
    [faceItems, setFaceItems] = useState<Photo[]>([]);
  const [status, setStatus] = useState<Status | null>(null),
    [folders, setFolders] = useState<string[]>([]),
    [browser, setBrowser] = useState<FolderListing | null>(null),
    [folderError, setFolderError] = useState(""),
    [browsing, setBrowsing] = useState(false),
    [photos, setPhotos] = useState<Photo[]>([]),
    [mode, setMode] = useState<Mode>("All"),
    [active, setActive] = useState<number | null>(null),
    [error, setError] = useState(""),
    [settings, setSettings] = useState(false),
    [width, setWidth] = useState(window.innerWidth);
  const [theme, setTheme] = useState(
      () => localStorage.getItem("photo-theme") || "light",
    ),
    [view, setView] = useState<"library" | "recycle" | "hidden">("library"),
    [selecting, setSelecting] = useState(false),
    [selected, setSelected] = useState<Set<number | string>>(new Set()),
    [confirm, setConfirm] = useState<(number | string)[] | null>(null),
    [moving, setMoving] = useState(false);
  const [moveAction, setMoveAction] = useState<"delete" | "hide" | "unhide">(
      "delete",
    ),
    [passwordDialog, setPasswordDialog] = useState<null | "open" | "hide">(
      null,
    ),
    [configured, setConfigured] = useState(false),
    [password, setPassword] = useState(""),
    [passwordAgain, setPasswordAgain] = useState(""),
    [passwordError, setPasswordError] = useState(""),
    [pendingHide, setPendingHide] = useState<(number | string)[]>([]),
    [unlocking, setUnlocking] = useState(false);
  const [faceMode, setFaceMode] = useState<
      "off" | "choose" | "matches" | "ignored"
    >("off"),
    [faces, setFaces] = useState<Face[]>([]),
    [faceStatus, setFaceStatus] = useState<FaceStatus | null>(null),
    [chosenFace, setChosenFace] = useState<Face | null>(null),
    [faceName, setFaceName] = useState(""),
    [faceBusy, setFaceBusy] = useState(false),
    [peopleTotal, setPeopleTotal] = useState(0),
    [nameMessage, setNameMessage] = useState(""),
    [savingName, setSavingName] = useState(false),
    [mergeFaces, setMergeFaces] = useState<Map<number, Face>>(new Map()),
    [mergePicking, setMergePicking] = useState(false),
    [correctionPicking, setCorrectionPicking] = useState(false),
    [coverPicking, setCoverPicking] = useState(false),
    [coverMessage, setCoverMessage] = useState(""),
    [arranging, setArranging] = useState(false),
    [ignoredFaces, setIgnoredFaces] = useState<IgnoredFace[]>([]),
    [ignoredTotal, setIgnoredTotal] = useState(0),
    [ignoredToAssign, setIgnoredToAssign] = useState<IgnoredFace | null>(null);
  const [issuesOpen, setIssuesOpen] = useState(false),
    [issues, setIssues] = useState<Issue[]>([]),
    [scanNoticeDismissed, setScanNoticeDismissed] = useState(false);
  const [videoState, setVideoState] = useState<{
      status: string;
      message?: string;
    }>({ status: "loading" }),
    [videoRetry, setVideoRetry] = useState(0),
    [videoForceKey, setVideoForceKey] = useState(""),
    [shareOpen, setShareOpen] = useState(false),
    [shareFile, setShareFile] = useState<File | null>(null),
    [shareBusy, setShareBusy] = useState(false),
    [shareError, setShareError] = useState("");
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("photo-theme", theme);
  }, [theme]);
  const scroller = useRef<HTMLDivElement>(null),
    loaded = useRef(0),
    fetching = useRef(false),
    previousRunning = useRef(false),
    viewRef = useRef(view),
    generation = useRef(0);
  viewRef.current = view;
  const refresh = useCallback(async () => {
    try {
      const s: Status = await request("/status");
      setStatus(s);
      if (
        previousRunning.current &&
        !s.running &&
        viewRef.current === "library"
      ) {
        loaded.current = 0;
        setPhotos([]);
      }
      previousRunning.current = s.running;
    } catch (e) {
      setError(String(e));
    }
  }, []);
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 2000);
    return () => clearInterval(timer);
  }, [refresh]);
  useEffect(() => {
    if (status?.running && !status.cancel_mode) setScanNoticeDismissed(false);
  }, [status?.running, status?.cancel_mode]);
  const recordApplicationIssue = useCallback((message: string) => {
    if (message)
      request("/issues", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message }),
      }).catch(() => {});
  }, []);
  useEffect(() => {
    recordApplicationIssue(error);
  }, [error, recordApplicationIssue]);
  useEffect(() => {
    recordApplicationIssue(folderError);
  }, [folderError, recordApplicationIssue]);
  useEffect(() => {
    recordApplicationIssue(passwordError);
  }, [passwordError, recordApplicationIssue]);
  useEffect(() => {
    recordApplicationIssue(shareError);
  }, [shareError, recordApplicationIssue]);
  useEffect(() => {
    if (videoState.status === "error" && videoState.message)
      recordApplicationIssue(videoState.message);
  }, [videoState, recordApplicationIssue]);
  useEffect(() => {
    if (faceStatus && !faceStatus.models_ready)
      setError(
        "Face models are missing. Follow the face-search setup instructions in the README.",
      );
  }, [faceStatus?.models_ready]);
  const unavailableKey = status?.unavailable_folders?.join(", ") || "";
  useEffect(() => {
    if (unavailableKey)
      setError(
        `Unavailable folders: ${unavailableKey}. Reconnect the drive to view their photos.`,
      );
  }, [unavailableKey]);
  async function openIssues() {
    try {
      setIssues(await request("/issues"));
      setIssuesOpen(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }


  useEffect(() => {
    const resize = () => setWidth(window.innerWidth);
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  const libraryCount = !status
    ? 0
    : mediaFilter === "photo"
      ? status.photo_count
      : mediaFilter === "video"
        ? status.video_count
        : status.count;
  const load = useCallback(async () => {
    if (
      faceMode !== "off" ||
      view !== "library" ||
      fetching.current ||
      !status ||
      loaded.current >= libraryCount
    )
      return;
    fetching.current = true;
    const requestGeneration = generation.current;
    try {
      const data: Photo[] = await request(
        `/photos?offset=${loaded.current}&limit=100&sort=${photoSort}&group=${mode}&media=${mediaFilter}`,
      );
      if (requestGeneration === generation.current) {
        loaded.current += data.length;
        setPhotos((p) => [...p, ...data]);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      if (requestGeneration === generation.current) fetching.current = false;
    }
  }, [status, view, faceMode, photoSort, mode, mediaFilter, libraryCount]);
  useEffect(() => {
    if (status && photos.length === 0 && view === "library") load();
  }, [status, photos.length, load, view]);
  const previousFaceScan = useRef(false),
    previousFaceCount = useRef(-1);
  const loadFaces = useCallback(async (offset = 0) => {
    const result: { items: Face[]; total: number } = await request(
      `/faces?offset=${offset}&limit=100`,
    );
    setPeopleTotal(result.total);
    setFaces((old) => (offset ? [...old, ...result.items] : result.items));
  }, []);
  const refreshFaces = useCallback(async () => {
    try {
      const info: FaceStatus = await request("/faces/status");
      if (
        !info.running &&
        (previousFaceScan.current || previousFaceCount.current !== info.count)
      )
        await loadFaces();
      previousFaceScan.current = info.running;
      previousFaceCount.current = info.count;
      setFaceStatus(info);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [loadFaces]);
  useEffect(() => {
    if (faceMode === "off") return;
    refreshFaces();
    const timer = setInterval(refreshFaces, 2000);
    return () => clearInterval(timer);
  }, [faceMode, refreshFaces]);
  async function movePerson(face: Face, direction: "up" | "down") {
    if (faceBusy) return;
    setFaceBusy(true);
    try {
      await request("/faces/order", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: face.id, direction }),
      });
      const refreshed: Face[] = [];
      let total = peopleTotal;
      for (let offset = 0; offset < faces.length; offset += 100) {
        const page: { items: Face[]; total: number } = await request(
          `/faces?offset=${offset}&limit=100`,
        );
        refreshed.push(...page.items);
        total = page.total;
      }
      setFaces(refreshed);
      setPeopleTotal(total);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setFaceBusy(false);
    }
  }
  async function loadIgnored(offset = 0) {
    const result: { items: IgnoredFace[]; total: number } = await request(
      `/faces/ignored?offset=${offset}&limit=100`,
    );
    setIgnoredTotal(result.total);
    setIgnoredFaces((old) =>
      offset ? [...old, ...result.items] : result.items,
    );
  }
  async function openIgnored() {
    try {
      setError("");
      setArranging(false);
      setFaceMode("ignored");
      await loadIgnored();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  async function restoreIgnored(face: IgnoredFace, target?: Face) {
    if (faceBusy) return;
    setFaceBusy(true);
    try {
      await request(`/faces/ignored/${face.id}/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_id: target?.id ?? null }),
      });
      setIgnoredToAssign(null);
      await Promise.all([loadFaces(), loadIgnored()]);
      setFaceMode("ignored");
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setFaceBusy(false);
    }
  }
  async function openPeople() {
    try {
      setError("");
      setSelecting(false);
      setSelected(new Set());
      generation.current++;
      fetching.current = false;
      setPhotos([]);
      setFaceMode("choose");
      await Promise.all([refreshFaces(), loadFaces()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  async function startFaces() {
    try {
      await request("/faces/scan", { method: "POST" });
      await refreshFaces();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  function filterFaceItems(items: Photo[], filter: MediaFilter) {
    return filter === "all"
      ? items
      : items.filter((item) => (item.media_type || "photo") === filter);
  }
  function changeFaceMedia(filter: MediaFilter) {
    setFaceMediaFilter(filter);
    setPhotos(filterFaceItems(faceItems, filter));
    setSelected(new Set());
    setSelecting(false);
    setCoverPicking(false);
    setCoverMessage("");
    scroller.current?.scrollTo(0, 0);
  }
  async function findFace(face: Face, filter: MediaFilter = "all") {
    setFaceBusy(true);
    try {
      const items: Photo[] = await request(`/faces/${face.id}/matches`);
      setFaceItems(items);
      setFaceMediaFilter(filter);
      setPhotos(filterFaceItems(items, filter));
      setChosenFace(face);
      setFaceName(face.label || "");
      setNameMessage("");
      setCoverPicking(false);
      setCoverMessage("");
      setFaceMode("matches");
      scroller.current?.scrollTo(0, 0);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setFaceBusy(false);
    }
  }
  async function nameFace() {
    if (!chosenFace || savingName) return;
    setSavingName(true);
    setNameMessage("");
    try {
      const result = await request(`/faces/${chosenFace.id}/label`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ label: faceName }),
      });
      const next = { ...chosenFace, label: result.label || null };
      setChosenFace(next);
      setFaceName(result.label);
      await loadFaces();
      setNameMessage(result.label ? "Name saved" : "Name removed");
    } catch (e) {
      setNameMessage(e instanceof Error ? e.message : String(e));
    } finally {
      setSavingName(false);
    }
  }
  function toggleMerge(face: Face) {
    setMergeFaces((current) => {
      const next = new Map(current);
      if (next.has(face.id)) next.delete(face.id);
      else next.set(face.id, face);
      return next;
    });
  }
  async function mergePeople() {
    if (mergeFaces.size < 2 || faceBusy) return;
    if (
      !window.confirm(
        `Merge ${mergeFaces.size} selected entries for the same person?`,
      )
    )
      return;
    setFaceBusy(true);
    try {
      const chosen = [...mergeFaces.values()];
      const result = await request("/faces/merge", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: chosen.map((face) => face.id) }),
      });
      setMergeFaces(new Map());
      setMergePicking(false);
      await loadFaces();
      await findFace({ ...chosen[0], label: result.label || null });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setFaceBusy(false);
    }
  }
  async function correctPhotos(target?: Face) {
    if (!chosenFace || selected.size === 0 || faceBusy) return;
    const action = target
      ? `assign them to ${target.label || "the selected person"}`
      : "remove them from this person";
    if (
      !window.confirm(
        `Correct ${selected.size} selected item(s) and ${action}? Original files will not be moved.${target ? "" : " The removed face matches will not appear in People; use Assign to another if you know the correct person."}`,
      )
    )
      return;
    setFaceBusy(true);
    try {
      const result = await request(`/faces/${chosenFace.id}/correct`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          photo_ids: [...selected],
          target_id: target?.id ?? null,
        }),
      });
      setSelected(new Set());
      setSelecting(false);
      setCorrectionPicking(false);
      await loadFaces();
      if (result.source_id)
        await findFace(
          { ...chosenFace, id: result.source_id },
          faceMediaFilter,
        );
      else {
        setChosenFace(null);
        setFaceMode("choose");
      }
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setFaceBusy(false);
    }
  }
  async function setPersonCover(photo: Photo) {
    if (!chosenFace || faceBusy || typeof photo.id !== "number") return;
    setFaceBusy(true);
    setCoverMessage("");
    try {
      await request(`/faces/${chosenFace.id}/cover`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ photo_id: photo.id }),
      });
      await loadFaces();
      setCoverPicking(false);
      setCoverMessage("People photo updated");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setFaceBusy(false);
    }
  }
  async function closePeople() {
    setIgnoredToAssign(null);
    setArranging(false);
    setCoverPicking(false);
    setCoverMessage("");
    setCorrectionPicking(false);
    setSelecting(false);
    setSelected(new Set());
    setFaceMode("off");
    setFaceItems([]);
    setFaceMediaFilter("all");
    setChosenFace(null);
    setMergeFaces(new Map());
    setMergePicking(false);
    await switchView("library");
  }
  const columns = width < 550 ? 3 : width < 900 ? 5 : 7;
  const rows = useMemo(() => {
    const result: Row[] = [];
    let current = "";
    for (const photo of photos) {
      const title = label(
        photo,
        mode,
        view === "library" && faceMode === "off" ? photoSort : "date_desc",
      );
      if (title !== current) {
        current = title;
        result.push({ title, photos: [] });
      }
      let last = result[result.length - 1];
      if (last.photos.length >= columns) {
        last = { title: "", photos: [] };
        result.push(last);
      }
      last.photos.push(photo);
    }
    return result;
  }, [photos, mode, columns, photoSort, view, faceMode]);
  const virtual = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: (i) =>
      (Math.min(width, 1300) - 32 - (columns - 1) * 3) / columns +
      (rows[i]?.title ? 57 : 3),
    overscan: 4,
  });
  useEffect(() => {
    const items = virtual.getVirtualItems();
    if (items.length && items[items.length - 1].index >= rows.length - 8)
      load();
  }, [virtual.getVirtualItems(), rows.length, load]);
  async function browseFolders(path = "") {
    setBrowsing(true);
    setFolderError("");
    try {
      setBrowser(await request(`/folders?path=${encodeURIComponent(path)}`));
    } catch (e) {
      setFolderError(e instanceof Error ? e.message : String(e));
    } finally {
      setBrowsing(false);
    }
  }
  function openSettings() {
    setFolders(status?.folders || []);
    setBrowser(null);
    setFolderError("");
    setSettings(true);
  }
  async function save() {
    try {
      setError("");
      setFolderError("");
      await request("/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folders }),
      });
      generation.current++;
      fetching.current = false;
      loaded.current = 0;
      viewRef.current = "library";
      setView("library");
      setPhotos([]);
      setSettings(false);
      await refresh();
      try {
        await request("/scan", { method: "POST" });
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
      await refresh();
    } catch (e) {
      setFolderError(e instanceof Error ? e.message : String(e));
    }
  }
  async function stopScan(mode: "keep" | "discard") {
    if (
      mode === "discard" &&
      !window.confirm(
        "Stop the scan and discard all index changes from this scan? Original files will stay on the drives.",
      )
    )
      return;
    try {
      await request(`/scan/stop?mode=${mode}`, { method: "POST" });
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      await refresh();
    }
  }
  async function rescan(selected: MediaFilter = mediaFilter) {
    try {
      setError("");
      const server: Status = await request("/status");
      if (server.scan_filter_version !== 1) {
        setError(
          "The backend is running an older version. Restart the backend, refresh this page, and try again.",
        );
        return;
      }
      const result: { media?: MediaFilter } = await request(
        `/scan?media=${selected}`,
        { method: "POST" },
      );
      if (result.media !== selected)
        throw new Error(
          "The backend did not confirm the selected media type. Restart it and try again.",
        );
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  async function changeSort(next: PhotoSort) {
    generation.current++;
    fetching.current = false;
    loaded.current = 0;
    setPhotos([]);
    setSelected(new Set());
    setSelecting(false);
    setPhotoSort(next);
    scroller.current?.scrollTo(0, 0);
  }
  function changeMedia(next: MediaFilter) {
    generation.current++;
    fetching.current = false;
    loaded.current = 0;
    setPhotos([]);
    setSelected(new Set());
    setSelecting(false);
    setMediaFilter(next);
    scroller.current?.scrollTo(0, 0);
  }
  async function jumpTo(value: string) {
    if (!value) return;
    const requestGeneration = ++generation.current;
    fetching.current = false;
    try {
      const result = await request(
        `/jump?date=${encodeURIComponent(value)}&sort=${photoSort}&group=${mode}&media=${mediaFilter}`,
      );
      if (result.found === false) {
        setError("No matching items found in that month.");
        return;
      }
      const data: Photo[] = await request(
        `/photos?offset=${result.offset}&limit=100&sort=${photoSort}&group=${mode}&media=${mediaFilter}`,
      );
      if (requestGeneration !== generation.current) return;
      loaded.current = result.offset + data.length;
      setPhotos(data);
      scroller.current?.scrollTo(0, 0);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  async function switchView(next: "library" | "recycle" | "hidden") {
    try {
      setError("");
      const data: Photo[] | null =
        next === "recycle"
          ? await request("/recycle")
          : next === "hidden"
            ? await request("/hidden")
            : null;
      if (viewRef.current === "hidden" && next !== "hidden")
        await request("/hidden/lock", { method: "POST" });
      generation.current++;
      fetching.current = false;
      viewRef.current = next;
      setView(next);
      setSelected(new Set());
      setSelecting(false);
      setActive(null);
      if (data) setPhotos(data);
      else {
        loaded.current = 0;
        setPhotos([]);
        await refresh();
      }
      scroller.current?.scrollTo(0, 0);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  function toggle(id: number | string) {
    setSelected((old) => {
      const next = new Set(old);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }
  const imageUrl = (p: Photo, variant: string) =>
    view === "library"
      ? `${api}/photos/${p.id}/${variant}`
      : `${api}/${view === "hidden" ? "hidden" : "recycle"}/file?name=${encodeURIComponent(p.filename)}&variant=${variant}`;
  async function moveSelected() {
    if (!confirm || moving) return;
    setMoving(true);
    try {
      const endpoint =
        moveAction === "hide"
          ? "/photos/hide"
          : moveAction === "unhide"
            ? "/hidden/unhide"
            : view === "library"
              ? "/photos/recycle"
              : "/recycle/delete";
      const body = view === "library" ? { ids: confirm } : { names: confirm };
      const result = await request(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const failures = result.errors as {
        id?: number;
        name?: string;
        message: string;
      }[];
      setConfirm(null);
      setActive(null);
      setSelected(new Set());
      setSelecting(false);
      await switchView(view);
      await refresh();
      if (failures.length)
        setError(
          `${result.moved.length} moved; ${failures.length} failed: ${failures.map((x) => `${x.id ?? x.name}: ${x.message}`).join("; ")}`,
        );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setConfirm(null);
    } finally {
      setMoving(false);
    }
  }
  async function promptPassword(
    action: "open" | "hide",
    ids: (number | string)[] = [],
  ) {
    try {
      const info = await request("/hidden/status");
      setConfigured(info.configured);
      setPendingHide(ids);
      setPassword("");
      setPasswordAgain("");
      setPasswordError("");
      setPasswordDialog(action);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  async function unlock(event: React.FormEvent) {
    event.preventDefault();
    if (!configured && password !== passwordAgain) {
      setPasswordError("Passwords do not match");
      return;
    }
    setUnlocking(true);
    try {
      await request("/hidden/unlock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password, create: !configured }),
      });
      const action = passwordDialog;
      setPasswordDialog(null);
      setPassword("");
      setPasswordAgain("");
      if (action === "open") await switchView("hidden");
      else {
        setMoveAction("hide");
        setConfirm(pendingHide);
      }
    } catch (e) {
      setPasswordError(e instanceof Error ? e.message : String(e));
    } finally {
      setUnlocking(false);
    }
  }
  const current = active === null ? null : photos[active];
  const videoUrl = (photo: Photo, action: "prepare" | "status" | "stream") => {
    const forced = videoForceKey === `${view}:${photo.id}`;
    return view === "library"
      ? `${api}/videos/${photo.id}/${action}?compatible=${forced}`
      : `${api}/storage/${view}/video/${action}?name=${encodeURIComponent(photo.filename)}&compatible=${forced}`;
  };
  useEffect(() => {
    setShareOpen(false);
    setShareFile(null);
    setShareError("");
    if (!current || current.media_type !== "video") return;
    let alive = true;
    let timer: ReturnType<typeof setInterval> | undefined;
    setVideoState({ status: "loading" });
    const poll = async () => {
      try {
        const response = await fetch(videoUrl(current, "status"));
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "Video unavailable");
        if (alive) {
          setVideoState(result);
          if ((result.status === "ready" || result.status === "error") && timer)
            clearInterval(timer);
        }
      } catch (e) {
        if (alive)
          setVideoState({
            status: "error",
            message: e instanceof Error ? e.message : String(e),
          });
        if (timer) clearInterval(timer);
      }
    };
    fetch(videoUrl(current, "prepare"), { method: "POST" })
      .then(async (response) => {
        const result = await response.json();
        if (!response.ok)
          throw new Error(result.detail || "Could not prepare video");
        if (alive) {
          setVideoState(result);
          if (result.status !== "ready" && result.status !== "error")
            timer = setInterval(poll, 2000);
        }
      })
      .catch((e) => {
        if (alive)
          setVideoState({
            status: "error",
            message: e instanceof Error ? e.message : String(e),
          });
      });
    return () => {
      alive = false;
      if (timer) clearInterval(timer);
    };
  }, [current?.id, current?.media_type, view, videoRetry, videoForceKey]);
  async function prepareShare() {
    if (!current || shareBusy) return;
    setShareBusy(true);
    setShareError("");
    try {
      const response = await fetch(imageUrl(current, "original"));
      if (!response.ok) throw new Error("Unable to read the original file");
      const blob = await response.blob();
      const file = new File([blob], current.filename, {
        type: blob.type || "application/octet-stream",
      });
      if (!navigator.canShare || !navigator.canShare({ files: [file] }))
        throw new Error(
          "This browser cannot share this file type. Use Download instead.",
        );
      setShareFile(file);
    } catch (e) {
      setShareError(e instanceof Error ? e.message : String(e));
    } finally {
      setShareBusy(false);
    }
  }
  async function sharePrepared() {
    if (!shareFile || !navigator.share) return;
    try {
      await navigator.share({ files: [shareFile], title: current?.filename });
      setShareOpen(false);
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError"))
        setShareError(e instanceof Error ? e.message : String(e));
    }
  }

  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (active === null) return;
      if (e.key === "Escape") setActive(null);
      if (e.key === "ArrowLeft") setActive(Math.max(0, active - 1));
      if (e.key === "ArrowRight")
        setActive(Math.min(photos.length - 1, active + 1));
    }
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [active, photos.length]);
  return (
    <div className="app">
      <header>
        <div>
          <div className="eyebrow">YOUR MEMORIES, CLOSE TO HOME</div>
          <h1>
            Photo Library<span>.</span>
          </h1>
        </div>
        <div className="header-actions">
          <button className="rescan issues-button" onClick={openIssues}>
            Issues
          </button>
          <button
            className="icon-button"
            onClick={openSettings}
            aria-label="Choose photo folder"
            title="Choose photo folder"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M3 6.5h7l2 2h9v9.5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
            </svg>
          </button>
          <button
            className="icon-button"
            onClick={() => setTheme(theme === "light" ? "dark" : "light")}
            aria-label={
              theme === "light"
                ? "Switch to dark theme"
                : "Switch to light theme"
            }
            title={theme === "light" ? "Dark theme" : "Light theme"}
          >
            {theme === "light" ? "☾" : "☀"}
          </button>
        </div>
      </header>
      <div className="toolbar">
        <div>
          <strong>
            {faceMode !== "off"
              ? "People"
              : view === "library"
                ? "Library"
                : view === "recycle"
                  ? "Recycle bin"
                  : "Hidden"}
          </strong>
          <small>
            {faceMode === "choose"
              ? `${peopleTotal} people`
              : faceMode === "ignored"
                ? `${ignoredTotal} removed faces`
                : faceMode === "matches"
                  ? `${photos.length} matching items`
                  : `${view === "library" ? (status ? libraryCount.toLocaleString() : "—") : photos.length} items`}
          </small>
        </div>
        <div className="toolbar-actions">
          {faceMode !== "off" ? (
            <button className="rescan" onClick={closePeople}>
              Library
            </button>
          ) : (
            <>
              <button
                className="rescan"
                onClick={() =>
                  switchView(view === "library" ? "recycle" : "library")
                }
                disabled={!status?.folder}
              >
                {view === "library" ? "Recycle bin" : "Library"}
              </button>
              {view === "library" && (
                <button
                  className="rescan"
                  onClick={openPeople}
                  disabled={!status?.folder}
                >
                  People
                </button>
              )}
              {view === "library" && (
                <button
                  className="rescan"
                  onClick={() => promptPassword("open")}
                  disabled={!status?.folder}
                >
                  Hidden
                </button>
              )}
              {view === "library" && (
                <button
                  className="rescan"
                  onClick={() => rescan()}
                  disabled={!status?.folder || status.running}
                  title={
                    mediaFilter === "all"
                      ? "Scans for photos and videos"
                      : mediaFilter === "photo"
                        ? "Scans for photos only"
                        : "Scans for videos only"
                  }
                >
                  ↻{" "}
                  <span>
                    {mediaFilter === "photo"
                      ? "Scan for photos"
                      : mediaFilter === "video"
                        ? "Scan for videos"
                        : "Scan for photos & videos"}
                  </span>
                </button>
              )}
              <button
                className="rescan"
                onClick={() => {
                  setSelecting(!selecting);
                  setSelected(new Set());
                }}
                disabled={!photos.length}
              >
                {selecting ? "Cancel" : "Select"}
              </button>
            </>
          )}
        </div>
      </div>
      {selecting && faceMode !== "choose" && faceMode !== "ignored" && (
        <div className="selection-bar">
          <span>{selected.size} selected</span>
          <div className="selection-actions">
            {faceMode === "matches" ? (
              <>
                <button
                  className="rescan"
                  disabled={!selected.size || faceBusy || faceStatus?.running}
                  onClick={() => correctPhotos()}
                >
                  Remove from person
                </button>
                <button
                  className="primary selection-unhide"
                  disabled={!selected.size || faceBusy || faceStatus?.running}
                  onClick={() => {
                    setCorrectionPicking(true);
                    setFaceMode("choose");
                  }}
                >
                  Assign to another
                </button>
              </>
            ) : (
              <>
                {view === "library" && (
                  <button
                    className="rescan"
                    disabled={!selected.size || status?.running}
                    onClick={() => promptPassword("hide", [...selected])}
                  >
                    Hide selected
                  </button>
                )}
                {view === "hidden" ? (
                  <button
                    className="primary selection-unhide"
                    disabled={!selected.size || status?.running}
                    onClick={() => {
                      setMoveAction("unhide");
                      setConfirm([...selected]);
                    }}
                  >
                    Unhide selected
                  </button>
                ) : (
                  <button
                    className="danger"
                    disabled={!selected.size || status?.running}
                    onClick={() => {
                      setMoveAction("delete");
                      setConfirm([...selected]);
                    }}
                  >
                    Delete selected
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      )}
      {faceMode === "off" && (
        <div className="navigation">
          <nav className="modes" aria-label="Group photos by">
            {(["All", "Day", "Week", "Month", "Year"] as Mode[]).map((m) => (
              <button
                key={m}
                className={m === mode ? "selected" : ""}
                onClick={() => {
                  if (
                    (photoSort === "location" ||
                      photoSort === "size_desc" ||
                      photoSort === "size_asc") &&
                    view === "library" &&
                    m !== mode
                  ) {
                    generation.current++;
                    fetching.current = false;
                    loaded.current = 0;
                    setPhotos([]);
                  }
                  setMode(m);
                  scroller.current?.scrollTo(0, 0);
                }}
              >
                {m}
              </button>
            ))}
          </nav>
          {view === "library" && (
            <div className="sort-controls">
              <label className="sort-label">
                Show{" "}
                <select
                  aria-label="Filter media"
                  value={mediaFilter}
                  onChange={(e) => changeMedia(e.target.value as MediaFilter)}
                >
                  <option value="all">Photos &amp; videos</option>
                  <option value="photo">Photos only</option>
                  <option value="video">Videos only</option>
                </select>
              </label>
              <label className="sort-label">
                Sort by{" "}
                <select
                  aria-label="Sort photos"
                  value={photoSort}
                  onChange={(e) => changeSort(e.target.value as PhotoSort)}
                >
                  <option value="date_desc">Date: newest first</option>
                  <option value="date_asc">Date: oldest first</option>
                  <option value="location">Location (GPS)</option>
                  <option value="size_desc">Size: largest first</option>
                  <option value="size_asc">Size: smallest first</option>
                </select>
              </label>
              <label className="jump">
                Jump to{" "}
                <input
                  aria-label="Jump to month"
                  type="month"
                  onChange={(e) => jumpTo(e.target.value)}
                />
              </label>
            </div>
          )}
        </div>
      )}
      {error && (
        <div className="notice error" role="alert">
          {error}
          <button onClick={() => setError("")}>×</button>
        </div>
      )}
      {status?.running && (
        <div className="notice scan-progress" role="status">
          <div className="scan-progress-heading">
            <strong>{status.pause_requested ? "Pausing after current item…" : status.paused ? "Scan paused" : status.message}</strong>
            <span>
              {status.scan_phase === "finding"
                ? `${(status.discovered || 0).toLocaleString()} found`
                : status.scan_phase === "finalizing"
                  ? "Finishing…"
                  : `${status.processed.toLocaleString()} / ${status.total.toLocaleString()}`}
            </span>
          </div>
          {status.scan_phase === "indexing" && status.total > 0 ? (
            <progress
              aria-label="Scan progress"
              value={status.processed}
              max={status.total}
            />
          ) : (
            <progress aria-label="Scan in progress" />
          )}
          {status.current_file && (
            <div className="scan-current" title={status.current_file}>
              {status.scan_phase === "finding" ? "Finding:" : "Processing:"}{" "}
              {status.current_file}
            </div>
          )}
          <div className="scan-current">Elapsed: {elapsedLabel(status.elapsed_seconds)} (includes pauses)</div>
          <div className="scan-actions">
            <button
              className="rescan"
              disabled={!!status.cancel_mode || !!status.pause_requested || status.scan_phase === "finalizing"}
              onClick={async () => {
                try {
                  await request(status.paused ? "/scan/resume" : "/scan/pause", { method: "POST" });
                  await refresh();
                } catch (e) {
                  setError(e instanceof Error ? e.message : String(e));
                  await refresh();
                }
              }}
            >
              {status.paused ? "Resume scan" : "Pause scan"}
            </button>
            <button
              className="rescan"
              disabled={
                !!status.cancel_mode || status.scan_phase === "finalizing"
              }
              onClick={() => stopScan("keep")}
            >
              Stop and keep indexed items
            </button>
            <button
              className="rescan"
              disabled={
                !!status.cancel_mode || status.scan_phase === "finalizing"
              }
              onClick={() => stopScan("discard")}
            >
              Stop and discard scan
            </button>
          </div>
        </div>
      )}
      {status &&
        !status.running &&
        status.cancel_mode &&
        !scanNoticeDismissed && (
          <div className="notice" role="status">
            {status.message}
            <button
              aria-label="Dismiss scan status"
              onClick={() => setScanNoticeDismissed(true)}
            >
              ×
            </button>
          </div>
        )}
      {view === "library" &&
        faceMode === "off" &&
        photoSort === "location" &&
        !!(status?.location_pending || status?.place_pending) &&
        !status?.running && (
          <div className="notice">
            {status?.place_lookup_available
              ? "Use the scan button to read location information and find nearby places."
              : "Install the updated backend requirements, restart the backend, and scan the library to enable place names."}
          </div>
        )}
      {faceMode === "off" &&
        view === "library" &&
        (photoSort === "size_desc" || photoSort === "size_asc") &&
        mode !== "All" && (
          <div className="notice">
            Items are sorted by size within each {mode.toLowerCase()} group.
            Select All to sort the entire library by size.
          </div>
        )}
      {!status?.running && status?.resume_media && <div className="notice" role="status">The previous scan did not finish. Completed items were saved. <button onClick={() => rescan(status.resume_media!)}>Resume scan</button></div>}
      {!!status?.pending_issue_count && <div className="notice error issue-notice" role="alert"><span>{status.pending_issue_count.toLocaleString()} scan issue(s). <button onClick={openIssues}>View issues</button></span><button aria-label="Dismiss all issue notifications" onClick={async()=>{try{await request('/issues/dismiss-all',{method:'POST'});await refresh()}catch(e){setError(e instanceof Error?e.message:String(e))}}}>×</button></div>}
      {faceMode === "choose" && (
        <div className="people-screen">
          <div className="people-intro">
            <div>
              <h2>
                {ignoredToAssign || correctionPicking
                  ? "Assign to another person"
                  : mergePicking
                    ? "Select entries to merge"
                    : "Find someone"}
              </h2>
              <p>
                {ignoredToAssign
                  ? "Select the person this removed face belongs to."
                  : correctionPicking
                    ? "Select the correct person for the selected items."
                    : mergePicking
                      ? "Select two or more entries for the same person. Entries with different names must be renamed to match first."
                      : "Scan new or changed photos, then select a person to find their photos. Some matches may be incorrect or missing."}
              </p>
              {ignoredToAssign ? (
                <button
                  className="rescan"
                  onClick={() => {
                    setIgnoredToAssign(null);
                    setFaceMode("ignored");
                  }}
                >
                  Cancel assignment
                </button>
              ) : correctionPicking ? (
                <button
                  className="rescan"
                  onClick={() => {
                    setCorrectionPicking(false);
                    setFaceMode("matches");
                  }}
                >
                  Cancel assignment
                </button>
              ) : mergePicking ? (
                <div className="merge-actions">
                  <button
                    className="rescan"
                    disabled={faceBusy}
                    onClick={() => {
                      setMergeFaces(new Map());
                      setMergePicking(false);
                    }}
                  >
                    Cancel
                  </button>
                  <button
                    className="primary"
                    disabled={
                      mergeFaces.size < 2 || faceBusy || faceStatus?.running
                    }
                    onClick={mergePeople}
                  >
                    Merge selected ({mergeFaces.size})
                  </button>
                </div>
              ) : (
                <button
                  className="rescan"
                  disabled={peopleTotal < 2 || faceStatus?.running}
                  onClick={() => {
                    setMergeFaces(new Map());
                    setMergePicking(true);
                  }}
                >
                  Merge duplicates
                </button>
              )}
              {!mergePicking && !correctionPicking && !ignoredToAssign && (
                <button className="rescan arrange-toggle" onClick={openIgnored}>
                  Removed faces
                </button>
              )}
              {!mergePicking && !correctionPicking && !ignoredToAssign && (
                <button
                  className="rescan arrange-toggle"
                  disabled={faceStatus?.running || peopleTotal < 2}
                  onClick={() => setArranging(!arranging)}
                >
                  {arranging ? "Done arranging" : "Arrange people"}
                </button>
              )}
              <p>
                Face data stays on this device; hidden and recycled photos are
                excluded.
              </p>
            </div>
            <button
              className="primary"
              onClick={startFaces}
              disabled={
                faceStatus?.running ||
                status?.running ||
                !faceStatus?.models_ready
              }
            >
              {faceStatus?.running ? "Scanning…" : "Scan new or changed photos"}
            </button>
          </div>
          {faceStatus?.running && (
            <div className="notice scan-progress" role="status">
              <div className="scan-progress-heading"><strong>{faceStatus.pause_requested ? "Pausing after current items…" : faceStatus.paused ? "Face scan paused" : faceStatus.message}</strong><span>{faceStatus.processed.toLocaleString()} / {faceStatus.total || "…"}</span></div>
              {faceStatus.total > 0 ? <progress aria-label="Face scan progress" value={faceStatus.processed} max={faceStatus.total}/> : <progress aria-label="Face scan in progress"/>}
              <div className="scan-current">Elapsed: {elapsedLabel(faceStatus.elapsed_seconds)} (includes pauses)</div>
              <div className="scan-actions"><button className="rescan" disabled={faceStatus.pause_requested} onClick={async()=>{try{await request(faceStatus.paused ? "/faces/scan/resume" : "/faces/scan/pause",{method:"POST"});await refreshFaces()}catch(e){setError(e instanceof Error?e.message:String(e));await refreshFaces()}}}>{faceStatus.paused ? "Resume face scan" : "Pause face scan"}</button></div>
            </div>
          )}
          <div className="faces-grid">
            {faces.map((face, index) => (
              <div className="face-entry" key={face.id}>
                <button
                  className={
                    "face-card " +
                    (mergeFaces.has(face.id) ? "face-selected" : "")
                  }
                  disabled={
                    faceBusy ||
                    (correctionPicking && chosenFace?.id === face.id)
                  }
                  aria-pressed={
                    mergePicking ? mergeFaces.has(face.id) : undefined
                  }
                  onClick={() =>
                    ignoredToAssign
                      ? restoreIgnored(ignoredToAssign, face)
                      : correctionPicking
                        ? correctPhotos(face)
                        : mergePicking
                          ? toggleMerge(face)
                          : findFace(face)
                  }
                >
                  <div className="face-image">
                    <img
                      loading="lazy"
                      src={`${api}/faces/${face.thumbnail_id}/thumbnail`}
                      alt=""
                    />
                    {mergePicking && (
                      <span className="face-check">
                        {mergeFaces.has(face.id) ? "✓" : ""}
                      </span>
                    )}
                  </div>
                  <span>{face.label || "Unnamed face"}</span>
                </button>
                {arranging &&
                  !mergePicking &&
                  !correctionPicking &&
                  !ignoredToAssign && (
                    <div className="face-order">
                      <button
                        disabled={faceBusy || index === 0}
                        aria-label={`Move ${face.label || "person"} earlier`}
                        onClick={() => movePerson(face, "up")}
                      >
                        ↑
                      </button>
                      <button
                        disabled={faceBusy || index === peopleTotal - 1}
                        aria-label={`Move ${face.label || "person"} later`}
                        onClick={() => movePerson(face, "down")}
                      >
                        ↓
                      </button>
                    </div>
                  )}
              </div>
            ))}
          </div>
          {faceStatus && faces.length < peopleTotal && (
            <button
              className="rescan"
              onClick={() =>
                loadFaces(faces.length).catch((e) => setError(String(e)))
              }
            >
              Load more faces
            </button>
          )}
          {!faces.length && !faceStatus?.running && (
            <p className="face-empty">
              No people to show yet. Start a face scan to find people in your
              library.
            </p>
          )}
        </div>
      )}
      {faceMode === "ignored" && (
        <div className="people-screen">
          <div className="people-intro">
            <div>
              <h2>Removed faces</h2>
              <p>
                These face matches were removed from People. Restore a face to
                People or assign it directly to the correct person. Your
                original photos remain in the library.
              </p>
              <button className="rescan" onClick={() => setFaceMode("choose")}>
                ← People
              </button>
            </div>
          </div>
          <div className="faces-grid">
            {ignoredFaces.map((face) => (
              <div className="face-entry ignored-entry" key={face.id}>
                <div className="face-image">
                  <img
                    loading="lazy"
                    src={`${api}/faces/ignored/${face.id}/thumbnail`}
                    alt="Removed face"
                  />
                </div>
                <span title={face.filename}>{face.filename}</span>
                <a
                  href={`${api}/photos/${face.photo_id}/preview`}
                  target="_blank"
                  rel="noreferrer"
                >
                  View photo
                </a>
                <button
                  className="rescan"
                  disabled={faceBusy || faceStatus?.running}
                  onClick={() => restoreIgnored(face)}
                >
                  Restore to People
                </button>
                <button
                  className="rescan"
                  disabled={
                    faceBusy || faceStatus?.running || peopleTotal === 0
                  }
                  onClick={() => {
                    setIgnoredToAssign(face);
                    setFaceMode("choose");
                  }}
                >
                  Assign to person
                </button>
              </div>
            ))}
          </div>
          {ignoredFaces.length < ignoredTotal && (
            <button
              className="rescan"
              onClick={() =>
                loadIgnored(ignoredFaces.length).catch((e) =>
                  setError(String(e)),
                )
              }
            >
              Load more faces
            </button>
          )}
          {!ignoredFaces.length && (
            <p className="face-empty">There are no removed faces to review.</p>
          )}
        </div>
      )}
      {faceMode === "matches" && (
        <div className="face-results">
          <button
            className="rescan"
            onClick={() => {
              setCoverPicking(false);
              setCoverMessage("");
              setSelecting(false);
              setSelected(new Set());
              setFaceMode("choose");
            }}
          >
            ← All faces
          </button>
          <button
            className="rescan"
            disabled={faceBusy || faceStatus?.running}
            onClick={() => {
              setSelecting(false);
              setSelected(new Set());
              setCoverMessage("");
              setCoverPicking(!coverPicking);
            }}
          >
            {coverPicking ? "Cancel cover selection" : "Choose People photo"}
          </button>
          <button
            className="rescan"
            onClick={() => {
              setCoverPicking(false);
              setSelecting(!selecting);
              setSelected(new Set());
            }}
          >
            {selecting
              ? "Cancel selection"
              : faceMediaFilter === "photo"
                ? "Select incorrect photos"
                : faceMediaFilter === "video"
                  ? "Select incorrect videos"
                  : "Select incorrect photos & videos"}
          </button>
          <button
            className="rescan"
            onClick={() => {
              setMergeFaces(
                chosenFace ? new Map([[chosenFace.id, chosenFace]]) : new Map(),
              );
              setMergePicking(true);
              setFaceMode("choose");
            }}
          >
            Merge with another
          </button>
          <label>
            {chosenFace?.label ? "Edit name" : "Name this person"}{" "}
            <input
              value={faceName}
              maxLength={80}
              onChange={(e) => {
                setFaceName(e.target.value);
                setNameMessage("");
              }}
              placeholder="Optional name"
            />
          </label>
          <button className="rescan" onClick={nameFace} disabled={savingName}>
            {savingName
              ? "Saving…"
              : chosenFace?.label
                ? "Update name"
                : "Save name"}
          </button>
          {nameMessage && (
            <span className="name-message" role="status">
              {nameMessage}
            </span>
          )}
          {coverMessage && (
            <span className="name-message" role="status">
              {coverMessage}
            </span>
          )}
          <label className="sort-label">
            Show{" "}
            <select
              aria-label="Filter person media"
              value={faceMediaFilter}
              onChange={(e) => changeFaceMedia(e.target.value as MediaFilter)}
            >
              <option value="all">Photos &amp; videos</option>
              <option value="photo">Photos only</option>
              <option value="video">Videos only</option>
            </select>
          </label>
        </div>
      )}
      {faceMode === "matches" && coverPicking && (
        <div className="notice">
          Select a photo or video to use its detected face in People.
        </div>
      )}
      {faceMode !== "choose" &&
        faceMode !== "ignored" &&
        (!status?.folder ? (
          <div className="empty">
            <div className="empty-icon">✳</div>
            <h2>Your memories belong here.</h2>
            <p>
              Connect your photo drive and choose a folder to start exploring
              your library.
            </p>
            <button className="primary" onClick={openSettings}>
              Choose photo folder
            </button>
          </div>
        ) : (
            faceMode === "matches"
              ? photos.length === 0
              : view === "library"
                ? libraryCount === 0 && !status.running
                : photos.length === 0
          ) ? (
          <div className="empty">
            <div className="empty-icon">✳</div>
            <h2>
              {faceMode === "matches"
                ? faceMediaFilter === "video"
                  ? "No matching videos."
                  : faceMediaFilter === "photo"
                    ? "No matching photos."
                    : "No matching items."
                : view === "library"
                  ? mediaFilter === "all"
                    ? "Ready when you are."
                    : mediaFilter === "photo"
                      ? "No photos found."
                      : "No videos found."
                  : view === "hidden"
                    ? "Your hidden album is empty."
                    : "Your recycle bin is empty."}
            </h2>
            <p>
              {faceMode === "matches"
                ? faceItems.length
                  ? "Try another media filter."
                  : "Try selecting another face."
                : view === "library"
                  ? mediaFilter === "all"
                    ? "Scan your folders to find your photos and videos."
                    : "Try another filter or scan for new items."
                  : "Photos moved here will appear in this view."}
            </p>
            {faceMode === "off" &&
              view === "library" &&
              (mediaFilter === "all" ? (
                <button className="primary" onClick={() => rescan()}>
                  Scan for photos &amp; videos
                </button>
              ) : (
                <button className="primary" onClick={() => changeMedia("all")}>
                  Show all items
                </button>
              ))}
          </div>
        ) : (
          <div className="scroll" ref={scroller}>
            <div
              style={{ height: virtual.getTotalSize(), position: "relative" }}
            >
              {virtual.getVirtualItems().map((item) => {
                const row = rows[item.index];
                return (
                  <div
                    key={item.key}
                    ref={virtual.measureElement}
                    data-index={item.index}
                    className="virtual-row"
                    style={{ transform: `translateY(${item.start}px)` }}
                  >
                    {row.title && (
                      <div className="group-title">
                        {row.title}
                        <span> ↗</span>
                      </div>
                    )}
                    <div
                      className="grid"
                      style={{ gridTemplateColumns: `repeat(${columns},1fr)` }}
                    >
                      {row.photos.map((p) => (
                        <button
                          className={
                            "tile " + (selected.has(p.id) ? "is-selected" : "")
                          }
                          key={p.id}
                          onClick={() => {
                            if (coverPicking && faceMode === "matches")
                              setPersonCover(p);
                            else if (selecting) toggle(p.id);
                            else {
                              setActive(photos.findIndex((x) => x.id === p.id));
                            }
                          }}
                          aria-label={`${coverPicking && faceMode === "matches" ? "Use as People photo" : selecting ? "Select" : "Open"} ${p.filename}`}
                          aria-pressed={
                            selecting ? selected.has(p.id) : undefined
                          }
                        >
                          <img
                            loading="lazy"
                            src={imageUrl(p, "thumb")}
                            alt=""
                          />
                          {faceMode === "off" &&
                            view === "library" &&
                            (photoSort === "size_desc" ||
                              photoSort === "size_asc") &&
                            p.size != null && (
                              <span className="size-badge">
                                {sizeLabel(p.size)}
                              </span>
                            )}
                          {p.media_type === "video" && (
                            <span className="video-badge">
                              ▶ {durationLabel(p.duration)}
                            </span>
                          )}
                          {selecting && (
                            <span className="selection-check">
                              {selected.has(p.id) ? "✓" : ""}
                            </span>
                          )}
                        </button>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
            {faceMode === "off" &&
              view === "library" &&
              loaded.current < libraryCount && (
                <div className="loading">Loading more memories…</div>
              )}
          </div>
        ))}
      <footer>
        YOUR LIBRARY <span>●</span> STORED LOCALLY
      </footer>
      {issuesOpen && (
        <div className="overlay" onClick={() => setIssuesOpen(false)}>
          <section
            className="dialog issues-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="issues-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="dialog-head">
              <div>
                <div className="eyebrow">ISSUE HISTORY</div>
                <h2 id="issues-title">Issues</h2>
              </div>
              <button
                className="close"
                aria-label="Close issues"
                onClick={() => setIssuesOpen(false)}
              >
                ×
              </button>
            </div>
            {issues.length ? (
              <ul className="issues-list">
                {issues.map((issue) => (
                  <li key={issue.id}>
                    <div>
                      <strong>{issue.category}</strong>
                      <time dateTime={issue.created_at}>
                        {new Date(issue.created_at).toLocaleString()}
                      </time>
                    </div>
                    <p>{issue.message}</p>
                  </li>
                ))}
              </ul>
            ) : (
              <p>No issues recorded yet.</p>
            )}
          </section>
        </div>
      )}
      {settings && (
        <div className="overlay" onClick={() => setSettings(false)}>
          <section
            className="dialog folder-dialog"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="dialog-head">
              <div>
                <div className="eyebrow">LIBRARY SETTINGS</div>
                <h2>Photo folders</h2>
              </div>
              <button
                className="close"
                onClick={() => setSettings(false)}
                aria-label="Close"
              >
                ×
              </button>
            </div>
            <p>
              Choose folders on the computer running the app. Photos in all
              selected folders appear together.
            </p>
            {folders.length ? (
              <div className="chosen-folders">
                {folders.map((folder) => (
                  <div key={folder}>
                    <span title={folder}>{folder}</span>
                    <button
                      className="rescan"
                      onClick={() =>
                        setFolders((old) => old.filter((x) => x !== folder))
                      }
                      aria-label={`Remove ${folder}`}
                    >
                      Remove
                    </button>
                  </div>
                ))}
              </div>
            ) : (
              <p className="hint">No folders selected yet.</p>
            )}
            <button
              className="rescan"
              disabled={browsing}
              onClick={() => browseFolders("")}
            >
              Browse folders
            </button>
            {browser && (
              <div className="folder-browser">
                <div className="folder-browser-head">
                  <strong title={browser.path}>
                    {browser.path || "Drives"}
                  </strong>
                  {browser.path && (
                    <button
                      className="rescan"
                      onClick={() => browseFolders(browser.parent || "")}
                      disabled={browsing}
                    >
                      ↑ Up
                    </button>
                  )}
                </div>
                <div className="folder-list">
                  {browser.folders.map((item) => (
                    <button
                      key={item.path}
                      disabled={browsing}
                      onClick={() => browseFolders(item.path)}
                    >
                      <span>▸</span> {item.name}
                    </button>
                  ))}
                  {!browser.folders.length && (
                    <p className="hint">No subfolders found.</p>
                  )}
                </div>
                {browser.path && (
                  <button
                    className="primary wide"
                    disabled={browsing || folders.includes(browser.path)}
                    onClick={() => {
                      setFolders((old) => [...old, browser.path]);
                      setBrowser(null);
                    }}
                  >
                    {folders.includes(browser.path)
                      ? "Already selected"
                      : "Add this folder"}
                  </button>
                )}
              </div>
            )}
            {folderError && (
              <p className="password-error" role="alert">
                {folderError}
              </p>
            )}
            <p className="hint">
              Selected folders must not overlap. Removing one hides its photos
              but does not delete the originals or index.
            </p>
            <button
              className="primary wide"
              onClick={save}
              disabled={status?.running || !folders.length}
            >
              Save and scan
            </button>
          </section>
        </div>
      )}
      {current && (
        <div className="viewer">
          <div className="viewer-top">
            <button
              onClick={() => {
                setActive(null);
              }}
            >
              ✕
            </button>
            <div>
              <strong>
                {dateOf(current)?.toLocaleDateString(undefined, {
                  day: "numeric",
                  month: "long",
                  year: "numeric",
                }) || "Unknown date"}
              </strong>
              <small>
                {current.filename} · {current.date_source}
                {current.latitude != null && current.longitude != null
                  ? ` · ${current.latitude.toFixed(5)}°, ${current.longitude.toFixed(5)}°`
                  : ""}
              </small>
            </div>
            <div className="viewer-actions">
              <button
                aria-label="Share"
                title="Share"
                onClick={() => {
                  setShareError("");
                  setShareFile(null);
                  setShareOpen(true);
                }}
              >
                <svg
                  className="trash-icon"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M12 16V3m-4 4 4-4 4 4M5 13v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6" />
                </svg>
              </button>
              <a
                href={imageUrl(current, "original")}
                download={current.filename}
                aria-label="Download original"
              >
                ↓
              </a>
              {view === "library" && (
                <button
                  aria-label="Hide photo"
                  title="Hide photo"
                  onClick={() => promptPassword("hide", [current.id])}
                  disabled={status?.running}
                >
                  <svg
                    className="trash-icon"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M3 3l18 18M10.6 10.6a2 2 0 0 0 2.8 2.8M9.9 5.2A11.8 11.8 0 0 1 12 5c5.2 0 8.5 4.2 9.5 7a12.2 12.2 0 0 1-3.1 4.2M6.2 6.2A12.7 12.7 0 0 0 2.5 12c1 2.8 4.3 7 9.5 7 1.1 0 2.1-.2 3-.5" />
                  </svg>
                </button>
              )}
              {view === "hidden" && (
                <button
                  aria-label="Unhide photo"
                  title="Unhide photo"
                  onClick={() => {
                    setMoveAction("unhide");
                    setConfirm([current.id]);
                  }}
                  disabled={status?.running}
                >
                  <svg
                    className="trash-icon"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M2.5 12c1-2.8 4.3-7 9.5-7s8.5 4.2 9.5 7c-1 2.8-4.3 7-9.5 7S3.5 14.8 2.5 12z" />
                    <circle cx="12" cy="12" r="3" />
                  </svg>
                </button>
              )}
              {view !== "hidden" && (
                <button
                  aria-label="Delete photo"
                  onClick={() => {
                    setMoveAction("delete");
                    setConfirm([current.id]);
                  }}
                  disabled={status?.running}
                >
                  <svg
                    className="trash-icon"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5" />
                  </svg>
                </button>
              )}
            </div>
          </div>
          {current.file_location && (
            <div className="viewer-location">
              <span>File location</span>
              <div>{current.file_location}</div>
            </div>
          )}
          {current.media_type === "video" ? (
            <div className="photo-stage">
              {videoState.status === "ready" ? (
                <video
                  key={`${view}-${current.id}`}
                  controls
                  playsInline
                  preload="metadata"
                  poster={imageUrl(current, "thumb")}
                  src={videoUrl(current, "stream")}
                  onError={() => {
                    if (videoForceKey !== `${view}:${current.id}`)
                      setVideoForceKey(`${view}:${current.id}`);
                    else
                      setVideoState({
                        status: "error",
                        message:
                          "This browser could not play the video. Download the original or try preparing it again.",
                      });
                  }}
                />
              ) : (
                <div className="video-message">
                  <img src={imageUrl(current, "thumb")} alt="" />
                  <p>
                    {videoState.status === "error"
                      ? videoState.message
                      : videoState.status === "queued"
                        ? "Video queued for conversion…"
                        : "Preparing video for playback…"}
                  </p>
                  {videoState.status === "error" && (
                    <button onClick={() => setVideoRetry((n) => n + 1)}>
                      Try again
                    </button>
                  )}
                </div>
              )}
            </div>
          ) : (
            <PhotoStage
              key={`${view}:${current.id}`}
              src={imageUrl(current, "preview")}
              alt={current.filename}
              onSwipe={(direction) => {
                if (direction === "next") {
                  setActive(Math.min(photos.length - 1, active! + 1));
                  if (active! >= photos.length - 5) load();
                } else setActive(Math.max(0, active! - 1));
              }}
            />
          )}
          <div className="viewer-bottom">
            <button
              disabled={active === 0}
              onClick={() => setActive(active! - 1)}
            >
              ← Previous
            </button>
            <span>
              {current.media_type === "video"
                ? "Video"
                : "Pinch or double tap to zoom"}
            </span>
            <button
              disabled={active === photos.length - 1}
              onClick={() => {
                setActive(active! + 1);
                if (active! >= photos.length - 5) load();
              }}
            >
              Next →
            </button>
          </div>
        </div>
      )}
      {shareOpen && current && (
        <div
          className="overlay confirmation"
          role="dialog"
          aria-modal="true"
          aria-labelledby="share-title"
        >
          <section className="dialog">
            <h2 id="share-title">
              Share {current.media_type === "video" ? "video" : "photo"}
            </h2>
            {!window.isSecureContext || !navigator.share ? (
              <p>
                Sharing from this browser requires a secure HTTPS connection and
                browser support. You can download the original instead.
              </p>
            ) : (
              <p>
                Prepare the original file on this device, then choose where to
                share it. Large videos can take time to load.
              </p>
            )}
            {shareError && (
              <p className="password-error" role="alert">
                {shareError}
              </p>
            )}
            <div className="confirm-actions">
              <button
                className="rescan"
                disabled={shareBusy}
                onClick={() => setShareOpen(false)}
              >
                Cancel
              </button>
              <a
                className="rescan share-download"
                href={imageUrl(current, "original")}
                download={current.filename}
              >
                Download
              </a>
              {window.isSecureContext &&
                !!navigator.share &&
                (shareFile ? (
                  <button className="primary" onClick={sharePrepared}>
                    Share file
                  </button>
                ) : (
                  <button
                    className="primary"
                    disabled={shareBusy}
                    onClick={prepareShare}
                  >
                    {shareBusy ? "Preparing…" : "Prepare file"}
                  </button>
                ))}
            </div>
          </section>
        </div>
      )}
      {passwordDialog && (
        <div
          className="overlay confirmation"
          role="dialog"
          aria-modal="true"
          aria-labelledby="password-title"
        >
          <form className="dialog" onSubmit={unlock}>
            <div className="eyebrow">HIDDEN ALBUM</div>
            <h2 id="password-title">
              {configured ? "Unlock hidden album" : "Set a password"}
            </h2>
            <p>
              {configured
                ? "Enter your password to continue."
                : "Create a password to protect access to hidden photos in this app."}
            </p>
            <label htmlFor="hidden-password">PASSWORD</label>
            <input
              id="hidden-password"
              type="password"
              autoComplete={configured ? "current-password" : "new-password"}
              minLength={8}
              maxLength={256}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              autoFocus
            />
            {!configured && (
              <>
                <label htmlFor="hidden-password-again">CONFIRM PASSWORD</label>
                <input
                  id="hidden-password-again"
                  type="password"
                  autoComplete="new-password"
                  minLength={8}
                  maxLength={256}
                  value={passwordAgain}
                  onChange={(e) => setPasswordAgain(e.target.value)}
                  required
                />
              </>
            )}
            {passwordError && (
              <p className="password-error" role="alert">
                {passwordError}
              </p>
            )}
            <div className="confirm-actions">
              <button
                type="button"
                className="rescan"
                disabled={unlocking}
                onClick={() => setPasswordDialog(null)}
              >
                Cancel
              </button>
              <button className="primary" disabled={unlocking}>
                {unlocking
                  ? "Please wait…"
                  : configured
                    ? "Unlock"
                    : "Set password"}
              </button>
            </div>
          </form>
        </div>
      )}
      {confirm && (
        <div
          className="overlay confirmation"
          role="dialog"
          aria-modal="true"
          aria-labelledby="confirm-title"
        >
          <section className="dialog">
            <div className="eyebrow">CONFIRM ACTION</div>
            <h2 id="confirm-title">
              Move {confirm.length} {confirm.length === 1 ? "item" : "items"}?
            </h2>
            <p>
              {moveAction === "unhide" ? (
                "Return selected items to their original folders."
              ) : (
                <>
                  Move selected items to{" "}
                  <span className="destination">
                    {moveAction === "hide"
                      ? "hidden"
                      : view === "library"
                        ? status?.recycle_folder
                        : status?.deleted_folder}
                  </span>
                  .
                </>
              )}
            </p>
            <p className="hint">
              Files with the same name will be kept and the moved photo will be
              renamed.
            </p>
            <div className="confirm-actions">
              <button
                className="rescan"
                disabled={moving}
                onClick={() => setConfirm(null)}
              >
                Cancel
              </button>
              <button
                className="danger"
                disabled={moving}
                onClick={moveSelected}
              >
                {moving ? "Moving…" : "Confirm move"}
              </button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
