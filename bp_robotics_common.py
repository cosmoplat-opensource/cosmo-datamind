"""Shared request checks and one exception→status mapping for the robotics blueprints.

四个机器人蓝图(构建/评审/任务/应用适配)共用这里的输入校验和错误处理:
同一种异常在任何入口都得到同一状态码,错误体一律是 {error:{code,message[,issues]}}。
未预期的异常只把细节写进服务端日志,对外是固定说明,不回显异常文字。
"""
import logging
import sqlite3

from flask import current_app, jsonify, request
from werkzeug.exceptions import BadRequest, HTTPException, RequestEntityTooLarge

from domain_runs.build_service import BuildRequestError
from ontology_assets.storage import NotFound

_LOG = logging.getLogger(__name__)

INVALID_MESSAGE = '请求字段或格式不符合契约。'
NOT_FOUND_MESSAGE = '指定的资产、版本、运行或工件不存在。'
STORAGE_MESSAGE = '存储暂不可用，请稍后重试。'
INTEGRITY_MESSAGE = '登记内容无效、已损坏，或当前状态不允许此操作。'
INTERNAL_MESSAGE = '服务内部出现错误，请稍后重试。'
TOO_LARGE_MESSAGE = '上传请求超过大小限制。'


def invalid(message=INVALID_MESSAGE):
    return BuildRequestError('invalid_request', message, 400)


def failure(code, message, status, issues=None):
    error = {'code': code, 'message': message}
    if issues is not None:
        error['issues'] = issues
    return jsonify(error=error), status


# ---- 输入校验:在进入服务与 SQLite 之前确认类型,避免 dict/list 被当作标识符绑定进查询 ----

def identifier(value, limit=256):
    """标识符/引用必须是长度合理的非空文字。"""
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\0' in value:
        raise invalid()
    return value


def revision(value):
    """请求体里的修订号:非负整数,布尔值不算。"""
    if type(value) is not int or value < 0:
        raise invalid()
    return value


def digits(raw, *, low=0, high=None):
    """查询串/路径里的数字:只接受 ASCII 十进制(“²”之类能过 isdigit 却不能 int)。"""
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit() or len(raw) > 10:
        raise invalid()
    number = int(raw)
    if number < low or (high is not None and number > high):
        raise invalid()
    return number


def integer_arg(name, default, low, high=None):
    return digits(request.args.get(name, str(default)), low=low, high=high)


def query_fields(allowed):
    if set(request.args) - set(allowed) or any(len(request.args.getlist(key)) != 1 for key in request.args):
        raise invalid()


def json_object(required, optional=()):
    """JSON 对象,字段恰好在约定范围内;expected_revision 一律是非负整数。"""
    data = request.get_json() if request.is_json else None
    required, optional = set(required), set(optional)
    if not isinstance(data, dict) or not required <= set(data) or set(data) - required - optional:
        raise invalid('请求字段不完整或包含不支持的字段。')
    if 'expected_revision' in data:
        revision(data['expected_revision'])
    return data


def reference(value, keys=('ontology_id', 'version_id')):
    """资产引用:只含约定键的对象,且每个值都是标识符。"""
    if not isinstance(value, dict) or set(value) != set(keys):
        raise invalid()
    for key in keys:
        identifier(value[key])
    return value


# ---- 统一的异常→状态码映射 ----

def install(bp, *, domain_errors=(), not_found_message=NOT_FOUND_MESSAGE, storage_message=STORAGE_MESSAGE,
            integrity_message=INTEGRITY_MESSAGE, too_large_message=TOO_LARGE_MESSAGE, malformed_message=INVALID_MESSAGE):
    """在蓝图上登记唯一的一套处理器。

    domain_errors: [(异常类, {code: status}, 默认状态码)],用于带 code 的领域异常。
    其余映射对四个蓝图完全相同:
      BuildRequestError → 自带状态码(保留 issues);NotFound → 404;
      OSError / sqlite3.Error → 503(绑定参数类型错误属于程序缺陷,按 500);
      其他 ValueError → 409 artifact_integrity;任何未预期异常 → 500 internal_error。
    """
    def request_error(exc):
        return failure(exc.code, str(exc), exc.status_code, exc.issues)

    def app_specific(exc, generic):
        """应用级为更具体的异常类登记过处理器(如生命周期错误)时让它优先,蓝图的兜底不盖住它。"""
        handlers = current_app.error_handler_spec.get(None, {}).get(None, {})
        for kind in type(exc).__mro__:
            if kind in generic:
                break
            if kind in handlers:
                return handlers[kind]
        return None

    def internal(exc):
        _LOG.error('机器人接口出现未预期的错误 %s %s', request.method, request.path,
                   exc_info=(type(exc), exc, exc.__traceback__))
        return failure('internal_error', INTERNAL_MESSAGE, 500)

    def coded(statuses, default):
        def handler(exc):
            return failure(exc.code, str(exc), statuses.get(exc.code, default), getattr(exc, 'issues', None))
        return handler

    def storage(exc):
        specific = app_specific(exc, (OSError, sqlite3.Error))
        if specific is not None:
            return specific(exc)
        if isinstance(exc, (sqlite3.ProgrammingError, sqlite3.InterfaceError)):
            return internal(exc)
        _LOG.warning('机器人接口存储访问失败 %s %s (%s)', request.method, request.path, type(exc).__name__)
        return failure('storage_unavailable', storage_message, 503)

    def integrity(exc):
        specific = app_specific(exc, (ValueError,))
        if specific is not None:
            return specific(exc)
        _LOG.warning('机器人接口拒绝了无效或损坏的内容 %s %s (%s)', request.method, request.path, type(exc).__name__)
        return failure('artifact_integrity', integrity_message, 409)

    def unexpected(exc):
        if isinstance(exc, HTTPException):
            return exc
        specific = app_specific(exc, (Exception,))
        return specific(exc) if specific is not None else internal(exc)

    bp.register_error_handler(BuildRequestError, request_error)
    for kind, statuses, default in domain_errors:
        bp.register_error_handler(kind, coded(statuses, default))
    bp.register_error_handler(NotFound, lambda exc: failure('not_found', not_found_message, 404))
    bp.register_error_handler(BadRequest, lambda exc: failure('invalid_request', malformed_message, 400))
    bp.register_error_handler(RequestEntityTooLarge, lambda exc: failure('file_too_large', too_large_message, 413))
    bp.register_error_handler(OSError, storage)
    bp.register_error_handler(sqlite3.Error, storage)
    bp.register_error_handler(ValueError, integrity)
    bp.register_error_handler(Exception, unexpected)
    return request_error
