"""When Somnium may work: system readings and the policy that turns them into run / hold.

Readings come only from what Linux offers without privileges or global hooks: ``/proc/stat`` (CPU),
``/proc/meminfo`` (memory), ``/sys/class/power_supply`` (AC, battery), ``/sys/class/hwmon`` (CPU
temperature) and GNOME's ``org.gnome.Mutter.IdleMonitor`` on the session bus (time since the last
keyboard/mouse input; on Wayland this is the supported way to ask). Whether Chrysa itself is playing is
told by the player. Anything that cannot be read is ``None`` and the policy treats it conservatively.

Deliberately *not* read: GPU utilisation. Phase 1 work never touches the GPU, and asking an NVIDIA laptop
GPU for its load (nvidia-smi / NVML) wakes it from runtime suspend, costing battery for nothing. Games and
other heavy programs show up as CPU load from processes other than Somnium's own.

The policy has hysteresis: a condition must persist for a while before it holds analysis back, and must
be clearly over for longer before analysis continues, so a brief spike never starts and stops the worker.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class Snapshot:
    taken_at: float
    cpu_busy: float | None = None         # share of all CPUs busy with *other* processes, 0..1
    mem_available: int | None = None      # bytes
    on_ac: bool | None = None
    battery: float | None = None          # percent
    temperature: float | None = None      # hottest CPU sensor, °C
    idle_seconds: float | None = None     # since the last keyboard/mouse input
    playing: bool = False                 # Chrysa is playing a video
    gpu_busy: float | None = None
    vram_available: int | None = None
    outranked: str | None = None          # a higher-priority app is working (shared broker, gpubroker.py)


@dataclass(frozen=True, slots=True)
class Decision:
    run: bool
    threads: int
    reason: str      # short, for people: "Paused while you watch"
    code: str        # stable, for code and tests: "playback", "busy", ...


@dataclass(frozen=True, slots=True)
class Limits:
    cpu_high: float | None        # other processes this busy (sustained) hold analysis back; None = ignore
    cpu_low: float                # ...until they are below this
    mem_floor: int                # bytes available below which analysis holds
    battery_floor: float | None   # on battery: hold below this percent; None = never run on battery
    temp_high: float
    temp_low: float
    need_idle: float | None       # seconds without input required; None = not required
    threads_active: int           # ffmpeg threads while the user is at the computer
    threads_idle: int             # ...and while they are away (on AC)


GB = 1024 ** 3

LIMITS: dict[str, Limits] = {
    # Default: work around the person. Quiet while they use the computer, faster when they are away.
    "automatic": Limits(0.55, 0.30, int(1.5 * GB), 50.0, 90.0, 80.0, None, 1, 2),
    "balanced": Limits(0.55, 0.30, int(1.5 * GB), 40.0, 90.0, 80.0, None, 1, 1),
    "idle": Limits(0.35, 0.15, int(1.5 * GB), None, 88.0, 78.0, 300.0, 2, 2),
    "performance": Limits(None, 0.0, int(0.8 * GB), 20.0, 95.0, 85.0, None, 3, 4),
}


class Latch:
    """A condition that turns on after ``trip`` seconds of being bad and off after ``clear`` seconds of being good."""

    def __init__(self, trip: float, clear: float) -> None:
        self.trip, self.clear = trip, clear
        self.active = False
        self._since: float | None = None

    def update(self, bad: bool, good: bool, now: float) -> bool:
        if not self.active:
            if bad:
                self._since = now if self._since is None else self._since
                if now - self._since >= self.trip:
                    self.active, self._since = True, None
            else:
                self._since = None
        else:
            if good:
                self._since = now if self._since is None else self._since
                if now - self._since >= self.clear:
                    self.active, self._since = False, None
            else:
                self._since = None
        return self.active

    def reset(self) -> None:
        self.active, self._since = False, None


@dataclass
class Policy:
    """Turns snapshots into decisions for one analysis mode. Keep one instance; it remembers (hysteresis)."""

    mode: str = "automatic"
    idle_override: int = 0  # seconds; 0 keeps the chosen mode's defaults
    cpu_override: float = 0.0
    latches: dict[str, Latch] = field(default_factory=lambda: {
        "playback": Latch(0.0, 20.0),   # stop at once; resume a little after the player closes
        "busy": Latch(8.0, 30.0),
        "graphics": Latch(10.0, 30.0),
        "memory": Latch(0.0, 20.0),
        "heat": Latch(5.0, 60.0),
        "battery": Latch(0.0, 60.0),
        "away": Latch(0.0, 0.0),
    })

    def set_mode(self, mode: str) -> None:
        if mode != self.mode:
            self.mode = mode
            for latch in self.latches.values():
                latch.reset()

    def decide(self, snap: Snapshot) -> Decision:
        if self.mode == "paused":
            return Decision(False, 0, "Paused", "mode")
        limits = LIMITS.get(self.mode, LIMITS["automatic"])
        now = snap.taken_at
        hold: list[tuple[str, str]] = []

        if self.latches["playback"].update(snap.playing, not snap.playing, now):
            hold.append(("playback", "Paused while you watch"))
        if snap.outranked:
            hold.append(("priority", f"Paused while {snap.outranked} is working"))

        mem_low = snap.mem_available is not None and snap.mem_available < limits.mem_floor
        mem_ok = snap.mem_available is None or snap.mem_available > limits.mem_floor * 1.3
        if self.latches["memory"].update(mem_low, mem_ok, now):
            hold.append(("memory", "Waiting for free memory"))

        if snap.temperature is not None:
            hot = snap.temperature >= limits.temp_high
            if self.latches["heat"].update(hot, snap.temperature <= limits.temp_low, now):
                hold.append(("heat", "Letting the computer cool down"))

        on_battery = snap.on_ac is False
        if on_battery:
            low = limits.battery_floor is None or (snap.battery is not None and snap.battery < limits.battery_floor)
            ok = not low and (snap.battery is None or limits.battery_floor is None
                              or snap.battery >= limits.battery_floor + 5)
        else:
            low, ok = False, True
        if self.latches["battery"].update(low, ok, now):
            hold.append(("battery", "Paused on battery"))

        cpu_high = self.cpu_override or limits.cpu_high
        cpu_low = min(limits.cpu_low, self.cpu_override * 0.65) if self.cpu_override and limits.cpu_low else (
            self.cpu_override * 0.65 if self.cpu_override else limits.cpu_low
        )
        if cpu_high is not None and snap.cpu_busy is not None:
            if self.latches["busy"].update(snap.cpu_busy >= cpu_high, snap.cpu_busy <= cpu_low, now):
                hold.append(("busy", "Waiting while the computer is busy"))
        if snap.gpu_busy is not None:
            if self.latches["graphics"].update(snap.gpu_busy >= 0.85, snap.gpu_busy <= 0.55, now):
                hold.append(("graphics", "Waiting while graphics are busy"))

        away = snap.idle_seconds is not None and snap.idle_seconds >= (self.idle_override or 120)
        if limits.need_idle is not None:
            if snap.idle_seconds is None:  # cannot tell: only when the machine is nearly quiet
                present = snap.cpu_busy is None or snap.cpu_busy > 0.15
            else:
                present = snap.idle_seconds < (self.idle_override or limits.need_idle)
            if self.latches["away"].update(present, not present, now):
                hold.append(("away", "Waiting until you step away"))
        if self.mode == "automatic" and on_battery and not away and not hold:
            hold.append(("battery", "Paused on battery while you work"))

        if hold:
            code, reason = hold[0]
            return Decision(False, 0, reason, code)
        threads = limits.threads_idle if away and not on_battery else limits.threads_active
        return Decision(True, threads, "Studying in the background" if threads <= 1 else "Studying while you are away",
                        "run")


def _outranked() -> str | None:
    """Priority 3 in the shared broker: hold for a foreground/game lease, or while JARVIS is generating."""
    try:
        from . import gpubroker
        rows = gpubroker.blocking(gpubroker.CHRYSA)
    except (OSError, PermissionError, ValueError):
        return None
    row = next((r for r in rows if r["priority"] == gpubroker.FOREGROUND or r["state"] == "busy"), None)
    return None if row is None else ("JARVIS" if row["holder"] == "jarvis" else row["holder"])


class SystemProbe:
    """Reads the system. Each call to :meth:`snapshot` covers the time since the previous call."""

    POWER_INTERVAL = 10.0  # mains/battery change slowly, and reading them goes through ACPI (tens of ms)

    def __init__(self, idle: Callable[[], float | None] | None = None) -> None:
        self._last_cpu: tuple[float, float] | None = None
        self._last_own: float | None = None
        self._idle = idle if idle is not None else _gnome_idle()
        self._hwmon = _find_cpu_temperature()
        self._supplies = _find_supplies()
        self._power: tuple[float, tuple[bool | None, float | None]] | None = None
        self._nvidia = shutil.which("nvidia-smi")
        self._gpu: tuple[float, tuple[float | None, int | None]] = (0.0, (None, None))

    def snapshot(self, playing: bool, own_cpu_seconds: float | None = None) -> Snapshot:
        now = time.time()
        snap = Snapshot(taken_at=now, playing=playing)
        snap.cpu_busy = self._cpu(own_cpu_seconds)
        snap.mem_available = _mem_available()
        if self._power is None or now - self._power[0] > self.POWER_INTERVAL:
            self._power = (now, _power(supplies=self._supplies))
        snap.on_ac, snap.battery = self._power[1]
        snap.temperature = _read_temperature(self._hwmon)
        if not playing and now - self._gpu[0] >= 15.0:
            self._gpu = now, _graphics(self._nvidia)
        snap.gpu_busy, snap.vram_available = self._gpu[1]
        snap.outranked = _outranked()
        try:
            snap.idle_seconds = self._idle() if self._idle else None
        except Exception:
            snap.idle_seconds = None
        return snap

    def _cpu(self, own_cpu_seconds: float | None) -> float | None:
        try:
            with open("/proc/stat", encoding="ascii") as handle:
                values = [int(v) for v in handle.readline().split()[1:]]
        except (OSError, ValueError):
            return None
        ticks = os.sysconf("SC_CLK_TCK")
        idle = (values[3] + (values[4] if len(values) > 4 else 0)) / ticks
        total = sum(values[:8]) / ticks
        previous, self._last_cpu = self._last_cpu, (total, idle)
        own_previous, self._last_own = self._last_own, own_cpu_seconds
        if previous is None:
            return None
        elapsed = total - previous[0]
        if elapsed <= 0:
            return None
        busy = elapsed - (idle - previous[1])
        if own_cpu_seconds is not None and own_previous is not None and own_cpu_seconds >= own_previous:
            busy -= own_cpu_seconds - own_previous  # our own analysis is not "the computer is busy"
        return max(0.0, min(1.0, busy / elapsed))


def _graphics(nvidia: str | None) -> tuple[float | None, int | None]:
    readings = []
    for gpu in Path("/sys/class/drm").glob("card*/device"):
        busy = _read(str(gpu / "gpu_busy_percent"))
        if busy and busy.isdecimal():
            total = _read(str(gpu / "mem_info_vram_total"))
            used = _read(str(gpu / "mem_info_vram_used"))
            free = max(0, int(total) - int(used)) if total and used and total.isdecimal() and used.isdecimal() else None
            readings.append((int(busy) / 100, free))
    devices = list(Path("/proc/driver/nvidia/gpus").glob("*"))
    active = any(_read(f"/sys/bus/pci/devices/{device.name}/power/runtime_status") in ("active", "unsupported", None)
                 for device in devices)
    if nvidia and active:
        try:
            result = subprocess.run([nvidia, "--query-gpu=utilization.gpu,memory.free", "--format=csv,noheader,nounits"],
                                    timeout=0.45, capture_output=True, text=True, check=True)
            for line in result.stdout.splitlines():
                usage, free = (int(value) for value in line.split(","))
                readings.append((usage / 100, free << 20))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return max(readings, key=lambda item: item[0], default=(None, None))


def _mem_available() -> int | None:
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return None


def _find_supplies(root: str = "/sys/class/power_supply") -> dict[str, list[str]]:
    """Mains adapters and batteries by directory (their ``type`` never changes, so it is read once)."""
    found: dict[str, list[str]] = {"Mains": [], "Battery": []}
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return found
    for name in names:
        try:
            with open(os.path.join(root, name, "type"), encoding="ascii") as handle:
                kind = handle.read().strip()
        except OSError:
            continue
        if kind in found:
            found[kind].append(os.path.join(root, name))
    return found


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="ascii") as handle:
            return handle.read().strip()
    except OSError:
        return None


def _power(root: str = "/sys/class/power_supply", supplies: dict[str, list[str]] | None = None
           ) -> tuple[bool | None, float | None]:
    """(on mains power, battery percent). A battery's ``status`` answers the first question cheaply;
    the adapter's ``online`` file (an ACPI call, ~60 ms on this laptop) is read only when it cannot."""
    supplies = supplies if supplies is not None else _find_supplies(root)
    if not supplies["Mains"] and not supplies["Battery"]:
        return (True, None) if os.path.isdir(root) else (None, None)  # a desktop: nothing to run down
    battery: float | None = None
    on_ac: bool | None = None
    for base in supplies["Battery"]:
        capacity = _read(os.path.join(base, "capacity"))
        if capacity is not None:
            try:
                battery = float(capacity)
            except ValueError:
                pass
        status = _read(os.path.join(base, "status"))
        if status == "Discharging":
            on_ac = False
        elif status in ("Charging", "Full", "Not charging") and on_ac is None:
            on_ac = True
    if on_ac is None:
        for base in supplies["Mains"]:
            online = _read(os.path.join(base, "online"))
            if online is not None:
                on_ac = (on_ac or False) or online == "1"
    return on_ac, battery


def _find_cpu_temperature(root: str = "/sys/class/hwmon") -> str | None:
    """The temperature input of the CPU package sensor (k10temp on AMD, coretemp on Intel)."""
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return None
    for entry in entries:
        base = os.path.join(root, entry)
        try:
            with open(os.path.join(base, "name"), encoding="ascii") as handle:
                name = handle.read().strip()
        except OSError:
            continue
        if name in ("k10temp", "zenpower", "coretemp", "cpu_thermal"):
            path = os.path.join(base, "temp1_input")
            if os.path.isfile(path):
                return path
    return None


def _read_temperature(path: str | None) -> float | None:
    if not path:
        return None
    try:
        with open(path, encoding="ascii") as handle:
            return int(handle.read().strip()) / 1000.0
    except (OSError, ValueError):
        return None


def _gnome_idle() -> Callable[[], float | None] | None:
    """Milliseconds since the last input from GNOME Mutter's IdleMonitor, as seconds; None outside GNOME."""
    try:
        from pydbus import SessionBus  # optional (Linux requirement of Chrysa's MPRIS support)

        monitor = SessionBus().get("org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core")
    except Exception:
        return None

    def read() -> float | None:
        try:
            return monitor.GetIdletime() / 1000.0
        except Exception:
            return None

    return read
