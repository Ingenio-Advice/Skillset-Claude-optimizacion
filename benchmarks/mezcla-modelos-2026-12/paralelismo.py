import os,json,statistics as st
from datetime import datetime
R=os.path.expanduser('~/.claude/projects'); ratios=[]; tot_sum=tot_union=0
def t(l):
    try: return datetime.fromisoformat(json.loads(l)['timestamp'].replace('Z','+00:00')).timestamp()
    except Exception: return None
for d,dirs,fs in os.walk(R):
    if os.path.basename(d)!='subagents': continue
    iv=[]
    for f in fs:
        if not f.endswith('.jsonl'): continue
        ls=open(os.path.join(d,f),errors='ignore').read().splitlines()
        ts=[x for x in (t(l) for l in ls[:5]+ls[-5:]) if x]
        if len(ts)>=2 and max(ts)-min(ts)<6*3600: iv.append((min(ts),max(ts)))
    if len(iv)<2: continue
    iv.sort(); s=sum(b-a for a,b in iv); u=0; cur=None
    for a,b in iv:
        if cur and a<=cur[1]: cur=(cur[0],max(cur[1],b))
        else:
            if cur: u+=cur[1]-cur[0]
            cur=(a,b)
    u+=cur[1]-cur[0]
    if u>0: ratios.append(s/u); tot_sum+=s; tot_union+=u
print(f"sesiones con 2+ subagentes: {len(ratios)}; concurrencia media ponderada {tot_sum/tot_union:.2f}; mediana por sesión {st.median(ratios):.2f}; p90 {sorted(ratios)[int(.9*len(ratios))]:.2f}")
