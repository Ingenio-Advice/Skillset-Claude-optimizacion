#!/usr/bin/env python3
"""uso_real: cuánto gastó cada proveedor, medido desde los registros y no desde lo que diga una sesión.

Fuentes (solo lectura):
  - Codex: rollouts ~/.codex/sessions/AAAA/MM/DD/rollout-*.jsonl (raíz en CUPOS_CODEX_SESSIONS).
    La primera línea es session_meta; un subagente trae parent_thread_id y su session_id es el id de
    la raíz, así que los nietos también caen en el árbol. El consumo es el acumulado por sesión
    (total_token_usage del último token_count).
  - Locales: registro.jsonl (CUPOS_REGISTRO). Filas con modelo que no sea claude-* ni gpt-6*.
    gpt-oss sí cuenta como local.
  - Claude: transcripciones ~/.claude/projects/**/*.jsonl (raíz en CLAUDE_CONFIG_DIR), filas
    assistant con message.usage, sin contar dos veces el mismo message.id.
  - Registro: boletas (filas codex_delegar), admitidos, negados y habria_negado (guardia).

Uso:
  uso_real.py [--horas 24] [--sesion ID] [--json]
Solo biblioteca estándar. Carga cupos.py de esta misma carpeta para reutilizar sus rutas.
"""
import argparse
import glob
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta

AQUI = os.path.dirname(os.path.realpath(__file__))
TAMANO_COLA = 512 * 1024  # bytes de cola de rollout que se leen para el acumulado

_cupos = None


def _cupos_mod():
    global _cupos
    if _cupos is None:
        spec = importlib.util.spec_from_file_location("cupos_uso", os.path.join(AQUI, "cupos.py"))
        _cupos = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_cupos)
    return _cupos


def _n(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _fecha(texto):
    """datetime con zona, o None. Sin zona se toma como hora local."""
    if not isinstance(texto, str):
        return None
    try:
        f = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    return f if f.tzinfo else f.astimezone()


# ── Codex ─────────────────────────────────────────────────────────────────────
def _rollouts(desde, mtime=None):
    """[(ruta, meta)] de los rollouts de la carpeta del día de `desde` en adelante.
    mtime: si se da, solo los modificados desde ese epoch."""
    base = _cupos_mod()._dir_sesiones()
    salida = []
    for ruta in glob.glob(os.path.join(base, "*", "*", "*", "rollout-*.jsonl")):
        if desde is not None:
            try:
                dia = datetime(*map(int, os.path.relpath(ruta, base).split(os.sep)[:3]))
            except ValueError:
                continue
            if dia.date() < desde.date():
                continue
        if mtime is not None:
            try:
                if os.path.getmtime(ruta) < mtime:
                    continue
            except OSError:
                continue
        meta = _meta(ruta)
        if meta is not None:
            salida.append((ruta, meta))
    return salida


def _meta(ruta):
    """payload de session_meta (primera línea) o None."""
    try:
        with open(ruta, encoding="utf-8", errors="replace") as fh:
            ev = json.loads(fh.readline())
    except (OSError, ValueError):
        return None
    p = ev.get("payload") if isinstance(ev, dict) else None
    if not isinstance(p, dict) or ev.get("type") != "session_meta":
        return None
    return p


def _consumo_cola(ruta):
    """total_token_usage del último token_count, leyendo primero solo la cola del archivo."""
    tam = os.path.getsize(ruta)
    for desde_byte in ([tam - TAMANO_COLA] if tam > TAMANO_COLA else []) + [0]:
        with open(ruta, "rb") as fh:
            fh.seek(desde_byte)
            lineas = fh.read().splitlines()
        if desde_byte:
            lineas = lineas[1:]  # la primera puede venir cortada
        for linea in reversed(lineas):
            if b'"token_count"' not in linea:
                continue
            try:
                ev = json.loads(linea)
            except ValueError:
                continue
            p = ev.get("payload") if isinstance(ev, dict) else None
            info = p.get("info") if isinstance(p, dict) else None
            if isinstance(p, dict) and p.get("type") == "token_count" and isinstance(info, dict) \
                    and isinstance(info.get("total_token_usage"), dict):
                return info["total_token_usage"]
    return None


def _escanear(ruta, completo):
    """Consumo de un rollout. completo=True lee todo: llamadas, contexto máximo y modelo."""
    if not completo:
        return {"total": _consumo_cola(ruta), "llamadas": None, "contexto_max": None, "modelo": None}
    total, llamadas, contexto, modelo = None, 0, 0, None
    with open(ruta, encoding="utf-8", errors="replace") as fh:
        for linea in fh:
            if '"token_count"' in linea:
                try:
                    ev = json.loads(linea)
                except ValueError:
                    continue
                p = ev.get("payload") if isinstance(ev, dict) else None
                info = p.get("info") if isinstance(p, dict) else None
                if isinstance(p, dict) and p.get("type") == "token_count" and isinstance(info, dict):
                    llamadas += 1
                    if isinstance(info.get("total_token_usage"), dict):
                        total = info["total_token_usage"]
                    ultimo = info.get("last_token_usage")
                    contexto = max(contexto, _n((ultimo or {}).get("input_tokens")))
            elif modelo is None and '"turn_context"' in linea:
                try:
                    ev = json.loads(linea)
                except ValueError:
                    continue
                p = ev.get("payload") if isinstance(ev, dict) else None
                if isinstance(p, dict) and isinstance(p.get("model"), str):
                    modelo = p["model"]
    return {"total": total, "llamadas": llamadas, "contexto_max": contexto, "modelo": modelo}


def _arbol(raiz, indice, completo):
    """Entradas (una por rollout) de la sesión `raiz` y sus hijos y nietos."""
    entradas = []
    for ruta, meta in indice:
        if raiz not in (meta.get("session_id"), meta.get("id")):
            continue
        e = _escanear(ruta, completo)
        e.update(ruta=ruta, propia=meta.get("id") == raiz, raiz=raiz)
        entradas.append(e)
    return entradas


def _agregar(entradas, completo):
    agg = {"entrada": 0, "cacheada": 0, "salida": 0, "llamadas": 0 if completo else None,
           "contexto_max": 0 if completo else None}
    for e in entradas:
        t = e["total"] or {}
        agg["entrada"] += _n(t.get("input_tokens"))
        agg["cacheada"] += _n(t.get("cached_input_tokens"))
        agg["salida"] += _n(t.get("output_tokens"))
        if completo:
            agg["llamadas"] += e["llamadas"] or 0
            agg["contexto_max"] = max(agg["contexto_max"], e["contexto_max"] or 0)
    return agg


def arbol_codex(thread_id, desde=None, completo=False):
    """Acumulado de una sesión de Codex: propio, hijos (incluye nietos) y n_hijos.

    Sin completo solo se lee la cola de cada rollout: llamadas y contexto_max quedan en None.
    encontrado es False si no hay rollout de la sesión en el periodo."""
    entradas = _arbol(thread_id, _rollouts(desde), completo)
    propio = [e for e in entradas if e["propia"]]
    hijos = [e for e in entradas if not e["propia"]]
    return {"propio": _agregar(propio, completo), "hijos": _agregar(hijos, completo),
            "n_hijos": len(hijos), "encontrado": bool(propio)}


def _informe_codex(desde, sesion):
    indice = _rollouts(desde)
    tocados = desde.timestamp()
    raices = sorted({m.get("session_id") or m.get("id") for r, m in indice
                     if (m.get("session_id") or m.get("id")) and os.path.getmtime(r) >= tocados})
    if sesion:
        raices = [r for r in raices if r == sesion]
    vistos, entradas = set(), []
    for raiz in raices:
        for e in _arbol(raiz, indice, True):
            if e["ruta"] not in vistos:
                vistos.add(e["ruta"])
                entradas.append(e)
    directas = [e for e in entradas if e["propia"]]
    hijos = [e for e in entradas if not e["propia"]]
    modelos = {}
    for e in entradas:
        modelos.setdefault(e["modelo"] or "desconocido", []).append(e)
    return {"sesiones": len(raices), "n_hijos": len(hijos), "directas": _agregar(directas, True),
            "hijos": _agregar(hijos, True), "total": _agregar(entradas, True),
            "modelos": {m: _agregar(es, True) for m, es in sorted(modelos.items())}}


# ── registro y locales ────────────────────────────────────────────────────────
def _filas_registro(desde, hasta, sesion):
    ruta = _cupos_mod()._registro()
    filas = []
    try:
        with open(ruta, encoding="utf-8", errors="replace") as fh:
            for linea in fh:
                try:
                    f = json.loads(linea)
                except ValueError:
                    continue
                t = _fecha(f.get("fecha")) if isinstance(f, dict) else None
                if t is None or not (desde <= t <= hasta):
                    continue
                if sesion and f.get("sesion") != sesion:
                    continue
                filas.append(f)
    except OSError:
        pass
    return filas


def _locales(filas):
    modelos = {}
    for f in filas:
        modelo = f.get("modelo")
        if not isinstance(modelo, str) or modelo.startswith("claude-") or modelo.startswith("gpt-6") \
                or f.get("proveedor") == "codex":
            continue
        ev = _n(f.get("eval_count"))
        if ev <= 0:
            continue
        b = modelos.setdefault(modelo, {"llamadas": 0, "prompt": 0, "eval": 0})
        b["llamadas"] += 1
        b["prompt"] += _n(f.get("prompt_eval_count"))
        b["eval"] += ev
    return {"modelos": modelos, "llamadas": sum(b["llamadas"] for b in modelos.values()),
            "prompt": sum(b["prompt"] for b in modelos.values()),
            "eval": sum(b["eval"] for b in modelos.values())}


def _registro_resumen(filas):
    boletas = [f for f in filas if f.get("tipo") == "codex_delegar"]
    negados = [f for f in boletas if f.get("resultado") == "negado"]
    return {"boletas": len(boletas), "admitidos": len(boletas) - len(negados), "negados": len(negados),
            "habria_negado": sum(1 for f in filas if f.get("evento") == "guardia"
                                 and f.get("accion") == "habria_negado")}


# ── Claude ────────────────────────────────────────────────────────────────────
def _claude(desde, hasta, sesion):
    casa = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    archivos = glob.glob(os.path.join(casa, "projects", "**", "*.jsonl"), recursive=True)
    vistos, principal, subagentes = set(), {}, {}
    for ruta in archivos:
        try:
            if os.path.getmtime(ruta) < desde.timestamp():
                continue
        except OSError:
            continue
        destino = subagentes if os.sep + "subagents" + os.sep in ruta else principal
        with open(ruta, encoding="utf-8", errors="replace") as fh:
            for linea in fh:
                if '"usage"' not in linea:
                    continue
                try:
                    row = json.loads(linea)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("type") != "assistant":
                    continue
                msg = row.get("message")
                if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                    continue
                t = _fecha(row.get("timestamp"))
                if t is None or not (desde <= t <= hasta):
                    continue
                if sesion and row.get("sessionId") != sesion:
                    continue
                mid = msg.get("id")
                if mid:
                    if mid in vistos:
                        continue
                    vistos.add(mid)
                u = msg["usage"]
                leido = _n(u.get("cache_read_input_tokens"))
                b = destino.setdefault(msg.get("model") or "desconocido",
                                       {"entrada": 0, "cacheada": 0, "salida": 0, "mensajes": 0})
                b["entrada"] += _n(u.get("input_tokens")) + _n(u.get("cache_creation_input_tokens")) + leido
                b["cacheada"] += leido
                b["salida"] += _n(u.get("output_tokens"))
                b["mensajes"] += 1
    return {"principal": principal, "subagentes": subagentes}


# ── informe ───────────────────────────────────────────────────────────────────
def informe(desde, hasta=None, sesion=None):
    """Uso por proveedor entre `desde` y `hasta` (datetime con zona). Codex cuenta las sesiones con
    algún rollout modificado en el periodo, con su acumulado completo (propio más hijos)."""
    hasta = hasta or datetime.now().astimezone()
    filas = _filas_registro(desde, hasta, sesion)
    locales = _locales(filas)
    return {"desde": desde.isoformat(timespec="seconds"), "hasta": hasta.isoformat(timespec="seconds"),
            "codex": _informe_codex(desde, sesion), "locales": locales,
            "claude": _claude(desde, hasta, sesion), "registro": _registro_resumen(filas)}


def _m(tokens):
    return "%.1f M" % (tokens / 1e6)


def _texto(res):
    lineas = []
    if res["locales"]["eval"] == 0:
        lineas.append("ALERTA: cero inferencias locales en el periodo.")
    lineas.append("Uso desde %s hasta %s" % (res["desde"][:16].replace("T", " "), res["hasta"][:16].replace("T", " ")))
    c = res["codex"]
    lineas.append("Codex: entrada %s, salida %s, sesiones %d, hijos %d (directas %s, hijos %s)" % (
        _m(c["total"]["entrada"]), _m(c["total"]["salida"]), c["sesiones"], c["n_hijos"],
        _m(c["directas"]["entrada"]), _m(c["hijos"]["entrada"])))
    for m, a in c["modelos"].items():
        lineas.append("   %s: entrada %s, llamadas %d" % (m, _m(a["entrada"]), a["llamadas"]))
    lo = res["locales"]
    lineas.append("Locales: %d llamadas, eval %s" % (lo["llamadas"], _m(lo["eval"])))
    for m, a in lo["modelos"].items():
        lineas.append("   %s: %d llamadas, eval %s" % (m, a["llamadas"], _m(a["eval"])))
    cl = res["claude"]
    lineas.append("Claude: principal %s, subagentes %s" % (
        _m(sum(b["entrada"] for b in cl["principal"].values())),
        _m(sum(b["entrada"] for b in cl["subagentes"].values()))))
    r = res["registro"]
    lineas.append("Registro: boletas %d, admitidos %d, negados %d, habria_negado %d" % (
        r["boletas"], r["admitidos"], r["negados"], r["habria_negado"]))
    return "\n".join(lineas)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Uso real de Codex, modelos locales y Claude desde los registros.")
    ap.add_argument("--horas", type=float, default=24)
    ap.add_argument("--sesion", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    hasta = datetime.now().astimezone()
    res = informe(hasta - timedelta(hours=a.horas), hasta, a.sesion)
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else _texto(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
