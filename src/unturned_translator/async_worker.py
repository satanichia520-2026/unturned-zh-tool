"""Reusable background task runner (daemon thread + Qt queued signals) and inline loading bar."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget
from qfluentwidgets import IndeterminateProgressBar, ProgressBar, TransparentPushButton

from .core import OperationCancelled
from .core.diagnostics import log_error, set_last_background_traceback


class BackgroundTaskRunner(QObject):
    """Manages one active background task at a time with re-entrancy protection and cancellation."""

    _sig_progress = Signal(int, int, int, str)
    _sig_finished = Signal(int, object)
    _sig_failed = Signal(int, str)
    _sig_cancelled = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._cancel_event: threading.Event | None = None
        self._running = False
        self._seq = 0
        self._callbacks: dict[str, Callable | None] = {}

        self._sig_progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self._sig_finished.connect(self._on_finished, Qt.ConnectionType.QueuedConnection)
        self._sig_failed.connect(self._on_failed, Qt.ConnectionType.QueuedConnection)
        self._sig_cancelled.connect(self._on_cancelled, Qt.ConnectionType.QueuedConnection)

    @property
    def is_running(self) -> bool:
        return self._running

    def _on_progress(self, seq: int, done: int, total: int, message: str) -> None:
        if seq != self._seq or not self._running:
            return
        cb = self._callbacks.get("progress")
        if cb is not None and (self._cancel_event is None or not self._cancel_event.is_set()):
            cb(done, total, message)

    def _clear_run(self, seq: int) -> dict[str, Callable | None] | None:
        if seq != self._seq:
            return None
        cbs = self._callbacks
        self._callbacks = {}
        self._running = False
        self._cancel_event = None
        self._thread = None
        return cbs

    def _on_finished(self, seq: int, result: Any) -> None:
        cbs = self._clear_run(seq)
        if cbs and cbs.get("finished") is not None:
            cbs["finished"](result)

    def _on_failed(self, seq: int, message: str) -> None:
        cbs = self._clear_run(seq)
        if cbs and cbs.get("failed") is not None:
            cbs["failed"](message)

    def _on_cancelled(self, seq: int) -> None:
        cbs = self._clear_run(seq)
        if cbs and cbs.get("cancelled") is not None:
            cbs["cancelled"]()

    def start(
        self,
        fn: Callable[[Callable[[int, int, str], None], Callable[[], bool]], Any],
        *,
        on_progress: Callable[[int, int, str], None] | None = None,
        on_finished: Callable[[Any], None] | None = None,
        on_failed: Callable[[str], None] | None = None,
        on_cancelled: Callable[[], None] | None = None,
    ) -> bool:
        """Start a background task. Returns False if a task is already running (blocks double-click)."""
        if self._running:
            return False

        self._running = True
        self._seq += 1
        run_seq = self._seq
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        self._callbacks = {
            "progress": on_progress,
            "finished": on_finished,
            "failed": on_failed,
            "cancelled": on_cancelled,
        }

        def _target() -> None:
            def _report(done: int, total: int, message: str) -> None:
                if not cancel_event.is_set():
                    try:
                        self._sig_progress.emit(run_seq, done, total, message)
                    except RuntimeError:
                        pass

            def _is_cancelled() -> bool:
                return cancel_event.is_set()

            try:
                result = fn(_report, _is_cancelled)
            except OperationCancelled:
                try:
                    self._sig_cancelled.emit(run_seq)
                except RuntimeError:
                    pass
                return
            except Exception as exc:  # noqa: BLE001
                tb_text = log_error("BackgroundTask", str(exc) or type(exc).__name__, exc=exc)
                set_last_background_traceback(tb_text)
                try:
                    self._sig_failed.emit(run_seq, str(exc) or f"{type(exc).__name__}")
                except RuntimeError:
                    pass
                return

            try:
                if cancel_event.is_set():
                    self._sig_cancelled.emit(run_seq)
                else:
                    self._sig_finished.emit(run_seq, result)
            except RuntimeError:
                pass

        thread = threading.Thread(target=_target, daemon=True)
        self._thread = thread
        thread.start()
        return True

    def cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()

    def stop_and_wait(self, timeout_ms: int = 3000) -> None:
        """Cancel active task and wait for it to finish cleanly."""
        self.cancel()
        self.wait_until_idle(timeout_ms)

    def wait_until_idle(self, timeout_ms: int = 10000) -> bool:
        """Wait for the active task to complete while pumping Qt events (for tests or clean shutdown)."""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while self._running and time.monotonic() < deadline:
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=0.015)
            QCoreApplication.processEvents()
        QCoreApplication.processEvents()
        return not self._running


class LoadingBanner(QWidget):
    """Compact inline progress strip with live message, animated bar, and Cancel button."""

    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("loadingBanner")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(10)

        self.label = QLabel("正在加载…")
        self.label.setObjectName("loadingText")
        self.indeterminate = IndeterminateProgressBar(self)
        self.indeterminate.setFixedWidth(220)
        self.progress = ProgressBar(self)
        self.progress.setFixedWidth(220)
        self.progress.setHidden(True)
        self.count_label = QLabel("")
        self.count_label.setObjectName("mutedHint")

        self.cancel_btn = TransparentPushButton("取消")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self._on_cancel)

        layout.addWidget(self.label, 1)
        layout.addWidget(self.indeterminate)
        layout.addWidget(self.progress)
        layout.addWidget(self.count_label)
        layout.addWidget(self.cancel_btn)
        self.setHidden(True)

    def start(self, message: str = "正在扫描，请稍候…") -> None:
        self.label.setText(message)
        self.progress.setHidden(True)
        self.count_label.setText("")
        self.indeterminate.setHidden(False)
        self.indeterminate.start()
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setText("取消")
        self.setHidden(False)

    def update_progress(self, done: int, total: int, message: str = "") -> None:
        if message:
            self.label.setText(message)
        if total > 0:
            self.indeterminate.stop()
            self.indeterminate.setHidden(True)
            self.progress.setHidden(False)
            self.progress.setRange(0, total)
            self.progress.setValue(min(done, total))
            self.count_label.setText(f"{done}/{total}")
        else:
            self.progress.setHidden(True)
            self.count_label.setText("")
            self.indeterminate.setHidden(False)
            self.indeterminate.start()

    def finish(self) -> None:
        self.indeterminate.stop()
        self.setHidden(True)

    def _on_cancel(self) -> None:
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText("正在取消…")
        self.label.setText("正在停止当前任务…")
        self.cancel_requested.emit()
