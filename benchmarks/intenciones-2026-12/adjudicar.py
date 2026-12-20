"""Jueces ciegos: re-etiquetan cada mensaje generado sin ver la etiqueta pedida.

Sirven para limpiar el ruido de etiqueta de los datos sintéticos (Generate-then-Refine):
  - prueba: juzgan gpt-oss:20b (otro prompt, razonamiento medio) y qwen3:14b. preparar.py descarta
    un caso solo si LOS DOS jueces coinciden en una etiqueta distinta de la pedida.
  - entrenamiento: juzga solo qwen3:14b (el mismo generador) para que gpt-oss no toque el
    entrenamiento; se descarta si no coincide.
Los lotes de 10 mezclan etiquetas al azar para que el juez no infiera la etiqueta del lote.
"""
import argparse
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from comun import DATOS, chat, definiciones, descargar, guardar
from generar import contexto_negocio


def aplanar(rol):
    crudo = json.load(open(DATOS / f"crudo_{rol}.json"))
    items = []
    for l in crudo["lotes"].values():
        for i, m in enumerate(l["mensajes"]):
            items.append({"id": f"{rol[0]}{l['lote']}-{i}", "texto": m, "verdadera": l["etiqueta"],
                          "estilo": l["estilo"], "persona": l["persona"], "tema": l["tema"],
                          "origen": crudo["modelo"]})
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rol", choices=["prueba", "entrenamiento"], required=True)
    ap.add_argument("--modelo", required=True)
    ap.add_argument("--hilos", type=int, default=3)
    ap.add_argument("--lote", type=int, default=10)
    args = ap.parse_args()
    defs = definiciones()
    etiquetas = list(defs)
    items = aplanar(args.rol)
    ruta = DATOS / f"juicio_{args.rol}_{args.modelo.split(':')[0]}.json"
    hechos = json.load(open(ruta)) if ruta.exists() else {}
    pend = [x for x in items if x["id"] not in hechos]
    random.Random(1).shuffle(pend)
    grupos = [pend[i:i + args.lote] for i in range(0, len(pend), args.lote)]
    think = "medium" if args.modelo.startswith("gpt-oss") else False
    print(f"{args.modelo} juzga {len(pend)} mensajes de {args.rol} en {len(grupos)} lotes", flush=True)

    def uno(g):
        n = len(g)
        esquema = {"type": "object", "properties": {"etiquetas": {
            "type": "array", "minItems": n, "maxItems": n, "items": {"type": "string", "enum": etiquetas}}},
            "required": ["etiquetas"]}
        lista = "\n".join(f"{i + 1}. {json.dumps(x['texto'], ensure_ascii=False)}" for i, x in enumerate(g))
        p = (contexto_negocio(defs) + "\n\nEres un anotador experto y estricto. Para cada mensaje, "
             "escoge la intención PRINCIPAL según las definiciones (si un mensaje solo saluda pero "
             "también pide algo, la intención es lo que pide; si no es sobre NATIVO, es "
             f"fuera_de_alcance).\n\nMENSAJES:\n{lista}\n\n"
             f'Responde solo JSON {{"etiquetas": [...]}} con {n} etiquetas en el mismo orden.')
        for intento in range(3):
            try:
                txt = chat(args.modelo, [{"role": "user", "content": p}], formato=esquema, think=think,
                           opciones={"temperature": 0, "seed": intento, "num_ctx": 8192},
                           etapa=f"juez-{args.rol}")
                es = json.loads(txt)["etiquetas"]
                if len(es) == n and all(e in defs for e in es):
                    return g, es
            except Exception as ex:  # noqa: BLE001
                print(f"  intento {intento}: {ex}", file=sys.stderr, flush=True)
        return g, [None] * n

    with ThreadPoolExecutor(args.hilos) as pool:
        futs = [pool.submit(uno, g) for g in grupos]
        for k, f in enumerate(as_completed(futs), 1):
            g, es = f.result()
            for x, e in zip(g, es):
                if e is not None:
                    hechos[x["id"]] = e
            if k % 10 == 0 or k == len(grupos):
                guardar(hechos, ruta)
                print(f"  {k}/{len(grupos)}", flush=True)
    guardar(hechos, ruta)
    descargar(args.modelo)
    acuerdo = sum(hechos.get(x["id"]) == x["verdadera"] for x in items) / max(1, len(items))
    print(f"listo: acuerdo con la etiqueta pedida {acuerdo:.1%}", flush=True)


if __name__ == "__main__":
    main()
