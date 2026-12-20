"""Cascadas sin volver a correr modelos: cada etapa decide si su confianza ≥ umbral; si no, pasa a la siguiente.

Lee las predicciones guardadas (resultados/<conjunto>/<nombre>.json) de cada etapa, elige umbrales en dev
y los aplica a test/legado. Reporta la curva cobertura–precisión (qué fracción decide cada etapa y con
qué exactitud) y la tasa de escalamiento a Haiku.

    python cascada.py --etapas emb_logistica nemotron_mejor haiku_contrastiva --tope-haiku 0.05 0.10 0.20
"""
import argparse
import itertools
import json

import numpy as np

from comun import RESULTADOS, guardar, ic_bootstrap, recall

FDA = "fuera_de_alcance"


def cargar_preds(conjunto, nombre):
    return json.load(open(RESULTADOS / conjunto / f"{nombre}.json"))["predicciones"]


def simular(etapas, umbrales, ids):
    """etapas: lista de dicts id→pred; umbrales: uno menos que etapas. Devuelve id→(p, y, etapa, seg)."""
    out = {}
    for i in ids:
        seg = 0.0
        for j, preds in enumerate(etapas):
            r = preds[i]
            seg += r["seg"]
            if j == len(etapas) - 1 or r["conf"] >= umbrales[j]:
                out[i] = (r["p"], r["y"], j, seg)
                break
    return out


def medir(sim, n_etapas):
    ac = [p == y for p, y, _, _ in sim.values()]
    y = [v[1] for v in sim.values()]
    p = [v[0] for v in sim.values()]
    reparto = [sum(1 for v in sim.values() if v[2] == j) / len(sim) for j in range(n_etapas)]
    return {"exactitud": float(np.mean(ac)), "recall_fda": recall(y, p, FDA),
            "reparto": reparto, "seg_medio": float(np.mean([v[3] for v in sim.values()]))}


def rejilla(preds, n=25):
    c = np.array([r["conf"] for r in preds.values()])
    return sorted(set([0.0, 1.01] + list(np.quantile(c, np.linspace(0, 1, n)))))


def elegir(dev_etapas, ids, tope_ultima):
    """Máxima exactitud en dev con la fracción que llega a la última etapa ≤ tope."""
    grids = [rejilla(e) for e in dev_etapas[:-1]]
    mejor = None
    curva = []
    for u in itertools.product(*grids):
        m = medir(simular(dev_etapas, u, ids), len(dev_etapas))
        curva.append({"umbrales": [float(x) for x in u], **m})
        if m["reparto"][-1] <= tope_ultima + 1e-9:
            clave = (m["exactitud"], m["recall_fda"] or 0, -m["seg_medio"])
            if mejor is None or clave > mejor[0]:
                mejor = (clave, [float(x) for x in u], m)
    return mejor, curva


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--etapas", nargs="+", required=True)
    ap.add_argument("--tope-ultima", nargs="+", type=float, default=[0.0, 0.05, 0.10, 0.20, 1.0])
    ap.add_argument("--conjuntos", nargs="+", default=["test", "legado"])
    ap.add_argument("--nombre", required=True)
    args = ap.parse_args()
    dev = [cargar_preds("dev", e) for e in args.etapas]
    ids_dev = sorted(set.intersection(*[set(d) for d in dev]))
    informe = {"etapas": args.etapas, "n_dev": len(ids_dev), "puntos": []}
    curva_guardada = None
    for tope in args.tope_ultima:
        mejor, curva = elegir(dev, ids_dev, tope)
        curva_guardada = curva_guardada or curva
        if mejor is None:
            continue
        _, u, m_dev = mejor
        punto = {"tope_ultima": tope, "umbrales": u, "dev": m_dev}
        for conj in args.conjuntos:
            try:
                etapas = [cargar_preds(conj, e) for e in args.etapas]
            except FileNotFoundError:
                continue
            ids = sorted(set.intersection(*[set(d) for d in etapas]))
            sim = simular(etapas, u, ids)
            m = medir(sim, len(etapas))
            _, lo, hi = ic_bootstrap([int(p == y) for p, y, _, _ in sim.values()])
            m["ic95"] = [lo, hi]
            m["n"] = len(ids)
            m["predicciones"] = {i: {"p": v[0], "y": v[1], "etapa": v[2], "seg": v[3]} for i, v in sim.items()}
            punto[conj] = m
        informe["puntos"].append(punto)
        print(f"tope {tope:.2f} u={['%.3f' % x for x in u]} dev {m_dev['exactitud']:.3f} reparto "
              f"{['%.2f' % r for r in m_dev['reparto']]} "
              + " ".join(f"{c} {punto[c]['exactitud']:.3f}" for c in args.conjuntos if c in punto), flush=True)
    informe["curva_dev"] = curva_guardada
    guardar(informe, RESULTADOS / f"cascada_{args.nombre}.json")


if __name__ == "__main__":
    main()
