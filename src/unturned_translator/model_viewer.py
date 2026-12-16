"""Hardware-accelerated OpenGL 3D asset preview widget with safe 2D/headless fallback."""

from __future__ import annotations

import ctypes
import math

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .core.unity_assets import AssetPreviewData
from .ui_style import get_active_theme, make_button

try:
    from PySide6.QtOpenGLWidgets import QOpenGLWidget
    from OpenGL import GL as gl  # type: ignore

    HAS_OPENGL = True
except Exception:  # noqa: BLE001
    QOpenGLWidget = QWidget  # type: ignore
    gl = None  # type: ignore
    HAS_OPENGL = False


class _PreparedSubMesh:
    __slots__ = ("v_arr", "n_arr", "uv_arr", "vert_count", "color", "tex_rgba", "tex_size", "tex_id")

    def __init__(self, sm) -> None:
        n_v = len(sm.vertices)
        self.vert_count = n_v // 3
        self.v_arr = (ctypes.c_float * n_v)(*sm.vertices)
        self.n_arr = (ctypes.c_float * len(sm.normals))(*sm.normals)
        self.uv_arr = (ctypes.c_float * len(sm.uvs))(*sm.uvs)
        self.color = sm.color
        self.tex_rgba = sm.texture_rgba
        self.tex_size = sm.texture_size
        self.tex_id: int = 0


class _OpenGLCanvas(QOpenGLWidget):  # type: ignore[misc]
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._yaw = 38.0
        self._pitch = 22.0
        self._distance = 2.75
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._last_pos: QPointF | None = None
        self._drag_mode: str = ""
        self._prepared: list[_PreparedSubMesh] = []
        self._textures_dirty = False
        self._gl_ready = False

        self._spin_timer = QTimer(self)
        self._spin_timer.setInterval(30)
        self._spin_timer.timeout.connect(self._on_spin_tick)

    def set_auto_rotate(self, enabled: bool) -> None:
        if enabled and self._prepared:
            self._spin_timer.start()
        else:
            self._spin_timer.stop()

    def reset_camera(self) -> None:
        self._yaw = 38.0
        self._pitch = 22.0
        self._distance = 2.75
        self._pan_x = 0.0
        self._pan_y = 0.0
        self.update()

    def set_mesh_data(self, data: AssetPreviewData | None, *, auto_rotate: bool = True) -> None:
        self._release_textures()
        self._prepared = [_PreparedSubMesh(sm) for sm in data.submeshes] if data and data.kind == "mesh" else []
        self._textures_dirty = True
        self.reset_camera()
        self.set_auto_rotate(auto_rotate)

    def _on_spin_tick(self) -> None:
        if self._drag_mode:
            return
        self._yaw = (self._yaw + 0.9) % 360.0
        self.update()

    def _release_textures(self) -> None:
        if not (HAS_OPENGL and gl is not None and self._gl_ready):
            return
        tex_ids = [m.tex_id for m in self._prepared if m.tex_id]
        if not tex_ids:
            return
        try:
            self.makeCurrent()
            gl.glDeleteTextures(tex_ids)
            for m in self._prepared:
                m.tex_id = 0
            self.doneCurrent()
        except Exception:  # noqa: BLE001
            pass

    def _upload_textures_if_needed(self) -> None:
        if not self._textures_dirty or not (HAS_OPENGL and gl is not None):
            return
        self._textures_dirty = False
        for mesh in self._prepared:
            if not mesh.tex_rgba or mesh.tex_size[0] <= 0 or mesh.tex_size[1] <= 0:
                continue
            try:
                tex_id = int(gl.glGenTextures(1))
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
                    mesh.tex_size[0],
                    mesh.tex_size[1],
                    0,
                    gl.GL_RGBA,
                    gl.GL_UNSIGNED_BYTE,
                    mesh.tex_rgba,
                )
                gl.glBindTexture(gl.GL_TEXTURE_2D, 0)
                mesh.tex_id = tex_id
            except Exception:  # noqa: BLE001
                mesh.tex_id = 0

    def initializeGL(self) -> None:
        if not (HAS_OPENGL and gl is not None):
            return
        try:
            self._gl_ready = True
            gl.glEnable(gl.GL_DEPTH_TEST)
            gl.glDepthFunc(gl.GL_LEQUAL)
            gl.glEnable(gl.GL_NORMALIZE)
            gl.glEnable(gl.GL_LIGHTING)
            gl.glEnable(gl.GL_LIGHT0)
            gl.glEnable(gl.GL_LIGHT1)
            gl.glEnable(gl.GL_COLOR_MATERIAL)
            gl.glColorMaterial(gl.GL_FRONT_AND_BACK, gl.GL_AMBIENT_AND_DIFFUSE)
            gl.glLightModelfv(gl.GL_LIGHT_MODEL_AMBIENT, (ctypes.c_float * 4)(0.38, 0.40, 0.44, 1.0))
            gl.glLightfv(gl.GL_LIGHT0, gl.GL_DIFFUSE, (ctypes.c_float * 4)(0.95, 0.94, 0.90, 1.0))
            gl.glLightfv(gl.GL_LIGHT0, gl.GL_SPECULAR, (ctypes.c_float * 4)(0.25, 0.25, 0.25, 1.0))
            gl.glLightfv(gl.GL_LIGHT1, gl.GL_DIFFUSE, (ctypes.c_float * 4)(0.42, 0.48, 0.58, 1.0))
            gl.glShadeModel(gl.GL_SMOOTH)
        except Exception:  # noqa: BLE001
            self._gl_ready = False

    def resizeGL(self, w: int, h: int) -> None:
        if not (HAS_OPENGL and gl is not None and self._gl_ready):
            return
        h = max(h, 1)
        dpr = max(1.0, float(self.devicePixelRatioF()))
        gl.glViewport(0, 0, int(w * dpr), int(h * dpr))
        gl.glMatrixMode(gl.GL_PROJECTION)
        gl.glLoadIdentity()
        aspect = w / float(h)
        fov_rad = math.radians(40.0)
        near = 0.05
        far = 50.0
        top = near * math.tan(fov_rad * 0.5)
        right = top * aspect
        gl.glFrustum(-right, right, -top, top, near, far)
        gl.glMatrixMode(gl.GL_MODELVIEW)

    def paintGL(self) -> None:
        if not (HAS_OPENGL and gl is not None and self._gl_ready):
            return
        is_dark = get_active_theme().mode == "dark"
        if is_dark:
            gl.glClearColor(0.08, 0.12, 0.19, 1.0)
        else:
            gl.glClearColor(0.92, 0.94, 0.97, 1.0)
        gl.glClear(gl.GL_COLOR_BUFFER_BIT | gl.GL_DEPTH_BUFFER_BIT)

        if not self._prepared:
            return

        self._upload_textures_if_needed()

        gl.glMatrixMode(gl.GL_MODELVIEW)
        gl.glLoadIdentity()
        gl.glLightfv(gl.GL_LIGHT0, gl.GL_POSITION, (ctypes.c_float * 4)(2.5, 4.0, 3.5, 0.0))
        gl.glLightfv(gl.GL_LIGHT1, gl.GL_POSITION, (ctypes.c_float * 4)(-3.0, -1.5, -2.5, 0.0))

        gl.glTranslatef(self._pan_x, self._pan_y, -self._distance)
        gl.glRotatef(self._pitch, 1.0, 0.0, 0.0)
        gl.glRotatef(self._yaw, 0.0, 1.0, 0.0)

        gl.glEnableClientState(gl.GL_VERTEX_ARRAY)
        gl.glEnableClientState(gl.GL_NORMAL_ARRAY)

        for mesh in self._prepared:
            r, g, b, a = mesh.color
            if mesh.tex_id:
                gl.glEnable(gl.GL_TEXTURE_2D)
                gl.glBindTexture(gl.GL_TEXTURE_2D, mesh.tex_id)
                gl.glEnableClientState(gl.GL_TEXTURE_COORD_ARRAY)
                gl.glTexCoordPointer(2, gl.GL_FLOAT, 0, mesh.uv_arr)
                gl.glColor4f(r, g, b, a)
            else:
                gl.glDisable(gl.GL_TEXTURE_2D)
                gl.glDisableClientState(gl.GL_TEXTURE_COORD_ARRAY)
                gl.glColor4f(r, g, b, a)

            gl.glVertexPointer(3, gl.GL_FLOAT, 0, mesh.v_arr)
            gl.glNormalPointer(gl.GL_FLOAT, 0, mesh.n_arr)
            gl.glDrawArrays(gl.GL_TRIANGLES, 0, mesh.vert_count)

        gl.glDisableClientState(gl.GL_TEXTURE_COORD_ARRAY)
        gl.glDisableClientState(gl.GL_NORMAL_ARRAY)
        gl.glDisableClientState(gl.GL_VERTEX_ARRAY)
        gl.glDisable(gl.GL_TEXTURE_2D)

    def mousePressEvent(self, event) -> None:
        self._last_pos = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_mode = "orbit"
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            self._drag_mode = "pan"
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._last_pos is None or not self._drag_mode:
            return
        pos = event.position()
        dx = pos.x() - self._last_pos.x()
        dy = pos.y() - self._last_pos.y()
        self._last_pos = pos
        if self._drag_mode == "orbit":
            self._yaw = (self._yaw + dx * 0.65) % 360.0
            self._pitch = max(-89.0, min(89.0, self._pitch + dy * 0.65))
        elif self._drag_mode == "pan":
            factor = self._distance * 0.0022
            self._pan_x += dx * factor
            self._pan_y -= dy * factor
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._drag_mode = ""
        self._last_pos = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        self.reset_camera()
        event.accept()

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        factor = 0.88 if delta > 0 else 1.14
        self._distance = max(0.65, min(12.0, self._distance * factor))
        self.update()
        event.accept()

    def closeEvent(self, event) -> None:
        self._spin_timer.stop()
        self._release_textures()
        super().closeEvent(event)


class Model3DPreviewPanel(QWidget):
    """Complete 3D/Texture asset preview panel with turntable toggle, camera reset, and safe fallback."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._data: AssetPreviewData | None = None

        self.stack = QStackedWidget()
        self.status_label = QLabel("未加载 3D 资产")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("mutedHint")

        self.texture_label = QLabel()
        self.texture_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.texture_label.setMinimumHeight(160)
        self._texture_pixmap = QPixmap()

        from PySide6.QtGui import QGuiApplication

        use_gl = HAS_OPENGL and QGuiApplication.platformName() != "offscreen"
        self.canvas: _OpenGLCanvas | None = _OpenGLCanvas(self) if use_gl else None
        self.stack.addWidget(self.status_label)  # index 0
        self.stack.addWidget(self.texture_label)  # index 1
        if self.canvas is not None:
            self.stack.addWidget(self.canvas)  # index 2

        self.info_label = QLabel("拖拽左键旋转｜右键平移｜滚轮缩放")
        self.info_label.setObjectName("mutedHint")
        self.info_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.info_label.setWordWrap(True)

        ctrl_row = QHBoxLayout()
        ctrl_row.setContentsMargins(0, 0, 0, 0)
        ctrl_row.setSpacing(6)
        self.auto_rotate_check = QCheckBox("旋转")
        self.auto_rotate_check.setChecked(True)
        self.auto_rotate_check.toggled.connect(self._on_auto_rotate_toggled)
        self.reset_btn = make_button("重置视角", self._reset_camera, variant="subtle")
        ctrl_row.addWidget(self.auto_rotate_check)
        ctrl_row.addStretch(1)
        ctrl_row.addWidget(self.reset_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.info_label)
        layout.addLayout(ctrl_row)
        self._set_controls_visible(False)

    def _set_controls_visible(self, visible: bool) -> None:
        self.auto_rotate_check.setHidden(not visible)
        self.reset_btn.setHidden(not visible)

    def _on_auto_rotate_toggled(self, checked: bool) -> None:
        if self.canvas is not None:
            self.canvas.set_auto_rotate(checked)

    def _reset_camera(self) -> None:
        if self.canvas is not None:
            self.canvas.reset_camera()

    def show_loading(self, message: str = "正在后台解析 3D 资产包…") -> None:
        if self.canvas is not None:
            self.canvas.set_auto_rotate(False)
        self.status_label.setText(message)
        self.stack.setCurrentIndex(0)
        self.info_label.setText("首次读取大型 .masterbundle 需数秒，随后自动缓存")
        self._set_controls_visible(False)

    def show_message(self, message: str) -> None:
        self._data = None
        if self.canvas is not None:
            self.canvas.set_mesh_data(None, auto_rotate=False)
        self.status_label.setText(message)
        self.stack.setCurrentIndex(0)
        self.info_label.setText("")
        self._set_controls_visible(False)

    def set_asset(self, data: AssetPreviewData | None) -> None:
        self._data = data
        if data is None:
            self.show_message("未在资产包中找到对应 3D 模型或贴图")
            return

        if data.kind == "texture" and data.image_rgba and data.image_size[0] > 0:
            w, h = data.image_size
            img = QImage(data.image_rgba, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
            self._texture_pixmap = QPixmap.fromImage(img)
            self._fit_texture()
            self.stack.setCurrentIndex(1)
            self.info_label.setText(f"{data.asset_label} ({w}×{h})｜来自 {data.bundle_name}")
            self._set_controls_visible(False)
            return

        if data.kind == "mesh" and data.submeshes:
            if self.canvas is not None:
                self.canvas.set_mesh_data(data, auto_rotate=self.auto_rotate_check.isChecked())
                self.stack.setCurrentIndex(2)
                tex_cnt = sum(1 for s in data.submeshes if s.texture_rgba)
                tex_tag = "含贴图" if tex_cnt else "纯色材质"
                att_tag = (
                    f" · 已自动装配 {', '.join(data.assembled_attachments)}"
                    if data.assembled_attachments
                    else ""
                )
                self.info_label.setText(
                    f"{data.asset_label} · {data.total_triangles} 面 ({tex_tag}{att_tag})\n左键旋转 · 右键平移 · 滚轮缩放"
                )
                self._set_controls_visible(True)
            else:
                self.show_message(f"已解析 {data.asset_label}（{data.total_triangles} 面），但当前环境未启用 OpenGL。")
            return

        self.show_message("资产无可预览几何体")

    def refresh_theme(self) -> None:
        if self.canvas is not None:
            self.canvas.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_texture()

    def _fit_texture(self) -> None:
        if self._texture_pixmap.isNull():
            return
        size = self.texture_label.size()
        if size.width() > 8 and size.height() > 8:
            self.texture_label.setPixmap(
                self._texture_pixmap.scaled(
                    size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
            )
