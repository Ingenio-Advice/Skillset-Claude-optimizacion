import json,os,re,collections,random
R=os.path.expanduser('~/.claude/projects'); fs=[]
for d,_,f in os.walk(R):
    if 'subagents' in d: continue
    fs+= [os.path.join(d,x) for x in f if x.endswith('.jsonl')]
random.seed(1); fs=random.sample(fs, min(400,len(fs)))
cat=collections.Counter(); tot=0
reglas=[('pruebas/lint/build',r'\b(pytest|npm (run )?(test|build|lint|typecheck)|npx (tsc|vitest|jest|eslint|playwright)|vitest|tsc\b|ruff|mypy|cargo test|go test|make\b|pnpm (test|build))'),
 ('git/gh',r'^\s*(cd [^&;]+(&&|;)\s*)?(git|gh)\b'),
 ('esperar/sondear',r'\bsleep\b|\buntil\b|\bwatch\b'),
 ('leer/buscar archivos',r'^\s*(cd [^&;]+(&&|;)\s*)?(cat|head|tail|sed -n|grep|rg|find|ls|wc|awk|less|tree|du|stat|file)\b'),
 ('remoto/ssh/VPS',r'\b(ssh|remoto|scp|rsync|fly|flyctl|docker)\b'),
 ('red/API',r'\bcurl\b|\bwget\b|\bhttp'),
 ('scripts python/node',r'\b(python3?|node|npx|tsx|uv run)\b'),
 ('editar por shell',r'sed -i|cat >|tee |>>|perl -pi'),
]
for f in fs:
    for l in open(f,errors='ignore'):
        if '"Bash"' not in l: continue
        try: d=json.loads(l)
        except: continue
        if d.get('type')!='assistant' or not str(d.get('message',{}).get('model','')).startswith('claude-opus'): continue
        for b in d['message'].get('content') or []:
            if isinstance(b,dict) and b.get('type')=='tool_use' and b.get('name')=='Bash':
                c=(b.get('input') or {}).get('command','') or ''; tot+=1
                for k,rx in reglas:
                    if re.search(rx,c): cat[k]+=1; break
                else: cat['otros']+=1
print(tot,'comandos'); [print(f"{k:24}{100*v/tot:5.1f}%") for k,v in cat.most_common()]
