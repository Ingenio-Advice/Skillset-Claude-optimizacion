#!/usr/bin/env python3
"""PostToolUse y PostToolUseFailure (todas las herramientas): cuenta llamadas `Bash` seguidas.

Política de mezcla de modelos (19-dic-2026): 63 % de las llamadas de Opus en la conversación
principal son comandos de terminal, y cada una relee todo el contexto. El contador vive por
`session_id` en ~/.claude/state/bash-seguidos/<session_id>.json: sube con cada `Bash` y vuelve
a cero con cualquier otra herramienta. Al llegar a 6 (y de nuevo a 12, 18…) devuelve
`additionalContext` recordando delegar la tarea en un agente que devuelva un resumen corto.

Solo cuenta el hilo principal: si la entrada trae `agent_id` (subagente), no cuenta ni reinicia.
Apagar el hook: ver docs/HOOKS-MEZCLA.md (archivo ~/.claude/apagar-hooks/contar-bash).
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _comun as c

UMBRAL = int(os.environ.get("KIT_BASH_UMBRAL", "6") or 6)
DIAS_RETENCION = 7

AVISO = ("Llevas {n} llamadas Bash seguidas en la conversación principal; cada una relee todo el "
         "contexto. Delega esta tarea en un agente (explorador, verificador o implementador; "
         "o /agentes si el Mac tiene Nemotron) que devuelva un resumen corto, en vez de seguir "
         "comando por comando.")


def archivo_estado(sid):
    carpeta = os.path.join(c.config_dir(), "state", "bash-seguidos")
    os.makedirs(carpeta, exist_ok=True)
    return carpeta, os.path.join(carpeta, re.sub(r"[^\w.\-]", "_", sid)[:100] + ".json")


def limpiar(carpeta):
    """Borra estados de sesiones viejas; barato y solo de vez en cuando."""
    try:
        if os.getpid() % 20:
            return
        corte = time.time() - DIAS_RETENCION * 86400
        for f in os.listdir(carpeta):
            p = os.path.join(carpeta, f)
            if f.endswith(".json") and os.path.getmtime(p) < corte:
                os.remove(p)
    except OSError:
        pass


def main():
    d = c.leer_entrada()
    sid = str(d.get("session_id") or "")
    if not sid or d.get("agent_id") or c.apagado("contar-bash"):
        return
    carpeta, ruta = archivo_estado(sid)
    try:
        with open(ruta) as fh:
            n = int(json.load(fh).get("bash_seguidos", 0))
    except Exception:
        n = 0
    n = n + 1 if d.get("tool_name") == "Bash" else 0
    tmp = ruta + ".%d.tmp" % os.getpid()
    with open(tmp, "w") as fh:
        json.dump({"bash_seguidos": n, "actualizado": int(time.time())}, fh)
    os.replace(tmp, ruta)
    limpiar(carpeta)
    if n and n % UMBRAL == 0:
        c.contexto(d.get("hook_event_name") or "PostToolUse", AVISO.format(n=n))


try:
    main()
except Exception:
    pass
sys.exit(0)
