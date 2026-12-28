#!/usr/bin/env python3
"""Feeds the bar's resources popup with JSON lines.

Every tick prints the machine totals. After "watch" on stdin each tick also scans the processes;
"idle" stops that. Closing stdin ends the program.
"""
import collections
import glob
import json
import os
import re
import select
import sys
import time

sys.dont_write_bytecode = True  # quickshell watches this folder
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from builds import Builds

INTERVAL = 3
HZ = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
METRICS = ("cpu", "mem", "swap", "disk")
MAX_EVENTS = 20

BUILD_NAMES = {
    "cargo", "rustc", "rustdoc", "ld", "ld.lld", "ld.bfd", "rust-lld", "lld", "mold", "cc", "cc1", "cc1plus",
    "gcc", "g++", "c++", "clang", "clang++", "collect2", "as", "go", "make", "ninja", "cmake", "sccache",
    "tsc", "esbuild", "msbuild", "VBCSCompiler", "makepkg", "gradle",
}
BUILD_SCRIPTS = re.compile(r"(^|/)(tsc|vite|webpack|vitest|jest|esbuild|turbo|rollup)(\.[cm]?js)?$")
BUILD_DOTNET = re.compile(r"^(build|test|publish|msbuild)$|MSBuild\.dll$|VBCSCompiler\.dll$")
AGENTS = {"claude": "Claude", "codex": "Codex", "opencode": "OpenCode", "gemini": "Gemini", "kimi": "Kimi"}
INTERPRETERS = {"python", "python3", "node", "node-MainThread", "MainThread", "bash", "sh", "java", "bun", "AppRun"}
# Processes that only launch others: whatever they start is an app of its own.
LAUNCHERS = {"systemd", "init", "Hyprland", "start-hyprland", "sddm", "sddm-helper", "tmux: server"}
APPS = {
    "chrome": ("Chrome", "public"), "firefox": ("Firefox", "public"), "qs": ("Bar (qs)", "toolbar"),
    "Hyprland": ("Hyprland", "desktop_windows"), "slack": ("Slack", "forum"), "code": ("VS Code", "code"),
    "kitty": ("Kitty", "terminal"), "dockerd": ("Docker", "deployed_code"),
    "containerd": ("Docker", "deployed_code"), "containerd-shim": ("Docker", "deployed_code"),
}


def read(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def number(path):
    try:
        return int(read(path))
    except ValueError:
        return 0


def fields(path):
    """"Name: 123 kB" and "name 123" files as a dict."""
    out = {}
    for line in read(path).splitlines():
        parts = line.replace(":", " ").split()
        if len(parts) >= 2 and parts[1].isdigit():
            out[parts[0]] = int(parts[1])
    return out


def find_sensor(chip, label):
    for hwmon in glob.glob("/sys/class/hwmon/hwmon*"):
        if read(hwmon + "/name").strip() != chip:
            continue
        for path in glob.glob(hwmon + "/temp*_label"):
            if read(path).strip().startswith(label):
                return path[: -len("_label")]
    return None


CPU_SENSOR = find_sensor("coretemp", "Package") or find_sensor("k10temp", "Tctl")
DISK_SENSOR = find_sensor("nvme", "Composite")
FREQ_DIRS = glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq")


def average_ghz(name):
    values = [v for v in (number(f"{d}/{name}") for d in FREQ_DIRS) if v]
    return sum(values) / len(values) / 1e6 if values else 0


BASE_GHZ = average_ghz("base_frequency")
MAX_GHZ = max([number(d + "/cpuinfo_max_freq") for d in FREQ_DIRS] or [0]) / 1e6


def temperature(sensor):
    if not sensor:
        return 0, 0
    return number(sensor + "_input") / 1000, number(sensor + "_crit") / 1000


def near_limit():
    now, limit = temperature(CPU_SENSOR)
    return limit > 0 and now >= limit - 10


def pressure(kind, level):
    match = re.search(rf"^{level} .*total=(\d+)", read("/proc/pressure/" + kind), re.M)
    return int(match[1]) if match else 0


def machine():
    """Cumulative counters of the whole machine."""
    cpu = [int(x) for x in read("/proc/stat").split("\n", 1)[0].split()[1:9]]
    # Listed every time: a USB disk can show up after the bar started.
    physical = {path.split("/")[3] for path in glob.glob("/sys/block/*/device")}
    disks = {}
    for line in read("/proc/diskstats").splitlines():
        p = line.split()
        if p[2] in physical:
            disks[p[2]] = (int(p[5]) * 512, int(p[9]) * 512, int(p[12]))
    vm = fields("/proc/vmstat")
    return {
        "at": time.monotonic(),
        "total": sum(cpu),
        "idle": cpu[3],
        "wait": cpu[4],
        "disks": disks,
        "swapIn": vm.get("pswpin", 0) * PAGE,
        "swapOut": vm.get("pswpout", 0) * PAGE,
        "throttle": number("/sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_total_time_ms"),
        "psiCpu": pressure("cpu", "some"),
        "psiMem": pressure("memory", "full"),
        "psiIo": pressure("io", "full"),
    }


def rates(old, new):
    ticks = max(1, new["total"] - old["total"])
    seconds = max(0.001, new["at"] - old["at"])
    per_second = {k: max(0, new[k] - old[k]) / seconds for k in ("swapIn", "swapOut", "throttle")}
    disks = [
        [max(0, b - a) / seconds for a, b in zip(old["disks"][name], new["disks"][name])]
        for name in new["disks"] if name in old["disks"]
    ]
    # Pressure counters are in microseconds, the disk one in milliseconds.
    stalled = {k: max(0, new[k] - old[k]) / seconds / 1e4 for k in ("psiCpu", "psiMem", "psiIo")}
    wait = 100 * max(0, new["wait"] - old["wait"]) / ticks
    idle = 100 * max(0, new["idle"] - old["idle"]) / ticks
    return {
        **per_second,
        **stalled,
        "work": max(0, 100 - wait - idle),
        "wait": wait,
        "read": sum(d[0] for d in disks),
        "write": sum(d[1] for d in disks),
        "busy": min(100, max((d[2] for d in disks), default=0) / 10),
    }


def find_cause(r, ghz, near_limit):
    if r["psiMem"] >= 10 or (r["swapIn"] >= 20 << 20 and r["psiMem"] >= 5):
        return "memory"
    if r["psiIo"] >= 20 or r["wait"] >= 40:
        return "disk"
    below_normal = 0 < ghz < BASE_GHZ
    # The kernel only adds to the throttle counter when an episode ends, so a long one shows up as
    # a low clock next to the temperature limit.
    if r["work"] >= 80 and (r["throttle"] >= 50 or (below_normal and near_limit)):
        return "heat"
    if r["work"] >= 80 and below_normal:
        return "slow"
    if r["work"] >= 90 and r["psiCpu"] >= 30:
        return "cpu"
    return ""


def memory():
    info = fields("/proc/meminfo")
    kb = lambda key: info.get(key, 0) * 1024
    on_disk = 0
    for line in read("/proc/swaps").splitlines()[1:]:
        p = line.split()
        if not p[0].startswith("/dev/zram"):
            on_disk += int(p[-2]) * 1024
    return {
        "used": kb("MemTotal") - kb("MemAvailable"),
        "total": kb("MemTotal"),
        "swapUsed": kb("SwapTotal") - kb("SwapFree"),
        "swapTotal": kb("SwapTotal"),
        "swapOnDisk": on_disk,
    }


def scan(old, with_swap):
    """Cumulative counters per process. "dead" is what its finished children had used."""
    procs = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        stat = read(f"/proc/{entry}/stat")
        if not stat:
            continue
        pid = int(entry)
        end = stat.rindex(")")
        f = stat[end + 2:].split()
        p = {
            "name": stat[stat.index("(") + 1:end],
            "ppid": int(f[1]),
            "own": int(f[11]) + int(f[12]),
            "dead": int(f[13]) + int(f[14]),
            "start": int(f[19]),
            "mem": 0,
            "swap": 0,
            "io": 0,
        }
        p["kernel"] = pid == 2 or p["ppid"] == 2
        if not p["kernel"]:
            before = old.get(pid)
            before = before if before and before["start"] == p["start"] else None
            pages = read(f"/proc/{entry}/statm").split()
            if len(pages) > 2:
                # Shared pages would be counted once per process.
                p["mem"] = max(0, int(pages[1]) - int(pages[2])) * PAGE
            io = fields(f"/proc/{entry}/io")
            p["io"] = io["read_bytes"] + io["write_bytes"] if "write_bytes" in io else before["io"] if before else 0
            if with_swap:
                p["swap"] = fields(f"/proc/{entry}/status").get("VmSwap", 0) * 1024
        procs[pid] = p
    return procs


def usage(old, new):
    """pid -> (own cpu ticks, finished children's cpu ticks, io bytes) between two scans."""
    alive = lambda pid: pid in new and new[pid]["start"] == old[pid]["start"]
    # A finished process hands its whole life to the parent; discount what earlier scans already showed.
    seen = collections.defaultdict(lambda: [0, 0])
    for pid, p in old.items():
        if alive(pid):
            continue
        heir = p["ppid"]
        while heir in old and not alive(heir):
            heir = old[heir]["ppid"]
        seen[heir][0] += p["own"] + p["dead"]
        seen[heir][1] += p["io"]
    out = {}
    for pid, p in new.items():
        before = old[pid] if pid in old and alive(pid) else {"own": 0, "dead": 0, "io": 0}
        out[pid] = (
            max(0, p["own"] - before["own"]),
            max(0, p["dead"] - before["dead"] - seen[pid][0]),
            max(0, p["io"] - before["io"] - seen[pid][1]),
        )
    return out


class Owners:
    """Decides which app, agent or project each process belongs to."""

    def __init__(self):
        self.args = {}
        self.projects = {}

    def forget(self, procs):
        self.args = {k: v for k, v in self.args.items() if k[0] in procs and procs[k[0]]["start"] == k[1]}

    def cmdline(self, pid, p):
        key = (pid, p["start"])
        if key not in self.args:
            self.args[key] = [a for a in read(f"/proc/{pid}/cmdline").split("\0") if a]
        return self.args[key]

    def builds(self, pid, p):
        name = p["name"]
        if name in BUILD_NAMES:
            return True
        if name not in INTERPRETERS and name != "dotnet":
            return False
        args = self.cmdline(pid, p)[1:4]
        if name == "dotnet":
            return any(BUILD_DOTNET.search(a) for a in args)
        if name == "java":
            return any("gradle" in a.lower() for a in self.cmdline(pid, p))
        return any(BUILD_SCRIPTS.search(a) for a in args)

    def label(self, pid, p):
        if p["name"] not in INTERPRETERS:
            return p["name"]
        args = self.cmdline(pid, p)[1:]
        python = p["name"].startswith("python")
        shell = p["name"] in ("bash", "sh")
        for i, arg in enumerate(args):
            if python and arg == "-m" and i + 1 < len(args):
                return args[i + 1]
            inline = re.fullmatch(r"-[a-zA-Z]*c", arg) if python or shell else arg in ("-e", "-p", "--eval", "--print")
            if inline and p["name"] != "java":
                return p["name"]
            if (python or shell) and not arg.startswith("-"):
                return os.path.basename(arg.rstrip("/"))[:60] or p["name"]
            if not arg.startswith("-") and "/" in arg and len(arg) < 200:
                return os.path.basename(arg.rstrip("/")) or p["name"]
        return p["name"]

    def project(self, pid):
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return ""
        if cwd not in self.projects:
            self.projects[cwd] = self.find_project(cwd)
        return self.projects[cwd]

    @staticmethod
    def find_project(cwd):
        path = cwd
        while path not in ("/", "", os.path.expanduser("~")):
            git = path + "/.git"
            if os.path.isdir(git):
                return os.path.basename(path)
            if os.path.isfile(git):
                repo = re.search(r"([^/]+)/\.git/worktrees/", read(git))
                return f"{repo[1]} · {os.path.basename(path)}" if repo else os.path.basename(path)
            path = os.path.dirname(path)
        return "" if cwd == os.path.expanduser("~") else os.path.basename(cwd)

    def owner(self, pid, procs):
        """(id, group description, opened by)."""
        if procs[pid]["kernel"]:
            return "kernel", {"name": "Linux kernel", "icon": "settings"}, ""
        app, build, agent, hangar = pid, None, "", False
        q = pid
        while q in procs and q > 1:
            p = procs[q]
            if p["name"] in LAUNCHERS and q != pid:
                break
            app = q
            if p["name"] in AGENTS:
                agent = p["name"]
                break
            if p["name"].startswith("hangar-"):
                hangar = True
                break
            if self.builds(q, p):
                build = q
            q = p["ppid"]
        if build:
            project = self.project(build)
            return f"build:{project}", {"name": "Build", "icon": "build", "detail": project}, AGENTS.get(agent, "")
        if agent:
            return agent, {"name": AGENTS[agent], "icon": "smart_toy"}, ""
        if hangar:
            return "hangar", {"name": "Hangar", "icon": "dns"}, ""
        name = self.label(app, procs[app])
        title, icon = APPS.get(name, (name, "apps"))
        return title, {"name": title, "icon": icon}, ""


def tmp_files():
    """(bytes in RAM, bytes in swap) of a /tmp that lives in memory."""
    if not re.search(r"^\S+ /tmp tmpfs ", read("/proc/mounts"), re.M):
        return 0, 0
    s = os.statvfs("/tmp")
    size = (s.f_blocks - s.f_bfree) * s.f_frsize
    in_ram = min(size, fields("/proc/meminfo").get("Shmem", 0) * 1024)
    return in_ram, size - in_ram


def group(old, new, ticks, seconds, owners):
    uptime = float(read("/proc/uptime").split()[0])
    used = usage(old, new)
    groups = {}
    for pid, p in new.items():
        own, dead, io = used[pid]
        if not (own or dead or io or p["mem"] or p["swap"]):
            continue
        key, info, opened_by = owners.owner(pid, new)
        g = groups.setdefault(key, {
            "id": key, "detail": "", **info, "openedBy": "", "age": 0, "count": 0, "main": 0,
            **dict.fromkeys(METRICS, 0), "rows": {},
        })
        g["openedBy"] = g["openedBy"] or opened_by
        g["age"] = max(g["age"], uptime - p["start"] / HZ)
        g["count"] += 1
        g["main"] += p["name"] == key
        label = p["name"].split("/")[0] if p["kernel"] else owners.label(pid, p)
        detail = owners.project(pid) if key in AGENTS else ""
        values = {"cpu": 100 * own / ticks, "mem": p["mem"], "swap": p["swap"], "disk": io / seconds}
        add_row(g, label, detail, values, 1)
        if dead:
            add_row(g, "", "", {"cpu": 100 * dead / ticks, "mem": 0, "swap": 0, "disk": 0}, 0)
    tmp, tmp_swapped = tmp_files()
    if tmp or tmp_swapped:
        groups["tmp"] = {
            "id": "tmp", "name": "Files in /tmp", "icon": "folder", "detail": "", "openedBy": "", "age": 0,
            "count": 0, "main": 0, "cpu": 0, "mem": tmp, "swap": tmp_swapped, "disk": 0, "rows": {},
        }
    return groups


def add_row(g, name, detail, values, count):
    row = g["rows"].setdefault((name, detail), {
        "name": name, "detail": detail, "count": 0, **dict.fromkeys(METRICS, 0),
    })
    row["count"] += count
    for m in METRICS:
        row[m] += values[m]
        g[m] += values[m]


def biggest(groups):
    """The groups that lead any column, each with the processes that lead any column inside it."""
    picked = {g["id"]: g for m in METRICS for g in sorted(groups.values(), key=lambda g: -g[m])[:7] if g[m] > 0}
    out = []
    for g in picked.values():
        rows = {}
        for m in METRICS:
            for key, row in sorted(g["rows"].items(), key=lambda kv: -kv[1][m])[:4]:
                if row[m] > 0:
                    rows[key] = row
        out.append({**g, "rows": list(rows.values())})
    return out


def culprit(groups, cause, disk_rate):
    metric = {"memory": "mem", "disk": "disk"}.get(cause, "cpu")
    candidates = [g for g in groups.values() if g["id"] != "kernel"]
    top = max(candidates, key=lambda g: g[metric], default=None)
    if cause == "disk" and sum(g["disk"] for g in candidates) < disk_rate / 2:
        # Disk use of other users' processes is not readable, so nobody listed explains the total.
        return {"name": "a system process", "detail": ""}
    if not top or top[metric] <= 0:
        return None
    return {"name": top["name"], "detail": top["detail"]}


class Monitor:
    def __init__(self):
        self.history = collections.deque([machine()], maxlen=4)
        self.owners = Owners()
        self.builds = Builds(self.owners)
        self.procs = None
        self.procs_at = None
        self.disk_rate = 0
        self.watching = False
        self.cause = ""
        self.events = []
        self.pending = 0
        self.quiet = 0

    def scan(self):
        before, at = self.procs, self.procs_at
        now = machine()
        with_swap = memory()["swapUsed"] > 0
        self.procs, self.procs_at = scan(before or {}, with_swap), now
        self.owners.forget(self.procs)
        if before is None:
            return None
        flow = rates(at, now)
        self.disk_rate = flow["read"] + flow["write"]
        return group(before, self.procs, max(1, now["total"] - at["total"]), max(0.001, now["at"] - at["at"]),
                     self.owners)

    def fresh_groups(self):
        """Groups for a moment when no earlier scan is recent enough to compare with."""
        self.procs = None
        self.scan()
        time.sleep(0.7)
        return self.scan()

    def track(self, cause, groups):
        """Opens a slowdown after two bad ticks in a row and closes it after two good ones."""
        current = self.events[0] if self.events and not self.events[0]["end"] else None
        now = time.time()
        if current and {cause, current["cause"]} == {"heat", "slow"}:
            # One hot spell moves between the two; it is still the same slowdown.
            current["cause"] = cause = "heat"
        if current and cause != current["cause"]:
            self.quiet += 1
            if self.quiet >= 2:
                current["end"] = now - INTERVAL
                current = None
        else:
            self.quiet = 0
        if current or not cause:
            self.pending = 0
            return
        self.pending += 1
        if self.pending < 2:
            return
        self.pending = self.quiet = 0
        if groups is None:
            groups = self.fresh_groups()
        event = {"cause": cause, "start": now - INTERVAL, "end": 0, "culprit": culprit(groups, cause, self.disk_rate)}
        self.events = [event, *self.events][:MAX_EVENTS]

    def tick(self):
        self.history.append(machine())
        ghz = average_ghz("scaling_cur_freq")
        # Averaged over the last ticks so a single busy moment is not reported as a slowdown.
        self.cause = find_cause(rates(self.history[0], self.history[-1]), ghz, near_limit())
        groups = self.scan() if self.watching else None
        self.track(self.cause, groups)
        if not self.watching:
            self.procs = None
        self.report(rates(self.history[-2], self.history[-1]), ghz, groups)

    def first_look(self):
        """Fills a popup that just opened, outside the regular ticks and their history."""
        before = machine()
        groups = self.fresh_groups()
        self.report(rates(before, machine()), average_ghz("scaling_cur_freq"), groups, extra=True)

    def report(self, last, ghz, groups, extra=False):
        cause = self.cause
        self.builds.poll()
        cpu_temp, cpu_limit = temperature(CPU_SENSOR)
        disk_temp, disk_limit = temperature(DISK_SENSOR)
        space = os.statvfs("/")
        out = {
            **last,
            "cause": cause,
            "extra": extra,
            "culprit": culprit(groups, cause, self.disk_rate) if groups else None,
            "ghz": ghz, "baseGhz": BASE_GHZ, "maxGhz": MAX_GHZ,
            "cpuTemp": cpu_temp, "cpuLimit": cpu_limit, "diskTemp": disk_temp, "diskLimit": disk_limit,
            "diskFree": space.f_bavail * space.f_frsize, "diskTotal": space.f_blocks * space.f_frsize,
            "memory": memory(),
            "events": self.events[:3],
            "builds": self.builds.report(),
        }
        if groups is not None:
            out["groups"] = biggest(groups)
        print(json.dumps(out), flush=True)

    def run(self):
        last_tick = time.monotonic()
        next_tick = last_tick + INTERVAL
        unread = b""
        while True:
            ready, _, _ = select.select([sys.stdin], [], [], max(0, next_tick - time.monotonic()))
            if not ready:
                last_tick = time.monotonic()
                next_tick = last_tick + INTERVAL
                self.tick()
                continue
            # Unbuffered on purpose: select() cannot see lines waiting in sys.stdin's buffer.
            data = os.read(sys.stdin.fileno(), 4096)
            if not data:
                return
            *commands, unread = (unread + data).split(b"\n")
            if not commands:
                continue
            self.watching = commands[-1].strip() == b"watch"
            if self.watching:
                self.first_look()
                # Leaves the next scan a full second to compare, without letting hovers starve the ticks.
                next_tick = min(max(next_tick, time.monotonic() + 1), last_tick + 2 * INTERVAL)


if __name__ == "__main__":
    try:
        Monitor().run()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
