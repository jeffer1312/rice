"""Follows running cargo builds and guesses how long they still need.

cargo hides its progress when it is not on a terminal, so this reads it from outside: which rustc is
running, how many of its object files were already written, and how long the same step took before.
"""
import glob
import hashlib
import json
import os
import re
import statistics
import sys
import time

HZ = os.sysconf("SC_CLK_TCK")
COMPILERS = {"rustc", "clippy-driver"}
LINKERS = {"cc", "gcc", "clang", "collect2", "ld", "ld.bfd", "ld.lld", "lld", "rust-lld", "mold", "wild"}
LIBRARIES = (".rlib", ".so", ".a", ".wasm", ".dll", ".dylib", ".lib")
# "cargo test" and "cargo run" stay alive after the last compiler, so the build ends without them.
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


def children(pid):
    """Names of the direct children. Per thread, because cargo and rustc start programs from workers."""
    lists = [read(path) for path in glob.glob(f"/proc/{pid}/task/*/children")]
    return [info[0] for child in " ".join(lists).split() if (info := stat(child))]


def is_build_script(name):
    return name.startswith(("build-script", "build_script"))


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
        if name in ("crate-name", "crate-type", "out-dir", "emit", "extra-filename", "incremental", "opt-level"):
            out[name] = value
    return out


class Step:
    """One rustc run. Times are seconds since boot, like the ones in /proc."""

    def __init__(self, pid, born, opts):
        self.pid = pid
        self.born = born
        self.slept = 0
        self.crate = opts["crate-name"]
        self.out_dir = opts.get("out-dir", "")
        self.incremental = opts.get("incremental", "")
        self.links = "link" in opts.get("emit", "link")
        self.library = opts.get("crate-type", "bin") != "bin" and "test" not in opts
        kind = "test" if "test" in opts else opts.get("crate-type", "bin")
        self.key = f"{self.crate}|{kind}|{'link' if self.links else 'check'}|{opts.get('opt-level', '0')}"
        self.prefix = self.crate + opts.get("extra-filename", "")
        self.parts = 0

    def previous_parts(self, since):
        """How many object files the last finished run of this same target had."""
        for target in self.targets() if self.incremental else []:
            sessions = [d for d in glob.glob(glob.escape(target) + "/s-*") if os.path.isdir(d)]
            try:
                if not any(d.endswith("-working") and os.stat(d).st_ctime >= since for d in sessions):
                    continue
                finished = [d for d in sessions if not d.endswith("-working")]
                return sum(n.endswith(".o") for n in os.listdir(max(finished, key=os.path.getmtime))) if finished else 0
            except OSError:
                continue
        return 0

    def targets(self):
        """The incremental folder this rustc holds locked, or every one that could be it."""
        for fd in glob.glob(f"/proc/{self.pid}/fd/*"):
            try:
                path = os.readlink(fd)
            except OSError:
                continue
            if path.startswith(self.incremental + "/") and path.endswith(".lock"):
                return [os.path.dirname(path)]
        return glob.glob(f"{glob.escape(self.incremental)}/{self.crate}-*")

    def files(self, boot):
        """Names of what this run wrote so far. ctime, because reused parts are hard links to old files."""
        names = []
        stems = {self.prefix, self.crate, "lib" + self.prefix}
        if self.library:
            stems.add("lib" + self.crate)
        try:
            with os.scandir(self.out_dir) as entries:
                for entry in entries:
                    try:
                        if entry.name.split(".")[0] in stems and entry.stat(follow_symlinks=False).st_ctime >= boot + self.born - 1:
                            names.append(entry.name)
                    except OSError:
                        continue  # rustc removes its parts at the end
        except OSError:
            pass
        return names

    def progress(self, boot):
        """(phase, percent or None)."""
        if not self.links:
            return "analyzing", None
        self.parts = self.parts or self.previous_parts(boot + self.born - 1)
        done = sum(name.startswith(self.prefix) and name.endswith(".rcgu.o") for name in self.files(boot))
        if (self.parts and done >= self.parts) or LINKERS.intersection(children(self.pid)):
            return "linking", None
        if not done:
            return "analyzing", None
        return "generating", int(100 * done / self.parts) if self.parts else None

    def succeeded(self, boot):
        """Whether the final file is there; an error or a cancelled build leaves only the parts."""
        names = self.files(boot)
        if not self.links:
            return any(name.endswith(".rmeta") for name in names)
        if self.library:
            return any(name.endswith(LIBRARIES) for name in names)
        return any(not name.endswith((".o", ".d", ".rmeta", ".rlib")) for name in names)


class Run:
    """One cargo command, from its first compiler to its last."""

    def __init__(self, born, command, project, group):
        self.born = born
        self.command = command
        self.repo = project.split(" · ")[0]
        self.group = group
        self.running = {}
        self.steps = []
        self.failed = False
        self.seen = 0


class Builds:
    def __init__(self, owners):
        self.owners = owners
        self.runs = {}
        self.known = {}
        self.refresh_clock()
        self.asleep = self.uptime - time.monotonic()
        try:
            self.history = json.loads(read(HISTORY) or "{}")
        except ValueError:
            self.history = {}

    def refresh_clock(self):
        self.uptime = time.clock_gettime(time.CLOCK_BOOTTIME)
        self.boot = time.time() - self.uptime

    def poll(self):
        """Cheap enough for every tick: only looks inside processes it has not seen twice."""
        self.refresh_clock()
        slept = self.uptime - time.monotonic() - self.asleep
        self.asleep += slept
        pids = {int(name) for name in os.listdir("/proc") if name.isdigit()}
        for pid, run in list(self.runs.items()):
            run.seen += slept
            for step in run.steps:
                step.slept += slept
            for step_pid in [p for p in run.running if p not in pids]:
                run.failed |= not run.running.pop(step_pid).succeeded(self.boot)
        self.known = {pid: times for pid, times in self.known.items() if pid in pids}
        for pid in pids:
            times = self.known.get(pid, 0)
            # Twice, because a process keeps its parent's name until it starts the real program.
            if times < 2:
                self.known[pid] = times + 1
                self.inspect(pid)
        for pid, run in list(self.runs.items()):
            if run.running or any(map(is_build_script, children(pid))):
                run.seen = self.uptime
            elif pid not in pids or self.uptime - run.seen > IDLE_LIMIT:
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
            if is_build_script(above[0]):
                return  # only probing what the compiler supports; failing is normal there
            parent = above[1]
        if not above or above[0] != "cargo":
            return
        opts = options(read(f"/proc/{pid}/cmdline").split("\0"))
        if opts.get("crate-name", "___") == "___":
            return
        run = self.runs.get(parent)
        if not run:
            run = self.runs[parent] = Run(above[2] / HZ, self.command(parent), self.owners.project(parent),
                                          self.group(parent))
        if pid not in run.running:
            step = Step(pid, start / HZ, opts)
            run.running[pid] = step
            run.steps.append(step)

    def group(self, pid):
        """The popup row this build belongs to."""
        chain = {}
        while pid > 1 and (info := stat(pid)):
            chain[pid] = {"name": info[0], "ppid": info[1], "start": info[2], "kernel": False}
            pid = info[1]
        return self.owners.owner(next(iter(chain)), chain)[0] if chain else ""

    @staticmethod
    def command(pid):
        """Identifies the command without keeping it: arguments can carry tokens and passwords."""
        args = [a for a in read(f"/proc/{pid}/cmdline").split("\0") if a]
        names = [os.path.basename(a) for a in args]
        args = args[names.index("cargo") + 1:] if "cargo" in names else args[1:]
        args = args[:args.index("--")] if "--" in args else args
        # The same build from another worktree or with another job limit is still the same build.
        text = " ".join(re.sub(r"\S*/", "", a) for a in args)
        text = re.sub(r"(^| )(-j ?\d+|--jobs[ =]\d+)", "", text)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def finish(self, run):
        if run.failed:
            return
        steps = self.history.setdefault(run.repo, {})
        for step in run.steps:
            left = run.seen - step.born - step.slept
            # Every package calls its build script the same, so their times would get mixed up.
            if left < 5 or step.crate.startswith("build_script_"):
                continue
            past = steps.setdefault(step.key, [])
            past.insert(0, {"command": run.command, "left": round(left)})
            del past[KEPT_RUNS:]
        try:
            os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
            with open(HISTORY + ".tmp", "w") as f:
                json.dump(self.history, f, indent=1)
            os.replace(HISTORY + ".tmp", HISTORY)
        except OSError as error:
            print(f"build times not saved: {error}", file=sys.stderr)

    def left(self, run, step):
        """Median time this command took from this step to its end, minus what already passed."""
        past = self.history.get(run.repo, {}).get(step.key, [])
        same = [p["left"] for p in past if p["command"] == run.command][:5]
        return statistics.median(same) - (self.uptime - step.born - step.slept) if same else None

    def report(self):
        """One entry per popup row; with several cargos in it, the one that should end last."""
        out = {}
        for run in self.runs.values():
            if not run.running:
                continue
            # The oldest compiler is the one holding the rest of the build.
            step = min(run.running.values(), key=lambda s: s.born)
            phase, percent = step.progress(self.boot)
            known = [left for s in run.running.values() if (left := self.left(run, s)) is not None]
            entry = {
                "group": run.group,
                "crate": step.crate,
                "others": len(run.running) - 1,
                "phase": phase,
                "percent": percent,
                "elapsed": self.uptime - run.born,
                "stepElapsed": self.uptime - step.born,
                "left": max(known) if known else None,
            }
            other = out.get(run.group)
            if other:
                order = lambda e: float("inf") if e["left"] is None else e["left"]
                compilers = entry["others"] + other["others"] + 1
                entry = {**max(entry, other, key=order), "others": compilers}
            out[run.group] = entry
        return list(out.values())
