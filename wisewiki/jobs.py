"""wisewiki.jobs: Background jobs and the write lock."""

import re
import sys
import threading
import time


# ───────────────────────────── web server ─────────────────────────────

JOBS = {}
WRITE_LOCK = threading.Lock()


JOB_STOPS = {}          # job id -> threading.Event, for jobs that can be stopped (deep research)


def parse_duration(s):
    """'90', '90s', '30m', '1h', '1h30m', '2h' → seconds (a bare number means minutes)."""
    s = str(s or "").strip().lower()
    if not s:
        return 0
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return int(float(s) * 60)
    s = re.sub(r"\s+", "", s).replace("min", "m")
    if not re.fullmatch(r"(\d+(?:\.\d+)?[hms])+", s):
        raise ValueError(f"bad duration '{s}' (use e.g. 30m, 1h, 1h30m)")
    parts = re.findall(r"(\d+(?:\.\d+)?)([hms])", s)
    return int(sum(float(a) * {"h": 3600, "m": 60, "s": 1}[b] for a, b in parts))


def start_job(kind, fn, on_finish=None, lock=True):
    jid = f"{kind}-{int(time.time() * 1000)}-{len(JOBS)}"
    job = {"id": jid, "kind": kind, "status": "running", "log": [], "result": None, "error": None, "started": time.time()}
    JOBS[jid] = job

    def logf(msg):
        job["log"].append(str(msg))
        print(msg)

    def run():
        try:
            if lock:
                with WRITE_LOCK:
                    job["result"] = fn(logf)
            else:
                job["result"] = fn(logf)
            job["status"] = "done"
        except BaseException as e:  # SystemExit from helpers too
            job["error"] = str(e)
            job["status"] = "error"
            job["log"].append("✗ " + str(e))
        job["finished"] = time.time()
        if on_finish:
            try:
                on_finish(job)
            except Exception as e:
                print(f"warning: could not record job {jid}: {e}", file=sys.stderr)
    threading.Thread(target=run, daemon=True).start()
    return jid
