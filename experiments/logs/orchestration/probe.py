import logging, httpx, time, uuid, json, sys, concurrent.futures as cf
logging.getLogger("httpx").setLevel(logging.WARNING)
from dotenv import dotenv_values
k=(dotenv_values("../.env").get("OPENCODE_API_KEY") or "").strip()
B="https://opencode.ai/zen/go/v1"
def usage(): return {n:v["percent"] for n,v in httpx.get(B+"/usage",headers={"Authorization":f"Bearer {k}"},timeout=30).json()["usage"].items()}
txt=open("data/external/manual_prompts/delivered_yesterday_s0.prompt.txt").read()
sys_part, task = txt.split("\n\nTASK\n\n",1)
msgs=[{"role":"system","content":sys_part.replace("SYSTEM INSTRUCTIONS\n\n","",1)},{"role":"user","content":task}]
print("before", usage(), flush=True)
def call(m):
    t=time.time()
    try:
        r=httpx.post(B+"/chat/completions",headers={"Authorization":f"Bearer {k}","x-opencode-session":uuid.uuid4().hex,"User-Agent":"db-performance-advisor/0.1"},
            json={"model":m,"messages":msgs,"max_tokens":32768,"temperature":0.7,"response_format":{"type":"json_object"}},timeout=600)
        dt=time.time()-t
        if r.status_code!=200: return m, r.status_code, round(dt), r.text[:150]
        j=r.json(); u=j.get("usage") or {}; oc=u.get("opencode") or {}
        c=j["choices"][0]["message"].get("content") or ""
        try: n=len(json.loads(c).get("candidates",[]))
        except Exception: n="unparsable"
        return m, 200, round(dt), dict(out=u.get("completion_tokens"), reason=(u.get("completion_tokens_details") or {}).get("reasoning_tokens"), allowance=oc.get("allowance"), cands=n, finish=j["choices"][0].get("finish_reason"))
    except Exception as e: return m, "ERR", round(time.time()-t), type(e).__name__
models=sys.argv[1].split(",")
with cf.ThreadPoolExecutor(len(models)) as ex:
    for res in ex.map(call, models): print(*res, flush=True)
print("after", usage(), flush=True)
