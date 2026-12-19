#!/usr/bin/env python3
"""medir_semana: reporte semanal corto del uso de Claude Code en este Mac.

Nace de los scripts de benchmarks/mezcla-modelos-2026-12/ (uso_claude, costos, tiempos,
tiempos_analisis, paralelismo) y de la política de mezcla de modelos del 19-dic-2026.
Recorre las transcripciones locales (~/.claude/projects) de los últimos 7 días y escribe un
markdown en ~/Documents/Reportes-disco/medicion-semanal-AAAA-MM-DD.md con:
  1. cupo equivalente (USD de API) por modelo y por proyecto;
  2. horas de máquina del hilo principal (modelo + herramientas) y de subagentes;
  3. llamadas Bash seguidas en el hilo principal (rachas de 6 o más);
  4. uso de Fable;
  5. escalamientos de la escalera local (~/Library/Caches/agentes/registro.jsonl).

Solo biblioteca estándar. Uso:
  medir_semana.py                 # semana que termina ahora; escribe el reporte
  medir_semana.py --stdout        # imprime en vez de escribir
  medir_semana.py --dias 14 --hasta 2026-12-20
Lo programa un LaunchAgent (domingo 21:00) que instala install.sh.
"""
import argparse
import collections
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

# USD por millón de tokens: entrada, escritura de caché (1 h), lectura de caché, salida.
# Precios oficiales de la API al 19-dic-2026 (los mismos de benchmarks/mezcla-modelos-2026-12/costos.py).
PRECIOS = {
    "claude-opus-5-5": (4, 8, .2, 20), "claude-sonnet-5-5": (2, 4, .1, 10), "claude-haiku-5-5": (.1, .2, .01, .5),
    "claude-opus-5": (5, 10, .5, 25), "claude-fable-5-2": (8, 16, .2, 40), "claude-fable-5-1": (10, 20, .25, 50),
    "claude-haiku-4-5-20251001": (1, 2, .1, 5), "claude-sonnet-5": (2, 4, .2, 10),
}
POR_FAMILIA = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5", "fable": "claude-fable-5-2"}
# Herramientas en las que el tiempo es del usuario, no de la máquina.
ESPERA_USUARIO = {"AskUserQuestion", "ExitPlanMode", "mcp__ccd_directory__change_directory",
                  "mcp__computer-use__request_access", "mcp__ccd_directory__request_directory"}
UMBRAL_RACHA = 6


def precio_de(modelo):
    if modelo in PRECIOS:
        return PRECIOS[modelo], False
    m = re.match(r"claude-(opus|sonnet|haiku|fable)", modelo or "")
    if m:
        return PRECIOS[POR_FAMILIA[m.group(1)]], True
    return None, False


def familia(modelo):
    m = re.match(r"claude-(opus|sonnet|haiku|fable)", modelo or "")
    return m.group(1) if m else (modelo or "?")


def proyecto_de(dir_codificado):
    """'-Users-jj-Developer-EyA-erp-eya--claude-worktrees-x-ab12' -> 'EyA-erp-eya'."""
    s = dir_codificado.split("--claude-worktrees")[0]
    s = re.sub(r"^-Users-[^-]+-", "", s)
    s = re.sub(r"^(Developer|Desktop)-", "", s)
    if s.startswith("Library-"):
        return "(espacios temporales de Claude)"
    return s.replace("--", "/") or dir_codificado


def ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def analizar_transcripcion(ruta, desde, hasta, sub, acc, proyecto):
    """Una pasada por el archivo; suma en `acc` solo lo que cae en [desde, hasta)."""
    prev = None
    solicitudes = {}      # clave -> dict(modelo, t0, t1, uso)
    herramientas = {}     # tool_use_id -> (t_inicio, nombre)
    racha = 0
    try:
        fh = open(ruta, errors="ignore")
    except OSError:
        return
    with fh:
        for linea in fh:
            if '"timestamp"' not in linea:
                continue
            try:
                e = json.loads(linea)
            except Exception:
                continue
            t = ts(e.get("timestamp"))
            tipo = e.get("type")
            if t is None or tipo not in ("user", "assistant"):
                continue
            dentro = desde <= t < hasta
            m = e.get("message") or {}
            if tipo == "assistant":
                clave = e.get("requestId") or m.get("id")
                u = m.get("usage") or {}
                nuevo = clave not in solicitudes
                if nuevo:
                    solicitudes[clave] = {"modelo": m.get("model", "?"), "t0": prev if prev else t, "t1": t, "u": {}, "dentro": dentro}
                s = solicitudes[clave]
                s["t1"] = t
                for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"):
                    s["u"][k] = max(s["u"].get(k, 0), u.get(k, 0) or 0)
                if nuevo:
                    for b in m.get("content") or []:
                        if isinstance(b, dict) and b.get("type") == "tool_use":
                            nombre = b.get("name", "")
                            herramientas[b.get("id")] = (t, nombre)
                            if dentro and not sub:
                                acc["herr_main"][nombre] += 1
                                if nombre == "Bash":
                                    racha += 1
                                    acc["bash_total"] += 1
                                    acc["racha_max"] = max(acc["racha_max"], racha)
                                    if racha == UMBRAL_RACHA:
                                        acc["rachas"] += 1
                                        acc["rachas_por_proyecto"][proyecto] += 1
                                else:
                                    racha = 0
                prev = t
            else:
                c = m.get("content")
                if isinstance(c, list):
                    for b in c:
                        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in herramientas:
                            t0, nombre = herramientas.pop(b["tool_use_id"])
                            dur = t - t0
                            if dentro and 0 <= dur < 4 * 3600 and nombre not in ESPERA_USUARIO:
                                acc["seg_herr_sub" if sub else "seg_herr_main"] += dur
                prev = t
    for s in solicitudes.values():
        if not s["dentro"]:
            continue
        modelo = s["modelo"]
        if not modelo or modelo.startswith("<"):
            continue
        u = s["u"]
        dur = s["t1"] - s["t0"]
        if 0 <= dur < 1800:
            acc["seg_modelo_sub" if sub else "seg_modelo_main"] += dur
        p, aprox = precio_de(modelo)
        if p is None:
            acc["sin_precio"][modelo] += 1
            continue
        usd = (u["input_tokens"] * p[0] + u["cache_creation_input_tokens"] * p[1]
               + u["cache_read_input_tokens"] * p[2] + u["output_tokens"] * p[3]) / 1e6
        if aprox:
            acc["precio_aprox"].add(modelo)
        fam = familia(modelo)
        rol = "sub" if sub else "main"
        acc["usd_modelo"][fam] += usd
        acc["llamadas_modelo"][fam] += 1
        acc["usd_rol"][rol] += usd
        acc["usd_proyecto"][proyecto] += usd
        acc["usd_total"] += usd
        if fam == "fable":
            acc["fable_usd"] += usd
            acc["fable_llamadas"][rol] += 1
            acc["fable_modelos"][modelo] += 1
            acc["fable_proyecto"][proyecto] += usd


def nuevo_acumulador():
    a = collections.defaultdict(float)
    for k in ("usd_modelo", "llamadas_modelo", "usd_rol", "usd_proyecto", "herr_main", "sin_precio",
              "fable_llamadas", "fable_modelos", "fable_proyecto", "rachas_por_proyecto"):
        a[k] = collections.Counter()
    a["precio_aprox"] = set()
    a["rachas"] = 0
    a["racha_max"] = 0
    a["bash_total"] = 0
    return a


def recorrer(proyectos_dir, desde, hasta):
    acc = nuevo_acumulador()
    archivos = 0
    for dirpath, _, files in os.walk(proyectos_dir):
        rel = os.path.relpath(dirpath, proyectos_dir)
        proyecto = proyecto_de(rel.split(os.sep)[0])
        sub = "subagents" in rel.split(os.sep)
        for f in files:
            if not f.endswith(".jsonl"):
                continue
            ruta = os.path.join(dirpath, f)
            try:
                if os.path.getmtime(ruta) < desde:
                    continue
            except OSError:
                continue
            archivos += 1
            analizar_transcripcion(ruta, desde, hasta, sub, acc, proyecto)
    acc["archivos"] = archivos
    return acc


def leer_registro(ruta, desde, hasta):
    """Escalera local: llamadas por nivel (sin las de verificación) dentro de la ventana."""
    niveles, tokens, usd = collections.Counter(), collections.Counter(), 0.0
    if not ruta or not os.path.exists(ruta):
        return None
    with open(ruta, errors="ignore") as fh:
        for linea in fh:
            try:
                d = json.loads(linea)
            except Exception:
                continue
            t = ts(d.get("fecha"))
            if t is None or not (desde <= t < hasta):
                continue
            if str(d.get("tarea_id", "")).startswith("verif"):
                niveles["verificaciones"] += 1
                continue
            niv = d.get("nivel") or "?"
            niveles[niv] += 1
            tokens[niv] += (d.get("prompt_eval_count") or 0) + (d.get("eval_count") or 0)
            usd += d.get("costo_usd") or 0
    return {"niveles": niveles, "tokens": tokens, "usd": usd}


MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def miles(n):
    return f"{int(n):,}".replace(",", ".")


def usd(x):
    return f"US${x:.2f}".replace(".", ",") if x < 10 else "US$" + miles(round(x))


def fecha_corta(t, con_anio=False):
    d = datetime.fromtimestamp(t)
    return f"{d.day}-{MESES[d.month - 1]}" + (f"-{d.year}" if con_anio else "")


def horas(seg):
    return f"{seg / 3600:.1f} h"


def tabla(filas, cabecera):
    out = ["| " + " | ".join(cabecera) + " |", "|" + "|".join(["---"] + ["---:"] * (len(cabecera) - 1)) + "|"]
    out += ["| " + " | ".join(str(c) for c in f) + " |" for f in filas]
    return "\n".join(out)


def redactar(acc, reg, desde, hasta):
    d0, d1 = fecha_corta(desde), fecha_corta(hasta - 1, True)
    total = acc["usd_total"]
    L = [f"# Medición semanal de Claude Code — {d0} a {d1}", "",
         f"Cupo equivalente (precios de API, no factura): **{usd(total)}** en {miles(sum(acc['llamadas_modelo'].values()))} llamadas "
         f"({acc['archivos']} transcripciones leídas).", ""]
    if total <= 0:
        L.append("Sin uso registrado en la ventana.")
    else:
        L += ["## 1. Cupo por modelo", "",
              tabla([(f.capitalize(), usd(v), f"{100 * v / total:.0f} %", miles(acc["llamadas_modelo"][f]))
                     for f, v in acc["usd_modelo"].most_common()], ["Modelo", "Equivalente API", "%", "Llamadas"]), "",
              f"Hilo principal {usd(acc['usd_rol']['main'])} ({100 * acc['usd_rol']['main'] / total:.0f} %), "
              f"subagentes {usd(acc['usd_rol']['sub'])}.", "",
              "## 2. Cupo por proyecto (los 10 mayores)", "",
              tabla([(p, usd(v), f"{100 * v / total:.0f} %") for p, v in acc["usd_proyecto"].most_common(10)],
                    ["Proyecto", "Equivalente API", "%"]), ""]
    main_s = acc["seg_modelo_main"] + acc["seg_herr_main"]
    L += ["## 3. Horas de máquina", "",
          f"- Hilo principal: **{horas(main_s)}** (modelo {horas(acc['seg_modelo_main'])} + herramientas {horas(acc['seg_herr_main'])}).",
          f"- Subagentes (suma, corren en paralelo): {horas(acc['seg_modelo_sub'] + acc['seg_herr_sub'])}.", ""]
    n_bash, n_herr = acc["bash_total"], sum(acc["herr_main"].values())
    L += [f"## 4. Llamadas Bash seguidas (hilo principal)", "",
          f"- Bash fue {n_bash} de {int(n_herr)} llamadas a herramientas ({100 * n_bash / n_herr:.0f} %)." if n_herr else "- Sin llamadas a herramientas.",
          f"- Rachas de {UMBRAL_RACHA} o más seguidas: **{acc['rachas']}**; la más larga, {acc['racha_max']}."]
    if acc["rachas_por_proyecto"]:
        L.append("- Donde más: " + ", ".join(f"{p} ({n})" for p, n in acc["rachas_por_proyecto"].most_common(3)) + ".")
    L.append("")
    L += ["## 5. Uso de Fable", ""]
    if acc["fable_usd"] > 0:
        L += [f"- **{usd(acc['fable_usd'])}** ({100 * acc['fable_usd'] / total:.0f} % del cupo): "
              f"{int(acc['fable_llamadas']['main'])} llamadas en el hilo principal, {int(acc['fable_llamadas']['sub'])} en subagentes.",
              "- Modelos: " + ", ".join(f"{m} ({n})" for m, n in acc["fable_modelos"].most_common()) + ".",
              "- Proyectos: " + ", ".join(f"{p} ({usd(v)})" for p, v in acc["fable_proyecto"].most_common(3)) + "."]
    else:
        L.append("- Ninguno. El hook `bloquear-fable` está haciendo su trabajo (o no se lanzó ninguno).")
    L.append("")
    L += ["## 6. Escalera local (Nemotron → Haiku → Sonnet)", ""]
    if reg is None:
        L.append("- No existe el registro (`~/Library/Caches/agentes/registro.jsonl`): no hubo escalera en este Mac.")
    else:
        n = reg["niveles"]
        tareas = n["nemotron"] + n["haiku"] + n["sonnet"] + n["opus"]
        if tareas == 0:
            L.append("- Sin actividad de la escalera esta semana.")
        else:
            esc = n["haiku"] + n["sonnet"] + n["opus"]
            L += [f"- Llamadas resueltas por nivel: Nemotron {n['nemotron']}, Haiku {n['haiku']}, Sonnet {n['sonnet']}, Opus {n['opus']} "
                  f"(más {n['verificaciones']} verificaciones de Nemotron).",
                  f"- **Escalamientos: {esc} de {tareas} ({100 * esc / tareas:.0f} %)**; costo de lo que subió a Claude: {usd(reg['usd'])}.",
                  "- Regla de la política: si Nemotron falla más de la mitad en un tipo de tarea, ese tipo arranca en Haiku."
                  + (" **Esta semana se cumple esa condición.**" if esc / tareas > .5 else "")]
    L.append("")
    notas = []
    if acc["sin_precio"]:
        notas.append("Modelos sin precio conocido (no suman): " + ", ".join(f"{m} ({n})" for m, n in acc["sin_precio"].items()))
    if acc["precio_aprox"]:
        notas.append("Precio aproximado por familia: " + ", ".join(sorted(acc["precio_aprox"])))
    notas.append("No incluye sesiones en la nube, Codex ni claude.ai. Generado por `herramientas/medir_semana.py` (skills-optimizacion).")
    L += ["---", *[f"_{x}_" for x in notas], ""]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dias", type=int, default=7)
    ap.add_argument("--hasta", help="fecha AAAA-MM-DD (excluida); por omisión, ahora")
    ap.add_argument("--proyectos", default=os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects"))
    ap.add_argument("--registro", default=os.path.expanduser("~/Library/Caches/agentes/registro.jsonl"))
    ap.add_argument("--salida", default=os.path.expanduser("~/Documents/Reportes-disco"))
    ap.add_argument("--stdout", action="store_true")
    a = ap.parse_args(argv)
    if a.hasta:
        hasta_dt = datetime.strptime(a.hasta, "%Y-%m-%d").astimezone()
    else:
        hasta_dt = datetime.now().astimezone()
    hasta = hasta_dt.timestamp()
    desde = (hasta_dt - timedelta(days=a.dias)).timestamp()
    acc = recorrer(a.proyectos, desde, hasta)
    texto = redactar(acc, leer_registro(a.registro, desde, hasta), desde, hasta)
    if a.stdout:
        print(texto)
        return 0
    os.makedirs(a.salida, exist_ok=True)
    ruta = os.path.join(a.salida, f"medicion-semanal-{(hasta_dt - timedelta(seconds=1)).strftime('%Y-%m-%d')}.md")
    with open(ruta, "w", encoding="utf-8") as fh:
        fh.write(texto)
    print(ruta)
    return 0


if __name__ == "__main__":
    sys.exit(main())
