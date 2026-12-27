#!/usr/bin/env python3
"""PreToolUse (Agent|Task|Workflow|codex_delegar): controla los subagentes de Claude y Codex.

Primero la negación por cupo (etapa E6 de docs/ENRUTADOR-CUPOS.md): niega solo si
`cupos.disponible("claude")` da falso. Con cupo, aplica la compuerta de la escalera
(Nemotron → Haiku → Codex → Sonnet → Opus): cada agente de Claude exige una boleta emitida por
un intento local real (`agentes.py boleta`, herramientas/escalera.py), que solo sirve para el
encargo de esa boleta (escrito en el prompt o en el archivo .md o .txt que el prompt nombra), en esa
sesión, dentro de 12 h y una sola vez por peldaño.

Modo de la escalera (escalera.json): «observar» no niega nunca por la escalera: anota
«habria_negado» y da el recordatorio como contexto. «exigir» niega lo que no tenga boleta.
Sonnet: máximo 12 admitidos en 24 h por sesión (ESCALERA_TOPE_SONNET). Opus: niega salvo que
Juan escriba «permiso escalera» (permisos.json, que no escribe este hook).

Rápido (sin red ni `codex app-server`) y fail-open: ante un error sale con código 0 sin imprimir
nada y la herramienta sigue, salvo en modo «exigir» con la escalera dañada, que niega.
Apagar el hook: archivo ~/.claude/apagar-hooks/cupos-agente. Apagar solo la compuerta:
~/.claude/apagar-hooks/escalera-agentes.
"""
import datetime
import importlib.util
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CODEX = "mcp__local__codex_delegar"
HERRAMIENTAS = {"Agent", "Task", "Workflow", CODEX}  # «Task» es el nombre antiguo de «Agent»
# Agentes que no hacen trabajo de la escalera (ayuda de Claude Code, configuración, web).
EXENTOS = {"claude-code-guide", "statusline-setup", "web-fetch"}
TOPE_SONNET_POR_DEFECTO = 12
RECORDATORIO = (
    "Escalera de modelos: Nemotron → Haiku → Codex terra → Codex sol → Sonnet → Codex astra → Opus. "
    "Antes de un agente de Claude corre `python3 ~/.local/share/kit-cupos/skills/agentes/scripts/agentes.py "
    "boleta \"<encargo>\" --dir <carpeta>` y pasa la boleta BOL-… que devuelve en el prompt.")
DANADO = ("Control de la escalera dañado (no carga herramientas/escalera.py): los agentes de Claude quedan "
          "negados hasta que Juan lo revise.")


def _cargar_escalera():
    ruta = os.environ.get("ESCALERA_PY") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "herramientas", "escalera.py")
    spec = importlib.util.spec_from_file_location("escalera", ruta)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _modo_directo():
    """Modo leído directo de escalera.json, sin cargar el módulo. Sin archivo o ilegible: «observar»."""
    base = os.environ.get("CUPOS_DIR") or os.path.expanduser("~/.local/state/cupos")
    try:
        with open(os.path.join(base, "escalera.json"), encoding="utf-8") as fh:
            datos = json.load(fh)
    except Exception:
        return "observar"
    return "exigir" if isinstance(datos, dict) and datos.get("modo") == "exigir" else "observar"


def _registro():
    return os.environ.get("CUPOS_REGISTRO") or os.path.expanduser("~/Library/Caches/agentes/registro.jsonl")


def _anotar(entrada, accion, motivo, peldano, boleta, sesion):
    """Una decisión de la compuerta en el registro (evento «escalera»)."""
    ti = entrada.get("tool_input") or {}
    fila = {"fecha": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "evento": "escalera", "accion": accion, "motivo": motivo, "peldano": peldano,
            "boleta": boleta, "sesion": sesion, "cwd": entrada.get("cwd", ""),
            "subagente": ti.get("subagent_type") or entrada.get("tool_name") or "",
            "descripcion": (ti.get("description") or "")[:80]}
    ruta = _registro()
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(fila, ensure_ascii=False) + "\n")


def _modelo_agente(config, tipo, cwd=""):
    """`model:` del agente: primero el del proyecto (.claude/agents, subiendo), luego el del perfil."""
    carpeta = os.path.abspath(cwd) if cwd else ""
    while carpeta and tipo and os.path.basename(tipo) == tipo:
        base = os.path.join(carpeta, ".claude")
        if os.path.isfile(os.path.join(base, "agents", tipo + ".md")):
            return _modelo_archivo(base, tipo)
        if os.path.dirname(carpeta) == carpeta:
            break
        carpeta = os.path.dirname(carpeta)
    return _modelo_archivo(config, tipo)


def _modelo_archivo(config, tipo):
    """`model:` del frontmatter de <config>/agents/<tipo>.md, o "" si no hay."""
    if not tipo or os.path.basename(tipo) != tipo:
        return ""
    try:
        with open(os.path.join(config, "agents", tipo + ".md"), encoding="utf-8") as fh:
            lineas = fh.read(4000).splitlines()
    except OSError:
        return ""
    if not lineas or lineas[0].strip() != "---":
        return ""
    for linea in lineas[1:]:
        if linea.strip() == "---":
            break
        if linea.startswith("model:"):
            return linea.split(":", 1)[1].strip().strip("'\"")
    return ""


def peldano_de(tool, ti, config, cwd=""):
    """haiku, sonnet u opus. Workflow abre muchos agentes con una sola llamada, así que va como opus; «fork» y cualquier otro modelo son opus."""
    if tool == "Workflow":
        return "opus"
    if tool == CODEX:
        return "codex-" + str(ti.get("nivel") or "terra-medium").split("-")[0]
    tipo = ti.get("subagent_type") or ""
    if tipo == "fork":
        return "opus"
    modelo = (ti.get("model") or _modelo_agente(config, tipo, cwd)
              or os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL") or "heredado")
    m = str(modelo).lower()
    if "haiku" in m:
        return "haiku"
    if "sonnet" in m:
        return "sonnet"
    return "opus"


def _tope_sonnet():
    try:
        return int(os.environ.get("ESCALERA_TOPE_SONNET") or TOPE_SONNET_POR_DEFECTO)
    except ValueError:
        return TOPE_SONNET_POR_DEFECTO


def _sonnets_admitidos(sesion, ahora):
    """Agentes Sonnet admitidos en las últimas 24 h en esta sesión, según el registro."""
    n = 0
    try:
        with open(_registro(), encoding="utf-8") as fh:
            for linea in fh:
                try:
                    f = json.loads(linea)
                except ValueError:
                    continue
                if not (f.get("evento") == "escalera" and f.get("accion") == "admitido"
                        and f.get("peldano") == "sonnet" and f.get("sesion") == sesion):
                    continue
                try:
                    fecha = datetime.datetime.fromisoformat(f["fecha"]).timestamp()
                except (KeyError, TypeError, ValueError):
                    continue
                if ahora - fecha <= 24 * 3600:
                    n += 1
    except OSError:
        pass
    return n


def _codex_pendiente(cupos, sesion, desde):
    """True si Codex está disponible y nadie lo intentó desde que se emitió la boleta."""
    try:
        if cupos is None or not cupos.disponible("codex"):
            return False
    except Exception:
        return False
    try:
        with open(_registro(), encoding="utf-8") as fh:
            for linea in fh:
                if '"delegar"' not in linea:
                    continue
                try:
                    f = json.loads(linea)
                    momento = datetime.datetime.fromisoformat(f["fecha"]).timestamp()
                except (ValueError, KeyError, TypeError):
                    continue
                if (f.get("evento") == "delegar" and f.get("proveedor") == "codex" and momento >= desde
                        and f.get("resultado") != "negado" and f.get("sesion", "") in ("", sesion)):
                    return False
    except OSError:
        pass
    return True


def _instruccion(falla):
    return (f"{falla}. Corre `python3 ~/.local/share/kit-cupos/skills/agentes/scripts/agentes.py boleta "
            "\"<encargo>\" --dir <carpeta>` y pasa en el prompt la boleta BOL-… que devuelve. "
            "Escribir «permiso escalera» es solo de Juan.")


def _decidir(c, E, modo, entrada, cupos=None, claude_libre=True):
    """None si la llamada pasa; ("negar", motivo) o ("contexto", texto) si no."""
    tool = entrada.get("tool_name")
    ti = entrada.get("tool_input") or {}
    sesion = str(entrada.get("session_id") or "")
    texto = str(ti.get({"Workflow": "script", CODEX: "tarea"}.get(tool, "prompt")) or "")
    peldano = peldano_de(tool, ti, c.config_dir(), entrada.get("cwd") or "")
    if E.permiso(sesion, "escalera") or (tool == CODEX and E.permiso(sesion, "codex")):
        _anotar(entrada, "admitido", "permiso de Juan", peldano, None, sesion)
        return None
    boleta, falla = None, None
    if peldano == "opus":
        falla = ("Workflow abre muchos agentes a la vez. Solo Juan lo autoriza, escribiendo «permiso escalera»"
                 if tool == "Workflow" else "Modelo opus: los subagentes de Claude con Opus están fuera de la escalera. "
                 "Solo Juan lo autoriza, escribiendo «permiso escalera»")
    elif peldano == "sonnet" and _sonnets_admitidos(sesion, time.time()) >= _tope_sonnet():
        falla = f"Tope de {_tope_sonnet()} agentes Sonnet en 24 h alcanzado en esta sesión"
    else:
        boleta = E.buscar_id(texto)
        if not boleta:
            falla = "El prompt no trae una boleta BOL-…"
        elif peldano == "sonnet" and _codex_pendiente(cupos, sesion, E.creada(boleta)):
            falla = "Codex va antes que Sonnet y está disponible: manda el encargo con `codex_delegar`"
        else:
            ok, motivo = E.consumir(boleta, texto, sesion, peldano, simular=(modo != "exigir"),
                                    sin_claude=not claude_libre,
                                    carpeta=str(entrada.get("cwd") or ""))
            if not ok:
                falla = f"Boleta rechazada: {motivo}"
    if falla is None:
        _anotar(entrada, "admitido", "", peldano, boleta, sesion)
        return None
    if modo == "exigir":
        _anotar(entrada, "negado", falla, peldano, boleta, sesion)
        return ("negar", _instruccion(falla))
    _anotar(entrada, "habria_negado", falla, peldano, boleta, sesion)
    return ("contexto", RECORDATORIO + " " + falla + ".")


def compuerta(c, entrada, cupos=None, claude_libre=True):
    """Compuerta de la escalera. Nunca lanza: en «exigir» un error o un módulo roto niega."""
    ti = entrada.get("tool_input") or {}
    if entrada.get("tool_name") != "Workflow" and ti.get("subagent_type") in EXENTOS:
        return None
    try:
        E = _cargar_escalera()
        modo = E.modo()
    except Exception:
        E = None
        modo = _modo_directo()
    if E is None:
        if modo == "exigir":
            try:
                _anotar(entrada, "negado", "escalera.py no carga", "", None, str(entrada.get("session_id") or ""))
            except OSError:
                pass
            return ("negar", DANADO)
        return None
    try:
        return _decidir(c, E, modo, entrada, cupos, claude_libre)
    except Exception:
        if modo == "exigir":
            return ("negar", DANADO)
        return None


def motivo(cupos, s, h):
    return ("Claude sin cupo: %s. Los subagentes de Claude están apagados hasta el reinicio. "
            "Manda esta tarea a Codex con la herramienta `%s` del MCP `local` (%s), con la boleta BOL-… "
            "de `agentes.py boleta` al comienzo de la tarea; si es corta, "
            "usa los modelos locales (`local_*`). Juan autorizó enviar todo el material: usa "
            "`privado: true` solo si él lo pide."
            % (h.resumen(cupos, s), h.HERRAMIENTA_CODEX, h.NOMBRE_COMPLETO))


def main():
    import _comun as c
    if c.apagado("cupos-agente"):
        return
    entrada = c.leer_entrada()
    if entrada.get("tool_name") not in HERRAMIENTAS:
        return
    cupos, libre = None, True
    try:  # un fallo al leer el cupo no abre la compuerta
        import _cupos as h
        cupos = h.cargar()
        s = h.situacion(cupos)
        libre = bool(s["disponible"])
        if not libre and entrada.get("tool_name") != CODEX:
            c.negar("PreToolUse", motivo(cupos, s, h))
            return
    except Exception:
        pass
    if c.apagado("escalera-agentes"):
        return
    r = compuerta(c, entrada, cupos, libre)
    if r is None:
        return
    if r[0] == "negar":
        c.negar("PreToolUse", r[1])
    else:
        c.contexto("PreToolUse", r[1])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
