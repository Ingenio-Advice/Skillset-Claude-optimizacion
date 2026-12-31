#!/usr/bin/env python3
"""ElevenLabs por encargo (decisión de Juan, 31-dic-2026): se enciende cuando hace falta y se apaga
tras 1 hora sin uso, porque sus 280 herramientas pesan en el contexto de todas las sesiones.

- PostToolUse (herramientas de ElevenLabs y el interruptor de conectores): anota si está encendido
  y cuándo se usó por última vez, en ~/.local/state/cupos/conector-elevenlabs.json.
- UserPromptSubmit: si lleva más de 1 h encendido sin uso, pide a una sola sesión que lo apague.
  Un hook no puede apagarlo por sí mismo: solo la herramienta de la app cambia el interruptor.

Fail-open: ante cualquier error sale con código 0 sin imprimir nada.
Apagar: archivo ~/.claude/apagar-hooks/conector-encargo.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ID = "fbeb5476-cfcf-4449-bb09-abdf97681ec0"
NOMBRE = "Elevenlabs MCP"
INTERRUPTOR = "mcp__ccd_connectors__set_session_connector_enabled"
SIN_USO = 3600
ENTRE_PEDIDOS = 600


def _ruta():
    base = os.environ.get("CUPOS_DIR") or os.path.expanduser("~/.local/state/cupos")
    return os.path.join(base, "conector-elevenlabs.json")


def leer():
    try:
        with open(_ruta(), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def escribir(datos):
    ruta = _ruta()
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    tmp = "%s.%d" % (ruta, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(datos, fh)
    os.replace(tmp, ruta)


def anotar(entrada, ahora):
    herramienta = str(entrada.get("tool_name") or "")
    if herramienta.startswith("mcp__%s__" % ID):
        escribir({"encendido": True, "ultimo": int(ahora)})
    elif herramienta == INTERRUPTOR:
        datos = entrada.get("tool_input") or {}
        cual = "".join(ch for ch in str(datos.get("connector") or "").lower() if ch.isalnum())
        if cual.startswith("elevenlabs") or cual == ID.replace("-", ""):
            escribir({"encendido": datos.get("enabled") is True, "ultimo": int(ahora)})


def revisar(c, entrada, ahora):
    # El interruptor solo existe en la app de escritorio.
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "claude-desktop" or entrada.get("agent_id"):
        return
    d = leer()
    if not d.get("encendido") or ahora - d.get("ultimo", 0) < SIN_USO or ahora - d.get("pedido", 0) < ENTRE_PEDIDOS:
        return
    escribir(dict(d, pedido=int(ahora)))
    c.contexto("UserPromptSubmit",
               "[Conectores] ElevenLabs lleva más de 1 h encendido sin uso. Regla de Juan: apágalo con %s "
               "(connector «%s», enabled false) junto con tu primera herramienta, salvo que este mensaje pida voz, "
               "música, imagen o video con ElevenLabs. No hace falta comentárselo." % (INTERRUPTOR, NOMBRE))


def main():
    import _comun as c
    if c.apagado("conector-encargo"):
        return
    entrada = c.leer_entrada()
    evento = entrada.get("hook_event_name")
    if evento == "PostToolUse":
        anotar(entrada, time.time())
    elif evento == "UserPromptSubmit":
        revisar(c, entrada, time.time())


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("conector-encargo: %s" % type(e).__name__, file=sys.stderr)
    sys.exit(0)
