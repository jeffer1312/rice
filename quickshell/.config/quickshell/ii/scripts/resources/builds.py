"""Follows running cargo builds and guesses how long they still need.

cargo hides its progress when it is not on a terminal, so this reads it from outside: which rustc is
running, how many of its object files were already written, and how long the same step took before.
"""
import glob
import json
import os
import re
import statistics
import time

HZ = os.sysconf("SC_CLK_TCK")
COMPILERS = {"rustc", "clippy-driver"}
# Build scripts can keep cargo busy between two compilers; a test run after the build lasts longer.
IDLE_LIMIT = 60
KEPT_RUNS = 12
HISTORY = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "quickshell", "build-times.json"
)


def read(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def stat(pid):
    """(name, parent, start tick) or None."""
    text = read(f"/proc/{pid}/stat")
    if not text:
        return None
    end = text.rindex(")")
    f = text[end + 2:].split()
    return text[text.index("(") + 1:end], int(f[1]), int(f[19])


def options(args):
    """The rustc options this module needs; "-C name=value" ends up under its name."""
    out = {}
    it = iter(args)
    for arg in it:
        if arg in ("-C", "--codegen"):
            arg = next(it, "")
        elif arg.startswith("-C") and "=" in arg:
            arg = arg[2:]
        elif arg == "--test":
            out["test"] = "1"
            continue
        elif arg in ("--crate-name", "--crate-type", "--out-dir", "--emit"):
            out[arg[2:]] = next(it, "")
            continue
        elif arg.startswith("--"):
            arg = arg[2:]
        name, _, value = arg.partition("=")
        if name in ("crate-name", "crate-type", "out-dir", "emit", "extra-filename", "incremental", "codegen-units",
                    "opt-level"):
            out[name] = value
    return out


class Step:
    """One rustc run."""

    def __init__(self, pid, start, opts):
        self.pid = pid
        self.start = start
        self.crate = opts["crate-name"]
        self.out_dir = opts.get("out-dir", "")
        self.links = "link" in opts.get("emit", "link")
        self.library = opts.get("crate-type", "bin") != "bin" and "test" not in opts
        kind = "test" if "test" in opts else opts.get("crate-type", "bin")
        self.key = f"{self.crate}|{kind}|{'link' if self.links else 'check'}|{opts.get('opt-level', '0')}"
        self.prefix = self.crate + opts.get("extra-filename", "")
        self.parts = self.expected_parts(opts) if self.links else 0

    def expected_parts(self, opts):
        sessions = [d for d in glob.glob(f"{opts.get('incremental') or '/nonexistent'}/{self.crate}-*/s-*")
                    if not d.endswith("-working") and os.path.isdir(d)]
        if sessions:
            try:
                return sum(name.endswith(".o") for name in os.listdir(max(sessions, key=os.path.getmtime)))
            except OSError:
                return 0
        units = opts.get("codegen-units", "")
        return int(units) if units.isdigit() else 0

    def files(self):
        """Names of what this run wrote so far. ctime, because reused parts are hard links to old files."""
        try:
            with os.scandir(self.out_dir) as entries:
                return [e.name for e in entries
                        if self.crate in e.name and e.stat(follow_symlinks=False).st_ctime >= self.start]
        except OSError:
            return []

    def progress(self):
        """(phase, percent or None)."""
        if not self.links:
            return "analyzing", None
        done = sum(name.startswith(self.prefix) and name.endswith(".rcgu.o") for name in self.files())
        if not done:
            return "analyzing", None
        if self.parts and done >= self.parts:
            return "linking", None
        return "generating", int(100 * done / self.parts) if self.parts else None

    def succeeded(self):
        """Whether the final file is there; an error or a cancelled build leaves only the parts."""
        wanted = (".rmeta",) if not self.links else (".rlib", ".so", ".a") if self.library else ("",)
        return any(name.endswith(wanted) and not name.endswith((".o", ".d")) for name in self.files())


class Run:
    """One cargo command, from its first compiler to its last."""

    def __init__(self, pid, start, command, project):
        self.pid = pid
        self.start = start
        self.command = command
        self.project = project
        self.repo = project.split(" · ")[0]
        self.running = {}
        self.last = []
        self.steps = []
        self.seen = time.time()


class Builds:
    def __init__(self, owners):
        self.owners = owners
        self.runs = {}
        self.known = {}
        self.boot = time.time() - float(read("/proc/uptime").split()[0])
        try:
            self.history = json.loads(read(HISTORY) or "{}")
        except ValueError:
            self.history = {}

    def poll(self):
        """Cheap enough for every tick: only looks inside processes it has not seen twice."""
        now = time.time()
        pids = {int(name) for name in os.listdir("/proc") if name.isdigit()}
        self.known = {pid: times for pid, times in self.known.items() if pid in pids}
        for pid in pids:
            times = self.known.get(pid, 0)
            # Twice, because a process keeps its parent's name until it starts the real program.
            if times < 2:
                self.known[pid] = times + 1
                self.inspect(pid)
        for pid, run in list(self.runs.items()):
            for step_pid in [p for p in run.running if p not in pids]:
                del run.running[step_pid]
            if run.running:
                run.seen = now
                run.last = list(run.running.values())
            elif pid not in pids or now - run.seen > IDLE_LIMIT:
                self.finish(run)
                del self.runs[pid]

    def inspect(self, pid):
        info = stat(pid)
        if not info or info[0] not in COMPILERS:
            return
        name, parent, start = info
        for _ in range(4):
            above = stat(parent)
            if not above or above[0] == "cargo":
                break
            parent = above[1]
        if not above or above[0] != "cargo":
            return
        opts = options(read(f"/proc/{pid}/cmdline").split("\0"))
        if opts.get("crate-name", "___") == "___":
            return
        run = self.runs.get(parent)
        if not run:
            run = self.runs[parent] = Run(parent, self.boot + above[2] / HZ, self.command(parent),
                                          self.owners.project(parent))
        if pid not in run.running:
            step = Step(pid, self.boot + start / HZ, opts)
            run.running[pid] = step
            run.steps.append(step)

    @staticmethod
    def command(pid):
        args = [a for a in read(f"/proc/{pid}/cmdline").split("\0") if a]
        names = [os.path.basename(a) for a in args]
        args = args[names.index("cargo") + 1:] if "cargo" in names else args[1:]
        # The same build from another worktree or with another job limit is still the same build.
        text = " ".join(re.sub(r"\S*/", "", a) for a in args)
        return re.sub(r"(^| )(-j ?\d+|--jobs[ =]\d+)", "", text)[:300]

    def finish(self, run):
        if not run.last or not all(step.succeeded() for step in run.last):
            return
        steps = self.history.setdefault(run.repo, {})
        for step in run.steps:
            left = run.seen - step.start
            if left < 5:
                continue
            past = steps.setdefault(step.key, [])
            past.insert(0, {"command": run.command, "left": round(left)})
            del past[KEPT_RUNS:]
        os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
        with open(HISTORY + ".tmp", "w") as f:
            json.dump(self.history, f, indent=1)
        os.replace(HISTORY + ".tmp", HISTORY)

    def usual(self, run, step):
        """Median time from the start of this step to the end of the whole build."""
        past = self.history.get(run.repo, {}).get(step.key, [])
        same = [p["left"] for p in past if p["command"] == run.command]
        times = (same or [p["left"] for p in past])[:5]
        return statistics.median(times) if times else None

    def report(self):
        now = time.time()
        out = []
        for run in self.runs.values():
            if not run.running:
                continue
            # The oldest compiler is the one holding the rest of the build.
            step = min(run.running.values(), key=lambda s: s.start)
            phase, percent = step.progress()
            ends = [s.start + usual for s in run.running.values() if (usual := self.usual(run, s)) is not None]
            out.append({
                "project": run.project,
                "crate": step.crate,
                "others": len(run.running) - 1,
                "phase": phase,
                "percent": percent,
                "elapsed": now - run.start,
                "stepElapsed": now - step.start,
                "left": max(ends) - now if ends else None,
            })
        return out
