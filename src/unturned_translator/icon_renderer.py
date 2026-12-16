"""Offscreen OpenGL 2D orthographic icon renderer & categorized PNG saver."""

from __future__ import annotations

import ctypes
import math
from pathlib import Path

from PySide6.QtGui import QGuiApplication, QImage

from .core.unity_assets import (
    AssetPreviewData,
    SubMeshData,
    _transform_dir,
    _transform_point,
)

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


class OffscreenIconRenderer:
    """Reusable GUI-thread offscreen OpenGL renderer for Unturned 2D transparent PNG icons."""

    def __init__(self) -> None:
        self._ctx: QOpenGLContext | None = None
        self._surface: QOffscreenSurface | None = None
        self._failed = False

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

    def render_image(self, data: AssetPreviewData, *, unit_px: int = 128, max_dim: int = 512) -> QImage | None:
        """Render an AssetPreviewData into a transparent RGBA QImage (must be called on GUI thread)."""
        if data.kind == "texture" and data.image_rgba and data.image_size[0] > 0 and data.image_size[1] > 0:
            w, h = data.image_size
            return QImage(data.image_rgba, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()

        if data.kind != "mesh":
            return None

        source_meshes: tuple[SubMeshData, ...] = data.raw_submeshes or data.submeshes
        if not source_meshes:
            return None

        if not self._ensure_context():
            return None
        assert self._ctx is not None and self._surface is not None and gl is not None

        prev_ctx = QOpenGLContext.currentContext()
        prev_surface = prev_ctx.surface() if prev_ctx is not None else None

        if not self._ctx.makeCurrent(self._surface):
            return None

        try:
            if data.icon_camera_mat is not None and data.raw_submeshes:
                return self._render_with_icon_camera(
                    data.raw_submeshes,
                    data.icon_camera_mat,
                    size_x=max(1, data.size_x),
                    size_y=max(1, data.size_y),
                    unit_px=unit_px,
                    max_dim=max_dim,
                )
            return self._render_fallback_isometric(data.submeshes, size=min(256, max_dim))
        except Exception:  # noqa: BLE001
            return None
        finally:
            self._ctx.doneCurrent()
            if prev_ctx is not None and prev_surface is not None:
                try:
                    prev_ctx.makeCurrent(prev_surface)
                except Exception:  # noqa: BLE001
                    pass

    def _render_with_icon_camera(
        self,
        submeshes: tuple[SubMeshData, ...],
        icon_mat: tuple[tuple[float, ...], ...],
        *,
        size_x: int,
        size_y: int,
        unit_px: int,
        max_dim: int,
    ) -> QImage | None:
        inv = _invert_rigid_mat4(icon_mat)
        cam_meshes: list[tuple[SubMeshData, list[float], list[float]]] = []
        min_x = min_y = min_z = float("inf")
        max_x = max_y = max_z = float("-inf")

        for sm in submeshes:
            v = sm.vertices
            n = sm.normals
            cv = [0.0] * len(v)
            cn = [0.0] * len(n)
            for i in range(0, len(v), 3):
                px, py, pz = _transform_point(inv, v[i], v[i + 1], v[i + 2])
                nx, ny, nz = _transform_dir(inv, n[i], n[i + 1], n[i + 2])
                cv[i], cv[i + 1], cv[i + 2] = px, py, -pz
                cn[i], cn[i + 1], cn[i + 2] = nx, ny, -nz
                if px < min_x:
                    min_x = px
                if px > max_x:
                    max_x = px
                if py < min_y:
                    min_y = py
                if py > max_y:
                    max_y = py
                if -pz < min_z:
                    min_z = -pz
                if -pz > max_z:
                    max_z = -pz
            cam_meshes.append((sm, cv, cn))

        if not cam_meshes or not math.isfinite(min_x):
            return None

        # Preserve exact Size_X : Size_Y aspect ratio capped within max_dim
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

        return self._draw_fbo(
            cam_meshes,
            w,
            h,
            ortho=(cx - half_w, cx + half_w, cy - half_h, cy + half_h, -(max_z + 5.0), -(min_z - 5.0)),
            modelview_rot=None,
        )

    def _render_fallback_isometric(self, submeshes: tuple[SubMeshData, ...], *, size: int = 256) -> QImage | None:
        if not submeshes:
            return None
        cam_meshes = [(sm, list(sm.vertices), list(sm.normals)) for sm in submeshes]
        return self._draw_fbo(
            cam_meshes,
            size,
            size,
            ortho=(-1.15, 1.15, -1.15, 1.15, -10.0, 10.0),
            modelview_rot=(24.0, 38.0),
        )

    def _draw_fbo(
        self,
        cam_meshes: list[tuple[SubMeshData, list[float], list[float]]],
        w: int,
        h: int,
        *,
        ortho: tuple[float, float, float, float, float, float],
        modelview_rot: tuple[float, float] | None,
    ) -> QImage | None:
        assert gl is not None and QOpenGLFramebufferObject is not None and QOpenGLFramebufferObjectFormat is not None
        fbo_fmt = QOpenGLFramebufferObjectFormat()
        fbo_fmt.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
        fbo_fmt.setSamples(4)
        fbo = QOpenGLFramebufferObject(w, h, fbo_fmt)
        if not fbo.isValid():
            fbo_fmt.setSamples(0)
            fbo = QOpenGLFramebufferObject(w, h, fbo_fmt)
        if not fbo.isValid():
            return None

        fbo.bind()
        tex_ids: list[int] = []
        try:
            gl.glViewport(0, 0, w, h)
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
            gl.glClear(gl.GL_COLOR_BUFFER_BIT | gl.GL_DEPTH_BUFFER_BIT)
            gl.glEnable(gl.GL_DEPTH_TEST)
            gl.glDepthFunc(gl.GL_LEQUAL)
            gl.glEnable(gl.GL_NORMALIZE)
            gl.glEnable(gl.GL_LIGHTING)
            gl.glEnable(gl.GL_LIGHT0)
            gl.glEnable(gl.GL_LIGHT1)
            gl.glEnable(gl.GL_COLOR_MATERIAL)
            gl.glColorMaterial(gl.GL_FRONT_AND_BACK, gl.GL_AMBIENT_AND_DIFFUSE)
            gl.glLightModelfv(gl.GL_LIGHT_MODEL_AMBIENT, (ctypes.c_float * 4)(0.58, 0.58, 0.60, 1.0))
            gl.glLightfv(gl.GL_LIGHT0, gl.GL_DIFFUSE, (ctypes.c_float * 4)(0.72, 0.72, 0.70, 1.0))
            gl.glLightfv(gl.GL_LIGHT1, gl.GL_DIFFUSE, (ctypes.c_float * 4)(0.30, 0.32, 0.35, 1.0))
            gl.glShadeModel(gl.GL_SMOOTH)

            gl.glMatrixMode(gl.GL_PROJECTION)
            gl.glLoadIdentity()
            gl.glOrtho(*ortho)

            gl.glMatrixMode(gl.GL_MODELVIEW)
            gl.glLoadIdentity()
            gl.glLightfv(gl.GL_LIGHT0, gl.GL_POSITION, (ctypes.c_float * 4)(1.5, 2.5, 4.0, 0.0))
            gl.glLightfv(gl.GL_LIGHT1, gl.GL_POSITION, (ctypes.c_float * 4)(-2.0, -1.0, 2.0, 0.0))
            if modelview_rot is not None:
                gl.glRotatef(modelview_rot[0], 1.0, 0.0, 0.0)
                gl.glRotatef(modelview_rot[1], 0.0, 1.0, 0.0)

            gl.glEnableClientState(gl.GL_VERTEX_ARRAY)
            gl.glEnableClientState(gl.GL_NORMAL_ARRAY)

            for sm, cv, cn in cam_meshes:
                if not cv:
                    continue
                v_arr = (ctypes.c_float * len(cv))(*cv)
                n_arr = (ctypes.c_float * len(cn))(*cn)
                r, g, b, a = sm.color
                if sm.texture_rgba and sm.texture_size[0] > 0 and sm.texture_size[1] > 0:
                    tex_id = int(gl.glGenTextures(1))
                    tex_ids.append(tex_id)
                    gl.glBindTexture(gl.GL_TEXTURE_2D, tex_id)
                    gl.glPixelStorei(gl.GL_UNPACK_ALIGNMENT, 1)
                    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MIN_FILTER, gl.GL_LINEAR)
                    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MAG_FILTER, gl.GL_NEAREST)
                    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_S, gl.GL_REPEAT)
                    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_T, gl.GL_REPEAT)
                    gl.glTexImage2D(
                        gl.GL_TEXTURE_2D,
                        0,
                        gl.GL_RGBA,
                        sm.texture_size[0],
                        sm.texture_size[1],
                        0,
                        gl.GL_RGBA,
                        gl.GL_UNSIGNED_BYTE,
                        sm.texture_rgba,
                    )
                    gl.glEnable(gl.GL_TEXTURE_2D)
                    gl.glEnableClientState(gl.GL_TEXTURE_COORD_ARRAY)
                    uv_arr = (ctypes.c_float * len(sm.uvs))(*sm.uvs)
                    gl.glTexCoordPointer(2, gl.GL_FLOAT, 0, uv_arr)
                else:
                    gl.glDisable(gl.GL_TEXTURE_2D)
                    gl.glDisableClientState(gl.GL_TEXTURE_COORD_ARRAY)

                gl.glColor4f(r, g, b, a)
                gl.glVertexPointer(3, gl.GL_FLOAT, 0, v_arr)
                gl.glNormalPointer(gl.GL_FLOAT, 0, n_arr)
                gl.glDrawArrays(gl.GL_TRIANGLES, 0, len(cv) // 3)
                gl.glDisableClientState(gl.GL_TEXTURE_COORD_ARRAY)
                gl.glDisable(gl.GL_TEXTURE_2D)

            gl.glDisableClientState(gl.GL_NORMAL_ARRAY)
            gl.glDisableClientState(gl.GL_VERTEX_ARRAY)
            return fbo.toImage()
        finally:
            if tex_ids:
                try:
                    gl.glDeleteTextures(tex_ids)
                except Exception:  # noqa: BLE001
                    pass
            fbo.release()

    def render_and_save(self, data: AssetPreviewData, dest_path: Path) -> Path | None:
        """Render data to transparent PNG and save atomically to dest_path."""
        img = self.render_image(data)
        if img is None or img.isNull():
            return None
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_suffix(".tmp.png")
        if not img.save(str(tmp_path), "PNG"):
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        tmp_path.replace(dest_path)
        return dest_path


_SHARED_RENDERER: OffscreenIconRenderer | None = None


def get_shared_icon_renderer() -> OffscreenIconRenderer:
    global _SHARED_RENDERER
    if _SHARED_RENDERER is None:
        _SHARED_RENDERER = OffscreenIconRenderer()
    return _SHARED_RENDERER
