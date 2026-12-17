"""任务状态机。

合法迁移（文档 11）::

    queued → resolving → acquiring → probing → analyzing → review_pending
           → rendering → completed
    任意阶段 → failed / cancelled；acquiring → paused → acquiring

非法迁移必须显式报错，而不是静默改状态；这样任务面板不会出现
「已完成又失败」这类自相矛盾的记录。
"""

from __future__ import annotations

from ..domain.enums import JobState

ALLOWED_TRANSITIONS: dict[JobState, set[JobState]] = {
    JobState.QUEUED: {JobState.RESOLVING, JobState.ACQUIRING, JobState.PROBING, JobState.RENDERING,
                      JobState.ANALYZING, JobState.FAILED, JobState.CANCELLED},
    # 解析任务只产出元数据，完成后直接到 COMPLETED（不需要再进 acquiring）；
    # 下载任务则继续走 acquiring → probing。
    JobState.RESOLVING: {JobState.ACQUIRING, JobState.PROBING, JobState.COMPLETED,
                         JobState.FAILED, JobState.CANCELLED},
    JobState.ACQUIRING: {JobState.PAUSED, JobState.PROBING, JobState.FAILED, JobState.CANCELLED},
    JobState.PAUSED: {JobState.ACQUIRING, JobState.CANCELLED, JobState.FAILED},
    JobState.PROBING: {JobState.ANALYZING, JobState.REVIEW_PENDING, JobState.RENDERING,
                       JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED},
    JobState.ANALYZING: {JobState.REVIEW_PENDING, JobState.RENDERING, JobState.FAILED,
                         JobState.CANCELLED, JobState.COMPLETED},
    JobState.REVIEW_PENDING: {JobState.RENDERING, JobState.COMPLETED, JobState.FAILED,
                              JobState.CANCELLED},
    JobState.RENDERING: {JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED},
    JobState.COMPLETED: set(),
    JobState.FAILED: {JobState.QUEUED},       # 允许重试
    JobState.CANCELLED: {JobState.QUEUED},    # 允许重新排队
}


class InvalidTransition(RuntimeError):
    def __init__(self, current: JobState, target: JobState) -> None:
        super().__init__(f"非法的任务状态迁移：{current.value} → {target.value}")
        self.current = current
        self.target = target


def can_transition(current: JobState, target: JobState) -> bool:
    if current == target:
        return True
    return target in ALLOWED_TRANSITIONS.get(current, set())


def assert_transition(current: JobState, target: JobState) -> None:
    if not can_transition(current, target):
        raise InvalidTransition(current, target)
