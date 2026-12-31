#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建作业的登记、执行、落盘和续看(DR-101、DR-259)。"""
import contextvars
import json
import logging
import os
import re
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any

from srv_context import WORK

_LOG = logging.getLogger("datamind")
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_build_jobs


def configure_build_jobs(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


# ── 构建作业(DR-101) ────────────────────────────────────────────────────
# 作业记录在本进程内存里(gunicorn 单 worker):进程重启后作业不再可查,已写入的图谱文件不受影响。
_BUILD_JOBS: dict[str, dict] = {}
_BUILD_JOBS_LOCK = threading.Lock()
_BUILD_JOBS_KEPT = 40                # 留存的作业数;超出时淘汰最早结束的
_BUILD_JOB_HEARTBEAT = 15.0          # 订阅者在没有新事件时每隔这么多秒收到一条 tick
_BUILD_JOB_ID = re.compile(r"^bj_[0-9a-f]{10}$")
_BUILD_JOB_ENDED = {"done": "done", "error": "error"}


def _build_job_file(job_id, work=None):
    return os.path.join(work or WORK, "build_jobs", job_id + ".json")


def _build_job_save(job):
    """作业记录落盘(DR-103):服务重启后仍可查。调用方持有 job["cond"]。写失败只记日志,不影响构建。"""
    try:
        path = _build_job_file(job["id"], job["work"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _host.atomic_json(path, {k: job[k] for k in ("id", "state", "meta", "created", "finished", "events")})
        job["saved"] = time.time()
    except OSError:
        _LOG.exception("构建作业 %s 落盘失败", job["id"])


def _build_job_prune(work):
    """磁盘上只留最近的作业记录。"""
    try:
        d = os.path.join(work, "build_jobs")
        files = sorted((os.path.join(d, f) for f in os.listdir(d) if _BUILD_JOB_ID.match(f[:-5]) and f.endswith(".json")),
                       key=os.path.getmtime)
        for f in files[:-_BUILD_JOBS_KEPT]:
            os.remove(f)
    except OSError:
        pass


def _build_job_start(make_stream, meta=None):
    """登记作业并在后台线程里跑完 make_stream()(产出 SSE 文本块的生成器)。返回作业记录。

    线程带着调用方的上下文变量运行(数据来源、请求上下文),与 _bounded 相同。
    流没有以 done 或 error 结束、或中途抛异常时,补一条 error 事件:半程不算完成(DR-056)。
    作业记录落盘(开始、结束、每个步骤;其余事件至多每 2 秒一次);收到取消请求后在两步之间关闭生成器,
    生成器里的 finally 照常执行。"""
    job = {"id": "bj_" + uuid.uuid4().hex[:10], "state": "running", "events": [], "meta": dict(meta or {}),
           "created": time.time(), "finished": None, "cond": threading.Condition(), "cancel": False,
           "work": WORK, "saved": 0.0}

    def add(ev):
        with job["cond"]:
            job["events"].append(ev)
            if ev.get("type") in _BUILD_JOB_ENDED:
                job["state"] = "cancelled" if ev.get("cancelled") else _BUILD_JOB_ENDED[ev["type"]]
            # 步骤事件逐条落盘(一次构建几十条);日志、状态这类高频事件至多每 2 秒落一次
            if job["state"] != "running" or ev.get("type") == "step" or time.time() - job["saved"] > 2:
                _build_job_save(job)
            job["cond"].notify_all()

    def run():
        stream = None
        try:
            stream = make_stream()
            for chunk in stream:
                if job["cancel"]:
                    stream.close()                               # 触发生成器内的 finally(临时文件、子进程的清理)
                    add({"type": "error", "error": "构建已取消", "cancelled": True})
                    break
                if not isinstance(chunk, str) or not chunk.startswith("data: "):
                    continue
                try:
                    ev = json.loads(chunk[6:])
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    add(ev)
                    if ev.get("type") in _BUILD_JOB_ENDED:
                        break
        except Exception as e:                                   # noqa: BLE001
            _LOG.exception("构建作业 %s 异常中止", job["id"])
            if job["state"] == "running":
                add({"type": "error", "error": "构建中断:%s" % type(e).__name__})
        finally:
            with job["cond"]:
                if job["state"] == "running":
                    cancelled = job["cancel"]
                    job["events"].append({"type": "error", "cancelled": True, "error": "构建已取消"} if cancelled else
                                         {"type": "error", "error": "构建未完成:过程在给出结果前结束"})
                    job["state"] = "cancelled" if cancelled else "error"
                job["finished"] = time.time()
                _build_job_save(job)
                job["cond"].notify_all()

    with _BUILD_JOBS_LOCK:
        _BUILD_JOBS[job["id"]] = job
        ended = [k for k, j in _BUILD_JOBS.items() if j["state"] != "running"]
        while len(_BUILD_JOBS) > _BUILD_JOBS_KEPT and ended:
            _BUILD_JOBS.pop(ended.pop(0), None)
    with job["cond"]:
        _build_job_save(job)
    _build_job_prune(job["work"])
    _ctx = contextvars.copy_context()
    job["thread"] = threading.Thread(target=lambda: _ctx.run(run), daemon=True, name="build-" + job["id"])
    job["thread"].start()
    return job


def _build_job_lookup(job_id):
    """按作业号取作业:先看本进程,再看磁盘。磁盘上仍标着「运行中」而本进程里没有的作业,
    是服务重启时正在执行的:构建线程已经不在,如实标为已中断(DR-103)。"""
    if not _BUILD_JOB_ID.match(job_id or ""):
        return None
    job = _BUILD_JOBS.get(job_id)
    if job is not None:
        return job
    try:
        with open(_build_job_file(job_id), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    job = {"id": job_id, "state": rec.get("state") or "error", "events": list(rec.get("events") or []),
           "meta": rec.get("meta") or {}, "created": rec.get("created") or 0, "finished": rec.get("finished"),
           "cond": threading.Condition(), "cancel": False, "work": WORK, "saved": 0.0}
    if job["state"] == "running":
        job["events"].append({"type": "error", "interrupted": True,
                              "error": "服务重启,构建中断;已写入的图谱文件不受影响,可重新发起"})
        job["state"], job["finished"] = "interrupted", job["finished"] or time.time()
        with job["cond"]:
            _build_job_save(job)
    with _BUILD_JOBS_LOCK:
        return _BUILD_JOBS.setdefault(job_id, job)


def _build_job_follow(job, start=0, heartbeat=None):
    """从第 start 条事件起逐条产出 SSE 文本块,直到作业结束。只读作业记录,不需要请求上下文。
    没有新事件时按 heartbeat 间隔发 tick:耗时几分钟的步骤(语义复核、交叉复核)期间,
    前端与代理据此知道连接仍然有效。"""
    beat = _BUILD_JOB_HEARTBEAT if heartbeat is None else heartbeat
    i, t0 = start, time.time()
    while True:
        with job["cond"]:
            if i >= len(job["events"]) and job["state"] == "running":
                job["cond"].wait(beat)
            batch = job["events"][i:]
            ended = job["state"] != "running"
        if not batch and not ended:
            yield "data: " + json.dumps({"type": "tick", "elapsed": round(time.time() - t0, 1)}) + "\n\n"
            continue
        for ev in batch:
            yield "data: " + json.dumps(ev, ensure_ascii=False, default=str) + "\n\n"
        i += len(batch)
        if ended and i >= len(job["events"]):
            return


def _build_job_view(job, after=0):
    with job["cond"]:
        events = list(job["events"][max(0, after):])
        total, state = len(job["events"]), job["state"]
    done = next((e for e in reversed(events if after == 0 else job["events"]) if e.get("type") == "done"), None)
    err = next((e.get("error") for e in reversed(job["events"]) if e.get("type") == "error"), None)
    return {"job_id": job["id"], "state": state, "events": events, "next": total,
            "done": done if state == "done" else None,
            "error": err if state not in ("running", "done") else None, "request": job["meta"],
            "cancel_requested": bool(job["cancel"]) and state == "running",
            "elapsed": round((job["finished"] or time.time()) - job["created"], 1)}
