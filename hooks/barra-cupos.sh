#!/bin/sh
# statusLine de Claude Code: guarda rate_limits en ~/.local/state/cupos/claude.json y muestra el semáforo
#   Claude 5h 42% · sem 31% │ Codex sem 1% (27-dic)
# Rápida y nunca falla: cualquier error se vuelve «cupos ?» con salida 0.
KIT="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)"
salida="$(python3 "$KIT/herramientas/cupos.py" barra 2>/dev/null)" || salida=""
[ -n "$salida" ] || salida="cupos ?"
printf '%s\n' "$salida"
exit 0
