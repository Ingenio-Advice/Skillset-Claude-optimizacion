# Recorre las transcripciones locales de Claude Code y agrega tokens por sesión y modelo.
import json, os, sys, re, collections, csv
RAIZ = os.path.expanduser("~/.claude/projects")
out = csv.writer(open(sys.argv[1], "w"))
out.writerow(["proyecto","archivo","subagente","modelo","desde","hasta","mensajes","entrada","cache_escr","cache_lect","salida",
              "bash","editar","leer","buscar","agente","web","usuario_msgs","rutas"])
for dirpath, _, files in os.walk(RAIZ):
    for f in files:
        if not f.endswith(".jsonl"): continue
        p = os.path.join(dirpath, f)
        rel = os.path.relpath(p, RAIZ); proyecto = rel.split(os.sep)[0]
        sub = "subagents" in rel
        vistos = set(); agg = {}
        tools = collections.Counter(); rutas = collections.Counter(); umsg = 0
        try:
            fh = open(p, errors="ignore")
        except Exception: continue
        for line in fh:
            if '"usage"' not in line and '"type":"user"' not in line and '"type": "user"' not in line: continue
            try: d = json.loads(line)
            except Exception: continue
            t = d.get("type")
            if t == "user":
                m = d.get("message", {}); c = m.get("content")
                if isinstance(c, str) and not d.get("isMeta"): umsg += 1
                continue
            if t != "assistant": continue
            m = d.get("message", {}); u = m.get("usage") or {}
            for b in m.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    n = b.get("name",""); tools[n] += 1
                    fp = (b.get("input") or {}).get("file_path") or (b.get("input") or {}).get("path") or ""
                    if isinstance(fp, str) and fp:
                        seg = [s for s in fp.split("/") if s and s not in ("Users","jj","Developer",".claude","worktrees")]
                        rutas["/".join(seg[1:4]) if len(seg) > 3 else "/".join(seg)] += 1
            k = d.get("requestId") or m.get("id")
            if not u or k in vistos: continue
            vistos.add(k)
            mod = m.get("model","?"); ts = d.get("timestamp","")
            a = agg.setdefault(mod, [ts, ts, 0, 0, 0, 0, 0])
            a[0] = min(a[0], ts) if ts else a[0]; a[1] = max(a[1], ts)
            a[2] += 1; a[3] += u.get("input_tokens",0) or 0; a[4] += u.get("cache_creation_input_tokens",0) or 0
            a[5] += u.get("cache_read_input_tokens",0) or 0; a[6] += u.get("output_tokens",0) or 0
        g = lambda *ns: sum(tools[n] for n in ns)
        top = ";".join(f"{r}:{c}" for r, c in rutas.most_common(4))
        for mod, a in agg.items():
            out.writerow([proyecto, os.path.basename(p), int(sub), mod, *a,
                          g("Bash"), g("Edit","Write","MultiEdit","NotebookEdit"), g("Read"), g("Grep","Glob"),
                          g("Agent","Task"), g("WebSearch","WebFetch"), umsg, top])
