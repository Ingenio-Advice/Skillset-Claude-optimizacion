"""Un modelo juez dice si cada mensaje expresa la intención pedida. Uso: python juzgar.py <dir_nati> <mensajes.jsonl> <juez> <salida.jsonl>"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

NATI, ENT, JUEZ, SAL = sys.argv[1], Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
os.environ["NATI_DATOS"] = str(SAL.parent)
os.environ["NATI_MODELO"] = JUEZ
sys.path.insert(0, NATI)
import comun  # noqa: E402

ESQ = {"type": "object", "properties": {"coincide": {"type": "boolean"}}, "required": ["coincide"]}
filas = [json.loads(l) for l in ENT.read_text(encoding="utf-8").splitlines() if l.strip()]
filas = [f for f in filas if "error" not in f]


def juzgar(f):
    p = ("Un cliente le escribió por WhatsApp a la asistente virtual de un minimercado de autoservicio:\n"
         f"«{f['texto']}»\n\n"
         f"¿Lo principal que dice o pide este mensaje es esto?: «{f['descripcion']}»\n"
         "Ignora el tono, los errores de ortografía y lo que mencione de pasada. "
         'Responde solo JSON: {"coincide": true} o {"coincide": false}.')
    try:
        r = comun.chat_json([{"role": "user", "content": p}], ESQ, temperatura=0.0, etapa="juez")
        return {"n": f["n"], "coincide": bool(r.get("coincide"))}
    except Exception as e:  # noqa: BLE001
        return {"n": f["n"], "error": str(e)}


with ThreadPoolExecutor(2) as ex:
    res = list(ex.map(juzgar, filas))
SAL.write_text("\n".join(json.dumps(r) for r in res) + "\n", encoding="utf-8")
comun.soltar_modelo()
print(json.dumps({"juez": JUEZ, "mensajes": len(res), "coinciden": sum(r.get("coincide", False) for r in res)}))
