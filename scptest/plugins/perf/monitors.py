# -*- coding: utf-8 -*-
"""后台性能采样器：本机进程（psutil + Win32 GDI/USER/卡死检测）与嵌入式设备（SSH /proc 采样）。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

import psutil

_IS_WIN = sys.platform == "win32"
_GR_GDIOBJECTS = 0
_GR_USEROBJECTS = 1


def _win_gui_counts_and_hung(pid: int) -> tuple[int, int, bool]:
    """在 Windows 上返回指定 PID 的 (GDI 对象数, USER 对象数, 是否有主窗口未响应)。"""
    if not _IS_WIN or pid <= 0:
        return 0, 0, False
    gdi = user = 0
    hung = False
    try:
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        hproc = k32.OpenProcess(0x0400, False, int(pid))  # PROCESS_QUERY_INFORMATION
        if hproc:
            try:
                gdi = int(u32.GetGuiResources(hproc, _GR_GDIOBJECTS))
                user = int(u32.GetGuiResources(hproc, _GR_USEROBJECTS))
            finally:
                k32.CloseHandle(hproc)
        # 检查该 PID 可见窗口是否处于未响应状态
        EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd: int, _lp: int) -> bool:
            nonlocal hung
            if not u32.IsWindowVisible(hwnd):
                return True
            wpid = wt.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if int(wpid.value) == int(pid) and u32.IsHungAppWindow(hwnd):
                hung = True
                return False
            return True

        u32.EnumWindows(EnumProc(_cb), 0)
    except Exception:
        pass
    return gdi, user, hung


def find_process(process_name: str = "", pid: int = 0) -> psutil.Process | None:
    if pid > 0:
        try:
            p = psutil.Process(int(pid))
            return p if p.is_running() else None
        except Exception:
            return None
    target = process_name.strip().lower()
    if not target:
        return None
    matches: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = str(proc.info.get("name") or "").lower()
            if pname == target or target in pname:
                matches.append(proc)
        except Exception:
            continue
    if not matches:
        return None
    # 同名取最新启动者
    matches.sort(key=lambda p: p.create_time() if p.is_running() else 0.0, reverse=True)
    return matches[0]


class HostProcessMonitor:
    """后台定时采集本机目标进程的 CPU、内存、线程、句柄、GDI/USER 对象与卡死状态。"""

    def __init__(self, process_name: str = "", pid: int = 0, interval_s: float = 0.5) -> None:
        self.process_name = process_name
        self.initial_pid = pid
        self.interval_s = max(0.15, float(interval_s))
        self.samples: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self._lock = threading.Lock()
        self.initial_seen_pid: int | None = None
        self.restarts: int = 0

    def start(self) -> dict[str, Any]:
        self._t0 = time.monotonic()
        self._stop.clear()
        proc = find_process(self.process_name, self.initial_pid)
        if proc:
            self.initial_seen_pid = proc.pid
            try:
                proc.cpu_percent(interval=None)  # 预热一次
            except Exception:
                pass
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return {"started": True, "pid": self.initial_seen_pid, "process_name": self.process_name}

    def _run(self) -> None:
        proc: psutil.Process | None = None
        last_pid: int | None = self.initial_seen_pid
        while not self._stop.is_set():
            ts = round(time.monotonic() - self._t0, 2)
            row: dict[str, Any] = {"t_s": ts, "alive": False}
            if proc is None or not proc.is_running():
                proc = find_process(self.process_name, self.initial_pid if not self.process_name else 0)
                if proc:
                    try:
                        proc.cpu_percent(interval=None)
                    except Exception:
                        pass
            if proc is not None:
                try:
                    cur_pid = proc.pid
                    if last_pid is not None and cur_pid != last_pid:
                        self.restarts += 1
                    last_pid = cur_pid
                    if self.initial_seen_pid is None:
                        self.initial_seen_pid = cur_pid
                    mem = proc.memory_info()
                    gdi, user_objs, hung = _win_gui_counts_and_hung(cur_pid)
                    handles = int(proc.num_handles()) if hasattr(proc, "num_handles") else 0
                    row.update({
                        "alive": True,
                        "pid": cur_pid,
                        "cpu_pct": round(float(proc.cpu_percent(interval=None)), 2),
                        "rss_mb": round(mem.rss / (1024 * 1024), 2),
                        "threads": int(proc.num_threads()),
                        "handles": handles,
                        "gdi_objects": gdi,
                        "user_objects": user_objs,
                        "hung": hung,
                    })
                except Exception:
                    proc = None
            with self._lock:
                self.samples.append(row)
            self._stop.wait(self.interval_s)

    def stop(self) -> list[dict[str, Any]]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
        with self._lock:
            return list(self.samples)


class SshDeviceMonitor:
    """后台通过 SSH 定期采集嵌入式 Linux 设备硬件与目标进程指标。"""

    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        *,
        source_ip: str = "",
        process_name: str = "MVP_Console",
        interval_s: float = 2.0,
        err_img_dir: str = "",
    ) -> None:
        self.host = host
        self.user = user
        self.password = password
        self.source_ip = source_ip
        self.process_name = process_name
        self.interval_s = max(0.8, float(interval_s))
        self.err_img_dir = err_img_dir
        self.samples: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self._askpass = ""
        self._prev_proc_ticks: int | None = None
        self._prev_total_ticks: int | None = None
        self._lock = threading.Lock()
        self.initial_pid: int | None = None
        self.restarts: int = 0

    def start(self) -> None:
        self._t0 = time.monotonic()
        self._stop.clear()
        if self.password:
            fd, path = tempfile.mkstemp(prefix="_scptest_askpass_", suffix=".cmd")
            os.close(fd)
            with open(path, "w", encoding="ascii", errors="ignore") as f:
                f.write(f"@echo {self.password}\r\n")
            self._askpass = path
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _sample_once(self, ts: float) -> dict[str, Any]:
        row: dict[str, Any] = {"t_s": ts, "ssh_ok": False}
        err_cmd = f"echo ERR_IMGS=$(ls {self.err_img_dir} 2>/dev/null | wc -l);" if self.err_img_dir else ""
        remote_cmd = (
            f"PID=$(pidof {self.process_name} | awk '{{print $1}}'); echo PID=$PID; "
            "if [ -n \"$PID\" ] && [ -r \"/proc/$PID/status\" ]; then "
            "awk '/VmRSS/{print \"RSS_KB=\"$2} /Threads/{print \"THREADS=\"$2}' /proc/$PID/status; "
            "awk '{print \"PROC_TICKS=\"($14+$15)}' /proc/$PID/stat; "
            "echo FD_CNT=$(ls /proc/$PID/fd 2>/dev/null | wc -l); fi; "
            "awk '/^cpu /{s=0; for(i=2;i<=NF;i++) s+=$i; print \"TOTAL_TICKS=\"s}' /proc/stat; "
            "free -m | awk '/Mem:/{print \"MEM_USED=\"$3; print \"MEM_AVAIL=\"$7}'; "
            "df -P / | awk 'NR==2{sub(\"%\",\"\",$5); print \"DISK=\"$5}'; "
            "awk '{print \"LOAD1=\"$1}' /proc/loadavg; "
            f"{err_cmd}"
        )
        ssh_exe = r"C:\Windows\System32\OpenSSH\ssh.exe" if (_IS_WIN and os.path.exists(r"C:\Windows\System32\OpenSSH\ssh.exe")) else "ssh"
        cmd = [ssh_exe, "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=5"]
        if self.source_ip:
            cmd.extend(["-b", self.source_ip])
        cmd.extend([f"{self.user}@{self.host}", remote_cmd])
        env = os.environ.copy()
        if self._askpass:
            env["SSH_ASKPASS"] = self._askpass
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = "none"
        try:
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
            if proc.returncode == 0:
                kv: dict[str, str] = {}
                for ln in proc.stdout.splitlines():
                    if "=" in ln:
                        k, v = ln.split("=", 1)
                        kv[k.strip()] = v.strip()
                row["ssh_ok"] = True
                if kv.get("PID", "").isdigit():
                    pid = int(kv["PID"])
                    row["pid"] = pid
                    if self.initial_pid is None:
                        self.initial_pid = pid
                    elif pid != self.initial_pid:
                        self.restarts += 1
                        self.initial_pid = pid
                        self._prev_proc_ticks = None
                if kv.get("RSS_KB", "").isdigit():
                    row["rss_mb"] = round(int(kv["RSS_KB"]) / 1024.0, 2)
                if kv.get("THREADS", "").isdigit():
                    row["threads"] = int(kv["THREADS"])
                if kv.get("FD_CNT", "").isdigit():
                    row["fd_cnt"] = int(kv["FD_CNT"])
                if kv.get("MEM_USED", "").isdigit():
                    row["mem_used_mb"] = int(kv["MEM_USED"])
                if kv.get("DISK", "").isdigit():
                    row["disk_pct"] = int(kv["DISK"])
                if kv.get("LOAD1"):
                    try:
                        row["load1"] = float(kv["LOAD1"])
                    except ValueError:
                        pass
                if kv.get("ERR_IMGS", "").isdigit():
                    row["err_imgs"] = int(kv["ERR_IMGS"])
                pt = int(kv["PROC_TICKS"]) if kv.get("PROC_TICKS", "").isdigit() else None
                tt = int(kv["TOTAL_TICKS"]) if kv.get("TOTAL_TICKS", "").isdigit() else None
                if pt is not None and tt is not None:
                    if self._prev_proc_ticks is not None and self._prev_total_ticks is not None:
                        dt = tt - self._prev_total_ticks
                        if dt > 0:
                            ncpu = max(1, os.cpu_count() or 1)
                            # /proc/stat 为所有核总 tick，这里按单核 100% 归一化更直观（嵌入板多核时若需整机口径可看 load1）
                            row["cpu_pct"] = round(max(0.0, (pt - self._prev_proc_ticks) / dt * 100.0), 2)
                    self._prev_proc_ticks = pt
                    self._prev_total_ticks = tt
            else:
                row["error"] = (proc.stderr or "").strip()[:120]
        except Exception as exc:
            row["error"] = str(exc)[:120]
        return row

    def _run(self) -> None:
        while not self._stop.is_set():
            ts = round(time.monotonic() - self._t0, 2)
            row = self._sample_once(ts)
            with self._lock:
                self.samples.append(row)
            self._stop.wait(self.interval_s)

    def stop(self) -> list[dict[str, Any]]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=4.0)
            self._thread = None
        if self._askpass and os.path.exists(self._askpass):
            try:
                os.unlink(self._askpass)
            except Exception:
                pass
            self._askpass = ""
        with self._lock:
            return list(self.samples)
