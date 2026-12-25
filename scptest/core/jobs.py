# -*- coding: utf-8 -*-
"""
异步任务管理器（JobManager）
为 Web 工作台 / CI / Agent 提供非阻塞执行能力：
  - start()       后台线程启动 GenericEngine.run()，返回 job_id
  - get()         获取任务状态、进度与最终结果
  - cancel()      通过 CancelToken 立即触发取消
  - iter_events() 供 SSE (text/event-stream) 实时推送步骤进度与结束事件
"""
from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterator
from urllib.parse import quote

from .context import CancelToken
from .contracts import ResultListener


class _JobStartProgressListener(ResultListener):
    """把引擎 on_step_start 转成 JobManager 的 phase=start step 事件（不改变引擎 on_progress 契约）。"""

    listener_id = "job_progress"

    def __init__(self, emit_event: Any) -> None:
        self._emit_event = emit_event

    def on_step_start(self, run_id: str, node_id: str, action: str, label: str, branch: str = "") -> None:
        try:
            self._emit_event({
                "phase": "start",
                "run_id": run_id,
                "node_id": node_id,
                "action": action,
                "label": label,
                "branch": branch,
                "ts": time.time(),
            })
        except Exception:
            pass


@dataclass
class _JobState:
    job_id: str
    plan_id: str
    plan_name: str
    project_id: str
    cancel_token: CancelToken = field(default_factory=CancelToken)
    status: str = "queued"  # queued | running | passed | failed | error | aborted | cancelled | truncated | empty
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str = ""
    cond: threading.Condition = field(default_factory=threading.Condition)
    done: bool = False

    def snapshot(self, *, include_result: bool = True) -> dict[str, Any]:
        with self.cond:
            out: dict[str, Any] = {
                "job_id": self.job_id,
                "plan_id": self.plan_id,
                "plan_name": self.plan_name,
                "project_id": self.project_id,
                "status": self.status,
                "done": self.done,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "event_count": len(self.events),
                "last_event": self.events[-1] if self.events else None,
                "error": self.error,
            }
            if include_result and self.result is not None:
                out["result"] = self.result
            return out


class JobManager:
    def __init__(self, max_history: int = 100) -> None:
        self._max_history = max(10, int(max_history))
        self._lock = threading.RLock()
        self._jobs: dict[str, _JobState] = {}
        self._order: deque[str] = deque()

    def _evict_if_needed(self) -> None:
        while len(self._order) > self._max_history:
            oldest_id = self._order[0]
            j = self._jobs.get(oldest_id)
            if j is not None and not j.done:
                break
            self._order.popleft()
            self._jobs.pop(oldest_id, None)

    def start(
        self,
        engine: Any,
        plan: dict[str, Any],
        **run_kwargs: Any,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        plan_id = str(plan.get("id") or "custom")
        plan_name = str(plan.get("name") or plan_id)
        project_id = str(plan.get("project_id") or "hub")
        st = _JobState(
            job_id=job_id,
            plan_id=plan_id,
            plan_name=plan_name,
            project_id=project_id,
        )

        user_cb = run_kwargs.pop("on_progress", None)
        run_kwargs.setdefault("cancel_token", st.cancel_token)
        tok = run_kwargs["cancel_token"]
        st.cancel_token = tok

        def _append_event(ev: dict[str, Any]) -> None:
            with st.cond:
                st.events.append(ev)
                st.cond.notify_all()

        def _on_progress(ev: dict[str, Any]) -> None:
            payload = {"type": "step", "job_id": job_id, "phase": "end", **ev}
            _append_event(payload)
            if callable(user_cb):
                try:
                    user_cb(ev)
                except Exception:
                    pass

        run_kwargs["on_progress"] = _on_progress
        # 注入内部 listener 捕获步骤开始事件，供前端实时高亮“正在执行”节点
        base_listeners = list(run_kwargs.get("listeners") or [])
        base_listeners.append(
            _JobStartProgressListener(
                lambda ev: _append_event({"type": "step", "job_id": job_id, **ev})
            )
        )
        run_kwargs["listeners"] = base_listeners

        with self._lock:
            self._jobs[job_id] = st
            self._order.append(job_id)
            self._evict_if_needed()

        def _done_payload() -> dict[str, Any]:
            run_id = st.result.get("run_id") if st.result else ""
            report_url = ""
            if run_id:
                report_url = (
                    f"/api/runs/{run_id}/report.html"
                    f"?project_id={quote(st.project_id, safe='')}"
                )
            return {
                "type": "done",
                "job_id": st.job_id,
                "status": st.status,
                "error": st.error,
                "run_id": run_id,
                "summary": st.result.get("summary") if st.result else {},
                "report_html_url": report_url,
                "project_id": st.project_id,
            }

        def _worker() -> None:
            with st.cond:
                st.status = "running"
                st.started_at = time.time()
                st.cond.notify_all()
            try:
                res = engine.run(plan, **run_kwargs)
                final_status = str(res.get("summary", {}).get("status") or ("passed" if res.get("summary", {}).get("overall_passed") else "failed"))
                with st.cond:
                    st.result = res
                    st.status = final_status
                    st.finished_at = time.time()
                    st.done = True
                    # done 作为持久事件入队，保证断线重连时 ID 稳定且只投递一次。
                    st.events.append(_done_payload())
                    st.cond.notify_all()
            except Exception as exc:
                with st.cond:
                    st.error = f"{type(exc).__name__}: {exc}"
                    st.status = "error"
                    st.finished_at = time.time()
                    st.done = True
                    st.events.append(_done_payload())
                    st.cond.notify_all()

        t = threading.Thread(target=_worker, daemon=True, name=f"scptest-job-{job_id}")
        t.start()
        return st.snapshot(include_result=False)

    def get(self, job_id: str, *, include_result: bool = True) -> dict[str, Any] | None:
        with self._lock:
            st = self._jobs.get(job_id)
        if st is None:
            return None
        return st.snapshot(include_result=include_result)

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._order))[: max(1, int(limit))]
            jobs = [self._jobs[jid] for jid in ids if jid in self._jobs]
        return [j.snapshot(include_result=False) for j in jobs]

    def cancel(self, job_id: str, reason: str = "用户取消") -> bool:
        with self._lock:
            st = self._jobs.get(job_id)
        if st is None:
            return False
        with st.cond:
            if st.done:
                return True
            st.cancel_token.cancel(reason)
            st.events.append({"type": "cancel_requested", "job_id": job_id, "reason": reason})
            st.cond.notify_all()
        return True

    def wait(self, job_id: str, timeout_s: float = 10.0) -> dict[str, Any] | None:
        with self._lock:
            st = self._jobs.get(job_id)
        if st is None:
            return None
        deadline = time.monotonic() + max(0.0, timeout_s)
        with st.cond:
            while not st.done:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                st.cond.wait(timeout=rem)
        return st.snapshot(include_result=True)

    def iter_events(
        self,
        job_id: str,
        *,
        from_index: int = 0,
        heartbeat_s: float = 15.0,
        include_id: bool = False,
    ) -> Iterator[tuple[str, dict[str, Any]] | tuple[str, dict[str, Any], int | None]]:
        """生成 SSE 事件流。

        ``from_index`` 表示客户端已消费的事件数，同时等于最后一个 SSE
        ``id``。事件 ID 从 1 开始且持久化在任务事件列表的位置上；ping 不携带
        ID，因此不会推进重连游标。
        """
        with self._lock:
            st = self._jobs.get(job_id)
        if st is None:
            payload = {"error": f"找不到任务: {job_id}"}
            if include_id:
                yield ("error", payload, None)
            else:
                yield ("error", payload)
            return

        try:
            requested_index = max(0, int(from_index))
        except (TypeError, ValueError):
            requested_index = 0
        with st.cond:
            # 拒绝未来游标吞掉当前及后续事件；负数和超大值均收敛到合法范围。
            idx = min(requested_index, len(st.events))

        while True:
            pending: list[tuple[int, dict[str, Any]]] = []
            finished = False
            with st.cond:
                while idx >= len(st.events) and not st.done:
                    notified = st.cond.wait(timeout=heartbeat_s)
                    if not notified:
                        break
                if idx < len(st.events):
                    start_idx = idx
                    pending = [
                        (event_idx + 1, ev)
                        for event_idx, ev in enumerate(st.events[idx:], start=start_idx)
                    ]
                    idx = len(st.events)
                finished = st.done and idx >= len(st.events)

            for event_id, ev in pending:
                event_name = str(ev.get("type") or "step")
                if include_id:
                    yield (event_name, ev, event_id)
                else:
                    yield (event_name, ev)
            if finished:
                return
            if not pending:
                ping = {"job_id": st.job_id, "status": st.status}
                if include_id:
                    yield ("ping", ping, None)
                else:
                    yield ("ping", ping)
