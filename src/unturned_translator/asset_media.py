"""Unified Asset Media & Icon Pipeline module (icon index, latest-wins 3D/2D loader, streaming renderer).

Consolidates duplicated 3D asset extraction, flat-GUID + legacy 2D icon resolution, live icon
registration, and viewport-prioritized streaming generation behind one clean interface with an
injectable offscreen renderer seam (real OpenGL FBO adapter in production, headless stub in tests).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import queue
import threading
import time
from typing import Callable, Protocol, Sequence

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage

from .async_worker import BackgroundTaskRunner
from .core.assets import AssetCatalog, AssetRecord
from .core.icons import (
    detect_icon_category,
    find_icon_for_asset,
    icon_save_path,
    index_icons_by_guid,
    index_icons_categorized,
    normalize_guid,
)
from .core.unity_assets import AssetPreviewData, resolve_asset_preview
from .icon_renderer import PreparedIconRender, get_shared_icon_renderer, prepare_icon_render


class IconRenderBackend(Protocol):
    """Seam between AssetMedia pipelines and the offscreen OpenGL renderer."""

    def is_available(self) -> bool: ...

    def render_prepared_batch(self, prepared_list: list[PreparedIconRender]) -> list[QImage | None]: ...

    def render_prepared_and_queue_save(
        self,
        prepared: PreparedIconRender,
        dest_path: Path,
        *,
        on_saved: Callable[[Path], None] | None = None,
    ) -> QImage | None: ...

    def queue_save(
        self,
        img: QImage,
        dest_path: Path,
        *,
        on_saved: Callable[[Path], None] | None = None,
    ) -> None: ...

    def flush_saves(self, timeout: float = 3.0) -> None: ...


class IconLibrary:
    """Unified flat-GUID + legacy categorized/flat 2D icon index with live cache updates."""

    def __init__(self, icons_root: Path | None = None) -> None:
        self._root: Path | None = None
        self.by_guid: dict[str, Path] = {}
        self.by_cat: dict[tuple[str, int], Path] = {}
        self.flat: dict[int, Path] = {}
        if icons_root is not None:
            self.reload(icons_root)

    @property
    def root(self) -> Path | None:
        return self._root

    def reload(self, icons_root: Path | None, *, force: bool = False) -> None:
        target = Path(icons_root) if icons_root else None
        if not force and target == self._root and (target is None or self.by_guid or self.flat):
            return
        self._root = target
        if target is not None and target.is_dir():
            self.by_guid = index_icons_by_guid(target)
            self.by_cat, self.flat = index_icons_categorized(target)
        else:
            self.by_guid = {}
            self.by_cat = {}
            self.flat = {}

    def resolve(
        self,
        *,
        asset_guid: str | None = None,
        category: str = "",
        asset_folder_name: str = "",
        asset_id: int | None = None,
        asset_path: Path | None = None,
    ) -> Path | None:
        if self._root is None:
            return self.flat.get(asset_id) if (asset_id is not None and asset_id > 0) else None
        return find_icon_for_asset(
            self._root,
            asset_guid=asset_guid,
            category=category,
            asset_folder_name=asset_folder_name,
            asset_id=asset_id,
            asset_path=asset_path,
            by_guid=self.by_guid,
            by_cat=self.by_cat,
            flat=self.flat,
        )

    def save_path_for(
        self,
        *,
        asset_guid: str | None = None,
        asset_folder_name: str = "",
        asset_id: int | None = None,
        asset_path: Path | None = None,
        category: str = "",
    ) -> Path | None:
        if self._root is None:
            return None
        return icon_save_path(
            self._root,
            asset_guid=asset_guid,
            asset_folder_name=asset_folder_name,
            asset_id=asset_id,
            asset_path=asset_path,
            category=category,
        )

    def register_saved(
        self,
        dest: Path,
        *,
        asset_guid: str | None = None,
        category: str = "",
        asset_id: int | None = None,
    ) -> None:
        norm_guid = normalize_guid(asset_guid)
        if norm_guid:
            self.by_guid[norm_guid] = dest
        if asset_id is not None and asset_id > 0:
            if category:
                self.by_cat[(category, asset_id)] = dest
            self.flat.setdefault(asset_id, dest)

    def map_records(
        self,
        records: Sequence[AssetRecord],
        *,
        game_root: Path | None = None,
        workshop_root: Path | None = None,
    ) -> dict[str, Path]:
        """Resolve existing icon paths for every AssetRecord in a single fast pass."""
        mapped: dict[str, Path] = {}
        if self._root is None:
            return mapped
        for rec in records:
            norm_guid = normalize_guid(rec.guid)
            if norm_guid:
                hit = self.by_guid.get(norm_guid)
                if hit is not None:
                    mapped[rec.key] = hit
                    continue
            cat = detect_icon_category(rec.folder, game_root=game_root, workshop_root=workshop_root, origin=rec.origin)
            icon_p = self.resolve(
                asset_guid=norm_guid or rec.guid,
                category=cat,
                asset_folder_name=rec.folder.name,
                asset_id=rec.asset_id,
                asset_path=rec.folder,
            )
            if icon_p is not None:
                mapped[rec.key] = icon_p
        return mapped


@dataclass(frozen=True, slots=True)
class SingleAssetRequest:
    """Parameters describing one on-demand 3D/2D single-asset preview load."""

    seq: int
    anchor_path: Path
    asset_guid: str
    asset_folder_name: str
    asset_id: int | None
    asset_path: Path
    category: str
    game_root: Path | None
    icons_root: Path | None
    need_3d: bool
    need_render_2d: bool
    attachment_resolver: Callable[[str, str], Path | None] | None = None
    record_key: str = ""


class SingleAssetMediaLoader(QObject):
    """Debounced, latest-wins 3D extraction + optional offscreen 2D fallback loader (zero retry polling)."""

    loaded = Signal(int, object, object, object, str)  # seq, AssetPreviewData|None, QImage|None, dest|None, record_key
    failed = Signal(int, str)  # seq, message

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        renderer: IconRenderBackend | None = None,
        extract_fn: Callable[..., AssetPreviewData | None] = resolve_asset_preview,
        prepare_fn: Callable[[AssetPreviewData], PreparedIconRender | None] = prepare_icon_render,
    ) -> None:
        super().__init__(parent)
        self._runner = BackgroundTaskRunner(self)
        self._renderer = renderer
        self._extract_fn = extract_fn
        self._prepare_fn = prepare_fn
        self._seq = 0
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self._flush_pending)
        self._pending: SingleAssetRequest | None = None

    def _get_renderer(self) -> IconRenderBackend:
        return self._renderer if self._renderer is not None else get_shared_icon_renderer()

    def cancel_pending(self) -> None:
        self._debounce.stop()
        self._seq += 1
        self._pending = None

    def request(
        self,
        *,
        anchor_path: Path,
        asset_guid: str,
        asset_folder_name: str,
        asset_id: int | None,
        asset_path: Path,
        category: str,
        game_root: Path | None,
        icons_root: Path | None,
        need_3d: bool,
        need_render_2d: bool,
        attachment_resolver: Callable[[str, str], Path | None] | None = None,
        record_key: str = "",
        debounce_ms: int = 0,
    ) -> int:
        """Schedule a latest-wins preview extraction. Returns the assigned request sequence number."""
        self._debounce.stop()
        self._seq += 1
        req = SingleAssetRequest(
            seq=self._seq,
            anchor_path=anchor_path,
            asset_guid=asset_guid,
            asset_folder_name=asset_folder_name,
            asset_id=asset_id,
            asset_path=asset_path,
            category=category,
            game_root=game_root,
            icons_root=icons_root,
            need_3d=need_3d,
            need_render_2d=need_render_2d,
            attachment_resolver=attachment_resolver,
            record_key=record_key,
        )
        self._pending = req
        if debounce_ms > 0:
            self._debounce.start(debounce_ms)
        else:
            self._flush_pending()
        return req.seq

    def _flush_pending(self) -> None:
        req = self._pending
        if req is None or req.seq != self._seq:
            return
        if self._runner.is_running:
            # Keep req queued in self._pending; _on_settled will immediately launch it once current finishes
            return
        self._pending = None
        self._launch(req)

    def _launch(self, req: SingleAssetRequest) -> None:
        extract_fn = self._extract_fn
        prepare_fn = self._prepare_fn

        def _work(_cb, _cancel):
            data = extract_fn(
                req.anchor_path,
                game_root=req.game_root,
                attachment_resolver=req.attachment_resolver,
            )
            prepared = prepare_fn(data) if (req.need_render_2d and data is not None) else None
            return data, prepared

        def _done(payload) -> None:
            data, prepared = payload
            if req.seq == self._seq:
                img: QImage | None = None
                dest: Path | None = None
                if req.need_render_2d and prepared is not None and req.icons_root is not None:
                    dest = icon_save_path(
                        req.icons_root,
                        asset_guid=req.asset_guid,
                        asset_folder_name=req.asset_folder_name,
                        asset_id=req.asset_id,
                        asset_path=req.asset_path,
                        category=req.category,
                    )
                    rendered = self._get_renderer().render_prepared_and_queue_save(prepared, dest)
                    if rendered is not None and not rendered.isNull():
                        img = rendered
                    else:
                        dest = None
                self.loaded.emit(req.seq, data, img, dest, req.record_key)
            self._flush_pending()

        def _fail(msg: str) -> None:
            if req.seq == self._seq:
                self.failed.emit(req.seq, msg)
            self._flush_pending()

        def _cancelled() -> None:
            self._flush_pending()

        self._runner.start(_work, on_finished=_done, on_failed=_fail, on_cancelled=_cancelled)

    def stop_and_wait(self, timeout_ms: int = 1200) -> None:
        self.cancel_pending()
        self._runner.stop_and_wait(timeout_ms)

    def wait_until_idle(self, timeout_ms: int = 5000) -> bool:
        return self._runner.wait_until_idle(timeout_ms)


class AssetMediaStreamer(QObject):
    """Viewport-prioritized background 3D -> offscreen 2D streaming icon pipeline."""

    icon_rendered = Signal(str, object, object)  # record_key, dest_path, QImage
    progress_changed = Signal(int, int)  # done, total
    stream_finished = Signal(int, bool)  # saved_count, was_cancelled

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        renderer: IconRenderBackend | None = None,
        extract_fn: Callable[..., AssetPreviewData | None] = resolve_asset_preview,
        prepare_fn: Callable[[AssetPreviewData], PreparedIconRender | None] = prepare_icon_render,
        tick_ms: int = 30,
        batch_size: int = 2,
    ) -> None:
        super().__init__(parent)
        self._renderer = renderer
        self._extract_fn = extract_fn
        self._prepare_fn = prepare_fn
        self._batch_size = max(1, batch_size)

        self._lock = threading.Lock()
        self._cancel: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._ready_q: queue.Queue[tuple[AssetRecord, Path, PreparedIconRender] | None] = queue.Queue(maxsize=24)
        self._pending: list[tuple[AssetRecord, Path]] = []
        self._pending_keys: set[str] = set()
        self._running = False
        self._total = 0
        self._done = 0
        self._saved = 0
        self._last_progress_emit = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(tick_ms)
        self._timer.timeout.connect(self._drain)

    def _get_renderer(self) -> IconRenderBackend:
        return self._renderer if self._renderer is not None else get_shared_icon_renderer()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def saved_count(self) -> int:
        return self._saved

    @property
    def total_count(self) -> int:
        return self._total

    def pause_rendering(self) -> None:
        if self._timer.isActive():
            self._timer.stop()

    def resume_rendering(self) -> None:
        if self._running and not self._timer.isActive():
            self._timer.start()

    def pending_keys_snapshot(self) -> list[str]:
        with self._lock:
            return [rec.key for rec, _ in self._pending]

    def start(
        self,
        catalog: AssetCatalog,
        candidates: Sequence[AssetRecord],
        icon_library: IconLibrary,
        record_icons: dict[str, Path],
        *,
        game_root: Path | None = None,
        workshop_root: Path | None = None,
        visible_keys: Sequence[str] = (),
        filtered_keys: Sequence[str] = (),
        force_overwrite: bool = False,
    ) -> int:
        """Start streaming 2D icons for visual AssetRecords. Returns number of queued items."""
        renderer = self._get_renderer()
        if not candidates or not renderer.is_available():
            return 0
        icons_root = icon_library.root
        if icons_root is None:
            return 0
        try:
            icons_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            return 0

        self.stop(wait=False)

        vis_order = {k: i for i, k in enumerate(visible_keys)}
        filt_order = {k: i for i, k in enumerate(filtered_keys)}

        pending: list[tuple[AssetRecord, Path]] = []
        seen_keys: set[str] = set()
        for rec in candidates:
            if not rec.is_visual or rec.key in seen_keys:
                continue
            seen_keys.add(rec.key)
            norm_guid = normalize_guid(rec.guid)
            if not force_overwrite:
                if rec.key in record_icons:
                    continue
                if norm_guid and norm_guid in icon_library.by_guid:
                    record_icons[rec.key] = icon_library.by_guid[norm_guid]
                    continue
            cat = (
                ""
                if norm_guid
                else detect_icon_category(rec.folder, game_root=game_root, workshop_root=workshop_root, origin=rec.origin)
            )
            dest = icon_save_path(
                icons_root,
                asset_guid=norm_guid or rec.guid,
                asset_folder_name=rec.folder.name,
                asset_id=rec.asset_id,
                asset_path=rec.folder,
                category=cat,
            )
            if not force_overwrite and not norm_guid and dest.is_file():
                record_icons[rec.key] = dest
                continue
            pending.append((rec, dest))

        if not pending:
            return 0

        pending.sort(
            key=lambda pair: (
                0 if pair[0].key in vis_order else (1 if pair[0].key in filt_order else 2),
                vis_order.get(pair[0].key, filt_order.get(pair[0].key, 999999)),
                0 if pair[0].origin == "mod" else 1,
            )
        )

        cancel_ev = threading.Event()
        self._cancel = cancel_ev
        ready_q: queue.Queue[tuple[AssetRecord, Path, PreparedIconRender] | None] = queue.Queue(maxsize=24)
        self._ready_q = ready_q
        with self._lock:
            self._pending = list(pending)
            self._pending_keys = {rec.key for rec, _ in pending}
        self._running = True
        self._total = len(pending)
        self._done = 0
        self._saved = 0
        self._last_progress_emit = 0.0

        extract_fn = self._extract_fn
        prepare_fn = self._prepare_fn

        def _resolver(_slot: str, ref: str) -> Path | None:
            hit = catalog.resolve_item(int(ref), None) if ref.isdigit() else catalog.resolve_item(None, ref)
            return hit.folder if (hit is not None and hit.folder.is_dir()) else None

        def _worker() -> None:
            try:
                while not cancel_ev.is_set():
                    with self._lock:
                        if cancel_ev is not self._cancel or not self._pending:
                            break
                        rec, dest = self._pending.pop(0)
                        self._pending_keys.discard(rec.key)
                    if not force_overwrite and dest.is_file():
                        if cancel_ev is self._cancel:
                            self._done += 1
                        continue
                    anchor = rec.english_dat or rec.source_dat
                    try:
                        data = extract_fn(
                            anchor,
                            game_root=game_root,
                            attachment_resolver=_resolver,
                            meta=rec.field_map(),
                            for_icon_only=True,
                        )
                        prepared = prepare_fn(data) if data is not None else None
                    except Exception:  # noqa: BLE001
                        prepared = None
                    if cancel_ev.is_set():
                        break
                    if prepared is None:
                        if cancel_ev is self._cancel:
                            self._done += 1
                        continue
                    while not cancel_ev.is_set():
                        try:
                            ready_q.put((rec, dest, prepared), timeout=0.05)
                            break
                        except queue.Full:
                            continue
            finally:
                while not cancel_ev.is_set():
                    try:
                        ready_q.put(None, timeout=0.05)
                        break
                    except queue.Full:
                        continue

        self.progress_changed.emit(0, self._total)
        th = threading.Thread(target=_worker, name="AssetIconStreamer", daemon=True)
        self._thread = th
        th.start()
        self._timer.start()
        return self._total

    def promote_visible(self, visible_keys: Sequence[str], filtered_keys: Sequence[str] = ()) -> None:
        """Move currently visible viewport keys to the front of the pending worker queue."""
        if not self._running or not visible_keys:
            return
        vis_order = {k: i for i, k in enumerate(visible_keys)}
        filt_order = {k: i for i, k in enumerate(filtered_keys)}
        with self._lock:
            if not self._pending:
                return
            if not any(k in self._pending_keys for k in vis_order):
                return
            self._pending.sort(
                key=lambda pair: (
                    0 if pair[0].key in vis_order else (1 if pair[0].key in filt_order else 2),
                    vis_order.get(pair[0].key, filt_order.get(pair[0].key, 999999)),
                    0 if pair[0].origin == "mod" else 1,
                )
            )

    def stop(self, *, wait: bool = False, emit_finished: bool = False) -> int:
        was_running = self._running
        saved = self._saved
        self._timer.stop()
        if self._cancel is not None:
            self._cancel.set()
        with self._lock:
            self._pending.clear()
            self._pending_keys.clear()
        while True:
            try:
                self._ready_q.get_nowait()
            except queue.Empty:
                break
        th = self._thread
        self._thread = None
        self._running = False
        if wait and th is not None and th.is_alive():
            th.join(timeout=1.0)
        if was_running and emit_finished:
            self.stream_finished.emit(saved, True)
        return saved

    def _drain(self) -> None:
        if not self._running:
            self._timer.stop()
            return

        renderer = self._get_renderer()
        finished = False
        batch: list[tuple[AssetRecord, Path, PreparedIconRender]] = []

        while len(batch) < self._batch_size:
            try:
                item = self._ready_q.get_nowait()
            except queue.Empty:
                break
            if item is None:
                finished = True
                break
            batch.append(item)

        if batch:
            images = renderer.render_prepared_batch([entry[2] for entry in batch])
            for (rec, dest, _prepared), img in zip(batch, images):
                self._done += 1
                if img is not None and not img.isNull():
                    renderer.queue_save(img, dest)
                    self._saved += 1
                    self.icon_rendered.emit(rec.key, dest, img)

        now = time.perf_counter()
        if finished:
            self._timer.stop()
            self._running = False
            self._thread = None
            self.stream_finished.emit(self._saved, False)
        elif now - self._last_progress_emit >= 0.18:
            self._last_progress_emit = now
            self.progress_changed.emit(min(self._done, self._total), self._total)
