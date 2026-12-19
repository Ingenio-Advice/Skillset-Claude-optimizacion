"""Compara los clientes inventados por cada modelo. Uso: python comparar.py <dir_nati> <dir_bench> <nati.joblib> <modelo1> <modelo2>

Por modelo: variedad (duplicados, pares de palabras distintos, parecido con el vecino más cercano), novedad frente a
las frases con que se entrenó Nati, cómo le va a Nati con esos clientes, fidelidad según los dos jueces y velocidad.
"""
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

NATI, BENCH, JOBLIB = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
MODELOS = sys.argv[4:]
sys.path.insert(0, NATI)
from comun import normalizar  # noqa: E402
from responder import Respondedor  # noqa: E402


def carpeta(m):
    return BENCH / m.replace(":", "_")


def leer(p):
    return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]


entreno = [f["texto"] for f in leer(Path(NATI) / "datos/piloto/limpias.jsonl")]
resp = Respondedor(JOBLIB)
sets = {m: [f for f in leer(carpeta(m) / "mensajes.jsonl") if "error" not in f] for m in MODELOS}
vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), min_df=1).fit(
    entreno + [f["texto"] for fs in sets.values() for f in fs])
E = vec.transform(entreno)

out = {}
for m, fs in sets.items():
    textos = [f["texto"] for f in fs]
    norm = [normalizar(t) for t in textos]
    X = vec.transform(textos)
    S = cosine_similarity(X)
    np.fill_diagonal(S, 0)
    bigr = [tuple(t.split()[i:i + 2]) for t in norm for i in range(max(len(t.split()) - 1, 0))]
    nov = cosine_similarity(X, E).max(axis=1)
    pred = [resp.responder(t) for t in textos]
    ok = [p["intencion"] == f["verdadera"] for p, f in zip(pred, fs)]
    cub = [p["intencion"] is not None for p in pred]
    jue = {}
    for j in MODELOS:
        p = carpeta(m) / f"juez_{j.replace(':', '_')}.jsonl"
        if p.exists():
            r = [x for x in leer(p) if "error" not in x]
            jue[j] = round(sum(x["coincide"] for x in r) / max(len(r), 1), 3)
    tok = [x for x in leer(carpeta(m) / "registro_tokens.jsonl") if x.get("etapa") == "benchmark"]
    out[m] = {
        "mensajes": len(fs),
        "palabras_promedio": round(float(np.mean([len(t.split()) for t in textos])), 1),
        "duplicados_exactos_%": round(100 * (1 - len(set(norm)) / len(norm)), 1),
        "pares_de_palabras_distintos_%": round(100 * len(set(bigr)) / max(len(bigr), 1), 1),
        "parecido_con_su_vecino_mas_cercano": round(float(S.max(axis=1).mean()), 3),
        "parecido_con_frases_de_entreno": round(float(nov.mean()), 3),
        "mensajes_nuevos_frente_al_entreno_%": round(100 * float((nov < 0.5).mean()), 1),
        "nati_acierto_%": round(100 * float(np.mean(ok)), 1),
        "nati_cobertura_%": round(100 * float(np.mean(cub)), 1),
        "nati_acierto_en_lo_que_contesta_%": round(100 * sum(o for o, c in zip(ok, cub) if c) / max(sum(cub), 1), 1),
        "fiel_a_la_intencion_segun_juez": jue,
        "segundos_por_mensaje": round(float(np.mean([f["segundos"] for f in fs])), 2),
        "tokens_salida_por_segundo": round(sum(x["eval_count"] for x in tok) / max(sum(x["segundos"] for x in tok), 1e-9), 1),
    }
(BENCH / "resultado.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))
