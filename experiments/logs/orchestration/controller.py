"""Every 10 min: project the weekly meter; if the strong models would overrun, stop the
lowest-priority one with SIGINT (clones are dropped, finished shapes are kept). Exits
after any action, or when the queue has ended, so the watcher reports it."""
import os, signal, subprocess, sys, time
from datetime import datetime
sys.path.insert(0, "/tmp/runs")
os.chdir("/home/subab/LLM-Verified-DB-Performance-Advisor/backend")
import budget

PRIORITY = ["kimi-k3.1-pro", "glm-5.4", "qwen4-max"]  # first = stopped first
LIMIT = 85.0  # projected weekly after the strong models; leaves room for error
QUEUE_PID = int(sys.argv[1])

def pids():
    out = subprocess.run(["pgrep", "-af", "scripts/llm_smoke.py"], capture_output=True, text=True).stdout
    found = {}
    for line in out.splitlines():
        pid, *cmd = line.split()
        if "--model" in cmd:
            found[cmd[cmd.index("--model") + 1]] = int(pid)
    return found

while True:
    now = datetime.now().strftime("%H:%M")
    if not os.path.exists(f"/proc/{QUEUE_PID}"):
        print(now, "queue ended"); break
    running = pids()
    try:
        meters, k, spent, remaining, projected, rows = budget.report(set(running))
    except Exception as exc:
        print(now, "meter read failed:", exc, flush=True); time.sleep(600); continue
    print(f"{now} weekly {meters['weekly']:.0f} rolling {meters['rolling']:.0f} monthly {meters['monthly']:.0f}"
          f" | k {k:.2f} | running {sorted(running)} | projected weekly {projected:.1f}", flush=True)
    strong = [m for m in PRIORITY if m in running]
    if meters["weekly"] >= 93:
        print(now, "weekly at the queue's stop line"); break
    if projected > LIMIT and len(strong) > 0:
        victim = strong[0]
        os.kill(running[victim], signal.SIGINT)
        print(now, f"projected {projected:.1f} > {LIMIT}: stopped {victim} (pid {running[victim]})", flush=True)
        break
    time.sleep(600)
