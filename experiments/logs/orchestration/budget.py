"""Budget projection for the OpenCode queue (weekly meter)."""
import glob, json, sys
sys.path.insert(0, ".")
from app.config import get_settings
from app.llm.opencode import usage_meters

ROOT = "../experiments/results/"
# Probe calls (2026-12-14): allowance (% of month) for one call, output tokens; prompt ~1450.
PROBE = {"deepseek-v4-pro": (0.00030888, 9, 90), "gpt-6-luna": (0.0051662, 2286, 1450),
         "claude-haiku-5-5": (0.0057441, 2366, 1450), "gemini-4-argon": (0.04928, 329, 1450),
         "glm-5.4": (0.2119952, 11664, 1450), "qwen4-max": (0.098346, 5028, 1450),
         "kimi-k3.1-pro": (0.0957, 9311, 1450), "mimo-v2.6-pro": (0.02732496, 7221, 1450),
         "glm-5.3": (0.0271749, 20196, 1450)}
OUT_W = 4  # output tokens assumed 4x the price of input tokens
PROBE_SPENT = 0.586 + 0.98  # the two probe rounds, % of month

def p_in(m):
    a, out, prompt = PROBE[m]
    return a / (prompt + OUT_W * out)

def runs():
    for f in sorted(glob.glob(ROOT + "llm_smoke_opencode_*.json")):
        d = json.load(open(f)); m = d["meta"]["model"]
        sh = [s for s in d["shapes"] if "samples" in s]
        ok = [s for s in sh if "provider_error" not in (s.get("rejected") or {})]
        price = lambda s: p_in(m) * (s["prompt_tokens"] + OUT_W * s["completion_tokens"])
        per = sum(map(price, ok)) / len(ok) if ok else None  # complete shapes only
        yield f.split("llm_smoke_opencode_")[1][:-5], m, len(ok), sum(map(price, sh)), per

def report(running):
    meters = usage_meters(get_settings())
    rows = list(runs()); spent = sum(r[3] for r in rows) + PROBE_SPENT
    k = meters["weekly"] / spent  # weekly points per estimated month-%; in-flight work makes it high (conservative)
    remaining = 0.0
    for name, m, done, cost, per in rows:
        if name in running and per is not None:
            remaining += per * (8 - done)
    return meters, k, spent, remaining, meters["weekly"] + k * remaining, rows

if __name__ == "__main__":
    running = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else set()
    meters, k, spent, remaining, projected, rows = report(running)
    for r in rows: print(f"  {r[0]:28s} shapes {r[2]} est {r[3]:.2f}%mo per-shape {r[4] and round(r[4],3)}")
    print(f"meters {meters} | est spent {spent:.2f}%mo | k {k:.2f} weekly/%mo | remaining {remaining:.2f}%mo | projected weekly {projected:.1f}")
