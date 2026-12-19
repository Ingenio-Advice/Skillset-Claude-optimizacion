"""Mide tiempos reales en las transcripciones de Claude Code: latencia de cada llamada al modelo,
duración de cada herramienta y espera del usuario. Salida: tiempos.csv (una fila por evento)."""
import json, os, re, csv, sys
from datetime import datetime
R = os.path.expanduser('~/.claude/projects')
REGLAS=[('pruebas/build',r'\b(pytest|npm (run )?(test|build|lint|typecheck)|npx (tsc|vitest|jest|eslint|playwright)|vitest|tsc\b|ruff|mypy|go test|make\b|pnpm (test|build))'),
 ('git/gh',r'^\s*(cd [^&;]+(&&|;)\s*)?(git|gh)\b'),('esperas',r'\bsleep\b|\buntil\b|\bwatch\b'),
 ('leer/buscar',r'^\s*(cd [^&;]+(&&|;)\s*)?(cat|head|tail|sed -n|grep|rg|find|ls|wc|awk|tree|du|stat|file)\b'),
 ('vps/ssh',r'\b(ssh|remoto|scp|rsync|fly|flyctl|docker)\b'),('red',r'\bcurl\b|\bwget\b'),
 ('scripts',r'\b(python3?|node|npx|tsx|uv run)\b'),('editar shell',r'sed -i|cat >|tee |perl -pi')]
def cat(c):
    for k,rx in REGLAS:
        if re.search(rx,c or ''): return k
    return 'otros'
def ts(s):
    try: return datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
    except Exception: return None
out = csv.writer(open('tiempos.csv','w'))
out.writerow(['sesion','sub','tipo','modelo','detalle','seg','ctx','salida','inicio'])
for d,_,fs in os.walk(R):
    for f in fs:
        if not f.endswith('.jsonl'): continue
        p=os.path.join(d,f); sub=int('subagents' in p); sid=f[:-6]
        prev=None; req={}; tools={}
        for line in open(p, errors='ignore'):
            try: e=json.loads(line)
            except Exception: continue
            t=ts(e.get('timestamp','')); ty=e.get('type')
            if t is None or ty not in ('user','assistant'): continue
            if ty=='assistant':
                m=e.get('message',{}); k=e.get('requestId') or m.get('id')
                if k not in req:
                    u=m.get('usage') or {}
                    req[k]=[prev if prev else t, t, m.get('model','?'),
                            (u.get('input_tokens',0) or 0)+(u.get('cache_creation_input_tokens',0) or 0)+(u.get('cache_read_input_tokens',0) or 0),
                            u.get('output_tokens',0) or 0]
                else:
                    req[k][1]=t
                    u=m.get('usage') or {}
                    req[k][4]=max(req[k][4], u.get('output_tokens',0) or 0)
                for b in m.get('content') or []:
                    if isinstance(b,dict) and b.get('type')=='tool_use':
                        n=b.get('name',''); inp=b.get('input') or {}
                        det=cat(inp.get('command')) if n=='Bash' else n
                        if n=='Bash' and inp.get('run_in_background'): det='bash fondo'
                        tools[b.get('id')]=(t,det)
                prev=t
            else:
                m=e.get('message',{}); c=m.get('content')
                if isinstance(c,list):
                    for b in c:
                        if isinstance(b,dict) and b.get('type')=='tool_result' and b.get('tool_use_id') in tools:
                            t0,det=tools.pop(b['tool_use_id'])
                            out.writerow([sid,sub,'herramienta','',det,round(t-t0,2),'','',t0])
                elif isinstance(c,str) and not e.get('isMeta') and prev:
                    out.writerow([sid,sub,'usuario','','',round(t-prev,2),'','',prev])
                prev=t
        for k,(a,b,mod,ctx,o) in req.items():
            out.writerow([sid,sub,'modelo',mod,'',round(b-a,2),ctx,o,a])
