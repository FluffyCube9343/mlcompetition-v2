# The runner's main process. Runs ONE step of ONE submission:
# clean, download, start wrapper.py, watch it, kill it, upload the results, clean.
#
# It has no AWS permissions. It gets temporary links to exactly the files it needs,
# and never passes them on to the team's code.

import ctypes
import json
import os
import resource
import shutil
import signal
import stat
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ON_LAMBDA = "AWS_LAMBDA_FUNCTION_NAME" in os.environ
SCRATCH = "/tmp/run"
WORK = f"{SCRATCH}/work"            # the team's files; their code runs in here
RESULTS = f"{SCRATCH}/results.jsonl"
ERROR = f"{SCRATCH}/error"
PRINTED = f"{SCRATCH}/printed"
MAX_PRINTED = 100_000               # bytes of the team's printed output to keep

PR_SET_DUMPABLE, PR_SET_CHILD_SUBREAPER = 4, 36


def harden():
    libc = ctypes.CDLL(None, use_errno=True)
    # the team's code can't read this process's memory or environment
    if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise RuntimeError("could not protect the runner process")
    # processes the team leaves behind come back to us, so we can find and kill them
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise RuntimeError("could not take over orphaned processes")


def descendants():
    parents = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/stat") as f:
                parents[int(pid)] = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError):
            pass
    found, frontier = [], {os.getpid()}
    while frontier:
        frontier = {pid for pid, parent in parents.items() if parent in frontier}
        found += frontier
    return found


def memory_in_use(pids):
    pages = 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/statm") as f:
                pages += int(f.read().split()[1])
        except (OSError, IndexError):
            pass
    return pages * resource.getpagesize() / 1048576


def kill_everything():
    for _ in range(200):
        for pid in descendants():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return
        time.sleep(0.01)
    os._exit(1)  # something won't die: AWS replaces this whole environment


def wipe():
    base = "/tmp" if ON_LAMBDA else SCRATCH
    os.makedirs(base, exist_ok=True)
    for entry in os.scandir(base):
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)
        else:
            os.unlink(entry.path)
    if ON_LAMBDA and os.listdir("/tmp"):
        os._exit(1)


def download(link, path):
    with urllib.request.urlopen(link, timeout=30) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)


def upload(path, link):
    with open(path, "rb") as f:
        request = urllib.request.Request(link, data=f, method="PUT", headers={
            "Content-Length": str(os.path.getsize(path)),
            "Content-Type": "application/octet-stream"})
        urllib.request.urlopen(request, timeout=60).close()


def is_plain_file(path):
    # the team's code could leave a shortcut to some other file here
    try:
        return stat.S_ISREG(os.lstat(path).st_mode) and os.path.realpath(path) == path
    except OSError:
        return False


def read_text(path, limit, tail=False):
    if not is_plain_file(path):
        return ""
    with open(path, "rb") as f:
        if tail:
            f.seek(max(0, os.path.getsize(path) - limit))
        return f.read(limit).decode("utf-8", "replace").strip()


def run_team_code(step, input_path, limits):
    """Returns (seconds, memory_mb, error or None)."""
    seconds, memory_mb = limits["seconds"], limits["memory_mb"]
    file_cap = int(limits["max_output_mb"] * 1048576)

    def child_limits():
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_cap, file_cap))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    # built from scratch, so no AWS keys are passed on
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": WORK, "TMPDIR": WORK,
           "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    if "LD_LIBRARY_PATH" in os.environ:
        env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    job = json.dumps({"file": step["file"], "call": step["call"], "returns": step["returns"],
                      "input": input_path, "results": RESULTS, "error": ERROR})

    error, peak, next_check = None, 0.0, 0.0
    with open(PRINTED, "wb") as printed:
        start = time.monotonic()
        child = subprocess.Popen(
            [sys.executable, f"{HERE}/wrapper.py", job], cwd=WORK, env=env,
            stdin=subprocess.DEVNULL, stdout=printed, stderr=subprocess.STDOUT,
            start_new_session=True, preexec_fn=child_limits)
        try:
            while True:
                pid, status, usage = os.wait4(child.pid, os.WNOHANG)
                elapsed = time.monotonic() - start
                if pid:
                    child.returncode = os.waitstatus_to_exitcode(status)
                    peak = max(peak, usage.ru_maxrss / 1024)
                    if child.returncode:
                        error = read_text(ERROR, 1000) or f"{step['file']} stopped unexpectedly"
                    break
                if elapsed > seconds:
                    error = f"over the {seconds} second limit"
                    break
                if elapsed >= next_check:
                    peak = max(peak, memory_in_use(descendants()))
                    next_check = elapsed + 0.02
                if peak > memory_mb:
                    break
                time.sleep(0.002)
        finally:
            kill_everything()
            if child.returncode is None:
                child.returncode = -9
    if peak > memory_mb:
        error = f"over the {memory_mb} MB memory limit"
    if not error:
        if not is_plain_file(RESULTS):
            error = "the results file is missing or was tampered with"
        elif os.path.getsize(RESULTS) > file_cap:
            error = f"results are over the {limits['max_output_mb']} MB limit"
    return round(elapsed, 3), round(peak, 1), error


def handler(event, context):
    harden()
    kill_everything()
    wipe()
    try:
        os.makedirs(WORK)
        for f in event["team_files"]:
            download(f["read_link"], f"{WORK}/{f['name']}")
        # keep the ending: the wrapper picks the reader from it
        input_path = f"{SCRATCH}/input{os.path.splitext(event['input']['name'])[1]}"
        download(event["input"]["read_link"], input_path)

        seconds, memory_mb, error = run_team_code(event, input_path, event["limits"])
        if not error:
            upload(RESULTS, event["write_link"])
        return {"ok": error is None, "seconds": seconds, "memory_mb": memory_mb,
                "error": error, "printed": read_text(PRINTED, MAX_PRINTED, tail=True)}
    finally:
        wipe()
