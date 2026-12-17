"""统一错误协议。

界面层只需要读取 ``AppError.code`` 与 ``AppError.message``，就能给出
可操作的提示；底层模块不允许抛出裸异常，必须包装成 AppError 派生类，
以便任务状态机把错误写进 jobs 表（文档 6.2 / 11 要求）。
"""

from __future__ import annotations

from .enums import ErrorCode


class AppError(Exception):
    """应用内所有可预期错误的基类。"""

    code: ErrorCode = ErrorCode.UNKNOWN

    def __init__(self, message: str, *, code: ErrorCode | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.detail = detail

    def __str__(self) -> str:
        if self.detail:
            return f"[{self.code.value}] {self.message}（{self.detail}）"
        return f"[{self.code.value}] {self.message}"

    def user_message(self) -> str:
        """给界面显示的中文一句话说明。"""
        return self.message


class NetworkError(AppError):
    code = ErrorCode.NETWORK


class PermissionError_(AppError):
    code = ErrorCode.PERMISSION


class MediaFormatError(AppError):
    code = ErrorCode.FORMAT


class DiskSpaceError(AppError):
    code = ErrorCode.DISK_SPACE


class DependencyMissingError(AppError):
    code = ErrorCode.DEPENDENCY_MISSING


class CancelledError(AppError):
    code = ErrorCode.CANCELLED

    def __init__(self, message: str = "操作已取消") -> None:
        super().__init__(message)


class InvalidInputError(AppError):
    code = ErrorCode.INVALID_INPUT


class InvalidRegionError(AppError):
    code = ErrorCode.INVALID_REGION


class NotFoundError(AppError):
    code = ErrorCode.NOT_FOUND


class RightsBlockedError(AppError):
    code = ErrorCode.RIGHTS_BLOCKED


class BusyError(AppError):
    code = ErrorCode.BUSY


class UnsupportedUrlError(InvalidInputError):
    """URL 不在允许范围内（含重定向到内网、非 B 站域名、非 https）。"""


def to_app_error(exc: BaseException) -> AppError:
    """把任意异常收敛成 AppError，避免任务表出现不可分类的错误。"""
    if isinstance(exc, AppError):
        return exc
    text = str(exc) or exc.__class__.__name__
    lowered = text.lower()
    if "no space left" in lowered or "not enough space" in lowered:
        return DiskSpaceError("磁盘空间不足", detail=text)
    if isinstance(exc, PermissionError):
        return PermissionError_("文件访问被系统拒绝", detail=text)
    if isinstance(exc, FileNotFoundError):
        return NotFoundError("文件不存在", detail=text)
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)) and "network" in lowered:
        return NetworkError("网络错误", detail=text)
    return AppError(text, detail=exc.__class__.__name__)
