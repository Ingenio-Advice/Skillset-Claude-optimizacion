#!/usr/bin/env python3
"""PreToolUse (Agent|Task): niega los subagentes de Claude cuando Claude no tiene cupo.

Etapa E6 de docs/ENRUTADOR-CUPOS.md. Niega solo si `cupos.disponible("claude")` da falso
(interruptor apagado o en prueba, o la ventana más gastada ≥ 98 %). Con cupo, o con el cupo
desconocido, deja pasar todo. El motivo de la negación le dice al modelo que mande la tarea a
Codex con `codex_delegar` del MCP `local`, o a los modelos locales.

Con cupo, además recuerda la escalera (Nemotron → Haiku → Codex → Sonnet → Opus): si la sesión
lanza un agente de Claude y su transcripción no muestra `/agentes`, `agentes.py`, las herramientas
`local_*` ni `codex_delegar`, inyecta un recordatorio (sin tocar la decisión de permiso: no niega
ni aprueba) y anota el salto en el registro de agentes (`evento: escalera`), que `agentes.py
ahorro` resume por proyecto. Sin `transcript_path` legible no recuerda ni anota nada.

Rápido (solo lee interruptor.json y claude.json: sin red ni `codex app-server`) y fail-open:
ante cualquier error sale con código 0 sin imprimir nada y la herramienta sigue.
Apagar el hook: archivo ~/.claude/apagar-hooks/cupos-agente; solo el recordatorio:
~/.claude/apagar-hooks/escalera-agentes.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HERRAMIENTAS = {"Agent", "Task"}  # «Task» es el nombre antiguo de «Agent»
# Huellas de haber pasado por la escalera en la transcripción de la sesión.
# Huellas de LLAMADAS reales (no de texto): los nombres `mcp__local__*` y `agentes.py` aparecen en
# toda transcripción (lista de herramientas, CLAUDE.md), así que solo cuentan como `tool_use`.
HUELLAS = (b'"name":"mcp__local__',                       # local_* y codex_delegar
           b'"name":"Skill","input":{"skill":"agentes"',  # skill invocado por el modelo
           b"<command-name>/agentes</command-name>")      # /agentes escrito por el usuario
BASH = b'"name":"Bash","input":{"command":"'              # un Bash que corre agentes.py
# Agentes que no hacen trabajo de la escalera (ayuda de Claude Code, configuración).
EXENTOS = {"claude-code-guide", "statusline-setup"}
RECORDATORIO = (
    "Escalera de modelos: esta sesión lanza un agente de Claude sin haber pasado por `/agentes` ni por "
    "las herramientas `local_*`. El protocolo es Nemotron → Haiku → Codex terra → Codex sol → Sonnet → "
    "Codex astra → Opus: manda la subtarea a `agentes.py tarea` (o a `local_*` si es resumir, clasificar o "
    "extraer) y solo lo que falle sube. Si arrancar más arriba es legítimo (Mac sin Nemotron, contexto que "
    "no se parte en trozos de 8k, o el registro muestra que Nemotron falla en ese tipo), dilo en una línea "
    "con el motivo. El salto quedó anotado en el registro (`agentes.py ahorro`).")


def paso_por_escalera(ruta):
    """True si la transcripción muestra uso de la escalera; None si no se puede leer."""
    import mmap
    try:
        with open(ruta, "rb") as fh:
            if os.fstat(fh.fileno()).st_size == 0:
                return False
            with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
                if any(m.find(h) != -1 for h in HUELLAS):
                    return True
                i = m.find(BASH)
                while i != -1:
                    j = i + len(BASH)
                    fin = m.find(b'","', j, j + 4000)
                    if m.find(b"agentes.py", j, fin if fin != -1 else j + 4000) != -1:
                        return True
                    i = m.find(BASH, j)
                return False
    except (OSError, ValueError, TypeError):
        return None


def anotar_salto(entrada):
    import datetime
    import json
    ruta = os.environ.get("CUPOS_REGISTRO") or os.path.expanduser("~/Library/Caches/agentes/registro.jsonl")
    ti = entrada.get("tool_input") or {}
    fila = {"fecha": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "evento": "escalera", "accion": "sin_agentes",
            "sesion": entrada.get("session_id", ""), "cwd": entrada.get("cwd", ""),
            "subagente": ti.get("subagent_type") or "general-purpose",
            "descripcion": (ti.get("description") or "")[:80]}
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(fila, ensure_ascii=False) + "\n")


def recordar_escalera(c, entrada):
    if c.apagado("escalera-agentes"):
        return
    ti = entrada.get("tool_input") or {}
    if ti.get("subagent_type") in EXENTOS:
        return
    ruta = entrada.get("transcript_path")
    if not ruta or paso_por_escalera(ruta) is not False:
        return
    try:
        anotar_salto(entrada)
    except OSError:
        pass
    c.contexto("PreToolUse", RECORDATORIO)


def motivo(cupos, s, h):
    return ("Claude sin cupo: %s. Los subagentes de Claude están apagados hasta el reinicio. "
            "Manda esta tarea a Codex con la herramienta `%s` del MCP `local` (%s); si es corta, "
            "usa los modelos locales (`local_*`). Lo privado nunca va a Codex: con `privado: true` "
            "se queda en los modelos locales o falla."
            % (h.resumen(cupos, s), h.HERRAMIENTA_CODEX, h.NOMBRE_COMPLETO))


def main():
    import _comun as c
    if c.apagado("cupos-agente"):
        return
    entrada = c.leer_entrada()
    if entrada.get("tool_name") not in HERRAMIENTAS:
        return
    import _cupos as h
    cupos = h.cargar()
    s = h.situacion(cupos)
    if s["disponible"]:
        recordar_escalera(c, entrada)
        return
    c.negar("PreToolUse", motivo(cupos, s, h))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
