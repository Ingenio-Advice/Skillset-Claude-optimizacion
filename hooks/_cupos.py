"""Lo que comparten los hooks de cupos (etapa E6 de docs/ENRUTADOR-CUPOS.md).

`herramientas/cupos.py` no es paquete: se carga con importlib desde el kit (la carpeta padre de
hooks/), o desde CUPOS_PY si está definida. Los hooks solo leen interruptor.json y claude.json:
sin red y sin `codex app-server`.
"""
import importlib.util
import os
import time

HERRAMIENTA_CODEX = "codex_delegar"           # herramienta del MCP `local` (etapa E2)
NOMBRE_COMPLETO = "mcp__local__codex_delegar"
UMBRAL_AVISO = 90                             # desde aquí el turno recibe contexto


def cargar():
    ruta = os.environ.get("CUPOS_PY") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "herramientas", "cupos.py")
    spec = importlib.util.spec_from_file_location("cupos", ruta)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def situacion(cupos, ahora=None):
    """Estado de Claude para los hooks.

    Devuelve dict con: disponible (bool), conocido (bool) y, si la lectura es conocida,
    ventana, usado, resets_at; además `interruptor` (estado y motivo).
    """
    ahora = ahora or time.time()
    lec = cupos.leer_claude()
    s = {"disponible": cupos.disponible("claude", ahora=ahora, lectura=lec), "conocido": lec["conocido"]}
    st = cupos._estado_prov(cupos._cargar_interruptor()[0], "claude")
    s["interruptor"] = {"estado": st.get("estado"), "motivo": st.get("motivo"), "resets_at": st.get("resets_at")}
    if lec["conocido"]:
        nombre, v, usado = cupos._peor(lec, ahora)
        s.update(ventana=nombre, usado=usado, resets_at=v["resets_at"])
    return s


def resumen(cupos, s):
    """«5h al 98% (quedan 2%, se reinicia el 20-dic 14:20)»; si lo apagó el interruptor por otra
    causa (p. ej. «forzar off») con la lectura bajo el 98 %, el motivo del interruptor."""
    inter = s.get("interruptor") or {}
    por_lectura = s.get("usado") is not None and (inter.get("estado") == "encendido" or s["usado"] >= 98)
    if por_lectura:
        quedan = max(0, 100 - s["usado"])
        return "%s al %s (quedan %s, se reinicia el %s)" % (
            s["ventana"], cupos._pct(s["usado"]), cupos._pct(quedan), cupos.fecha_corta(s["resets_at"], True))
    texto = "apagado en el interruptor"
    if inter.get("motivo"):
        texto += " (%s)" % inter["motivo"]
    if inter.get("resets_at"):
        texto += ", vuelve el %s" % cupos.fecha_corta(inter["resets_at"], True)
    return texto
