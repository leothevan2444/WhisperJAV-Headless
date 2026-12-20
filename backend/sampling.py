"""Linux counters. All values are local to the worker namespace except GPU telemetry."""

import os
import shutil
import subprocess
import time
from pathlib import Path

CG = Path("/sys/fs/cgroup")
PROC = Path("/proc")
TICKS = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")


def read(path):
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def fields(text):
    return {
        parts[0].rstrip(":"): int(parts[1])
        for row in text.splitlines()
        if len(parts := row.split()) == 2 and parts[1].isdigit()
    }


def cgroup_root():
    for line in read(PROC / "self/cgroup").splitlines():
        if line.startswith("0::"):
            relative = Path(line[3:].lstrip("/"))
            if ".." not in relative.parts and (CG / relative / "cpu.stat").is_file():
                return CG / relative
    return None


def counters(root):
    cpu = fields(read(root / "cpu.stat")).get("usage_usec")
    memory = read(root / "memory.current")
    maximum = read(root / "memory.max")
    quota = read(root / "cpu.max").split()
    capacity = len(os.sched_getaffinity(0))
    if len(quota) == 2 and all(v.isdigit() and int(v) > 0 for v in quota):
        capacity = min(capacity, int(quota[0]) / int(quota[1]))
    io = {}
    for row in read(root / "io.stat").splitlines():
        for part in row.split()[1:]:
            name, _, value = part.partition("=")
            if name in ("rbytes", "wbytes") and value.isdigit():
                io[name] = io.get(name, 0) + int(value)
    return dict(
        cpu=cpu,
        memory_bytes=int(memory) if memory.isdigit() else None,
        memory_limit=int(maximum) if maximum.isdigit() else None,
        cpu_limit=capacity,
        read=io.get("rbytes"),
        write=io.get("wbytes"),
    )


def rates(before, current, dt):
    def rate(key, unit=1):
        start = before.get(key)
        value = current[key]
        if start is not None and value is not None and dt > 0 and value >= start:
            return round((value - start) / dt / unit, 4)

    return dict(
        cpu_cores=rate("cpu", 1e6),
        read_bps=rate("read"),
        write_bps=rate("write"),
        **{k: current[k] for k in ("cpu_limit", "memory_limit", "memory_bytes")},
    )


def gpu(executable):
    if not executable:
        return {}
    try:
        # The NVIDIA runtime exposes nvidia-smi (NVML) on devices with utility access.
        data = subprocess.check_output(
            [
                executable,
                "--query-gpu=utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            timeout=1,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        devices = [tuple(map(int, line.split(","))) for line in data.splitlines()]
        if devices:
            util, used, total = zip(*devices)
            return dict(
                gpu_percent=round(sum(util) / len(devices), 2),
                vram_bytes=sum(used) * 1048576,
                vram_limit=sum(total) * 1048576,
            )
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {}


def processes(groups, root=PROC):
    # start_new_session=True makes each worker PID the ID of its own session.
    result = {g: {} for g in groups}
    if not result:
        return result
    for path in root.iterdir():
        if not path.name.isdigit():
            continue
        data = read(path / "stat").rpartition(") ")[2].split()
        if len(data) < 22 or data[0] == "Z":
            continue
        session = int(data[3])
        if session not in result:
            continue
        io = fields(read(path / "io"))
        # Include start ticks to distinguish recycled PIDs.
        result[session][path.name, data[19]] = (
            (int(data[11]) + int(data[12])) / TICKS,
            int(data[21]) * PAGE,
            io.get("read_bytes"),
            io.get("write_bytes"),
        )
    return result


class Reader:
    def __init__(self):
        self.root = cgroup_root()
        self.smi = shutil.which("nvidia-smi")
        self.before = {}
        self.last = 0

    def sample(self, groups):
        now = time.monotonic()
        point = dict(at=time.time())
        if self.root:
            current = counters(self.root)
            point.update(rates(self.before, current, now - self.last))
            self.before = current
            self.last = now
        workers = processes(groups)
        point.update(gpu(self.smi))
        return now, point, workers
