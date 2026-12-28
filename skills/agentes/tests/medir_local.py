"""Medición con los modelos de verdad (no es una prueba automática). Carga Nemotron y, si cabe, gpt-oss.

  python3 skills/agentes/tests/medir_local.py <carpeta del repo> <encargos.json>

encargos.json: {"paquetes": ["encargo de programar", …], "preguntas": [["pregunta", "expresión que debe
traer la respuesta"], …]}. Se niega con un render en curso, no emite boletas ni escribe en el registro,
y descarga los modelos al terminar.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import agentes as A  # noqa: E402

GRANDE = A.SEGUNDOS["gpt-oss"][0]


def parar_si_hay_render():
    motivo = A.recursos.render()
    if motivo:
        sys.exit(f"No mido: {motivo}")


def preguntar(modelo, preguntas):
    for pregunta, espera in preguntas:
        parar_si_hay_render()
        t0, A._tl.limite_t = time.time(), time.time() + 60
        A._tl.segundo = ("gpt-oss", A.SEGUNDOS["gpt-oss"]) if modelo == GRANDE else None
        try:
            r = A.subagente(pregunta, "medir", FUNCIONES, ESQUEMAS)[0]
        except (OSError, ValueError) as e:
            r = f"NO_TERMINÓ ({type(e).__name__})"
        bien = bool(re.search(espera, r)) and not A.sin_terminar(r)
        print(f"\n[{'BIEN' if bien else 'MAL'}] {modelo} {time.time() - t0:.0f} s | {pregunta[:90]}\n{r[:500]}", flush=True)
    A._tl.segundo = A._tl.limite_t = None


if __name__ == "__main__":
    A.CFG.update({"dir": os.path.abspath(sys.argv[1]), "max_pasos": 6, "segundo_local": False})
    A.registrar = lambda *a, **k: None
    with open(sys.argv[2], encoding="utf-8") as fh:
        casos = json.load(fh)
    ESQUEMAS, FUNCIONES = A.herramientas_disponibles()
    parar_si_hay_render()
    print(f"memoria libre {A.recursos.memoria_libre_gb():.1f} GB, tarjeta {A.recursos.uso_tarjeta()} %; "
          f"{GRANDE}: {A.recursos.ocupada(GRANDE) or 'cabe'}")
    try:
        for tarea in casos.get("paquetes", []):
            parar_si_hay_render()
            t0, A._tl.limite_t = time.time(), time.time() + A.LIMITE_BOLETA_S
            texto, error = A.preparar.paquete(tarea, A.CFG["dir"], A.chat_json)
            A._tl.limite_t = None
            print(f"\n=== paquete en {time.time() - t0:.0f} s, error: {error}\n{texto}", flush=True)
        preguntar(A.MODELO, casos.get("preguntas", []))
        A._post_json(A.OLLAMA_URL + "/api/generate", {"model": A.MODELO, "keep_alive": 0}, 10)
        time.sleep(3)
        motivo = A.recursos.ocupada(GRANDE)
        print(f"\nsin Nemotron, {GRANDE}: {motivo or 'cabe'} ({A.recursos.memoria_libre_gb():.1f} GB libres)")
        if not motivo:
            preguntar(GRANDE, casos.get("preguntas", [])[-1:])
    finally:
        for m in (A.MODELO, GRANDE):
            try:
                A._post_json(A.OLLAMA_URL + "/api/generate", {"model": m, "keep_alive": 0}, 10)
            except OSError:
                pass
