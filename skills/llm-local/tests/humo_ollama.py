#!/usr/bin/env python3
"""Prueba de humo contra Ollama real, de punta a punta por JSON-RPC/stdio.

5 cuentas (Qwen3) y 5 extracciones (Nemotron) del banco del torneo, más una llamada a las otras
tres herramientas. Usa un registro aislado (no ensucia el del repartidor). Mide segundos y aciertos.
  python3 skills/llm-local/tests/humo_ollama.py [--solo extraer|cuentas|otras]
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata

AQUI = os.path.dirname(os.path.abspath(__file__))
SERVIDOR = os.path.join(AQUI, "..", "scripts", "servidor_mcp.py")
BANCO = "/Users/jj/Developer/skills-optimizacion/benchmarks/torneo-modelos-2026-12/tareas"

ESQ_APU = {"type": "object", "properties": {"componentes": {"type": "array", "items": {
    "type": "object", "properties": {
        "descripcion": {"type": "string"}, "consumo": {"type": "number"},
        "desperdicio": {"type": "number"}, "precio": {"type": "number"}},
    "required": ["descripcion", "consumo", "desperdicio", "precio"]}}}, "required": ["componentes"]}


def leer(nombre):
    with open(os.path.join(BANCO, nombre)) as f:
        return [json.loads(l) for l in f]


def norm(s):
    s = unicodedata.normalize("NFKD", str(s).lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in s if not unicodedata.combining(c))).strip()


def cerca(a, b, tol):
    return isinstance(a, (int, float)) and abs(a - b) <= max(tol * abs(b), 1e-9 if b < 1 else 1.0)


class Cliente:
    def __init__(self, cache):
        env = dict(os.environ, LOCAL_MCP_CACHE=cache)
        self.p = subprocess.Popen([sys.executable, SERVIDOR], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        self.n = 0
        self.pedir("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "humo", "version": "1"}})
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")

    def pedir(self, metodo, params):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": metodo, "params": params}) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())["result"]

    def llamar(self, nombre, **args):
        t = time.time()
        r = self.pedir("tools/call", {"name": nombre, "arguments": args})
        return r["content"][0]["text"], r["isError"], time.time() - t

    def cerrar(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)


def principal():
    solo = sys.argv[sys.argv.index("--solo") + 1] if "--solo" in sys.argv else None
    cache = tempfile.mkdtemp(prefix="humo_local_")
    c = Cliente(cache)
    resumen = {}
    if solo in (None, "extraer"):
        tiempos, puntos, total = [], 0, 0
        for x in leer("extraccion.jsonl")[:5]:
            txt, err, seg = c.llamar("local_extraer", texto=x["texto"], esquema=ESQ_APU, privado=True)
            tiempos.append(seg)
            try:
                comps = json.loads(txt.split("\n\n[local")[0])["componentes"]
            except Exception:
                comps = []
            for k in x["componentes"]:
                total += 4
                m = max(comps, key=lambda e: len(set(norm(e.get("descripcion", "")).split()) & set(norm(k["descripcion"]).split())), default={})
                puntos += bool(m) and len(set(norm(m.get("descripcion", "")).split()) & set(norm(k["descripcion"]).split())) >= 1
                puntos += cerca(m.get("consumo"), k["consumo"], 0.001)
                puntos += cerca(m.get("desperdicio"), k["desperdicio"], 0.001)
                puntos += cerca(m.get("precio"), k["precio"], 0.0005)
            print(f"extraer #{x['id']}: {seg:.1f} s {'ERROR ' + txt[:120] if err else 'ok'}", flush=True)
        resumen["extraer"] = (f"{puntos}/{total} campos", round(sum(tiempos) / len(tiempos), 1))
    if solo in (None, "otras"):
        t, e, s = c.llamar("local_clasificar", textos=["nati cuanto vale el tinto", "me cobraron doble el pan"],
                           etiquetas=["precio", "cobro_doble_o_errado", "horario"], privado=True)
        print(f"clasificar: {s:.1f} s {'ERROR' if e else 'ok'}\n{t}", flush=True)
        resumen["clasificar"] = ("error" if e else "ok", round(s, 1))
        readme = os.path.join(AQUI, "..", "SKILL.md")
        t, e, s = c.llamar("local_resumir", rutas=[readme], pregunta="¿Qué modelo usa y cuánta memoria ocupa?", privado=True)
        print(f"resumir: {s:.1f} s {'ERROR' if e else 'ok'}\n{t}", flush=True)
        resumen["resumir"] = ("error" if e else "ok", round(s, 1))
        t, e, s = c.llamar("local_segunda_opinion", pregunta="¿Cuánto es 17,5 % de $1.200.000?",
                           respuesta_a="$210.000", respuesta_b="$21.000")
        print(f"segunda_opinion: {s:.1f} s {'ERROR' if e else 'ok'}\n{t[:300]}", flush=True)
        resumen["segunda_opinion"] = ("error" if e else "ok", round(s, 1))
    if solo in (None, "cuentas"):
        vistos, elegidas = set(), []
        for x in leer("cuentas.jsonl"):
            if x["tipo"] not in vistos and len(elegidas) < 5:
                vistos.add(x["tipo"])
                elegidas.append(x)
        bien, tiempos = 0, []
        for x in elegidas:
            txt, err, seg = c.llamar("local_cuentas", enunciado=x["enunciado"], privado=True)
            tiempos.append(seg)
            try:
                r = json.loads(txt.split("\n\n[Cifra")[0])["respuesta"]
            except Exception:
                r = None
            ok = cerca(r, x["respuesta"], 0.002)
            bien += ok
            print(f"cuentas #{x['id']} ({x['tipo']}): {seg:.1f} s, obtuvo {r}, esperado {x['respuesta']} -> {'OK' if ok else 'MAL'}", flush=True)
        resumen["cuentas"] = (f"{bien}/{len(elegidas)}", round(sum(tiempos) / len(tiempos), 1))
    c.cerrar()
    print("\nRESUMEN (acierto, segundos medios por llamada):", json.dumps(resumen, ensure_ascii=False))
    with open(os.path.join(cache, "registro.jsonl")) as f:
        filas = [json.loads(l) for l in f]
    print(f"registro aislado: {len(filas)} filas; ejemplo: {json.dumps(filas[-1], ensure_ascii=False)}")
    print("ps de Ollama al final:", subprocess.run(["curl", "-s", "127.0.0.1:11434/api/ps"], capture_output=True, text=True).stdout[:200])


if __name__ == "__main__":
    principal()
