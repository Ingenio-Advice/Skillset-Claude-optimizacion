"""Genera N primeros mensajes de cliente con el mismo prompt de evaluar.py de Nati, para un modelo dado.

Uso: python generar_clientes.py <dir_nati> <dir_salida> <modelo> <N>
Mismas semillas para todos los modelos: la conversación n tiene la misma persona, ánimo, sede e intención.
No escribe nada en el proyecto de Nati (NATI_DATOS apunta a la salida).
"""
import json
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

NATI, OUT, MOD, N = sys.argv[1], Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
OUT.mkdir(parents=True, exist_ok=True)
os.environ["NATI_DATOS"] = str(OUT)
os.environ["NATI_MODELO"] = MOD
sys.path.insert(0, NATI)

import comun  # noqa: E402
from evaluar import ANIMOS, DIFICILES, FORMAS, PERSONAS, REGIONES, actor_de  # noqa: E402
from generar import CIUDADES, PRODUCTOS, SEDES  # noqa: E402

SEMILLA, P_DIFICIL = 11, 0.2
intenciones = comun.cargar_json(Path(NATI) / "piloto.json")["intenciones"]
por_id = {i["id"]: i for i in intenciones}
negocio = [i for i in intenciones if i["id"] != "fuera_de_alcance"]


def una(n):
    rng = random.Random(SEMILLA * 100003 + n)
    dificil = rng.choice(list(DIFICILES)) if rng.random() < P_DIFICIL else None
    A = por_id["fuera_de_alcance"] if rng.random() < 0.07 else rng.choice(negocio)
    ctx = actor_de(A).format(sede=rng.choice(SEDES), ciudad=rng.choice(CIUDADES))
    sistema = (f"Haces de cliente en una prueba. Eres {rng.choice(PERSONAS)}, {rng.choice(REGIONES)}, "
               f"estás {rng.choice(ANIMOS)} y {rng.choice(FORMAS)}. {ctx} "
               "Escribes por WhatsApp a Nati, la asistente virtual de NATIVO. Devuelve SOLO tu mensaje, sin comillas "
               "ni explicaciones.")
    situacion = (f"Lo que quieres decir o pedir: {A['descripcion']} "
                 f"(si sirve, el producto es {rng.choice(PRODUCTOS)}).")
    if dificil:
        otra = rng.choice([i for i in negocio if i["id"] != A["id"]])
        situacion += " " + DIFICILES[dificil].format(otra=otra["descripcion"].lower())
    msgs = [{"role": "system", "content": sistema},
            {"role": "user", "content": situacion + "\nEscribe tu primer mensaje."}]
    t0 = time.time()
    try:
        texto = comun.chat(msgs, temperatura=1.0, etapa="benchmark").strip().strip('"')
    except Exception as e:  # noqa: BLE001
        return {"n": n, "error": str(e)}
    return {"n": n, "verdadera": A["id"], "descripcion": A["descripcion"], "dificil": dificil,
            "texto": texto, "segundos": round(time.time() - t0, 2)}


t0 = time.time()
with ThreadPoolExecutor(2) as ex:
    filas = list(ex.map(una, range(N)))
(OUT / "mensajes.jsonl").write_text("\n".join(json.dumps(f, ensure_ascii=False) for f in filas) + "\n", encoding="utf-8")
comun.soltar_modelo()
print(json.dumps({"modelo": MOD, "mensajes": len(filas), "errores": sum("error" in f for f in filas),
                  "minutos": round((time.time() - t0) / 60, 1)}))
