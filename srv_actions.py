#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""动作层共享存储与参数 schema 原语。

DR-043 的路由拆分要求 blueprint 不反向导入 ``server``。动作注册表同时被动作 API
与本体构建投影消费，因此把文件位置、读取和 schema 校验留在这一层；HTTP 行为放在
``bp_actions``，主应用只注入数据目录查询函数。
"""
import json
import logging
import os
import re

from srv_context import WORK

ACTION_TYPES_F = os.path.join(WORK, "action_types.json")
ACTION_LOG_F = os.path.join(WORK, "action_log.json")
ACTION_PARAM_TYPES = ("text", "textarea", "select", "number")
_LOG = logging.getLogger("datamind.actions")


class ActionStoreError(RuntimeError):
    """动作登记文件存在但读不出来。写入方必须停下:按空列表继续写会把整份审计记录覆盖掉。"""


def _read_list(path, strict=False):
    """文件不存在 → 空列表(首次使用)。文件存在却读不出或不是列表:strict 时抛
    ``ActionStoreError``(写入路径据此拒绝写入,原文件保持不动);否则留一条告警后按空列表给只读方。
    用 utf-8-sig 读,记事本类工具存出来的带 BOM 文件也能读。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
        # 空文件(如部署时 touch 出来的)没有可丢失的记录,与 JsonStore 一样按不存在处理。
        value = json.loads(text) if text.strip() else []
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        value = exc
    if isinstance(value, list):
        return value
    _LOG.warning("动作登记文件 %s 无法读取(%s),原文件未改动", os.path.basename(str(path)), type(value).__name__)
    if strict:
        raise ActionStoreError("动作记录文件已损坏或无法读取，为保护已有记录已暂停写入；请联系管理员检查工作目录中的 "
                               + os.path.basename(str(path)) + " 后重试")
    return []


def load_action_types(strict=False):
    return _read_list(ACTION_TYPES_F, strict)


def load_action_log(strict=False):
    return _read_list(ACTION_LOG_F, strict)


def valid_action_params(params):
    """参数 schema 校验 → 规整后的列表；非法返回 ``None``。"""
    if not isinstance(params, list) or len(params) > 12:
        return None
    out, seen = [], set()
    for param in params:
        if not isinstance(param, dict):
            return None
        name = str(param.get("name") or "").strip()[:30]
        if not re.match(r"^[a-z][a-z0-9_]*$", name) or name in seen:
            return None
        seen.add(name)
        typ = param.get("type") or "text"
        if typ not in ACTION_PARAM_TYPES:      # 不认识的类型不能悄悄当成文本:声明的校验会失效
            return None
        row = {
            "name": name,
            "cn": str(param.get("cn") or "").strip()[:30] or name,
            "type": typ,
            "required": bool(param.get("required")),
        }
        if typ == "select":
            if not isinstance(param.get("options"), list):
                return None
            options = [
                str(option).strip()[:40]
                for option in param["options"]
                if str(option).strip()
            ][:12]
            if not options:
                return None
            row["options"] = options
        out.append(row)
    return out


# ── 动作结论(DR-211):后端、MCP、页面对同一条记录给出同一个结论 ──
# 状态和写回分开说:executed 只表示这条动作办结了,有没有写回业务系统看 writeback。
# MCP 包不能导入本模块,mcp_action_server._outcome_fallback 按同一规则推导(单测锁定两者一致)。
OUTCOME_STATUSES = ("pending", "executing", "executed", "denied", "failed", "unknown")
OUTCOME_WRITEBACK = ("written", "not_written", "unknown")
OUTCOME_NEXT = ("none", "await_approval", "check_later", "reconcile", "retry")


def action_outcome(record):
    """动作记录 → {"status", "mode", "writeback", "retry_safe", "next"}。

    - writeback:written 已写回 / not_written 未写回 / unknown 无法确定(须人核对业务系统);
      待审批和已驳回的记录没有调用过执行器,一定未写回;已发出调用、尚无回执的一定无法确定。
    - retry_safe:只有确定没有办成、也确定没有写回的记录才可以重新发起。
    - next:下一步该做什么,给智能体和页面用的固定代码。"""
    record = record if isinstance(record, dict) else {}
    status = record.get("status")
    status = status if status in OUTCOME_STATUSES else "unknown"
    written = record.get("real_writeback")
    if status in ("pending", "denied"):
        writeback = "not_written"
    elif status == "executing":
        writeback = "unknown"
    else:
        writeback = {True: "written", False: "not_written"}.get(written, "unknown") \
            if isinstance(written, bool) else "unknown"
    retry_safe = status == "failed" and writeback == "not_written"
    if status == "pending":
        step = "await_approval"
    elif status == "executing":
        step = "check_later"
    elif status == "unknown" or (status == "failed" and writeback == "unknown"):
        step = "reconcile"
    elif retry_safe:
        step = "retry"
    else:
        step = "none"
    return {"status": status, "mode": str(record.get("execution_mode") or "decision_capture"),
            "writeback": writeback, "retry_safe": retry_safe, "next": step}
