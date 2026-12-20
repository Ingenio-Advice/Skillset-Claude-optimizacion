#!/usr/bin/env python3
"""PreToolUse (Agent|Task): niega los subagentes de Claude cuando Claude no tiene cupo.

Etapa E6 de docs/ENRUTADOR-CUPOS.md. Niega solo si `cupos.disponible("claude")` da falso
(interruptor apagado o en prueba, o la ventana más gastada ≥ 98 %). Con cupo, o con el cupo
desconocido, deja pasar todo. El motivo de la negación le dice al modelo que mande la tarea a
Codex con `codex_delegar` del MCP `local`, o a los modelos locales.

Rápido (solo lee interruptor.json y claude.json: sin red ni `codex app-server`) y fail-open:
ante cualquier error sale con código 0 sin imprimir nada y la herramienta sigue.
Apagar el hook: archivo ~/.claude/apagar-hooks/cupos-agente.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HERRAMIENTAS = {"Agent", "Task"}  # «Task» es el nombre antiguo de «Agent»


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
        return
    c.negar("PreToolUse", motivo(cupos, s, h))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
