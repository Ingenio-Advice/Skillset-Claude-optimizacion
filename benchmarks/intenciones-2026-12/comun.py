"""Utilidades comunes de la Etapa 5 (intenciones de Nati): Ollama, embeddings, estadística y registro
de tokens. Solo biblioteca estándar + numpy (numpy viene en el venv lora-mlx)."""
import json
import math
import random
import threading
import time
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
DATOS = AQUI / "datos"
RESULTADOS = AQUI / "resultados"
OLLAMA = "http://127.0.0.1:11434"
REGISTRO = RESULTADOS / "tokens.jsonl"
_candado = threading.Lock()

ETIQUETAS_ORIG = AQUI.parent / "torneo-modelos-2026-12/tareas/intenciones.json"


def definiciones(ruta=ETIQUETAS_ORIG):
    return json.load(open(ruta))


def registrar(evento):
    RESULTADOS.mkdir(exist_ok=True)
    evento["t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with _candado, open(REGISTRO, "a") as f:
        f.write(json.dumps(evento, ensure_ascii=False) + "\n")


def http(ruta, cuerpo, timeout=900):
    req = urllib.request.Request(OLLAMA + ruta, data=json.dumps(cuerpo).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def chat(modelo, mensajes, formato=None, think=False, opciones=None, etapa="", keep_alive="5m"):
    cuerpo = {"model": modelo, "messages": mensajes, "stream": False, "keep_alive": keep_alive,
              "options": opciones or {}}
    if formato is not None:
        cuerpo["format"] = formato
    if think is not None:
        cuerpo["think"] = think
    t0 = time.time()
    d = http("/api/chat", cuerpo)
    registrar({"etapa": etapa, "modelo": modelo, "prompt_eval_count": d.get("prompt_eval_count", 0),
               "eval_count": d.get("eval_count", 0), "seg": round(time.time() - t0, 2)})
    return d["message"].get("content", "")


def descargar(modelo):
    """keep_alive 0: saca el modelo de memoria."""
    try:
        http("/api/generate", {"model": modelo, "keep_alive": 0}, timeout=60)
    except Exception:
        pass


MODELO_EMBED = "qwen3-embedding:0.6b"
INSTR_EMBED = ("Instruct: Clasifica la intención del mensaje de WhatsApp de un cliente a la asistente "
               "de un minimercado de autoservicio\nQuery: ")


def embeber(textos, instruccion=True, lote=64, etapa="embed"):
    import numpy as np
    vecs = []
    for i in range(0, len(textos), lote):
        trozo = [(INSTR_EMBED if instruccion else "") + t for t in textos[i:i + lote]]
        d = http("/api/embed", {"model": MODELO_EMBED, "input": trozo, "truncate": True,
                                "keep_alive": "2m"})
        registrar({"etapa": etapa, "modelo": MODELO_EMBED,
                   "prompt_eval_count": d.get("prompt_eval_count", 0), "eval_count": 0})
        vecs += d["embeddings"]
    v = np.array(vecs, dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def cargar(nombre):
    return json.load(open(DATOS / nombre))


def guardar(obj, ruta):
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(ruta.suffix + ".tmp")
    json.dump(obj, open(tmp, "w"), ensure_ascii=False, indent=1)
    tmp.replace(ruta)


# ------------------------------------------------------------------ estadística
def ic_bootstrap(aciertos, b=10000, semilla=0, alfa=0.05):
    """IC percentil del promedio de un vector 0/1 (o de cualquier métrica por caso)."""
    import numpy as np
    x = np.asarray(aciertos, dtype=float)
    rng = np.random.default_rng(semilla)
    idx = rng.integers(0, len(x), size=(b, len(x)))
    medias = x[idx].mean(axis=1)
    return float(x.mean()), float(np.quantile(medias, alfa / 2)), float(np.quantile(medias, 1 - alfa / 2))


def ic_bootstrap_metrica(y, p, fn, b=2000, semilla=0, alfa=0.05):
    """IC bootstrap de una métrica que depende de (verdad, predicción), p. ej. recall de una etiqueta."""
    import numpy as np
    y, p = list(y), list(p)
    rng = np.random.default_rng(semilla)
    n = len(y)
    vals = []
    for _ in range(b):
        idx = rng.integers(0, n, size=n)
        v = fn([y[i] for i in idx], [p[i] for i in idx])
        if v is not None:
            vals.append(v)
    return fn(y, p), float(np.quantile(vals, alfa / 2)), float(np.quantile(vals, 1 - alfa / 2))


def mcnemar(a, b):
    """Prueba exacta de McNemar (binomial bilateral) entre dos vectores de aciertos pareados.
    Devuelve (b01, b10, p): b01 = casos que A falla y B acierta."""
    b01 = sum(1 for x, y in zip(a, b) if not x and y)
    b10 = sum(1 for x, y in zip(a, b) if x and not y)
    n = b01 + b10
    if n == 0:
        return b01, b10, 1.0
    k = min(b01, b10)
    p = sum(math.comb(n, i) for i in range(0, k + 1)) / 2 ** n * 2
    return b01, b10, min(1.0, p)


def recall(y, p, etiqueta):
    tot = sum(1 for a in y if a == etiqueta)
    return None if tot == 0 else sum(1 for a, b in zip(y, p) if a == etiqueta and b == etiqueta) / tot


def precision(y, p, etiqueta):
    tot = sum(1 for b in p if b == etiqueta)
    return None if tot == 0 else sum(1 for a, b in zip(y, p) if a == etiqueta and b == etiqueta) / tot


def macro_f1(y, p, etiquetas):
    f = []
    for e in etiquetas:
        r, pr = recall(y, p, e), precision(y, p, e)
        if r is None:
            continue
        pr = pr or 0.0
        f.append(0.0 if r + pr == 0 else 2 * r * pr / (r + pr))
    return sum(f) / len(f)


def estratificar(casos, fraccion, semilla):
    rng = random.Random(semilla)
    por = {}
    for c in casos:
        por.setdefault(c["verdadera"], []).append(c)
    a, b = [], []
    for e in sorted(por):
        g = por[e][:]
        rng.shuffle(g)
        k = round(len(g) * fraccion)
        a += g[:k]
        b += g[k:]
    return a, b
