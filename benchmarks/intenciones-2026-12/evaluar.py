"""Evalúa una variante de Nemotron (MLX, 4 bits) sobre dev, test o legado.

    PY=~/.local/share/venvs/lora-mlx/bin/python
    $PY evaluar.py --conjunto dev --nombre base
    $PY evaluar.py --conjunto dev --nombre contrastiva --defs contrastiva
    $PY evaluar.py --conjunto dev --nombre knn8 --defs contrastiva --k 8 --por-etiqueta 2
    $PY evaluar.py --conjunto dev --nombre lora --adaptador ruta/adaptador

Prompt idéntico al del servidor MCP (h_clasificar): sistema con la lista de etiquetas y la instrucción
de contexto + definiciones, y el texto en el turno de usuario. Los ejemplos kNN (si k > 0) van como
turnos previos usuario/asistente, del menos al más parecido. Decodificación restringida a las etiquetas
(trie de tokens: lo mismo que el «enum» de Ollama). Confianza = producto, sobre los pasos con más de
un candidato, de la probabilidad softmax del token elegido restringida a los candidatos válidos.

Salida: resultados/<conjunto>/<nombre>.json con la predicción, la confianza y los tokens de cada caso.
"""
import argparse
import json
import time
from pathlib import Path

import numpy as np

from comun import DATOS, RESULTADOS, cargar, definiciones, guardar, registrar

MODELO_MLX = Path.home() / ".local/share/modelos-mlx/nemotron-e4b-4bit"
CONTEXTO = ("Son mensajes de WhatsApp a Nati, la asistente de los minimercados NATIVO; la etiqueta es "
            "la intención principal. Definiciones:\n")


def sistema(defs):
    lista = ", ".join(defs)
    if not any(defs.values()):  # prompt corto: solo la lista de etiquetas, sin definiciones
        return ("Clasificas textos en español. Responde solo JSON {\"etiqueta\": ...} con exactamente "
                f"una de estas etiquetas: {lista}.")
    instruccion = CONTEXTO + "\n".join(f"- {k}: {v}" for k, v in defs.items())
    return ("Clasificas textos en español. Responde solo JSON {\"etiqueta\": ...} con exactamente "
            f"una de estas etiquetas: {lista}. {instruccion}")


def pregunta(texto):
    return f"TEXTO:\n{texto}\n\n¿Cuál es la etiqueta?"


def respuesta(etiqueta):
    return json.dumps({"etiqueta": etiqueta}, ensure_ascii=False)


def mensajes(sist, texto, ejemplos=(), etiqueta=None):
    m = [{"role": "system", "content": sist}]
    for t, e in ejemplos:
        m += [{"role": "user", "content": pregunta(t)}, {"role": "assistant", "content": respuesta(e)}]
    m.append({"role": "user", "content": pregunta(texto)})
    if etiqueta is not None:
        m.append({"role": "assistant", "content": respuesta(etiqueta)})
    return m


def cargar_defs(nombre):
    if nombre == "orig":
        return definiciones()
    if nombre == "ninguna":  # mismas etiquetas, sin definiciones (prompt corto)
        return {k: "" for k in definiciones()}
    return json.load(open(Path(__file__).resolve().parent / f"definiciones_{nombre}.json"))


# ------------------------------------------------------------------ recuperación kNN
class Banco:
    """Ejemplos de entrenamiento con su embedding (qwen3-embedding, con instrucción)."""

    def __init__(self, conjunto="train"):
        from comun import embeber
        self.casos = cargar(f"{conjunto}.json")
        self.v = vectores(conjunto, embeber)
        self.y = [c["verdadera"] for c in self.casos]

    def vecinos(self, q, k, por_etiqueta=0, excluir=None):
        sims = self.v @ q
        orden = np.argsort(-sims)
        elegidos, cuenta = [], {}
        for i in orden:
            c = self.casos[i]
            if excluir and c["id"] == excluir:
                continue
            if por_etiqueta and cuenta.get(c["verdadera"], 0) >= por_etiqueta:
                continue
            elegidos.append(i)
            cuenta[c["verdadera"]] = cuenta.get(c["verdadera"], 0) + 1
            if len(elegidos) == k:
                break
        return [(self.casos[i]["texto"], self.casos[i]["verdadera"], float(sims[i]))
                for i in reversed(elegidos)]


def vectores(conjunto, embeber=None):
    """Embeddings de un conjunto, guardados en datos/emb_<conjunto>.npy (se recalculan si cambian)."""
    casos = cargar(f"{conjunto}.json")
    ids = [c["id"] for c in casos]
    ruta, ruta_ids = DATOS / f"emb_{conjunto}.npy", DATOS / f"emb_{conjunto}.ids.json"
    if ruta.exists() and ruta_ids.exists() and json.load(open(ruta_ids)) == ids:
        return np.load(ruta)
    if embeber is None:
        from comun import embeber
    v = embeber([c["texto"] for c in casos], instruccion=True, etapa=f"embed-{conjunto}")
    np.save(ruta, v)
    json.dump(ids, open(ruta_ids, "w"))
    return v


# ------------------------------------------------------------------ modelo y decodificación
class Nemotron:
    def __init__(self, etiquetas, adaptador=None, ruta=MODELO_MLX, cache_prefijo=False):
        import mlx.core as mx
        from mlx_lm import load
        self.mx = mx
        self.model, self.tok = load(str(ruta), adapter_path=str(adaptador) if adaptador else None)
        self.etiquetas = list(etiquetas)
        self.forzado, self.trie = self._trie()
        self.cache_prefijo = cache_prefijo
        self._pref_ids, self._pref_cache = None, None

    def _cache(self, ids):
        """Caché KV del prefijo fijo (system prompt): se llena una vez y se copia en cada mensaje.
        Devuelve (cache, ids_restantes)."""
        import copy
        from mlx_lm.models.cache import make_prompt_cache
        if not self.cache_prefijo:
            return make_prompt_cache(self.model), ids
        p = self._pref_ids
        if p is None or len(ids) <= len(p) or ids[:len(p)] != p:
            # el prefijo es lo que precede al texto del mensaje: se cachea hasta el último
            # token común con el prompt de un texto vacío
            vacio = self.tok.encode(self.tok.apply_chat_template(
                self._msgs_vacio, add_generation_prompt=True, tokenize=False), add_special_tokens=False)
            n = 0
            while n < min(len(vacio), len(ids)) - 1 and vacio[n] == ids[n]:
                n += 1
            n = max(n - 1, 1)  # deja al menos un token fuera por seguridad de tokenización
            self._pref_ids = ids[:n]
            self._pref_cache = make_prompt_cache(self.model)
            self.model(self.mx.array(self._pref_ids)[None], cache=self._pref_cache)
            self.mx.eval([c.state for c in self._pref_cache])
            p = self._pref_ids
        return copy.deepcopy(self._pref_cache), ids[len(p):]

    def _trie(self):
        pref = '{"etiqueta": "'
        seqs = {e: self.tok.encode(pref + e + '"}', add_special_tokens=False) for e in self.etiquetas}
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

    def predecir(self, msgs):
        from mlx_lm.models.cache import make_prompt_cache
        mx = self.mx
        prompt = self.tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False)
        ids = self.tok.encode(prompt, add_special_tokens=False) + self.forzado
        self._msgs_vacio = msgs[:1] + [{"role": "user", "content": ""}]
        cache, resto = self._cache(ids)
        logits = self.model(mx.array(resto)[None], cache=cache)[:, -1, :]
        nodo, pasos, logconf, primero = self.trie, 0, 0.0, None
        while None not in nodo:
            cands = list(nodo)
            if len(cands) == 1:
                t = cands[0]
            else:
                sub = logits[0, mx.array(cands)].astype(mx.float32)
                p = mx.softmax(sub).tolist()
                j = int(np.argmax(p))
                t = cands[j]
                logconf += float(np.log(max(p[j], 1e-12)))
                if primero is None:
                    primero = sorted(p, reverse=True)
            nodo = nodo[t]
            pasos += 1
            if None not in nodo:
                logits = self.model(mx.array([[t]]), cache=cache)[:, -1, :]
        margen = (primero[0] - primero[1]) if primero and len(primero) > 1 else 1.0
        return nodo[None], float(np.exp(logconf)), float(margen), len(ids), pasos

    def liberar(self):
        del self.model
        self.mx.clear_cache()


class Ollama:
    """El mismo modelo servido por Ollama (la ruta del MCP): JSON con «enum» y logprobs.
    Confianza = probabilidad conjunta de los tokens de la etiqueta; margen = diferencia entre las dos
    alternativas más probables del primer token de la etiqueta."""

    def __init__(self, etiquetas, modelo="nemotron-3.5-bolt:e4b"):
        self.modelo, self.etiquetas = modelo, list(etiquetas)
        self.esquema = {"type": "object", "properties": {"etiqueta": {"type": "string", "enum": self.etiquetas}},
                        "required": ["etiqueta"]}

    def predecir(self, msgs):
        import urllib.request
        cuerpo = {"model": self.modelo, "messages": msgs, "stream": False, "think": False,
                  "format": self.esquema, "logprobs": True, "top_logprobs": 5, "keep_alive": "5m",
                  "options": {"temperature": 0, "num_ctx": 12288}}
        req = urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(cuerpo).encode(),
                                     {"Content-Type": "application/json"})
        r = json.load(urllib.request.urlopen(req, timeout=300))
        texto = r["message"]["content"]
        try:
            p = json.loads(texto)["etiqueta"]
        except Exception:
            p = next((e for e in self.etiquetas if e in texto), self.etiquetas[0])
        lp = r.get("logprobs") or []
        ini = texto.find(p, texto.find("etiqueta") + 8)
        fin, pos, sel = ini + len(p), 0, []
        for t in lp:
            a, pos = pos, pos + len(t["token"])
            if pos > ini and a < fin:
                sel.append(t)
        conf = float(np.exp(sum(t["logprob"] for t in sel))) if sel else 1.0
        tops = sorted((np.exp(x["logprob"]) for x in (sel[0].get("top_logprobs") or [])), reverse=True) if sel else []
        margen = float(tops[0] - tops[1]) if len(tops) > 1 else 1.0
        return p, conf, margen, r.get("prompt_eval_count", 0), r.get("eval_count", 0)

    def liberar(self):
        import urllib.request
        ps = json.load(urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=10))
        self.memoria_gb = max([m.get("size", 0) / 1e9 for m in ps.get("models", [])
                               if m.get("name", "").startswith(self.modelo)] or [0])
        req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
                                     json.dumps({"model": self.modelo, "keep_alive": 0}).encode(),
                                     {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=60).read()


def evaluar(clf, casos, defs, banco=None, k=0, por_etiqueta=0, vq=None, excluir_mismo=False):
    sist = sistema(defs)
    out = {}
    t0 = time.time()
    for i, c in enumerate(casos):
        ej = []
        if k:
            ej = [(t, e) for t, e, _ in banco.vecinos(vq[i], k, por_etiqueta,
                                                     c["id"] if excluir_mismo else None)]
        t1 = time.time()
        p, conf, margen, n, g = clf.predecir(mensajes(sist, c["texto"], ej))
        out[c["id"]] = {"p": p, "y": c["verdadera"], "conf": round(conf, 5), "margen": round(margen, 5),
                        "seg": round(time.time() - t1, 3), "prompt_tokens": n, "gen_tokens": g}
    seg = time.time() - t0
    return out, seg


def resumen(preds, etiquetas):
    from comun import ic_bootstrap, macro_f1, recall
    y = [v["y"] for v in preds.values()]
    p = [v["p"] for v in preds.values()]
    ac = [int(a == b) for a, b in zip(y, p)]
    _, lo, hi = ic_bootstrap(ac)
    return {"n": len(ac), "aciertos": sum(ac), "exactitud": round(sum(ac) / len(ac), 4),
            "ic95": [round(lo, 4), round(hi, 4)], "macro_f1": round(macro_f1(y, p, etiquetas), 4),
            "recall_fda": None if recall(y, p, "fuera_de_alcance") is None else round(recall(y, p, "fuera_de_alcance"), 4),
            "seg_por_texto": round(float(np.mean([v["seg"] for v in preds.values()])), 3),
            "prompt_tokens_medio": round(float(np.mean([v["prompt_tokens"] for v in preds.values()])), 1),
            "por_etiqueta": {e: round(recall(y, p, e), 3) for e in etiquetas if e in y}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--conjunto", default="dev")
    ap.add_argument("--nombre", required=True)
    ap.add_argument("--defs", default="orig")
    ap.add_argument("--k", type=int, default=0)
    ap.add_argument("--por-etiqueta", type=int, default=0)
    ap.add_argument("--adaptador", default=None)
    ap.add_argument("--limite", type=int, default=0)
    ap.add_argument("--motor", default="mlx", choices=["mlx", "ollama"])
    ap.add_argument("--modelo-ollama", default="nemotron-3.5-bolt:e4b",
                    help="modelo de Ollama (p. ej. nemotron-intenciones, el LoRA fusionado)")
    ap.add_argument("--cache-prefijo", action="store_true",
                    help="reutiliza la caché KV del system prompt entre mensajes (solo mlx)")
    args = ap.parse_args()

    defs = cargar_defs(args.defs)
    casos = cargar(f"{args.conjunto}.json")
    if args.limite:
        casos = casos[:args.limite]
    banco = vq = None
    if args.k:
        banco = Banco("train")
        vq = vectores(args.conjunto)[:len(casos)]
    import mlx.core as mx
    clf = Ollama(defs, args.modelo_ollama) if args.motor == "ollama" else Nemotron(defs, args.adaptador, cache_prefijo=args.cache_prefijo)
    pico0 = mx.get_peak_memory() if hasattr(mx, "get_peak_memory") else 0
    preds, seg = evaluar(clf, casos, defs, banco, args.k, args.por_etiqueta, vq)
    pico = (mx.get_peak_memory() if hasattr(mx, "get_peak_memory") else 0) / 1e9
    clf.liberar()
    pico = getattr(clf, "memoria_gb", pico)
    r = resumen(preds, list(defs))
    r.update({"variante": vars(args), "segundos": round(seg, 1), "memoria_pico_gb": round(pico, 2)})
    registrar({"etapa": f"evaluar-{args.conjunto}-{args.nombre}", "modelo": f"{args.modelo_ollama}-ollama" if args.motor == "ollama" else "nemotron-e4b-4bit-mlx",
               "prompt_eval_count": sum(v["prompt_tokens"] for v in preds.values()),
               "eval_count": sum(v["gen_tokens"] for v in preds.values()), "seg": round(seg, 1)})
    carpeta = RESULTADOS / args.conjunto
    carpeta.mkdir(parents=True, exist_ok=True)
    guardar({"resumen": r, "predicciones": preds}, carpeta / f"{args.nombre}.json")
    print(json.dumps({k: v for k, v in r.items() if k != "por_etiqueta"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
