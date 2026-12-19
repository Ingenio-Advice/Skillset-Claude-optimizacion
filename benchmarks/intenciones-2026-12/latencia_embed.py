"""Latencia de embeber UN mensaje (como en producción, de a uno) con qwen3-embedding vía Ollama.

Es el costo que se suma a kNN few-shot y al clasificador de embeddings. 100 mensajes de dev, tras 5 de
calentamiento. Escribe resultados/latencia_embed.json.
"""
import time

import numpy as np

from comun import RESULTADOS, cargar, embeber, guardar


def main():
    textos = [c["texto"] for c in cargar("dev.json")][:105]
    tiempos = []
    for i, t in enumerate(textos):
        t0 = time.time()
        embeber([t], etapa="latencia-embed")
        if i >= 5:
            tiempos.append(time.time() - t0)
    r = {"n": len(tiempos), "seg_medio": round(float(np.mean(tiempos)), 4),
         "seg_p50": round(float(np.median(tiempos)), 4), "seg_p95": round(float(np.quantile(tiempos, 0.95)), 4)}
    guardar(r, RESULTADOS / "latencia_embed.json")
    print(r)


if __name__ == "__main__":
    main()
