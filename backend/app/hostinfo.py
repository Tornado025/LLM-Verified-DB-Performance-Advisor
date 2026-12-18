"""Host conditions around a measurement: temperature, load, clock and power.

Paired blocks cancel slow drifts (thermal throttling, background load) that hit
both arms of a block alike. They do not cancel a change *within* a block. Each
side of every block therefore records a snapshot at its start and end, so that
within-block changes can be checked afterwards and shown not to have happened.

Linux only (sysfs and procfs); elsewhere every field is None. Reading these
files takes well under a millisecond and never raises.
"""

from __future__ import annotations

import glob
import os
from pathlib import Path


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _hwmon_temp(names: tuple[str, ...]) -> float | None:
    """Highest temp1 reading (deg C) among hwmon devices with one of these names."""
    values = []
    for folder in glob.glob("/sys/class/hwmon/hwmon*"):
        if _read(f"{folder}/name") in names:
            raw = _read(f"{folder}/temp1_input")
            if raw and raw.lstrip("-").isdigit():
                values.append(int(raw) / 1000)
    return max(values) if values else None


def _cpu_times() -> tuple[int, int] | None:
    """(busy, total) jiffies across all CPUs, from /proc/stat."""
    line = (_read("/proc/stat") or "").splitlines()[:1]
    if not line or not line[0].startswith("cpu "):
        return None
    fields = [int(x) for x in line[0].split()[1:]]
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)  # idle + iowait
    return sum(fields) - idle, sum(fields)


def _mean_clock_mhz() -> float | None:
    values = []
    for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        raw = _read(path)
        if raw and raw.isdigit():
            values.append(int(raw) / 1000)
    return round(sum(values) / len(values), 1) if values else None


def _on_ac() -> bool | None:
    for folder in glob.glob("/sys/class/power_supply/*"):
        if _read(f"{folder}/type") == "Mains":
            online = _read(f"{folder}/online")
            if online is not None:
                return online == "1"
    return None


def snapshot() -> dict:
    """One reading of host conditions; cheap, never raises."""
    load = (_read("/proc/loadavg") or "").split()
    times = _cpu_times()
    return {
        "cpu_temp_c": _hwmon_temp(("k10temp", "coretemp", "zenpower", "cpu_thermal")),
        "nvme_temp_c": _hwmon_temp(("nvme",)),
        "load_1m": float(load[0]) if load else None,
        "clock_mhz": _mean_clock_mhz(),
        "governor": _read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
        "on_ac": _on_ac(),
        "cpu_jiffies": list(times) if times else None,
        "cpus": os.cpu_count(),
    }


def busy_fraction(start: dict, end: dict) -> float | None:
    """Share of CPU time that was busy between two snapshots (all processes)."""
    a, b = start.get("cpu_jiffies"), end.get("cpu_jiffies")
    if not a or not b or b[1] <= a[1]:
        return None
    return round((b[0] - a[0]) / (b[1] - a[1]), 4)
