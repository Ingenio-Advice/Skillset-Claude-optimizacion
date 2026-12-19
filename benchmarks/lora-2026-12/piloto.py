"""Piloto LoRA (Etapa 4 de la mezcla de modelos): ¿un Nemotron ajustado con ejemplos verificados
clasifica lo bastante bien para que esas tareas no suban a Haiku?

Corre en el Mac (GPU, MLX) con el venv aislado ~/.local/share/venvs/lora-mlx:

    ~/.local/share/venvs/lora-mlx/bin/python benchmarks/lora-2026-12/piloto.py

Método (mismo conjunto y mismo prompt que la Etapa 3, benchmarks/memoria-ejemplos-2026-12):
  - 120 casos de clasificación de intención (21 etiquetas) del torneo de modelos.
  - Validación cruzada estratificada de 5 pliegues: se entrena con 96 y se mide con los 24 restantes,
    de modo que cada caso se mide una vez sin haberse visto en el entrenamiento.
  - Curva de aprendizaje: en cada pliegue se entrena con 24, 48 y 96 ejemplos (subconjuntos anidados).
  - Línea base: el mismo modelo sin adaptador, mismo prompt, mismo motor (MLX), sobre los 120.
  - Decodificación restringida a las etiquetas válidas (equivale al «enum» que Ollama impone en el
    servidor MCP), así que nunca hay salidas inválidas: lo que se mide es solo si acierta.
  - LoRA rango 8 en 16 capas, lr 1e-4, 4 épocas, lote 1 con acumulación de 4 y gradient checkpointing.
  - Criterio para ganar: adaptador con 96 ejemplos ≥ 95 % (≥ 114/120) y no peor que la base en
    ningún pliegue. Con n = 120 el ruido es de unos ±6 puntos.

Los datos de entrenamiento y los adaptadores quedan fuera de git (~/.local/share/modelos-mlx/lora-piloto).
"""
import argparse
import json
import math
import random
import subprocess
import sys
import time
from pathlib import Path

import mlx.core as mx
from mlx_lm import load
from mlx_lm.models.cache import make_prompt_cache

AQUI = Path(__file__).resolve().parent
RAIZ_PRINCIPAL = Path("/Users/jj/Developer/skills-optimizacion")
TAREAS = RAIZ_PRINCIPAL / "benchmarks/torneo-modelos-2026-12/tareas"
MODELOS = Path.home() / ".local/share/modelos-mlx"
VENV = Path.home() / ".local/share/venvs/lora-mlx/bin"


# ------------------------------------------------------------------ prompt (idéntico al servidor MCP)
def prompts(tareas):
    intenciones = json.load(open(tareas / "intenciones.json"))
    etiquetas = list(intenciones)
    instruccion = ("Son mensajes de WhatsApp a Nati, la asistente de los minimercados NATIVO; la "
                   "etiqueta es la intención principal. Definiciones:\n"
                   + "\n".join(f"- {k}: {v}" for k, v in intenciones.items()))
    lista = ", ".join(etiquetas)
    sistema = ("Clasificas textos en español. Responde solo JSON {\"etiqueta\": ...} con exactamente "
               f"una de estas etiquetas: {lista}. {instruccion}")
    return etiquetas, sistema


def pregunta(texto):
    return f"TEXTO:\n{texto}\n\n¿Cuál es la etiqueta?"


def respuesta(etiqueta):
    return json.dumps({"etiqueta": etiqueta}, ensure_ascii=False)


def mensajes(sistema, texto, etiqueta=None):
    m = [{"role": "system", "content": sistema}, {"role": "user", "content": pregunta(texto)}]
    if etiqueta is not None:
        m.append({"role": "assistant", "content": respuesta(etiqueta)})
    return m


# ------------------------------------------------------------------ pliegues y subconjuntos
def pliegues_estratificados(casos, k, semilla):
    rng = random.Random(semilla)
    por = {}
    for c in casos:
        por.setdefault(c["verdadera"], []).append(c)
    orden = []
    for e in sorted(por):
        grupo = por[e][:]
        rng.shuffle(grupo)
        orden += grupo
    pliegues = [[] for _ in range(k)]
    for i, c in enumerate(orden):
        pliegues[i % k].append(c)
    return pliegues


def intercalar(casos, semilla):
    """Ordena alternando etiquetas, para que cualquier prefijo cubra el máximo de etiquetas."""
    rng = random.Random(semilla)
    por = {}
    for c in casos:
        por.setdefault(c["verdadera"], []).append(c)
    for g in por.values():
        rng.shuffle(g)
    claves = sorted(por)
    rng.shuffle(claves)
    salida = []
    while any(por.values()):
        for e in claves:
            if por[e]:
                salida.append(por[e].pop())
    return salida


# ------------------------------------------------------------------ decodificación restringida
def construir_trie(tok, etiquetas):
    pref = '{"etiqueta": "'
    seqs = {e: tok.encode(pref + e + '"}', add_special_tokens=False) for e in etiquetas}
    todas = list(seqs.values())
    k = 0
    while all(len(s) > k for s in todas) and len({s[k] for s in todas}) == 1:
        k += 1
    trie = {}
    for e, s in seqs.items():
        nodo = trie
        for t in s[k:]:
            nodo = nodo.setdefault(t, {})
        nodo[None] = e
    return todas[0][:k], trie


def predecir(model, tok, sistema, texto, forzado, trie, plantilla_args):
    prompt = tok.apply_chat_template(mensajes(sistema, texto), add_generation_prompt=True,
                                     tokenize=False, **plantilla_args)
    ids = tok.encode(prompt, add_special_tokens=False) + forzado
    cache = make_prompt_cache(model)
    logits = model(mx.array(ids)[None], cache=cache)[:, -1, :]
    nodo, pasos = trie, 0
    while None not in nodo:
        cands = list(nodo)
        if len(cands) == 1:
            t = cands[0]
        else:
            t = cands[int(mx.argmax(logits[0, mx.array(cands)]).item())]
        nodo = nodo[t]
        pasos += 1
        if None not in nodo:
            logits = model(mx.array([[t]]), cache=cache)[:, -1, :]
    return nodo[None], len(ids), pasos


def evaluar(ruta_modelo, adaptador, casos, sistema, etiquetas, plantilla_args):
    model, tok = load(str(ruta_modelo), adapter_path=str(adaptador) if adaptador else None)
    forzado, trie = construir_trie(tok, etiquetas)
    t0 = time.time()
    preds, tok_prompt, tok_gen = {}, 0, 0
    for c in casos:
        p, n, g = predecir(model, tok, sistema, c["texto"], forzado, trie, plantilla_args)
        preds[c["id"]] = p
        tok_prompt += n
        tok_gen += g
    seg = time.time() - t0
    del model
    mx.clear_cache()
    return preds, {"segundos": round(seg, 1), "seg_por_texto": round(seg / len(casos), 2),
                   "prompt_eval_count": tok_prompt, "eval_count": tok_gen}


# ------------------------------------------------------------------ entrenamiento
def entrenar(ruta_modelo, ejemplos, sistema, carpeta, args):
    datos = carpeta / "datos"
    datos.mkdir(parents=True, exist_ok=True)
    with open(datos / "train.jsonl", "w") as f:
        for c in ejemplos:
            f.write(json.dumps({"messages": mensajes(sistema, c["texto"], c["verdadera"])},
                               ensure_ascii=False) + "\n")
    with open(datos / "valid.jsonl", "w") as f:
        for c in ejemplos[:4]:
            f.write(json.dumps({"messages": mensajes(sistema, c["texto"], c["verdadera"])},
                               ensure_ascii=False) + "\n")
    iters = max(20, math.ceil(args.epocas * len(ejemplos) / args.lote))
    cmd = [str(VENV / "mlx_lm.lora"), "--model", str(ruta_modelo), "--train", "--data", str(datos),
           "--adapter-path", str(carpeta / "adaptador"), "--mask-prompt",
           "--num-layers", str(args.capas), "--batch-size", str(args.lote), "--iters", str(iters),
           "--grad-accumulation-steps", str(args.acumular), "--grad-checkpoint",
           "--learning-rate", str(args.lr), "--val-batches", "1", "--steps-per-eval", str(iters + 1),
           "--steps-per-report", "10", "--max-seq-length", "2048", "--seed", str(args.semilla)]
    t0 = time.time()
    with open(carpeta / "entrenamiento.log", "w") as log:
        r = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        sys.exit(f"Falló el entrenamiento en {carpeta}; ver entrenamiento.log")
    return carpeta / "adaptador", {"iters": iters, "segundos": round(time.time() - t0, 1)}


# ------------------------------------------------------------------ principal
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--modelo", default=str(MODELOS / "nemotron-e4b-4bit"))
    ap.add_argument("--tareas", default=str(TAREAS))
    ap.add_argument("--trabajo", default=str(MODELOS / "lora-piloto"))
    ap.add_argument("--pliegues", type=int, default=5)
    ap.add_argument("--tamanos", default="24,48,96")
    ap.add_argument("--epocas", type=float, default=4)
    # Lote 1 con acumulación de 4 (lote efectivo 4): con lote 4 la GPU se queda sin memoria, porque
    # el vocabulario de 262 mil tokens hace enormes los logits de cada secuencia de ~900 tokens.
    ap.add_argument("--lote", type=int, default=1)
    ap.add_argument("--acumular", type=int, default=4)
    ap.add_argument("--capas", type=int, default=16)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--semilla", type=int, default=0)
    ap.add_argument("--plantilla", default="{}", help="JSON con argumentos de la plantilla de chat")
    ap.add_argument("--solo-base", action="store_true")
    ap.add_argument("--limite", type=int, default=0)
    args = ap.parse_args()

    tareas, trabajo = Path(args.tareas), Path(args.trabajo)
    casos = [json.loads(x) for x in open(tareas / "clasificacion.jsonl") if x.strip()]
    if args.limite:
        casos = casos[:args.limite]
    etiquetas, sistema = prompts(tareas)
    plantilla_args = json.loads(args.plantilla)
    pliegues = pliegues_estratificados(casos, args.pliegues, args.semilla)
    tamanos = [int(x) for x in args.tamanos.split(",")]
    verdad = {c["id"]: c["verdadera"] for c in casos}

    def aciertos(preds, ids):
        return sum(preds[i] == verdad[i] for i in ids)

    informe = {"fecha": time.strftime("%Y-%m-%d"), "modelo": args.modelo, "casos": len(casos),
               "etiquetas": len(etiquetas), "config": {k: v for k, v in vars(args).items()
                                                       if k not in ("tareas", "trabajo")}}

    print("Línea base (sin adaptador)…", flush=True)
    base, costo = evaluar(args.modelo, None, casos, sistema, etiquetas, plantilla_args)
    informe["base"] = {"aciertos": aciertos(base, verdad), "costo": costo,
                       "por_pliegue": [aciertos(base, [c["id"] for c in p]) for p in pliegues],
                       "errores": [{"id": i, "verdadera": verdad[i], "predicha": p}
                                   for i, p in base.items() if p != verdad[i]]}
    print(f"  base: {informe['base']['aciertos']}/{len(casos)}", flush=True)
    if args.solo_base:
        json.dump(informe, open(AQUI / "informe-base.json", "w"), ensure_ascii=False, indent=1)
        return

    informe["lora"] = {}
    for n in tamanos:
        preds_todas, por_pliegue, entren, evals = {}, [], [], []
        for k, prueba in enumerate(pliegues):
            resto = [c for j, p in enumerate(pliegues) if j != k for c in p]
            ejemplos = intercalar(resto, args.semilla + k)[:n]
            carpeta = trabajo / f"n{n}-p{k}"
            print(f"Entrenando n={n} pliegue {k} ({len(ejemplos)} ejemplos)…", flush=True)
            adaptador, info = entrenar(args.modelo, ejemplos, sistema, carpeta, args)
            preds, costo = evaluar(args.modelo, adaptador, prueba, sistema, etiquetas, plantilla_args)
            preds_todas.update(preds)
            por_pliegue.append(aciertos(preds, list(preds)))
            entren.append(info)
            evals.append(costo)
            print(f"  {por_pliegue[-1]}/{len(prueba)} en {info['segundos']} s", flush=True)
        informe["lora"][str(n)] = {
            "aciertos": aciertos(preds_todas, list(preds_todas)), "por_pliegue": por_pliegue,
            "entrenamiento": entren, "evaluacion": evals,
            "errores": [{"id": i, "verdadera": verdad[i], "predicha": p}
                        for i, p in preds_todas.items() if p != verdad[i]]}
        json.dump(informe, open(AQUI / "informe.json", "w"), ensure_ascii=False, indent=1)

    mayor = informe["lora"][str(max(tamanos))]
    umbral = math.ceil(0.95 * len(casos))
    informe["veredicto"] = {
        "umbral": umbral, "aciertos_lora": mayor["aciertos"], "aciertos_base": informe["base"]["aciertos"],
        "ningun_pliegue_peor": all(a >= b for a, b in zip(mayor["por_pliegue"],
                                                          informe["base"]["por_pliegue"])),
        "memoria_pico_gb": round(mx.get_peak_memory() / 1e9, 2)}
    v = informe["veredicto"]
    v["gana"] = v["aciertos_lora"] >= umbral and v["ningun_pliegue_peor"]
    json.dump(informe, open(AQUI / "informe.json", "w"), ensure_ascii=False, indent=1)
    print(json.dumps(v, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
