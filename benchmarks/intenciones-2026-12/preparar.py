"""Arma los conjuntos finales a partir de lo generado y juzgado.

  dev.json    35 % de la prueba (gpt-oss), para escoger variantes.
  test.json   65 % de la prueba, se mira una sola vez al final.
  train.json  entrenamiento (qwen3), banco de ejemplos para kNN y LoRA.
  legado.json los 120 casos de las etapas 3 y 4, para continuidad.

Limpieza:
  - prueba: se descarta un caso si los dos jueces ciegos (gpt-oss y qwen3) coinciden en otra etiqueta.
    Si solo uno discrepa, el caso se queda y se marca «disputado».
  - entrenamiento: se descarta si el juez qwen3 no coincide con la etiqueta pedida.
  - duplicados exactos (texto normalizado) y casi duplicados por embeddings (coseno ≥ 0,95 dentro
    de un conjunto).
  - contaminación: se borra de train todo lo que tenga coseno ≥ 0,92 con algún caso de dev, test o legado.
"""
import json
import re
import unicodedata

import numpy as np

from comun import DATOS, cargar, embeber, estratificar, guardar
from adjudicar import aplanar

UMBRAL_CONTAM = 0.92
UMBRAL_DUP = 0.95


def norm(t):
    t = unicodedata.normalize("NFKD", t.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9ñ]+", " ", t).strip()


def sin_exactos(items):
    vistos, out = set(), []
    for x in items:
        k = norm(x["texto"])
        if k and k not in vistos:
            vistos.add(k)
            out.append(x)
    return out


def sin_casi(items, v, umbral):
    keep = []
    for i in range(len(items)):
        if keep and float(np.max(v[keep] @ v[i])) >= umbral:
            continue
        keep.append(i)
    return [items[i] for i in keep], v[keep]


def main():
    stats = {}
    prueba = aplanar("prueba")
    jg = json.load(open(DATOS / "juicio_prueba_gpt-oss.json"))
    jq = json.load(open(DATOS / "juicio_prueba_qwen3.json"))
    limpia = []
    descartes = {"ambos_jueces_otra": 0, "sin_juicio": 0}
    for x in prueba:
        a, b = jg.get(x["id"]), jq.get(x["id"])
        if a is None or b is None:
            descartes["sin_juicio"] += 1
            continue
        if a == b != x["verdadera"]:
            descartes["ambos_jueces_otra"] += 1
            continue
        x["disputado"] = not (a == b == x["verdadera"])
        x["jueces"] = {"gpt-oss": a, "qwen3": b}
        limpia.append(x)
    stats["prueba"] = {"generados": len(prueba), "descartes": descartes}
    prueba = sin_exactos(limpia)

    ent = aplanar("entrenamiento")
    jt = json.load(open(DATOS / "juicio_entrenamiento_qwen3.json"))
    stats["entrenamiento"] = {"generados": len(ent)}
    ent = [x for x in ent if jt.get(x["id"]) == x["verdadera"]]
    stats["entrenamiento"]["tras_juez"] = len(ent)
    ent = sin_exactos(ent)

    legado = [json.loads(l) for l in open(
        DATOS.parent.parent / "torneo-modelos-2026-12/tareas/clasificacion.jsonl") if l.strip()] \
        if (DATOS.parent.parent / "torneo-modelos-2026-12/tareas/clasificacion.jsonl").exists() else \
        [json.loads(l) for l in open("/Users/jj/Developer/skills-optimizacion/benchmarks/"
                                     "torneo-modelos-2026-12/tareas/clasificacion.jsonl") if l.strip()]
    for c in legado:
        c["id"] = f"l{c['id']}"

    vp = embeber([x["texto"] for x in prueba], instruccion=False, etapa="embed-preparar")
    prueba, vp = sin_casi(prueba, vp, UMBRAL_DUP)
    ve = embeber([x["texto"] for x in ent], instruccion=False, etapa="embed-preparar")
    ent, ve = sin_casi(ent, ve, UMBRAL_DUP)
    vl = embeber([x["texto"] for x in legado], instruccion=False, etapa="embed-preparar")
    contam = np.max(ve @ np.vstack([vp, vl]).T, axis=1)
    stats["entrenamiento"]["contaminados_borrados"] = int((contam >= UMBRAL_CONTAM).sum())
    ent = [x for x, c in zip(ent, contam) if c < UMBRAL_CONTAM]
    stats["prueba"]["final"] = len(prueba)
    stats["prueba"]["disputados"] = sum(x["disputado"] for x in prueba)
    stats["entrenamiento"]["final"] = len(ent)
    stats["max_coseno_train_vs_prueba"] = float(np.max(contam[contam < UMBRAL_CONTAM])) if len(ent) else None

    dev, test = estratificar(prueba, 0.35, semilla=0)
    for nombre, conj in (("dev", dev), ("test", test), ("train", ent), ("legado", legado)):
        guardar(conj, DATOS / f"{nombre}.json")
        por = {}
        for x in conj:
            por[x["verdadera"]] = por.get(x["verdadera"], 0) + 1
        stats[nombre] = {"n": len(conj), "por_etiqueta": dict(sorted(por.items()))}
    guardar(stats, DATOS / "preparacion.json")
    print(json.dumps({k: (v["n"] if "n" in v else v) for k, v in stats.items()
                      if isinstance(v, dict)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
