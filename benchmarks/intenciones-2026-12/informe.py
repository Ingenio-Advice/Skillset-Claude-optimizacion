"""Informe final del banco de intenciones: tabla de ablación con IC 95 %, McNemar pareado, recall por
etiqueta frente a la base, latencia, memoria, tokens y gráficos SVG hechos a mano (sin matplotlib).

Lee todo lo que dejaron los demás scripts en resultados/ y no corre ningún modelo:

    python informe.py            # escribe informe.json, resultados/tabla.md y graficos/*.svg

Las métricas se recalculan aquí desde las predicciones guardadas, igual para todas las variantes.
"""
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from comun import AQUI, RESULTADOS, definiciones, guardar, ic_bootstrap, ic_bootstrap_metrica, macro_f1, mcnemar, recall

FDA = "fuera_de_alcance"
GRAF = AQUI / "graficos"
AZUL, NARANJA, GRIS, TEXTO, TEXTO2 = "#257de0", "#f47230", "#9c9c9c", "#191919", "#666666"

NOMBRES = {
    "base": "Nemotron, prompt original (base)",
    "contrastiva": "+ definiciones contrastivas",
    "mejor_prompt": "Mejor prompt elegido en dev",
    "emb_knn": "Embeddings + kNN (sin LLM)",
    "emb_centroide": "Embeddings + centroide (sin LLM)",
    "emb_logistica": "Embeddings + regresión logística (sin LLM)",
    "lora_knn": "LoRA + kNN en el prompt",
    "lora_cache": "LoRA + caché KV del system prompt",
    "lora_corto": "LoRA con prompt corto (sin definiciones, 1 época)",
    "ollama_base": "Nemotron por Ollama (producción), prompt original",
    "ollama_mejor": "Nemotron por Ollama (producción), mejor prompt",
    "haiku_contrastiva": "Haiku 5.5 por API, definiciones contrastivas",
}


def nombre_largo(n):
    if n in NOMBRES:
        return NOMBRES[n]
    if n.startswith("knn"):
        k = n[3:].split("_")[0]
        return f"+ kNN few-shot k={k}" + (" balanceado (2 por etiqueta)" if "bal" in n else "")
    if n.startswith("lora_s"):
        return f"LoRA (semilla {n[6:]})"
    if n.startswith("cascada:"):
        return "Cascada " + n.split(":", 1)[1]
    return n


def cargar_variantes(conjunto):
    out = {}
    carpeta = RESULTADOS / conjunto
    if not carpeta.exists():
        return out
    for f in sorted(carpeta.glob("*.json")):
        if f.stem == "humo" or "_it" in f.stem:
            continue
        d = json.load(open(f))
        if "predicciones" in d:
            out[f.stem] = {"predicciones": d["predicciones"], "resumen": d.get("resumen", {})}
    return out


def cargar_cascadas(conjunto):
    out = {}
    for f in sorted(RESULTADOS.glob("cascada_*.json")):
        d = json.load(open(f))
        vistos = set()
        for pt in d["puntos"]:
            # dev solo guarda el resumen (ahí se eligen los umbrales); topes con los mismos umbrales se repiten
            if conjunto not in pt or "predicciones" not in pt[conjunto] or tuple(pt["umbrales"]) in vistos:
                continue
            vistos.add(tuple(pt["umbrales"]))
            tope = pt["tope_ultima"]
            n = f"cascada:{f.stem[8:]}@{int(round(tope * 100))}%"
            out[n] = {"predicciones": pt[conjunto]["predicciones"], "resumen": {},
                      "etapas": d["etapas"], "reparto": pt[conjunto]["reparto"],
                      "umbrales": pt["umbrales"], "reparto_dev": pt["dev"]["reparto"]}
    return out


def metricas(preds, etiquetas, seg_fijo=None):
    ids = sorted(preds)
    y = [preds[i]["y"] for i in ids]
    p = [preds[i]["p"] for i in ids]
    ac = [int(a == b) for a, b in zip(y, p)]
    _, lo, hi = ic_bootstrap(ac)
    r_fda = recall(y, p, FDA)
    ic_fda = None
    if r_fda is not None:
        _, flo, fhi = ic_bootstrap_metrica(y, p, lambda yy, pp: recall(yy, pp, FDA) or 0.0)
        ic_fda = [round(flo, 4), round(fhi, 4)]
    segs = [preds[i].get("seg") for i in ids if preds[i].get("seg") is not None]
    toks = [preds[i].get("prompt_tokens") for i in ids if preds[i].get("prompt_tokens")]
    seg = seg_fijo if seg_fijo is not None else (float(np.mean(segs)) if segs else None)
    return {"n": len(ac), "aciertos": sum(ac), "exactitud": round(sum(ac) / len(ac), 4),
            "ic95": [round(lo, 4), round(hi, 4)], "macro_f1": round(macro_f1(y, p, etiquetas), 4),
            "recall_fda": None if r_fda is None else round(r_fda, 4), "ic95_recall_fda": ic_fda,
            "seg_por_texto": None if seg is None else round(seg, 3),
            "seg_p95": round(float(np.percentile(segs, 95)), 3) if segs and seg_fijo is None else None,
            "prompt_tokens_medio": round(float(np.mean(toks)), 1) if toks else None,
            "por_etiqueta": {e: round(recall(y, p, e), 3) for e in etiquetas if e in y}}


def pareado(pa, pb):
    ids = sorted(set(pa) & set(pb))
    a = [int(pa[i]["p"] == pa[i]["y"]) for i in ids]
    b = [int(pb[i]["p"] == pb[i]["y"]) for i in ids]
    b01, b10, p = mcnemar(a, b)
    return {"n": len(ids), "solo_a_acierta": b10, "solo_b_acierta": b01, "p": round(p, 4),
            "diferencia": round((sum(b) - sum(a)) / len(ids), 4)}


def tokens_por_etapa():
    tot = defaultdict(lambda: {"llamadas": 0, "prompt": 0, "salida": 0})
    ruta = RESULTADOS / "tokens.jsonl"
    if not ruta.exists():
        return {}
    for linea in open(ruta):
        try:
            e = json.loads(linea)
        except json.JSONDecodeError:
            continue
        k = f'{e.get("modelo", "?")} | {e.get("etapa", "?")}'
        tot[k]["llamadas"] += 1
        tot[k]["prompt"] += int(e.get("prompt_tokens") or e.get("prompt_eval_count") or 0)
        tot[k]["salida"] += int(e.get("gen_tokens") or e.get("eval_count") or 0)
    return dict(sorted(tot.items()))


def curva_cobertura(preds):
    """Ordena por confianza: con cobertura c (fracción que el modelo decide), ¿qué exactitud tiene?"""
    v = sorted(preds.values(), key=lambda r: -float(r.get("conf", 1.0)))
    ac = np.array([int(r["p"] == r["y"]) for r in v])
    pts = []
    for c in np.linspace(0.5, 1.0, 11):
        m = max(1, int(round(c * len(ac))))
        pts.append((round(float(c), 3), round(float(ac[:m].mean()), 4)))
    return pts


# ---------------------------------------------------------------- SVG a mano

def _esc(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def svg_barras_ic(filas, titulo, ruta, meta=0.95):
    """Barras horizontales de exactitud en test con su IC 95 % y la meta como línea de referencia."""
    alto_fila, izq, ancho_plot = 26, 330, 380
    alto = 60 + alto_fila * len(filas) + 40
    x0, x1 = 0.70, 1.0
    X = lambda v: izq + (max(x0, min(x1, v)) - x0) / (x1 - x0) * ancho_plot  # noqa: E731
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{izq + ancho_plot + 90}" height="{alto}" '
         f'font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" font-size="12">',
         f'<rect width="100%" height="100%" fill="#ffffff"/>',
         f'<text x="16" y="24" font-size="14" font-weight="600" fill="{TEXTO}">{_esc(titulo)}</text>']
    for v in np.arange(x0, x1 + 1e-9, 0.05):
        s.append(f'<line x1="{X(v):.1f}" y1="40" x2="{X(v):.1f}" y2="{alto - 34}" stroke="#efefef"/>')
        s.append(f'<text x="{X(v):.1f}" y="{alto - 18}" text-anchor="middle" fill="{TEXTO2}">{v:.0%}</text>')
    s.append(f'<line x1="{X(meta):.1f}" y1="40" x2="{X(meta):.1f}" y2="{alto - 34}" stroke="{TEXTO2}" '
             f'stroke-dasharray="4 3"/><text x="{X(meta) + 4:.1f}" y="50" fill="{TEXTO2}">meta {meta:.0%}</text>')
    for k, f in enumerate(filas):
        y = 60 + k * alto_fila
        color = NARANJA if f.get("destacar") else AZUL
        s.append(f'<text x="{izq - 8}" y="{y + 13}" text-anchor="end" fill="{TEXTO}">{_esc(f["etiqueta"])}</text>')
        s.append(f'<rect x="{izq}" y="{y + 4}" width="{max(0, X(f["valor"]) - izq):.1f}" height="12" rx="4" fill="{color}"/>')
        lo, hi = f["ic"]
        s.append(f'<line x1="{X(lo):.1f}" y1="{y + 10}" x2="{X(hi):.1f}" y2="{y + 10}" stroke="{TEXTO}" stroke-width="1.5"/>')
        for xx in (lo, hi):
            s.append(f'<line x1="{X(xx):.1f}" y1="{y + 5}" x2="{X(xx):.1f}" y2="{y + 15}" stroke="{TEXTO}" stroke-width="1.5"/>')
        s.append(f'<text x="{X(hi) + 6:.1f}" y="{y + 14}" fill="{TEXTO}">{f["valor"]:.1%}</text>')
    s.append("</svg>")
    ruta.write_text("\n".join(s))


def svg_lineas(series, titulo, ruta, xlab, ylab, xr, yr, puntos=None, meta=None, meta_txt="meta", ny=5, nx=5, meta_izq=False):
    """Líneas (máx. 4 series, con nombre al final) y puntos sueltos opcionales; un solo eje y."""
    W, H, L, R, T, B = 720, 380, 60, 190, 40, 50
    X = lambda v: L + (v - xr[0]) / (xr[1] - xr[0]) * (W - L - R)  # noqa: E731
    Y = lambda v: H - B - (min(max(v, yr[0]), yr[1]) - yr[0]) / (yr[1] - yr[0]) * (H - T - B)  # noqa: E731
    colores = [AZUL, NARANJA, "#00b894", "#6a4ce2"]
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
         f'font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" font-size="12">',
         '<rect width="100%" height="100%" fill="#ffffff"/>',
         f'<text x="16" y="24" font-size="14" font-weight="600" fill="{TEXTO}">{_esc(titulo)}</text>']
    for v in np.linspace(yr[0], yr[1], ny):
        s.append(f'<line x1="{L}" y1="{Y(v):.1f}" x2="{W - R}" y2="{Y(v):.1f}" stroke="#efefef"/>'
                 f'<text x="{L - 6}" y="{Y(v) + 4:.1f}" text-anchor="end" fill="{TEXTO2}">{v:.0%}</text>')
    for v in np.linspace(xr[0], xr[1], nx):
        etiqueta = f"{v:.0%}" if xr[1] <= 1.0 else f"{v:.0f}"
        s.append(f'<text x="{X(v):.1f}" y="{H - B + 18}" text-anchor="middle" fill="{TEXTO2}">{etiqueta}</text>')
    s.append(f'<text x="{(L + W - R) / 2:.0f}" y="{H - 10}" text-anchor="middle" fill="{TEXTO2}">{_esc(xlab)}</text>')
    s.append(f'<text x="14" y="{(T + H - B) / 2:.0f}" transform="rotate(-90 14 {(T + H - B) / 2:.0f})" '
             f'text-anchor="middle" fill="{TEXTO2}">{_esc(ylab)}</text>')
    if meta is not None:
        s.append(f'<line x1="{L}" y1="{Y(meta):.1f}" x2="{W - R}" y2="{Y(meta):.1f}" stroke="{TEXTO2}" '
                 f'stroke-dasharray="4 3"/><text x="{L + 6 if meta_izq else W - R - 6}" y="{Y(meta) + (-5 if meta_izq else 15):.1f}" '
                 f'text-anchor="{'start' if meta_izq else 'end'}" fill="{TEXTO2}">{_esc(meta_txt)} {meta:.1%}</text>')
    usados = []
    for k, (nombre, pts) in enumerate(series[:4]):
        if not pts:
            continue
        c = colores[k]
        d = " ".join(f"{'M' if j == 0 else 'L'}{X(a):.1f},{Y(b):.1f}" for j, (a, b) in enumerate(pts))
        s.append(f'<path d="{d}" fill="none" stroke="{c}" stroke-width="2"/>')
        for a, b in pts:
            s.append(f'<circle cx="{X(a):.1f}" cy="{Y(b):.1f}" r="4" fill="{c}" stroke="#ffffff" stroke-width="2"/>')
        ya, xa = Y(pts[-1][1]) + 4, X(pts[-1][0])
        while any(abs(ya - u) < 14 and abs(xa - x0) < 120 for x0, u in usados):
            ya += 14
        usados.append((xa, ya))
        s.append(f'<text x="{X(pts[-1][0]) + 8:.1f}" y="{ya:.1f}" fill="{TEXTO}">{_esc(nombre)}</text>')
    for nombre, a, b in (puntos or []):
        s.append(f'<circle cx="{X(a):.1f}" cy="{Y(b):.1f}" r="5" fill="{TEXTO}" stroke="#ffffff" stroke-width="2"/>'
                 f'<text x="{X(a) + 8:.1f}" y="{Y(b) - 6:.1f}" fill="{TEXTO}">{_esc(nombre)}</text>')
    s.append("</svg>")
    ruta.write_text("\n".join(s))


# ---------------------------------------------------------------- principal

def main():
    etiquetas = list(definiciones())
    lat_embed = None
    if (RESULTADOS / "latencia_embed.json").exists():
        lat_embed = json.load(open(RESULTADOS / "latencia_embed.json")).get("seg_medio")
    informe = {"conjuntos": {}, "metas": {"exactitud": 0.95, "recall_fda": 0.90, "seg_por_texto": 1.0}}
    for conj in ("dev", "test", "legado"):
        variantes = {**cargar_variantes(conj), **cargar_cascadas(conj)}
        filas = {}
        for n, v in variantes.items():
            seg_fijo = lat_embed if n.startswith("emb_") and lat_embed else None
            m = metricas(v["predicciones"], etiquetas, seg_fijo)
            m["descripcion"] = nombre_largo(n)
            m["memoria_pico_gb"] = v["resumen"].get("memoria_pico_gb")
            for k in ("etapas", "reparto", "umbrales", "reparto_dev"):
                if k in v:
                    m[k] = v[k]
            if "reparto" in v:
                m["tasa_escalamiento"] = round(v["reparto"][-1], 4)
            filas[n] = m
        if "base" in variantes:
            base = variantes["base"]["predicciones"]
            for n, v in variantes.items():
                if n != "base":
                    filas[n]["vs_base"] = pareado(base, v["predicciones"])
                    peores = {e: round(r - filas["base"]["por_etiqueta"][e], 3)
                              for e, r in filas[n]["por_etiqueta"].items()
                              if e in filas["base"]["por_etiqueta"] and r < filas["base"]["por_etiqueta"][e] - 1e-9}
                    filas[n]["etiquetas_peores_que_base"] = peores
        if filas:
            orden = sorted(filas, key=lambda n: -filas[n]["exactitud"])
            mejor = orden[0]
            for n in orden[1:]:
                filas[n]["vs_mejor"] = pareado(variantes[mejor]["predicciones"], variantes[n]["predicciones"])
            informe["conjuntos"][conj] = {"mejor": mejor, "variantes": {n: filas[n] for n in orden}}

    # LoRA: curvas y resumen
    lora = {}
    for f in sorted((RESULTADOS / "lora").glob("*.json")) if (RESULTADOS / "lora").exists() else []:
        d = json.load(open(f))
        lora[f.stem] = {k: d.get(k) for k in ("config", "n_train", "iters", "seg_entrenamiento",
                                               "memoria_pico_entreno_gb", "curva", "mejor")}
    informe["lora"] = lora
    informe["latencia_embed"] = json.load(open(RESULTADOS / "latencia_embed.json")) \
        if (RESULTADOS / "latencia_embed.json").exists() else None
    informe["tokens"] = tokens_por_etapa()
    if (RESULTADOS / "seleccion.json").exists():
        informe["seleccion_en_dev"] = json.load(open(RESULTADOS / "seleccion.json"))

    # Metas en test
    t = informe["conjuntos"].get("test", {}).get("variantes", {})
    cumple = {}
    for n, m in t.items():
        cumple[n] = {"exactitud_95": m["exactitud"] >= 0.95, "ic_inferior_95": m["ic95"][0] >= 0.95,
                     "recall_fda_90": (m["recall_fda"] or 0) >= 0.90,
                     "ninguna_etiqueta_peor": not m.get("etiquetas_peores_que_base"),
                     "latencia_1s": m["seg_por_texto"] is not None and m["seg_por_texto"] <= 1.0}
    informe["metas_test"] = cumple
    guardar(informe, AQUI / "informe.json")

    # Tabla markdown
    lineas = ["| Variante | Exactitud test [IC 95 %] | Recall fuera de alcance | Macro-F1 | Δ vs base (McNemar p) "
              "| Escala a Haiku | s/mensaje | Tokens prompt | Memoria GB | Legado (120) |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    leg = informe["conjuntos"].get("legado", {}).get("variantes", {})
    for n, m in t.items():
        vb = m.get("vs_base")
        dl = f'{vb["diferencia"]:+.1%} (p={vb["p"]:.3f})' if vb else "—"
        rf = "—" if m["recall_fda"] is None else f'{m["recall_fda"]:.1%}'
        esc = "—" if m.get("tasa_escalamiento") is None else f'{m["tasa_escalamiento"]:.1%}'
        sg = "—" if m["seg_por_texto"] is None else f'{m["seg_por_texto"]:.2f}'
        tk = "—" if m["prompt_tokens_medio"] is None else f'{m["prompt_tokens_medio"]:.0f}'
        mem = "—" if not m.get("memoria_pico_gb") else f'{m["memoria_pico_gb"]:.1f}'
        lg = f'{leg[n]["exactitud"]:.1%}' if n in leg else "—"
        lineas.append(f'| {m["descripcion"]} (`{n}`) | {m["exactitud"]:.1%} [{m["ic95"][0]:.1%}–{m["ic95"][1]:.1%}] '
                      f'| {rf} | {m["macro_f1"]:.3f} | {dl} | {esc} | {sg} | {tk} | {mem} | {lg} |')
    (RESULTADOS / "tabla.md").write_text("\n".join(lineas) + "\n")

    # Gráficos
    GRAF.mkdir(exist_ok=True)
    if t:
        mejor_t = informe["conjuntos"]["test"]["mejor"]
        filas = [{"etiqueta": n if len(n) < 42 else n[:40] + "…", "valor": m["exactitud"], "ic": m["ic95"],
                  "destacar": n in ("base", mejor_t)} for n, m in t.items()]
        svg_barras_ic(filas, "Exactitud en test (645 mensajes) con IC 95 %", GRAF / "exactitud_test.svg")
        series = []
        vt = {**cargar_variantes("test"), **cargar_cascadas("test")}
        for n in ("base", "ollama_mejor", "emb_logistica", "lora_s0"):
            if n in vt:
                series.append((n, curva_cobertura(vt[n]["predicciones"])))
        svg_lineas(series, "Cobertura vs. precisión en test: el modelo decide solo lo que más confía",
                   GRAF / "cobertura_precision.svg", "Cobertura (fracción que decide el modelo local)",
                   "Exactitud de lo decidido", (0.5, 1.0), (0.85, 1.0), meta=0.95, ny=6, nx=6, meta_izq=True)
    if lora:
        series = []
        for n, d in sorted(lora.items(), key=lambda kv: kv[0])[:4]:
            pts = [(c["iter"], c["exactitud_dev"]) for c in (d.get("curva") or []) if c.get("exactitud_dev") is not None]
            if pts and max(b for _, b in pts) < 0.80:
                n += " (diverge, <80 %)"
            series.append((n, pts))
        it_max = max([p[0] for _, pts in series for p in pts] or [1])
        base_dev = informe["conjuntos"].get("dev", {}).get("variantes", {}).get("base", {}).get("exactitud")
        svg_lineas(series, "LoRA: exactitud en dev por iteración (tasa de aprendizaje)", GRAF / "lora_curvas.svg",
                   "Iteración", "Exactitud en dev", (0, it_max), (0.80, 1.0), meta=base_dev, meta_txt="base sin LoRA")
    print((RESULTADOS / "tabla.md").read_text())


if __name__ == "__main__":
    main()
