"""后台任务队列：有界线程池 + 持久化状态 + 取消/重试。

不依赖 Qt，便于在纯 Python 测试里验证。界面通过回调适配成 Qt 信号。
"""

from __future__ import annotations

import json
import queue
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from ..domain.enums import ErrorCode, JobKind, JobState
from ..domain.errors import AppError, CancelledError, to_app_error
from ..storage.db import Database
from ..storage.repositories import JobRepository
from ..version import APP_NAME
from .state import assert_transition, can_transition

ProgressListener = Callable[["JobEvent"], None]


@dataclass(slots=True)
class JobEvent:
    job_id: str
    kind: str
    state: JobState
    progress: float
    message: str = ""
    error_code: str | None = None
    payload: Any = None


@dataclass(slots=True)
class JobContext:
    """传给任务处理函数的最小上下文。"""

    job_id: str
    kind: JobKind
    data: dict[str, Any]
    cancel_token: "CancelToken"
    db: Database
    _progress_cb: Callable[[float, str], None] = field(default=lambda p, m="": None)

    def progress(self, value: float, message: str = "") -> None:
        self._progress_cb(max(0.0, min(1.0, float(value))), message)

    def check_cancel(self) -> None:
        self.cancel_token.raise_if_cancelled()


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise CancelledError()


#: 处理函数：接收 JobContext，返回任意可 JSON 序列化的结果。
Handler = Callable[[JobContext], Any]


class JobQueue:
    def __init__(
        self,
        db: Database,
        *,
        max_heavy_jobs: int = 1,
        max_light_jobs: int = 2,
        listeners: list[ProgressListener] | None = None,
    ) -> None:
        self.db = db
        self.jobs = JobRepository(db)
        self._handlers: dict[JobKind, Handler] = {}
        self._tokens: dict[str, CancelToken] = {}
        self._queue: "queue.Queue[str | None]" = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._heavy = threading.Semaphore(max(1, max_heavy_jobs))
        self._light = threading.Semaphore(max(1, max_light_jobs))
        self._listeners: list[ProgressListener] = list(listeners or [])
        self._lock = threading.RLock()
        self._stopped = threading.Event()
        self._pending: dict[str, tuple[JobKind, dict[str, Any], bool]] = {}
        self._results: dict[str, Any] = {}
        self._active: set[str] = set()
        self._workers = max(1, min(4, max_heavy_jobs + max_light_jobs))

    # ------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._threads:
            return
        self._stopped.clear()
        for index in range(self._workers):
            thread = threading.Thread(
                target=self._worker_loop, name=f"{APP_NAME}-job-{index}", daemon=True
            )
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 5.0) -> None:
        self._stopped.set()
        for _ in self._threads:
            self._queue.put(None)
        deadline = time.time() + timeout
        for token in list(self._tokens.values()):
            token.cancel()
        for thread in self._threads:
            thread.join(max(0.05, deadline - time.time()))
        self._threads.clear()

    def add_listener(self, listener: ProgressListener) -> None:
        with self._lock:
            self._listeners.append(listener)

    # ------------------------------------------------------------- 提交/取消
    def register(self, kind: JobKind, handler: Handler) -> None:
        self._handlers[kind] = handler

    def submit(
        self,
        kind: JobKind,
        data: dict[str, Any],
        *,
        heavy: bool = True,
        job_id: str | None = None,
    ) -> str:
        if kind not in self._handlers:
            raise KeyError(f"未注册的任务类型：{kind.value}")
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
        record = self.jobs.create(kind.value, payload, job_id=job_id)
        token = CancelToken()
        with self._lock:
            self._tokens[record.id] = token
            self._pending[record.id] = (kind, data, heavy)
            self._active.add(record.id)
        self._queue.put(record.id)
        self._emit(record.id, kind, JobState.QUEUED, 0.0, "已加入队列")
        return record.id

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            token = self._tokens.get(job_id)
        if token is None:
            return False
        token.cancel()
        record = self.jobs.get(job_id)
        if record and JobState.parse(record.state, JobState.QUEUED) == JobState.QUEUED:
            self.jobs.update(job_id, state=JobState.CANCELLED, error_code=ErrorCode.CANCELLED.value,
                             error_message="用户已取消")
            self._emit(job_id, JobKind(record.kind) if record.kind in JobKind._value2member_map_ else JobKind.RENDER_CLIP,
                       JobState.CANCELLED, float(record.progress), "已取消")
        return True

    def retry(self, job_id: str) -> str:
        """把失败/取消的任务重新排队，复用原输入，不重复创建业务记录。"""
        record = self.jobs.get(job_id)
        if record is None:
            raise KeyError(f"任务不存在：{job_id}")
        current = JobState.parse(record.state, JobState.FAILED)
        if not can_transition(current, JobState.QUEUED):
            raise RuntimeError(f"当前状态 {current.value} 不允许重试")
        kind = JobKind(record.kind)
        data = record.input_data()
        self.jobs.update(job_id, state=JobState.QUEUED, progress=0.0,
                         attempts=record.attempts + 1, error_code="", error_message="")
        with self._lock:
            self._tokens[job_id] = CancelToken()
            self._pending[job_id] = (kind, data, True)
            self._active.add(job_id)
        self._queue.put(job_id)
        self._emit(job_id, kind, JobState.QUEUED, 0.0, "重新排队")
        return job_id

    def result(self, job_id: str) -> Any:
        with self._lock:
            return self._results.get(job_id)

    def active_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._active)

    def wait_idle(self, timeout: float = 30.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                if not self._active:
                    return True
            time.sleep(0.02)
        return False

    # ------------------------------------------------------------- 内部
    def _worker_loop(self) -> None:
        while not self._stopped.is_set():
            job_id = self._queue.get()
            if job_id is None:
                return
            with self._lock:
                entry = self._pending.pop(job_id, None)
            if entry is None:
                continue
            kind, data, heavy = entry
            semaphore = self._heavy if heavy else self._light
            with semaphore:
                self._run_one(job_id, kind, data)

    def _run_one(self, job_id: str, kind: JobKind, data: dict[str, Any]) -> None:
        record = self.jobs.get(job_id)
        if record is None:
            return
        state = JobState.parse(record.state, JobState.QUEUED)
        if state in {JobState.CANCELLED, JobState.COMPLETED}:
            self._finish_active(job_id)
            return
        with self._lock:
            token = self._tokens.setdefault(job_id, CancelToken())
        handler = self._handlers.get(kind)

        def progress_cb(value: float, message: str = "") -> None:
            self.jobs.update(job_id, progress=value)
            self._emit(job_id, kind, JobState.parse(self.jobs.get(job_id).state, JobState.QUEUED)
                       if self.jobs.get(job_id) else JobState.QUEUED, value, message)

        ctx = JobContext(job_id=job_id, kind=kind, data=data, cancel_token=token,
                         db=self.db, _progress_cb=progress_cb)
        try:
            if state == JobState.QUEUED:
                self._transition(job_id, kind, JobState.RESOLVING if kind in {
                    JobKind.ACQUIRE, JobKind.RESOLVE,
                } else JobState.PROBING)
            if handler is None:
                raise KeyError(f"未注册的任务类型：{kind.value}")
            result = handler(ctx)
        except CancelledError as exc:
            self._fail(job_id, kind, JobState.CANCELLED, ErrorCode.CANCELLED.value, str(exc))
        except AppError as exc:
            self._fail(job_id, kind, JobState.FAILED, exc.code.value, exc.message)
        except Exception as exc:  # noqa: BLE001 - 任务线程必须兜住所有异常
            app_error = to_app_error(exc)
            detail = (str(exc) + "\n" + traceback.format_exc(limit=3))[:1500]
            self._fail(job_id, kind, JobState.FAILED, app_error.code.value, detail)
        else:
            with self._lock:
                self._results[job_id] = result
            self._transition(job_id, kind, JobState.COMPLETED, 1.0, "已完成")
            self.jobs.update(job_id, progress=1.0)
        finally:
            with self._lock:
                self._tokens.pop(job_id, None)
            self._finish_active(job_id)

    def _finish_active(self, job_id: str) -> None:
        with self._lock:
            self._active.discard(job_id)

    def _transition(
        self,
        job_id: str,
        kind: JobKind,
        target: JobState,
        progress: float | None = None,
        message: str = "",
    ) -> None:
        record = self.jobs.get(job_id)
        current = JobState.parse(record.state, JobState.QUEUED) if record else JobState.QUEUED
        if not can_transition(current, target):
            # 用户取消后的最终态不再覆盖
            if current in {JobState.CANCELLED, JobState.FAILED}:
                return
            assert_transition(current, target)
        self.jobs.update(job_id, state=target, progress=progress)
        self._emit(job_id, kind, target, progress if progress is not None else float(record.progress if record else 0), message)

    def _fail(self, job_id: str, kind: JobKind, state: JobState, code: str, message: str) -> None:
        from ..safety.redaction import redact

        self.jobs.update(job_id, state=state, error_code=code, error_message=redact(message, max_length=900))
        self._emit(job_id, kind, state, 0.0, redact(message, max_length=300), error_code=code)

    def _emit(
        self,
        job_id: str,
        kind: JobKind,
        state: JobState,
        progress: float,
        message: str = "",
        error_code: str | None = None,
    ) -> None:
        event = JobEvent(job_id=job_id, kind=kind.value, state=state, progress=progress,
                         message=message, error_code=error_code)
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:
                pass
