"""Selección determinista en dev (nunca en test) de lo que pasa a la fase 2.

    python seleccionar.py            # escribe resultados/seleccion.json e imprime las variables para zsh

Criterio en todo: mayor exactitud en dev; desempata el recall de fuera_de_alcance y luego la latencia.
- prompt: entre base, contrastiva y las variantes kNN (k ∈ {4, 8, 16}, con y sin 2 por etiqueta).
- lr de LoRA: entre los lr*_s0 (cada uno en su mejor checkpoint por parada temprana).
"""
import json

from comun import RESULTADOS, guardar


def clave(r):
    return (r["exactitud"], r["recall_fda"] or 0, -r["seg_por_texto"])


def main():
    prompts = {}
    for n in ["base", "contrastiva"] + [f"knn{k}{s}" for k in (4, 8, 16) for s in ("", "_bal2")]:
        f = RESULTADOS / "dev" / f"{n}.json"
        if f.exists():
            prompts[n] = json.load(open(f))["resumen"]
    mejor_prompt = max(prompts, key=lambda n: clave(prompts[n]))
    v = prompts[mejor_prompt]["variante"]

    loras = {}
    for f in sorted((RESULTADOS / "lora").glob("lr*_s0.json")):
        loras[f.stem] = json.load(open(f))
    mejor_lora = max(loras, key=lambda n: (loras[n]["mejor"]["exactitud_dev"],
                                            loras[n]["mejor"]["recall_fda_dev"] or 0)) if loras else None
    sel = {
        "prompt": {"nombre": mejor_prompt, "defs": v["defs"], "k": v["k"], "por_etiqueta": v["por_etiqueta"],
                   "dev": {k: prompts[mejor_prompt][k] for k in ("exactitud", "ic95", "recall_fda")}},
        "candidatos_prompt": {n: {"exactitud": r["exactitud"], "recall_fda": r["recall_fda"],
                                  "seg_por_texto": r["seg_por_texto"]} for n, r in prompts.items()},
        "lora": None if not mejor_lora else {
            "nombre": mejor_lora, "lr": loras[mejor_lora]["config"]["lr"],
            "iter": loras[mejor_lora]["mejor"]["iter"], "dev": loras[mejor_lora]["mejor"]},
        "candidatos_lora": {n: d["mejor"] for n, d in loras.items()},
    }
    guardar(sel, RESULTADOS / "seleccion.json")
    p = sel["prompt"]
    print(f"PROMPT={p['nombre']} DEFS={p['defs']} K={p['k']} POR={p['por_etiqueta']} "
          f"LR={sel['lora']['lr'] if sel['lora'] else ''} LORA={mejor_lora or ''}")


if __name__ == "__main__":
    main()
