"""High-performance offscreen OpenGL 2D orthographic icon renderer with FBO reuse & async PNG saving."""

from __future__ import annotations

from array import array
from collections import OrderedDict
import ctypes
from dataclasses import dataclass
import math
from pathlib import Path
import queue
import threading
from typing import Callable

from PySide6.QtGui import QGuiApplication, QImage

from .core.unity_assets import (
    AssetPreviewData,
    SubMeshData,
)

try:
    from PIL import Image as PilImage  # type: ignore
except ImportError:  # pragma: no cover
    PilImage = None  # type: ignore

try:
    from PySide6.QtGui import QOffscreenSurface, QOpenGLContext, QSurfaceFormat
    from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat
    from OpenGL import GL as gl  # type: ignore

    HAS_OFFSCREEN_GL = True
except Exception:  # noqa: BLE001
    QOffscreenSurface = None  # type: ignore
    QOpenGLContext = None  # type: ignore
    QSurfaceFormat = None  # type: ignore
    QOpenGLFramebufferObject = None  # type: ignore
    QOpenGLFramebufferObjectFormat = None  # type: ignore
    gl = None  # type: ignore
    HAS_OFFSCREEN_GL = False


@dataclass(frozen=True, slots=True)
class PreparedSubMesh:
    """Pre-packed C-contiguous float32 buffers prepared on a worker thread for zero-copy OpenGL draw."""

    vertex_bytes: bytes
    normal_bytes: bytes
    uv_bytes: bytes
    vertex_count: int
    color: tuple[float, float, float, float]
    texture_rgba: bytes | None
    texture_size: tuple[int, int]


@dataclass(frozen=True, slots=True)
class PreparedIconRender:
    """Worker-thread precomputed render job ready for instant (<3ms) GUI-thread FBO draw."""

    kind: str  # "mesh" | "texture"
    width: int
    height: int
    submeshes: tuple[PreparedSubMesh, ...] = ()
    ortho: tuple[float, float, float, float, float, float] = (-1.15, 1.15, -1.15, 1.15, -10.0, 10.0)
    modelview_rot: tuple[float, float] | None = None
    image_rgba: bytes | None = None


def _invert_rigid_mat4(m: tuple[tuple[float, ...], ...]) -> list[list[float]]:
    def _norm3(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
        length = math.sqrt(vx * vx + vy * vy + vz * vz) or 1.0
        return (vx / length, vy / length, vz / length)

    rx = _norm3(m[0][0], m[1][0], m[2][0])
    ry = _norm3(m[0][1], m[1][1], m[2][1])
    rz = _norm3(m[0][2], m[1][2], m[2][2])
    tx, ty, tz = m[0][3], m[1][3], m[2][3]
    return [
        [rx[0], rx[1], rx[2], -(rx[0] * tx + rx[1] * ty + rx[2] * tz)],
        [ry[0], ry[1], ry[2], -(ry[0] * tx + ry[1] * ty + ry[2] * tz)],
        [rz[0], rz[1], rz[2], -(rz[0] * tx + rz[1] * ty + rz[2] * tz)],
        [0.0, 0.0, 0.0, 1.0],
    ]


def prepare_icon_render(
    data: AssetPreviewData,
    *,
    unit_px: int = 128,
    max_dim: int = 384,
) -> PreparedIconRender | None:
    """Transform and pack vertices into C float32 buffers off the GUI thread."""
    if data.kind == "texture" and data.image_rgba and data.image_size[0] > 0 and data.image_size[1] > 0:
        return PreparedIconRender(
            kind="texture",
            width=data.image_size[0],
            height=data.image_size[1],
            image_rgba=data.image_rgba,
        )

    if data.kind != "mesh":
        return None

    if data.icon_camera_mat is not None and data.raw_submeshes:
        inv = _invert_rigid_mat4(data.icon_camera_mat)
        m00, m01, m02, m03 = inv[0]
        m10, m11, m12, m13 = inv[1]
        m20, m21, m22, m23 = inv[2]
        sqrt = math.sqrt

        prepared: list[PreparedSubMesh] = []
        min_x = min_y = min_z = float("inf")
        max_x = max_y = max_z = float("-inf")

        for sm in data.raw_submeshes:
            v = sm.vertices
            n = sm.normals
            if not v:
                continue
            count = len(v)
            cv = array("f", [0.0]) * count
            cn = array("f", [0.0]) * len(n)
            for i in range(0, count, 3):
                vx, vy, vz = v[i], v[i + 1], v[i + 2]
                px = m00 * vx + m01 * vy + m02 * vz + m03
                py = m10 * vx + m11 * vy + m12 * vz + m13
                pz = -(m20 * vx + m21 * vy + m22 * vz + m23)
                cv[i] = px
                cv[i + 1] = py
                cv[i + 2] = pz
                if px < min_x:
                    min_x = px
                if px > max_x:
                    max_x = px
                if py < min_y:
                    min_y = py
                if py > max_y:
                    max_y = py
                if pz < min_z:
                    min_z = pz
                if pz > max_z:
                    max_z = pz

                nx0, ny0, nz0 = n[i], n[i + 1], n[i + 2]
                nx = m00 * nx0 + m01 * ny0 + m02 * nz0
                ny = m10 * nx0 + m11 * ny0 + m12 * nz0
                nz = -(m20 * nx0 + m21 * ny0 + m22 * nz0)
                nlen = sqrt(nx * nx + ny * ny + nz * nz)
                if nlen > 1e-8:
                    inv_l = 1.0 / nlen
                    cn[i] = nx * inv_l
                    cn[i + 1] = ny * inv_l
                    cn[i + 2] = nz * inv_l
                else:
                    cn[i] = 0.0
                    cn[i + 1] = 1.0
                    cn[i + 2] = 0.0

            uv_bytes = array("f", sm.uvs).tobytes() if (sm.texture_rgba and sm.uvs) else b""
            prepared.append(
                PreparedSubMesh(
                    vertex_bytes=cv.tobytes(),
                    normal_bytes=cn.tobytes(),
                    uv_bytes=uv_bytes,
                    vertex_count=count // 3,
                    color=sm.color,
                    texture_rgba=sm.texture_rgba,
                    texture_size=sm.texture_size,
                )
            )

        if not prepared or not math.isfinite(min_x):
            return None

        size_x = max(1, data.size_x)
        size_y = max(1, data.size_y)
        scale = min(1.0, max_dim / float(max(size_x, size_y) * unit_px))
        w = max(64, int(round(size_x * unit_px * scale)))
        h = max(64, int(round(size_y * unit_px * scale)))
        aspect = w / float(h)

        cx = (min_x + max_x) * 0.5
        cy = (min_y + max_y) * 0.5
        span_x = max(max_x - min_x, 1e-4)
        span_y = max(max_y - min_y, 1e-4)
        pad = 1.08
        half_h = max(span_y * 0.5, (span_x * 0.5) / aspect) * pad
        half_w = half_h * aspect

        return PreparedIconRender(
            kind="mesh",
            width=w,
            height=h,
            submeshes=tuple(prepared),
            ortho=(cx - half_w, cx + half_w, cy - half_h, cy + half_h, -(max_z + 5.0), -(min_z - 5.0)),
            modelview_rot=None,
        )

    # Fallback 3/4 isometric framing (vehicles, objects, resources without Icon hook)
    source_meshes: tuple[SubMeshData, ...] = data.submeshes
    if not source_meshes:
        return None
    prepared_iso: list[PreparedSubMesh] = []
    for sm in source_meshes:
        if not sm.vertices:
            continue
        prepared_iso.append(
            PreparedSubMesh(
                vertex_bytes=array("f", sm.vertices).tobytes(),
                normal_bytes=array("f", sm.normals).tobytes(),
                uv_bytes=array("f", sm.uvs).tobytes() if (sm.texture_rgba and sm.uvs) else b"" ,
                vertex_count=len(sm.vertices) // 3,
                color=sm.color,
                texture_rgba=sm.texture_rgba,
                texture_size=sm.texture_size,
            )
        )
    if not prepared_iso:
        return None
    size = min(256, max_dim)
    return PreparedIconRender(
        kind="mesh",
        width=size,
        height=size,
        submeshes=tuple(prepared_iso),
        ortho=(-1.15, 1.15, -1.15, 1.15, -10.0, 10.0),
        modelview_rot=(24.0, 38.0),
    )


def _write_png_atomic(raw_rgba: bytes, width: int, height: int, dest_path: Path) -> bool:
    """Compress RGBA pixels and atomically write PNG to disk (safe on any thread)."""
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.stem}.{threading.get_ident()}.tmp.png")
    try:
        if PilImage is not None:
            pil_img = PilImage.frombytes("RGBA", (width, height), raw_rgba)
            pil_img.save(str(tmp_path), format="PNG", compress_level=1)
        else:
            qimg = QImage(raw_rgba, width, height, width * 4, QImage.Format.Format_RGBA8888)
            if not qimg.save(str(tmp_path), "PNG"):
                tmp_path.unlink(missing_ok=True)
                return False
        tmp_path.replace(dest_path)
        return True
    except Exception:  # noqa: BLE001
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _qimage_to_rgba_bytes(img: QImage) -> tuple[bytes, int, int]:
    rgba_img = img if img.format() == QImage.Format.Format_RGBA8888 else img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgba_img.width(), rgba_img.height()
    bpl = rgba_img.bytesPerLine()
    ptr = rgba_img.constBits()
    raw = bytes(ptr[: bpl * h])
    if bpl == w * 4:
        return raw, w, h
    # Strip row padding if any
    row_bytes = w * 4
    packed = b"".join(raw[y * bpl : y * bpl + row_bytes] for y in range(h))
    return packed, w, h


class _AsyncPngSaver:
    """Dedicated background PNG compression & atomic disk writer so GUI thread never blocks on zlib."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[bytes, int, int, Path, Callable[[Path], None] | None] | None] = queue.Queue(maxsize=96)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="IconPngSaver", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break
            raw, w, h, dest, cb = item
            try:
                if _write_png_atomic(raw, w, h, dest) and cb is not None:
                    cb(dest)
            finally:
                self._queue.task_done()

    def submit(self, img: QImage, dest_path: Path, on_saved: Callable[[Path], None] | None = None) -> None:
        raw, w, h = _qimage_to_rgba_bytes(img)
        self._ensure_thread()
        try:
            self._queue.put_nowait((raw, w, h, Path(dest_path), on_saved))
        except queue.Full:
            # Back-pressure: wait briefly so we don't drop icons
            self._queue.put((raw, w, h, Path(dest_path), on_saved))

    def flush(self, timeout: float = 3.0) -> None:
        if self._thread is None or not self._thread.is_alive():
            return
        # Bounded wait via polling queue.unfinished_tasks
        import time

        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks > 0 and time.monotonic() < deadline:
            time.sleep(0.01)


class OffscreenIconRenderer:
    """Reusable GUI-thread offscreen OpenGL renderer with FBO cache, GPU texture cache & batch context reuse."""

    def __init__(self) -> None:
        self._ctx: QOpenGLContext | None = None
        self._surface: QOffscreenSurface | None = None
        self._fbo_cache: OrderedDict[tuple[int, int], QOpenGLFramebufferObject] = OrderedDict()
        self._max_fbos = 10
        # GPU texture LRU cache: id(rgba_bytes) -> (gl_tex_id, strong_ref_to_bytes)
        self._tex_cache: OrderedDict[int, tuple[int, bytes]] = OrderedDict()
        self._max_gpu_textures = 96
        self._state_initialized = False
        self._failed = False
        self._saver = _AsyncPngSaver()

    def is_available(self) -> bool:
        if not HAS_OFFSCREEN_GL or gl is None or self._failed:
            return False
        if QGuiApplication.instance() is None:
            return False
        if QGuiApplication.platformName() == "offscreen":
            return False
        return True

    def _ensure_context(self) -> bool:
        if not self.is_available():
            return False
        if self._ctx is not None and self._surface is not None:
            return True
        try:
            fmt = QSurfaceFormat()
            fmt.setDepthBufferSize(24)
            fmt.setAlphaBufferSize(8)
            fmt.setSamples(4)
            ctx = QOpenGLContext()
            ctx.setFormat(fmt)
            if not ctx.create():
                self._failed = True
                return False
            surface = QOffscreenSurface()
            surface.setFormat(ctx.format())
            surface.create()
            if not surface.isValid():
                self._failed = True
                return False
            self._ctx = ctx
            self._surface = surface
            return True
        except Exception:  # noqa: BLE001
            self._failed = True
            return False

    def _get_fbo(self, w: int, h: int) -> QOpenGLFramebufferObject | None:
        assert QOpenGLFramebufferObject is not None and QOpenGLFramebufferObjectFormat is not None
        key = (w, h)
        cached = self._fbo_cache.get(key)
        if cached is not None and cached.isValid():
            self._fbo_cache.move_to_end(key)
            return cached
        fbo_fmt = QOpenGLFramebufferObjectFormat()
        fbo_fmt.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
        fbo_fmt.setSamples(4)
        fbo = QOpenGLFramebufferObject(w, h, fbo_fmt)
        if not fbo.isValid():
            fbo_fmt.setSamples(0)
            fbo = QOpenGLFramebufferObject(w, h, fbo_fmt)
        if not fbo.isValid():
            return None
        self._fbo_cache[key] = fbo
        self._fbo_cache.move_to_end(key)
        while len(self._fbo_cache) > self._max_fbos:
            _old_key, _old_fbo = self._fbo_cache.popitem(last=False)
        return fbo

    def _init_static_gl_state(self) -> None:
        assert gl is not None
        gl.glClearColor(0.0, 0.0, 0.0, 0.0)
        gl.glDisable(gl.GL_BLEND)
        gl.glEnable(gl.GL_DEPTH_TEST)
        gl.glDepthFunc(gl.GL_LEQUAL)
        gl.glEnable(gl.GL_NORMALIZE)
        gl.glEnable(gl.GL_LIGHTING)
        gl.glEnable(gl.GL_LIGHT0)
        gl.glEnable(gl.GL_LIGHT1)
        gl.glEnable(gl.GL_COLOR_MATERIAL)
        gl.glColorMaterial(gl.GL_FRONT_AND_BACK, gl.GL_AMBIENT_AND_DIFFUSE)
        gl.glLightModeli(gl.GL_LIGHT_MODEL_TWO_SIDE, gl.GL_TRUE)
        gl.glLightModelfv(gl.GL_LIGHT_MODEL_AMBIENT, (ctypes.c_float * 4)(0.42, 0.42, 0.44, 1.0))
        gl.glLightfv(gl.GL_LIGHT0, gl.GL_AMBIENT, (ctypes.c_float * 4)(0.0, 0.0, 0.0, 1.0))
        gl.glLightfv(gl.GL_LIGHT0, gl.GL_DIFFUSE, (ctypes.c_float * 4)(0.64, 0.64, 0.62, 1.0))
        gl.glLightfv(gl.GL_LIGHT0, gl.GL_SPECULAR, (ctypes.c_float * 4)(0.05, 0.05, 0.05, 1.0))
        gl.glLightfv(gl.GL_LIGHT1, gl.GL_AMBIENT, (ctypes.c_float * 4)(0.0, 0.0, 0.0, 1.0))
        gl.glLightfv(gl.GL_LIGHT1, gl.GL_DIFFUSE, (ctypes.c_float * 4)(0.22, 0.24, 0.28, 1.0))
        gl.glLightfv(gl.GL_LIGHT1, gl.GL_SPECULAR, (ctypes.c_float * 4)(0.0, 0.0, 0.0, 1.0))
        gl.glShadeModel(gl.GL_SMOOTH)
        self._state_initialized = True

    def _get_or_upload_texture(self, rgba: bytes, size: tuple[int, int]) -> int:
        assert gl is not None
        key = id(rgba)
        hit = self._tex_cache.get(key)
        if hit is not None and hit[1] is rgba:
            self._tex_cache.move_to_end(key)
            return hit[0]

        tex_id = int(gl.glGenTextures(1))
        gl.glBindTexture(gl.GL_TEXTURE_2D, tex_id)
        gl.glPixelStorei(gl.GL_UNPACK_ALIGNMENT, 1)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MIN_FILTER, gl.GL_LINEAR)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MAG_FILTER, gl.GL_NEAREST)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_S, gl.GL_REPEAT)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_T, gl.GL_REPEAT)
        # CRITICAL: internalFormat=GL_RGB strips Unity's Smoothness/Paintable-Mask alpha channel
        # so opaque vehicle bodies never write alpha=0 into the transparent PNG framebuffer!
        gl.glTexImage2D(
            gl.GL_TEXTURE_2D,
            0,
            gl.GL_RGB,
            size[0],
            size[1],
            0,
            gl.GL_RGBA,
            gl.GL_UNSIGNED_BYTE,
            rgba,
        )
        self._tex_cache[key] = (tex_id, rgba)
        self._tex_cache.move_to_end(key)
        while len(self._tex_cache) > self._max_gpu_textures:
            _old_k, (old_tid, _old_ref) = self._tex_cache.popitem(last=False)
            try:
                gl.glDeleteTextures([old_tid])
            except Exception:  # noqa: BLE001
                pass
        return tex_id

    def render_prepared_batch(self, items: list[PreparedIconRender]) -> list[QImage | None]:
        """Render a batch of PreparedIconRenders under ONE makeCurrent() context switch."""
        if not items:
            return []
        results: list[QImage | None] = [None] * len(items)
        mesh_indices: list[int] = []
        for idx, prepared in enumerate(items):
            if prepared.kind == "texture" and prepared.image_rgba and prepared.width > 0 and prepared.height > 0:
                results[idx] = QImage(
                    prepared.image_rgba,
                    prepared.width,
                    prepared.height,
                    prepared.width * 4,
                    QImage.Format.Format_RGBA8888,
                ).copy()
            elif prepared.kind == "mesh" and prepared.submeshes:
                mesh_indices.append(idx)

        if not mesh_indices or not self._ensure_context():
            return results
        assert self._ctx is not None and self._surface is not None and gl is not None

        prev_ctx = QOpenGLContext.currentContext()
        prev_surface = prev_ctx.surface() if prev_ctx is not None else None
        if not self._ctx.makeCurrent(self._surface):
            return results
        try:
            if not self._state_initialized:
                self._init_static_gl_state()
            for idx in mesh_indices:
                try:
                    results[idx] = self._draw_prepared_fbo(items[idx])
                except Exception:  # noqa: BLE001
                    results[idx] = None
            return results
        finally:
            self._ctx.doneCurrent()
            if prev_ctx is not None and prev_surface is not None:
                try:
                    prev_ctx.makeCurrent(prev_surface)
                except Exception:  # noqa: BLE001
                    pass

    def render_prepared(self, prepared: PreparedIconRender) -> QImage | None:
        """Render a pre-packed PreparedIconRender on the GUI thread (~1-2 ms)."""
        res = self.render_prepared_batch([prepared])
        return res[0] if res else None

    def _draw_prepared_fbo(self, prepared: PreparedIconRender) -> QImage | None:
        assert gl is not None
        fbo = self._get_fbo(prepared.width, prepared.height)
        if fbo is None:
            return None

        fbo.bind()
        try:
            gl.glViewport(0, 0, prepared.width, prepared.height)
            gl.glClear(gl.GL_COLOR_BUFFER_BIT | gl.GL_DEPTH_BUFFER_BIT)

            gl.glMatrixMode(gl.GL_PROJECTION)
            gl.glLoadIdentity()
            gl.glOrtho(*prepared.ortho)

            gl.glMatrixMode(gl.GL_MODELVIEW)
            gl.glLoadIdentity()
            gl.glLightfv(gl.GL_LIGHT0, gl.GL_POSITION, (ctypes.c_float * 4)(1.5, 2.5, 3.5, 0.0))
            gl.glLightfv(gl.GL_LIGHT1, gl.GL_POSITION, (ctypes.c_float * 4)(-2.5, -1.2, -1.5, 0.0))
            if prepared.modelview_rot is not None:
                gl.glRotatef(prepared.modelview_rot[0], 1.0, 0.0, 0.0)
                gl.glRotatef(prepared.modelview_rot[1], 0.0, 1.0, 0.0)

            gl.glEnableClientState(gl.GL_VERTEX_ARRAY)
            gl.glEnableClientState(gl.GL_NORMAL_ARRAY)

            for sm in prepared.submeshes:
                if sm.vertex_count <= 0:
                    continue
                r, g, b, _a = sm.color
                if sm.texture_rgba and sm.texture_size[0] > 0 and sm.texture_size[1] > 0 and sm.uv_bytes:
                    tex_id = self._get_or_upload_texture(sm.texture_rgba, sm.texture_size)
                    gl.glBindTexture(gl.GL_TEXTURE_2D, tex_id)
                    gl.glEnable(gl.GL_TEXTURE_2D)
                    gl.glEnableClientState(gl.GL_TEXTURE_COORD_ARRAY)
                    gl.glTexCoordPointer(2, gl.GL_FLOAT, 0, sm.uv_bytes)
                else:
                    gl.glDisable(gl.GL_TEXTURE_2D)
                    gl.glDisableClientState(gl.GL_TEXTURE_COORD_ARRAY)

                # Always render opaque 3D geometry with alpha=1.0 so FBO destination alpha is solid
                gl.glColor4f(r, g, b, 1.0)
                gl.glVertexPointer(3, gl.GL_FLOAT, 0, sm.vertex_bytes)
                gl.glNormalPointer(gl.GL_FLOAT, 0, sm.normal_bytes)
                gl.glDrawArrays(gl.GL_TRIANGLES, 0, sm.vertex_count)
                gl.glDisableClientState(gl.GL_TEXTURE_COORD_ARRAY)
                gl.glDisable(gl.GL_TEXTURE_2D)

            gl.glDisableClientState(gl.GL_NORMAL_ARRAY)
            gl.glDisableClientState(gl.GL_VERTEX_ARRAY)
            return fbo.toImage()
        finally:
            fbo.release()

    def queue_save(self, img: QImage, dest_path: Path, *, on_saved: Callable[[Path], None] | None = None) -> None:
        self._saver.submit(img, dest_path, on_saved=on_saved)

    def render_image(self, data: AssetPreviewData, *, unit_px: int = 128, max_dim: int = 384) -> QImage | None:
        """Render an AssetPreviewData into a transparent RGBA QImage (must be called on GUI thread)."""
        prepared = prepare_icon_render(data, unit_px=unit_px, max_dim=max_dim)
        if prepared is None:
            return None
        return self.render_prepared(prepared)

    def render_prepared_and_queue_save(
        self,
        prepared: PreparedIconRender,
        dest_path: Path,
        *,
        on_saved: Callable[[Path], None] | None = None,
    ) -> QImage | None:
        """Render on GUI thread (~1-3ms), immediately return QImage for instant UI display, and save PNG asynchronously."""
        img = self.render_prepared(prepared)
        if img is None or img.isNull():
            return None
        self._saver.submit(img, dest_path, on_saved=on_saved)
        return img

    def render_and_save(self, data: AssetPreviewData, dest_path: Path) -> Path | None:
        """Synchronously render data to transparent PNG and save atomically to dest_path."""
        img = self.render_image(data)
        if img is None or img.isNull():
            return None
        raw, w, h = _qimage_to_rgba_bytes(img)
        return Path(dest_path) if _write_png_atomic(raw, w, h, Path(dest_path)) else None

    def flush_saves(self, timeout: float = 3.0) -> None:
        self._saver.flush(timeout=timeout)


_SHARED_RENDERER: OffscreenIconRenderer | None = None


def get_shared_icon_renderer() -> OffscreenIconRenderer:
    global _SHARED_RENDERER
    if _SHARED_RENDERER is None:
        _SHARED_RENDERER = OffscreenIconRenderer()
    return _SHARED_RENDERER
