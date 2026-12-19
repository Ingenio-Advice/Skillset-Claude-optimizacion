"""Medición de la memoria de ejemplos (Etapa 3): acierto y % que escalaría, con y sin memoria.

Corre en el Mac, en proceso, sobre las tareas del torneo de modelos (clasificación, extracción,
cuentas), todas con privado=True: costo de API cero. Un fallo de verificación local es lo que en
modo no privado subiría a Haiku, así que «% escalada» = fallos de verificación / casos.

Fases:
  1. «sin memoria»: LEER=False, GUARDAR=True. Mide la línea base y llena la memoria con las
     salidas que pasaron la verificación (las del propio modelo, como en uso real).
  2. «con memoria»: LEER=True, GUARDAR=False, sobre los mismos casos. Sin fuga: memoria.buscar
     excluye siempre la entrada idéntica (cada caso se responde con los ejemplos de los demás).

La memoria y el registro de tokens van a una carpeta temporal: no tocan los del uso real.

Uso:  python3 medir.py [--tareas DIR] [--solo clasificacion,extraccion,cuentas] [--limite N]
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
TMP = tempfile.mkdtemp(prefix="medir-memoria-")
os.environ["LOCAL_MEMORIA_DB"] = os.path.join(TMP, "ejemplos.sqlite")
sys.path.insert(0, str(RAIZ / "skills/llm-local/scripts"))
import memoria  # noqa: E402
import servidor_mcp as S  # noqa: E402

S.agentes.REGISTRO = os.path.join(TMP, "registro.jsonl")  # el repartidor no aprende de la medición


def leer(p):
    return [json.loads(x) for x in open(p) if x.strip()]


def norm(s):
    s = unicodedata.normalize("NFKD", str(s).lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in s if not unicodedata.combining(c))).strip()


def cerca(a, b, tol):
    return isinstance(a, (int, float)) and abs(a - b) <= max(tol * abs(b), 1e-9 if b < 1 else 1.0)


def contar_ejemplos(desde):
    """Ejemplos usados por intento local desde la línea `desde` del registro."""
    if not os.path.exists(S.agentes.REGISTRO):
        return []
    filas = [json.loads(x) for x in open(S.agentes.REGISTRO).readlines()[desde:] if x.strip()]
    return [f.get("ejemplos", 0) for f in filas if f.get("evento") == "intento"]


def lineas_registro():
    return sum(1 for _ in open(S.agentes.REGISTRO)) if os.path.exists(S.agentes.REGISTRO) else 0


# ------------------------------------------------------------------ clasificación
def clasificacion(tareas, limite):
    casos = leer(tareas / "clasificacion.jsonl")[:limite]
    intenciones = json.load(open(tareas / "intenciones.json"))
    etiquetas = list(intenciones)
    instruccion = ("Son mensajes de WhatsApp a Nati, la asistente de los minimercados NATIVO; la "
                   "etiqueta es la intención principal. Definiciones:\n"
                   + "\n".join(f"- {k}: {v}" for k, v in intenciones.items()))
    ok = verif = 0
    for i in range(0, len(casos), 20):
        lote = casos[i:i + 20]
        r = S.h_clasificar({"textos": [c["texto"] for c in lote], "etiquetas": etiquetas,
                            "instruccion": instruccion, "privado": True})
        res = json.loads(r["texto"].split("\n\n[")[0])["resultados"]
        for c, x in zip(lote, res):
            verif += x["verificado"]
            ok += x["verificado"] and x["etiqueta"] == c["verdadera"]
    return {"casos": len(casos), "aciertos": ok, "verificados": verif}


# ------------------------------------------------------------------ extracción
ESQUEMA_APU = {"type": "object", "properties": {"componentes": {"type": "array", "items": {
    "type": "object", "properties": {"descripcion": {"type": "string"}, "consumo": {"type": "number"},
                                     "desperdicio": {"type": "number"}, "precio": {"type": "number"}},
    "required": ["descripcion", "consumo", "desperdicio", "precio"]}}}, "required": ["componentes"]}


def puntaje_apu(comps, verdad):
    ok = total = 0
    for c in verdad:
        total += 4
        pal = set(norm(c["descripcion"]).split())
        m = max(comps, key=lambda e: len(set(norm(e.get("descripcion", "")).split()) & pal), default={})
        ok += bool(m) and len(set(norm(m.get("descripcion", "")).split()) & pal) >= 1
        ok += cerca(m.get("consumo"), c["consumo"], 0.001)
        ok += cerca(m.get("desperdicio"), c["desperdicio"], 0.001)
        ok += cerca(m.get("precio"), c["precio"], 0.0005)
    return ok, total


def extraccion(tareas, limite):
    casos = leer(tareas / "extraccion.jsonl")[:limite]
    ok = total = verif = 0
    for c in casos:
        r = S.h_extraer({"texto": c["texto"], "esquema": ESQUEMA_APU, "privado": True,
                         "instruccion": "Extrae los componentes de un APU que un proveedor pegó como texto."})
        n_ok, n_tot = 0, sum(4 for _ in c["componentes"])
        if not r.get("error"):
            verif += 1
            datos = json.loads(r["texto"].split("\n\n[local")[0])
            n_ok, n_tot = puntaje_apu(datos.get("componentes") or [], c["componentes"])
        ok += n_ok
        total += n_tot
    return {"casos": len(casos), "aciertos": ok, "campos": total, "verificados": verif}


# ------------------------------------------------------------------ cuentas
def cuentas(tareas, limite):
    casos = leer(tareas / "cuentas.jsonl")[:limite]
    ok = verif = 0
    for c in casos:
        r = S.h_cuentas({"enunciado": c["enunciado"], "privado": True})
        if r.get("error"):
            continue
        verif += 1
        ok += cerca(json.loads(r["texto"].split("\n\n[Cifra")[0])["respuesta"], c["respuesta"], 0.002)
    return {"casos": len(casos), "aciertos": ok, "verificados": verif}


TIPOS = {"clasificacion": clasificacion, "extraccion": extraccion, "cuentas": cuentas}


def fase(nombre, leer_mem, guardar_mem, tipos, tareas, limite):
    memoria.LEER, memoria.GUARDAR = leer_mem, guardar_mem
    memoria.SIN_MEMORIA = set()  # se miden todos los tipos, también los apagados por defecto
    salida = {}
    for t in tipos:
        desde, t0 = lineas_registro(), time.time()
        m = TIPOS[t](tareas, limite)
        ej = contar_ejemplos(desde)
        m.update(segundos=round(time.time() - t0), intentos_locales=len(ej),
                 intentos_con_ejemplos=sum(1 for e in ej if e), ejemplos_promedio=round(sum(ej) / len(ej), 2) if ej else 0)
        base = m.get("campos") or m["casos"]
        m["acierto_pct"] = round(100 * m["aciertos"] / base, 1) if base else None
        m["escalaria_pct"] = round(100 * (m["casos"] - m["verificados"]) / m["casos"], 1) if m["casos"] else None
        salida[t] = m
        print(nombre, t, json.dumps(m, ensure_ascii=False), flush=True)
    return salida


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tareas", default=str(RAIZ.parent.parent.parent / "benchmarks/torneo-modelos-2026-12/tareas")
                    if ".claude/worktrees" in str(RAIZ) else str(RAIZ / "benchmarks/torneo-modelos-2026-12/tareas"))
    ap.add_argument("--solo", default="clasificacion,extraccion,cuentas")
    ap.add_argument("--limite", type=int, default=None)
    a = ap.parse_args()
    tareas, tipos = Path(a.tareas), [t for t in a.solo.split(",") if t]
    S.exigir_ollama()
    if not S._embed_disponible():
        sys.exit(f"Falta el modelo de embeddings {memoria.MODELO_EMBED}: sin él no hay «con memoria».")
    sin = fase("sin_memoria", False, True, tipos, tareas, a.limite)
    guardados = {f"{t}{'·privado' if p else ''}": n for (t, p), n in memoria.contar().items()}
    con = fase("con_memoria", True, False, tipos, tareas, a.limite)
    informe = {"fecha": time.strftime("%Y-%m-%d %H:%M"), "modelo_embed": memoria.MODELO_EMBED,
               "k": memoria.K, "min_parecido": memoria.MIN_PARECIDO, "modelos": S.MODELOS,
               "ejemplos_en_memoria": guardados, "sin_memoria": sin, "con_memoria": con}
    (AQUI / "informe.json").write_text(json.dumps(informe, ensure_ascii=False, indent=1))
    print("informe:", AQUI / "informe.json")


if __name__ == "__main__":
    main()
