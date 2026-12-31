"""Reusable background task runner (daemon thread + Qt queued signals) and inline loading bar."""

from __future__ import annotations

import inspect
import threading
import time
from typing import Any, Callable, Literal

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget
from qfluentwidgets import IndeterminateProgressBar, ProgressBar, TransparentPushButton

from .core import OperationCancelled
from .core.diagnostics import log_error


def _invoke_failed_callback(cb: Callable[..., Any], message: str, tb_text: str) -> None:
    """Pass (message, tb_text) to 2-arg handlers, or (message,) to legacy 1-arg handlers."""
    try:
        params = list(inspect.signature(cb).parameters.values())
    except (TypeError, ValueError):
        cb(message, tb_text)
        return
    has_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
    positional = [
        p for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if has_varargs or len(positional) >= 2:
        cb(message, tb_text)
    else:
        cb(message)


class BackgroundTaskRunner(QObject):
    """Manages background work with per-task traceback delivery, cancellation, and reject/latest_wins modes."""

    _sig_progress = Signal(int, int, int, str)
    _sig_finished = Signal(int, object)
    _sig_failed = Signal(int, str, str)
    _sig_cancelled = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._retired_threads: list[threading.Thread] = []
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
        self._retired_threads = [t for t in self._retired_threads if t.is_alive()]
        return cbs

    def _on_finished(self, seq: int, result: Any) -> None:
        cbs = self._clear_run(seq)
        if cbs and cbs.get("finished") is not None:
            cbs["finished"](result)

    def _on_failed(self, seq: int, message: str, tb_text: str) -> None:
        cbs = self._clear_run(seq)
        if cbs and cbs.get("failed") is not None:
            _invoke_failed_callback(cbs["failed"], message, tb_text)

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
        on_failed: Callable[..., None] | None = None,
        on_cancelled: Callable[[], None] | None = None,
        mode: Literal["reject", "latest_wins"] = "reject",
    ) -> bool:
        """Start a background task.

        - ``mode="reject"`` (default): returns False if a task is already running (blocks double-click).
        - ``mode="latest_wins"``: cancels any running task, supersedes its sequence id so stale
          callbacks are silently dropped, and immediately launches the new task.
        """
        if self._running:
            if mode != "latest_wins":
                return False
            if self._cancel_event is not None:
                self._cancel_event.set()
            if self._thread is not None and self._thread.is_alive():
                self._retired_threads = [t for t in self._retired_threads if t.is_alive()]
                self._retired_threads.append(self._thread)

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
                try:
                    self._sig_failed.emit(run_seq, str(exc) or f"{type(exc).__name__}", tb_text)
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
        """Cancel active task and wait for active & superseded threads to finish cleanly."""
        self.cancel()
        self.wait_until_idle(timeout_ms)
        deadline = time.monotonic() + max(0.05, timeout_ms / 1000.0)
        for retired in list(self._retired_threads):
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            if retired.is_alive():
                retired.join(timeout=min(0.05, rem))
        self._retired_threads = [t for t in self._retired_threads if t.is_alive()]

    def wait_until_idle(self, timeout_ms: int = 10000) -> bool:
        """Wait for the active task to complete while pumping Qt events (for tests or clean shutdown)."""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while self._running and time.monotonic() < deadline:
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=0.015)
            QCoreApplication.processEvents()
        QCoreApplication.processEvents()
        self._retired_threads = [t for t in self._retired_threads if t.is_alive()]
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
