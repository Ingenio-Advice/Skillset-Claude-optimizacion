"""LoRA bien hecho sobre Nemotron e4b (MLX, 4 bits): todas las capas, todas las lineales (atención y MLP),
escala α/r ≤ 2, dropout 0.1, coseno con calentamiento y parada temprana por exactitud en dev.

Lo que cambia respecto a la Etapa 4: mlx-lm por defecto usa solo las últimas 16 capas y escala 20
(α = 160 con r = 8), que empuja a memorizar. Aquí --num-layers -1 y escala 2 (α = 2r).

    python lora.py --nombre lr1e-4_s0 --lr 1e-4 --semilla 0 [--k 8 --por-etiqueta 0] [--epocas 3]

Escribe resultados/lora/<nombre>.json (curva por checkpoint en dev) y deja solo el mejor adaptador en
adaptadores/<nombre>/ (no va a git).
"""
import argparse
import json
import math
import shutil
import subprocess
import sys
import time

from comun import AQUI, RESULTADOS, cargar, guardar, registrar
from evaluar import MODELO_MLX, Banco, Nemotron, cargar_defs, evaluar, mensajes, resumen, sistema, vectores

PY = sys.executable


def datos_entrenamiento(carpeta, defs, k, por_etiqueta, semilla):
    import numpy as np
    rng = np.random.default_rng(semilla)
    sist = sistema(defs)
    train = cargar("train.json")
    banco = Banco("train") if k else None
    filas = []
    for i, c in enumerate(train):
        ej = []
        if k:
            ej = [(t, e) for t, e, _ in banco.vecinos(banco.v[i], k, por_etiqueta, excluir=c["id"])]
        filas.append({"messages": mensajes(sist, c["texto"], ej, c["verdadera"])})
    rng.shuffle(filas)
    dev = cargar("dev.json")
    vdev = vectores("dev") if k else None
    val = []
    for j in rng.choice(len(dev), size=min(48, len(dev)), replace=False):
        c = dev[j]
        ej = [(t, e) for t, e, _ in banco.vecinos(vdev[j], k, por_etiqueta)] if k else []
        val.append({"messages": mensajes(sist, c["texto"], ej, c["verdadera"])})
    carpeta.mkdir(parents=True, exist_ok=True)
    for nombre, fs in (("train", filas), ("valid", val)):
        with open(carpeta / f"{nombre}.jsonl", "w") as f:
            for x in fs:
                f.write(json.dumps(x, ensure_ascii=False) + "\n")
    return len(filas)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nombre", required=True)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--rango", type=int, default=8)
    ap.add_argument("--escala", type=float, default=2.0, help="α/r; ≤ 2")
    ap.add_argument("--dropout", type=float, default=0.1)
    ap.add_argument("--capas", type=int, default=-1)
    ap.add_argument("--lote", type=int, default=4)
    ap.add_argument("--epocas", type=float, default=3)
    ap.add_argument("--checkpoints", type=int, default=6)
    ap.add_argument("--semilla", type=int, default=0)
    ap.add_argument("--defs", default="contrastiva")
    ap.add_argument("--k", type=int, default=0)
    ap.add_argument("--por-etiqueta", type=int, default=0)
    ap.add_argument("--limite-dev", type=int, default=0, help="solo para pruebas de humo")
    args = ap.parse_args()

    defs = cargar_defs(args.defs)
    base = AQUI / "adaptadores" / args.nombre
    if base.exists():
        shutil.rmtree(base)
    datos = base / "datos"
    n = datos_entrenamiento(datos, defs, args.k, args.por_etiqueta, args.semilla)
    iters = int(math.ceil(args.epocas * n / args.lote))
    cada = max(1, iters // args.checkpoints)
    calent = max(1, int(0.05 * iters))
    cfg = {
        "model": str(MODELO_MLX), "train": True, "data": str(datos), "fine_tune_type": "lora",
        "num_layers": args.capas, "batch_size": args.lote, "iters": iters, "learning_rate": args.lr,
        "lr_schedule": {"name": "cosine_decay", "warmup": calent, "warmup_init": args.lr / 20,
                        "arguments": [args.lr, iters - calent, args.lr / 20]},
        "lora_parameters": {"rank": args.rango, "scale": args.escala, "dropout": args.dropout},
        "mask_prompt": True, "adapter_path": str(base / "ckpt"), "save_every": cada,
        "steps_per_eval": cada, "steps_per_report": 20, "val_batches": -1, "max_seq_length": 3072,
        "grad_checkpoint": True, "seed": args.semilla,
    }
    (base / "config.yaml").write_text(json.dumps(cfg, indent=1))  # JSON es YAML válido
    t0 = time.time()
    log = open(base / "entrenamiento.log", "w")
    envoltura = ("import sys, mlx.core as mx; from mlx_lm import lora; "
                 f"sys.argv = ['lora', '-c', {str(base / 'config.yaml')!r}]; lora.main(); "
                 "print(f'PICO_GB {mx.get_peak_memory() / 1e9:.3f}')")
    r = subprocess.run([PY, "-c", envoltura], stdout=log, stderr=subprocess.STDOUT,
                       env={**__import__("os").environ, "TERM": "dumb", "NO_COLOR": "1"})
    seg_entreno = time.time() - t0
    if r.returncode != 0:
        raise SystemExit(f"mlx_lm lora falló; ver {base / 'entrenamiento.log'}")
    texto_log = (base / "entrenamiento.log").read_text()
    import re
    limpio = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", texto_log)
    # formato de mlx-lm 0.32 (cli_ui.TrainUI.report_val): "  <iter>    val <loss>    <t>s"
    val_loss = {int(m[1]): float(m[2]) for m in re.finditer(r"^\s*(\d+)\s+val\s+([\d.]+)", limpio, re.M)}
    m = re.search(r"PICO_GB ([\d.]+)", limpio)
    pico_entreno = float(m[1]) if m else None

    # parada temprana: exactitud en dev de cada checkpoint
    ckpt = base / "ckpt"
    dev = cargar("dev.json")
    if args.limite_dev:
        dev = dev[:args.limite_dev]
    banco = Banco("train") if args.k else None
    vq = vectores("dev") if args.k else None
    curva = []
    for archivo in sorted(ckpt.glob("0*_adapters.safetensors")):
        it = int(archivo.name.split("_")[0])
        d = base / f"it{it}"
        d.mkdir(exist_ok=True)
        shutil.copy(ckpt / "adapter_config.json", d / "adapter_config.json")
        shutil.move(str(archivo), d / "adapters.safetensors")
        clf = Nemotron(defs, d)
        preds, seg = evaluar(clf, dev, defs, banco, args.k, args.por_etiqueta, vq)
        clf.liberar()
        res = resumen(preds, list(defs))
        curva.append({"iter": it, "exactitud_dev": res["exactitud"], "recall_fda_dev": res["recall_fda"],
                      "macro_f1_dev": res["macro_f1"], "val_loss": val_loss.get(it), "seg_por_texto": res["seg_por_texto"]})
        guardar({"resumen": res, "predicciones": preds}, RESULTADOS / "dev" / f"lora_{args.nombre}_it{it}.json")
        registrar({"etapa": f"lora-dev-{args.nombre}-it{it}", "modelo": "nemotron-e4b-4bit-mlx+lora",
                   "prompt_eval_count": sum(v["prompt_tokens"] for v in preds.values()),
                   "eval_count": sum(v["gen_tokens"] for v in preds.values()), "seg": round(seg, 1)})
        print(f"{args.nombre} it{it} dev {res['exactitud']:.3f} fda {res['recall_fda']}", flush=True)
    mejor = max(curva, key=lambda x: (x["exactitud_dev"], x["recall_fda_dev"] or 0, -x["iter"]))
    for d in base.glob("it*"):
        if d.name != f"it{mejor['iter']}":
            shutil.rmtree(d)
    shutil.rmtree(ckpt, ignore_errors=True)
    (base / f"it{mejor['iter']}").rename(base / "mejor")
    guardar({"config": vars(args), "n_train": n, "iters": iters, "seg_entrenamiento": round(seg_entreno),
             "memoria_pico_entreno_gb": pico_entreno, "curva": curva, "mejor": mejor},
            RESULTADOS / "lora" / f"{args.nombre}.json")
    print(json.dumps({"nombre": args.nombre, "mejor": mejor, "seg_entrenamiento": round(seg_entreno)}), flush=True)


if __name__ == "__main__":
    main()
