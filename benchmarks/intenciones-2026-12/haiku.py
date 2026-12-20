"""Haiku 5.5 como último escalón: mide su exactitud con el mismo prompt (definiciones) que Nemotron.

Se llama igual que el MCP (Claude Code no interactivo, `claude -p`), pero sin herramientas ni MCP,
con un system prompt corto. Presupuesto duro: 2.000 llamadas en todo el estudio (se cuentan en
resultados/tokens.jsonl). Reanudable: lo ya clasificado no se vuelve a pedir.

    python haiku.py --conjunto dev --defs contrastiva [--ids id1 id2 ...] [--hilos 4]
"""
import argparse
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from comun import REGISTRO, RESULTADOS, cargar, guardar, registrar
from evaluar import cargar_defs, sistema

MODELO = "claude-haiku-5-5"
PRESUPUESTO = 2000
_candado = threading.Lock()


def usadas():
    if not REGISTRO.exists():
        return 0
    return sum(1 for linea in open(REGISTRO) if '"etapa": "haiku' in linea)


def llamar(sist, texto, etiquetas, cwd, sin_mcp):
    tarea = (f"TEXTO:\n{texto}\n\n¿Cuál es la etiqueta? Responde SOLO con JSON "
             "{\"etiqueta\": \"...\"}, con una etiqueta de la lista.")
    cmd = ["claude", "-p", tarea, "--model", MODELO, "--output-format", "json", "--tools", "",
           "--max-turns", "1", "--strict-mcp-config", "--mcp-config", sin_mcp,
           "--disable-slash-commands", "--setting-sources", "project", "--no-session-persistence",
           "--system-prompt", sist]
    t0 = time.time()
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=300)
    seg = time.time() - t0
    try:
        datos = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None, seg, {}
    uso = datos.get("usage") or {}
    texto_r = datos.get("result") or ""
    m = re.search(r'"etiqueta"\s*:\s*"([^"]+)"', texto_r)
    p = m.group(1) if m and m.group(1) in etiquetas else "invalida"
    return p, seg, {"entrada": uso.get("input_tokens", 0) + uso.get("cache_creation_input_tokens", 0)
                    + uso.get("cache_read_input_tokens", 0), "salida": uso.get("output_tokens", 0),
                    "costo_usd": datos.get("total_cost_usd")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--conjunto", required=True)
    ap.add_argument("--defs", default="contrastiva")
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--hilos", type=int, default=4)
    args = ap.parse_args()
    defs = cargar_defs(args.defs)
    etiquetas = list(defs)
    sist = sistema(defs)
    casos = cargar(f"{args.conjunto}.json")
    if args.ids:
        casos = [c for c in casos if c["id"] in set(args.ids)]
    ruta = RESULTADOS / args.conjunto / f"haiku_{args.defs}.json"
    preds = json.load(open(ruta))["predicciones"] if ruta.exists() else {}
    pendientes = [c for c in casos if c["id"] not in preds]
    disponibles = PRESUPUESTO - usadas()
    if len(pendientes) > disponibles:
        raise SystemExit(f"Presupuesto: faltan {len(pendientes)} llamadas y quedan {disponibles}.")
    cwd = tempfile.mkdtemp(prefix="haiku-")
    sin_mcp = os.path.join(cwd, "sin_mcp.json")
    open(sin_mcp, "w").write('{"mcpServers": {}}')
    hechas = [0]

    def uno(c):
        p, seg, uso = llamar(sist, c["texto"], etiquetas, cwd, sin_mcp)
        registrar({"etapa": f"haiku-{args.conjunto}", "modelo": MODELO, "id": c["id"],
                   "prompt_eval_count": uso.get("entrada"), "eval_count": uso.get("salida"),
                   "costo_usd": uso.get("costo_usd"), "seg": round(seg, 2), "ok": p is not None})
        if p is None:
            return
        with _candado:
            preds[c["id"]] = {"p": p, "y": c["verdadera"], "conf": 1.0, "margen": 1.0, "seg": seg,
                              "prompt_tokens": uso.get("entrada"), "gen_tokens": uso.get("salida")}
            hechas[0] += 1
            if hechas[0] % 20 == 0:
                guardar({"predicciones": preds}, ruta)
                print(f"  {hechas[0]}/{len(pendientes)}", flush=True)

    with ThreadPoolExecutor(args.hilos) as ex:
        list(ex.map(uno, pendientes))
    ac = [r["p"] == r["y"] for r in preds.values()]
    res = {"n": len(ac), "aciertos": sum(ac), "exactitud": sum(ac) / max(len(ac), 1),
           "seg_por_texto": sum(r["seg"] for r in preds.values()) / max(len(ac), 1)}
    guardar({"resumen": res, "predicciones": preds}, ruta)
    print(json.dumps(res), flush=True)


if __name__ == "__main__":
    main()
