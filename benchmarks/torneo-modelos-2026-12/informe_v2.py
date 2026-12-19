"""Informe del torneo corregido (ver AUDITORIA.md).

Los cuatro modelos dudosos (Phi-4, Mistral, DeepSeek, Gemma) se repitieron con el protocolo corregido en
resultados_v2/. Qwen3, Nemotron y gpt-oss se toman de resultados/ (su corrida original no tuvo esas fallas).
Las cuentas se califican por categoría: bien, error de formato colombiano (mil veces arriba o abajo),
sin respuesta, error de conexión o tiempo, y mal.

  python3 informe_v2.py
"""
import json, random, re, statistics
from pathlib import Path
from torneo import AQUI, TAREAS, leer, norm, cerca

V1, V2 = AQUI / "resultados", AQUI / "resultados_v2"
DUDOSOS = {"phi4-reasoning_14b", "mistral-small3.2_24b", "deepseek-r1_8b", "gemma4_12b"}
MODELOS = ["qwen3_14b", "nemotron-3.5-bolt_e4b", "gpt-oss_20b"] + sorted(DUDOSOS)


def origen(mod, tarea):
    p = V2 / mod / f"{tarea}.jsonl"
    return p if mod in DUDOSOS and p.exists() else V1 / mod / f"{tarea}.jsonl"


def categoria(r, clave):
    if r.get("error"):
        return "error"
    v = (r.get("json") or {}).get("respuesta")
    if not isinstance(v, (int, float)):
        return "sin_respuesta"
    if cerca(v, clave, 0.002):
        return "bien"
    if cerca(v * 1000, clave, 0.002) or cerca(v / 1000, clave, 0.002):
        return "formato"
    return "mal"


def main():
    cuentas = {x["id"]: x for x in leer(TAREAS / "cuentas.jsonl")}
    ext = {x["id"]: x for x in leer(TAREAS / "extraccion.jsonl")}
    red = {x["id"]: x for x in leer(TAREAS / "redaccion.jsonl")}
    filas, por_tipo, ciegas = [], {}, {}
    for mod in MODELOS:
        rs = leer(origen(mod, "cuentas"))
        cat = {k: 0 for k in ("bien", "formato", "sin_respuesta", "error", "mal")}
        for r in rs:
            c = categoria(r, cuentas[r["id"]]["respuesta"])
            cat[c] += 1
            t = por_tipo.setdefault(cuentas[r["id"]]["tipo"], {}).setdefault(mod, [0, 0])
            t[0] += c == "bien"; t[1] += 1
        ok = total = 0
        rx = leer(origen(mod, "extraccion"))
        for r in rx:
            comps = (r.get("json") or {}).get("componentes") or []
            for c in ext[r["id"]]["componentes"]:
                total += 4
                pal = set(norm(c["descripcion"]).split())
                m = max(comps, key=lambda e: len(set(norm(e.get("descripcion", "")).split()) & pal), default={})
                ok += bool(m) and len(set(norm(m.get("descripcion", "")).split()) & pal) >= 1
                ok += cerca(m.get("consumo"), c["consumo"], 0.001)
                ok += cerca(m.get("desperdicio"), c["desperdicio"], 0.001)
                ok += cerca(m.get("precio"), c["precio"], 0.0005)
        filas.append({"modelo": mod, "corrida": "v2" if mod in DUDOSOS else "v1", "cuentas": cat,
                      "cuentas_seg_mediana": statistics.median([r.get("segundos", 0) for r in rs]) if rs else None,
                      "extraccion": f"{100 * ok / total:.1f} %" if total else "—",
                      "extraccion_errores": sum(1 for r in rx if r.get("error"))})
        for r in leer(origen(mod, "redaccion")):
            tx = re.sub(r"<think>.*?</think>", "", r.get("texto", ""), flags=re.S).strip()
            if "TEXTO FINAL:" in tx:
                tx = tx.rsplit("TEXTO FINAL:", 1)[1].strip()
            ciegas.setdefault(r["id"], []).append((mod, tx))
    json.dump({"filas": filas, "cuentas_por_tipo": por_tipo}, open(AQUI / "informe_v2.json", "w"), ensure_ascii=False, indent=1)
    for f in filas:
        print(f)
    print(json.dumps(por_tipo))
    # redacción a ciegas, solo la respuesta final de cada modelo
    rnd, clave = random.Random(11), {}
    md = ["# Redacción a ciegas (versión corregida)\n", "Califica cada texto de 1 a 5. No mires clave_redaccion_v2.json hasta terminar.\n"]
    for i, textos in sorted(ciegas.items()):
        rnd.shuffle(textos)
        md.append(f"\n## {i + 1}. {red[i]['tema']}\n\n> {red[i]['pedido']}\n")
        for k, (mod, tx) in enumerate(textos):
            letra = "ABCDEFG"[k]
            clave[f"{i + 1}{letra}"] = mod
            if len(tx) > 2500:
                print("OJO: texto largo, posible razonamiento colado:", mod, i, len(tx))
            md.append(f"\n**{letra}.**\n\n{tx}\n")
    (AQUI / "redaccion_a_ciegas_v2.md").write_text("\n".join(md))
    json.dump(clave, open(AQUI / "clave_redaccion_v2.json", "w"), indent=1)


if __name__ == "__main__":
    main()
