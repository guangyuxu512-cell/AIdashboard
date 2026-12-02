from app.core.exceptions import AppError


class ReportingUnavailable(AppError):
    code = "REPORTING_UNAVAILABLE"
    message = "汇总服务尚未配置"
    status_code = 503


class ReportingConflict(AppError):
    code = "REPORTING_EVENT_CONFLICT"
    message = "事件编号已被不同内容使用"
    status_code = 409


class ReportingForbidden(AppError):
    code = "REPORTING_SOURCE_FORBIDDEN"
    message = "无权访问此汇总来源"
    status_code = 403


class ReportingTokenInvalid(AppError):
    code = "REPORTING_TOKEN_INVALID"
    message = "Token 不存在或不具备汇总写入权限"
    status_code = 422


class ReportingCursorInvalid(AppError):
    code = "REPORTING_CURSOR_INVALID"
    message = "分页游标无效"
    status_code = 422


class ReportingSnapshotNotFound(AppError):
    code = "REPORTING_SNAPSHOT_NOT_FOUND"
    message = "未找到该分组快照"
    status_code = 404
