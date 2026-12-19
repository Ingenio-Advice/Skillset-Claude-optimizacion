"""Clasificadores sobre embeddings (qwen3-embedding:0.6b): kNN, centroide y regresión logística.

Se ajustan con train, los hiperparámetros se eligen en dev y se aplican tal cual a test y legado.
Cada predicción lleva su confianza (probabilidad top-1) y su margen (top1 − top2), para simular
cascadas sin volver a correr nada (cascada.py).

    python emb_clf.py                       # elige en dev y escribe resultados/<conjunto>/emb_*.json
    python emb_clf.py --conjuntos dev test legado
"""
import argparse
import json
import time

import numpy as np

from comun import RESULTADOS, cargar, guardar, ic_bootstrap, macro_f1, recall
from evaluar import vectores

FDA = "fuera_de_alcance"


def softmax(z):
    z = z - z.max(axis=1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=1, keepdims=True)


class KNN:
    def __init__(self, k, temp=0.05):
        self.k, self.temp = k, temp

    def fit(self, X, y, clases):
        self.X, self.y, self.clases = X, np.array([clases.index(e) for e in y]), clases
        return self

    def proba(self, Q):
        S = Q @ self.X.T
        idx = np.argsort(-S, axis=1)[:, :self.k]
        P = np.zeros((len(Q), len(self.clases)))
        for i in range(len(Q)):
            w = np.exp(S[i, idx[i]] / self.temp)
            np.add.at(P[i], self.y[idx[i]], w)
        return P / P.sum(axis=1, keepdims=True)


class Centroide:
    def __init__(self, temp=0.05):
        self.temp = temp

    def fit(self, X, y, clases):
        y = np.array([clases.index(e) for e in y])
        C = np.stack([X[y == j].mean(0) for j in range(len(clases))])
        self.C = C / np.linalg.norm(C, axis=1, keepdims=True)
        return self

    def proba(self, Q):
        return softmax((Q @ self.C.T) / self.temp)


class Logistica:
    """Regresión logística multinomial con L2, descenso de gradiente con Adam (numpy puro)."""

    def __init__(self, l2=1e-3, iters=600, lr=0.05, semilla=0):
        self.l2, self.iters, self.lr, self.semilla = l2, iters, lr, semilla

    def fit(self, X, y, clases):
        rng = np.random.default_rng(self.semilla)
        n, d = X.shape
        K = len(clases)
        Y = np.zeros((n, K))
        Y[np.arange(n), [clases.index(e) for e in y]] = 1
        # pesos por clase inversos a la frecuencia (las clases están desbalanceadas)
        frec = Y.sum(0)
        w = (n / (K * np.maximum(frec, 1)))[np.argmax(Y, 1)][:, None]
        W = rng.normal(0, 0.01, (d, K))
        b = np.zeros(K)
        m = [np.zeros_like(W), np.zeros_like(b)]
        v = [np.zeros_like(W), np.zeros_like(b)]
        Xs = X * 10.0  # escala: los embeddings normalizados tienen componentes pequeños
        for t in range(1, self.iters + 1):
            P = softmax(Xs @ W + b)
            G = (P - Y) * w / n
            gW = Xs.T @ G + self.l2 * W
            gb = G.sum(0)
            for i, (p, g) in enumerate(((W, gW), (b, gb))):
                m[i] = 0.9 * m[i] + 0.1 * g
                v[i] = 0.999 * v[i] + 0.001 * g * g
                p -= self.lr * (m[i] / (1 - 0.9 ** t)) / (np.sqrt(v[i] / (1 - 0.999 ** t)) + 1e-8)
        self.W, self.b = W, b
        return self

    def proba(self, Q):
        return softmax((Q * 10.0) @ self.W + self.b)


def candidatos():
    for k in (1, 3, 5, 10, 20):
        for temp in (0.02, 0.05, 0.1):
            yield f"knn_k{k}_t{temp}", "knn", KNN(k, temp)
    for temp in (0.02, 0.05, 0.1):
        yield f"centroide_t{temp}", "centroide", Centroide(temp)
    for l2 in (1e-4, 1e-3, 1e-2, 1e-1):
        yield f"logistica_l2{l2}", "logistica", Logistica(l2)


def predicciones(P, casos, clases, seg):
    orden = np.argsort(-P, axis=1)
    out = {}
    for i, c in enumerate(casos):
        a, b = orden[i, 0], orden[i, 1]
        out[c["id"]] = {"p": clases[a], "y": c["verdadera"], "conf": float(P[i, a]),
                        "margen": float(P[i, a] - P[i, b]), "seg": seg, "prompt_tokens": 0, "gen_tokens": 0}
    return out


def resumen(preds, clases):
    ys = [r["y"] for r in preds.values()]
    ps = [r["p"] for r in preds.values()]
    ac = [int(a == b) for a, b in zip(ys, ps)]
    _, lo, hi = ic_bootstrap(ac)
    return {"n": len(ac), "aciertos": sum(ac), "exactitud": sum(ac) / len(ac), "ic95": [lo, hi],
            "macro_f1": macro_f1(ys, ps, clases), "recall_fda": recall(ys, ps, FDA),
            "seg_por_texto": float(np.mean([r["seg"] for r in preds.values()])),
            "por_etiqueta": {e: recall(ys, ps, e) for e in clases}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--conjuntos", nargs="+", default=["dev", "test", "legado"])
    args = ap.parse_args()
    train = cargar("train.json")
    Xtr = vectores("train")
    ytr = [c["verdadera"] for c in train]
    clases = sorted(set(ytr))
    dev = cargar("dev.json")
    Xdev = vectores("dev")
    ydev = [c["verdadera"] for c in dev]

    # 1) selección en dev: el mejor de cada familia por exactitud (desempate: recall de fuera_de_alcance)
    tabla, mejores = [], {}
    for nombre, familia, modelo in candidatos():
        modelo.fit(Xtr, ytr, clases)
        P = modelo.proba(Xdev)
        p = [clases[j] for j in P.argmax(1)]
        ex = float(np.mean([a == b for a, b in zip(ydev, p)]))
        rf = recall(ydev, p, FDA) or 0.0
        tabla.append({"nombre": nombre, "familia": familia, "exactitud_dev": ex, "recall_fda_dev": rf})
        if familia not in mejores or (ex, rf) > mejores[familia][0]:
            mejores[familia] = ((ex, rf), nombre, modelo)
        print(f"{nombre:24s} dev {ex:.3f}  fda {rf:.3f}", flush=True)
    guardar({"barrido": tabla, "elegidos": {f: m[1] for f, m in mejores.items()}},
            RESULTADOS / "emb_seleccion.json")

    # 2) los elegidos se aplican a cada conjunto
    for conjunto in args.conjuntos:
        casos = cargar(f"{conjunto}.json")
        Q = vectores(conjunto)
        for familia, (_, nombre, modelo) in mejores.items():
            t0 = time.time()
            P = modelo.proba(Q)
            seg = (time.time() - t0) / len(casos)
            preds = predicciones(P, casos, clases, seg)
            r = resumen(preds, clases)
            r["config"] = nombre
            guardar({"resumen": r, "predicciones": preds}, RESULTADOS / conjunto / f"emb_{familia}.json")
            print(f"{conjunto:7s} emb_{familia:10s} {r['exactitud']:.3f} [{r['ic95'][0]:.3f}, {r['ic95'][1]:.3f}] "
                  f"fda {r['recall_fda']}", flush=True)


if __name__ == "__main__":
    main()
