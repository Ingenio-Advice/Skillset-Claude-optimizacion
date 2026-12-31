#!/usr/bin/env python3
"""Consumo y etapas de las sesiones de Claude (decisión de Juan, 31-dic-2026).

Un solo archivo para tres eventos:
- SessionStart (matcher `compact`): tras cada compactación automática cuenta cuántas lleva la sesión
  y recuerda la regla de etapas. Desde la segunda pide cerrar la etapa y seguir en sesión nueva.
- PostToolUse (matcher `mcp__ccd_session_mgmt__get_usage`): guarda el consumo real que devuelve la
  app en ~/.local/state/cupos/claude.json. La barra de estado no corre en la app de escritorio, y por
  eso el control de cupos se quedaba con un dato viejo.
- UserPromptSubmit: si ese dato tiene más de 6 h, pide a una sola sesión que lo consulte.

Fail-open: ante cualquier error sale con código 0 sin imprimir nada.
Apagar: archivo ~/.claude/apagar-hooks/consumo.
"""
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HERRAMIENTA = "mcp__ccd_session_mgmt__get_usage"
ETIQUETAS = {"weekly · all models": "seven_day", "5-hour": "five_hour", "5 hour": "five_hour",
             "five-hour": "five_hour"}
LECTURA_VIEJA = 6 * 3600
ENTRE_PEDIDOS = 3600
CIERRE = 2  # compactaciones desde las que se pide sesión nueva


def _epoch(texto):
    return datetime.fromisoformat(str(texto).replace("Z", "+00:00")).timestamp()


# ── etapas ───────────────────────────────────────────────────────────────────
def compactaciones(ruta):
    """Compactaciones automáticas de esta sesión. Una bifurcación copia la historia de la original:
    solo cuentan las posteriores a la creación del archivo."""
    st = os.stat(ruta)
    nacio = getattr(st, "st_birthtime", 0)
    vistas = set()
    with open(ruta, encoding="utf-8", errors="ignore") as fh:
        for linea in fh:
            if '"compactMetadata"' not in linea:
                continue
            try:
                d = json.loads(linea)
                if d.get("type") != "system" or (d.get("compactMetadata") or {}).get("trigger") != "auto":
                    continue
                if _epoch(d["timestamp"]) >= nacio - 1:
                    vistas.add(d.get("uuid") or d["timestamp"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return len(vistas)


def texto_etapa(n):
    if n < CIERRE:
        return ("[Etapas] Esta sesión ya se compactó %d vez. Termina la etapa en curso. Si lo que sigue es otra "
                "etapa u otro tema, va en sesión nueva (regla «Cuándo abrir sesión nueva» de CLAUDE.md)." % n)
    return ("[Etapas] Esta sesión ya se compactó %d veces: es muy larga y cada paso cuesta releerla. Cierra la "
            "etapa en el próximo punto seguro (sin cortar un render, una prueba ni un cambio a medias): sube los "
            "cambios, escribe TRASPASO.md y propón a Juan la sesión nueva, con el botón de sesión nueva si lo "
            "tienes o con un mensaje listo para pegar. No empieces aquí otra etapa, salvo que Juan lo pida." % n)


def etapa(c, entrada):
    if entrada.get("source") != "compact":
        return
    n = compactaciones(entrada["transcript_path"])
    if n:
        c.contexto("SessionStart", texto_etapa(n))


# ── consumo real ─────────────────────────────────────────────────────────────
def _plan(respuesta):
    if isinstance(respuesta, dict) and "content" in respuesta:
        respuesta = respuesta["content"]
    if isinstance(respuesta, list):
        respuesta = "".join(b.get("text", "") for b in respuesta if isinstance(b, dict))
    if isinstance(respuesta, str):
        respuesta = json.loads(respuesta)
    return respuesta["plan"]


def limites(respuesta):
    plan = _plan(respuesta)
    if plan.get("status") != "ok":
        return {}
    salida = {}
    for v in plan.get("windows") or []:
        clave = ETIQUETAS.get(str(v.get("label", "")).strip().lower())
        usado = v.get("percentUsed")
        if clave and isinstance(usado, (int, float)) and not isinstance(usado, bool) and v.get("resetsAt"):
            salida[clave] = {"used_percentage": usado, "resets_at": int(round(_epoch(v["resetsAt"])))}
    return salida


def guardar(cupos, entrada, ahora):
    nuevos = limites(entrada.get("tool_response"))
    if "seven_day" not in nuevos:
        return
    with cupos._Candado():
        cupos._escribir_json(cupos._ruta("claude.json"), {"rate_limits": nuevos, "escrito": int(ahora)})


def pedir(c, cupos, entrada, ahora):
    # La herramienta solo existe en la app de escritorio.
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "claude-desktop" or entrada.get("agent_id"):
        return
    datos, _ = cupos._leer_json(cupos._ruta("claude.json"))
    escrito = datos.get("escrito") if isinstance(datos, dict) else 0
    if isinstance(escrito, (int, float)) and ahora - escrito < LECTURA_VIEJA:
        return
    with cupos._Candado():
        pedido, _ = cupos._leer_json(cupos._ruta("lectura-pedida.json"))
        ultimo = pedido.get("en") if isinstance(pedido, dict) else 0
        if isinstance(ultimo, (int, float)) and ahora - ultimo < ENTRE_PEDIDOS:
            return
        cupos._escribir_json(cupos._ruta("lectura-pedida.json"), {"en": int(ahora)})
    c.contexto("UserPromptSubmit",
               "[Cupos] El consumo de Claude no se lee hace más de 6 h. Llama una vez a %s junto con tu primera "
               "herramienta (el control guarda la cifra solo); no se lo comentes a Juan salvo que pase de 85 %%."
               % HERRAMIENTA)


def main():
    import _comun as c
    if c.apagado("consumo"):
        return
    entrada = c.leer_entrada()
    evento = entrada.get("hook_event_name")
    if evento == "SessionStart":
        return etapa(c, entrada)
    import _cupos
    cupos = _cupos.cargar()
    if evento == "PostToolUse" and entrada.get("tool_name") == HERRAMIENTA:
        guardar(cupos, entrada, time.time())
    elif evento == "UserPromptSubmit":
        pedir(c, cupos, entrada, time.time())


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("consumo: %s" % type(e).__name__, file=sys.stderr)
    sys.exit(0)
