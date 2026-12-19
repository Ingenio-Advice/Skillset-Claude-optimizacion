"""Genera mensajes sintéticos de clientes de NATIVO para una etiqueta, un estilo y una persona.

Dos fuentes separadas a propósito (para que el modelo que escribe la prueba no sea el que escribe el
entrenamiento):
  --rol prueba          gpt-oss:20b  -> datos/crudo_prueba.json  (de aquí salen dev y test)
  --rol entrenamiento   qwen3:14b    -> datos/crudo_entrenamiento.json

Los negativos difíciles de fuera_de_alcance usan listas de temas DISJUNTAS para prueba y
entrenamiento, de modo que la prueba mide generalización a temas que el entrenamiento no vio.
Es reanudable: si se corta, vuelve a correr y salta los lotes ya hechos.
"""
import argparse
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from comun import DATOS, chat, definiciones, descargar, guardar

ESTILOS = {
    "claro": "redactados con claridad, unos formales y otros informales, con buena ortografía",
    "ortografia": ("escritos rápido en WhatsApp: errores de ortografía, sin tildes, abreviaturas "
                   "(q, xq, pa, tmb, k), minúsculas, puntuación pobre"),
    "voz": ("como transcripción automática de una nota de voz: sin puntuación, con muletillas (eh, "
            "este, o sea, mire), palabras mal transcritas por el reconocedor de voz, frases que se "
            "repiten o se corrigen a mitad"),
    "jerga": ("con jerga y modismos colombianos de distintas regiones (parce, qué más pues, "
              "regáleme, me hace el favor, mijo, veci, ome, qué pena con usted, de una, bacano)"),
    "mixto": ("largos, con contexto de la situación, y que además mencionan de pasada un segundo "
              "tema menor; la intención PRINCIPAL debe seguir siendo inequívocamente la pedida"),
    "corto": "muy cortos (de 1 a 6 palabras), a veces solo con emojis o una palabra clave",
}

PERSONAS = [
    "empleado de oficina en una sede empresarial", "residente de un conjunto residencial",
    "estudiante universitario", "señora mayor poco acostumbrada a la tecnología",
    "joven que escribe con muchos emojis", "persona de Medellín (paisa)", "persona de Bogotá (rolo)",
    "persona de la costa Caribe (costeño)", "persona de Cali (caleño)", "trabajador de turno nocturno",
    "persona apurada y molesta", "persona muy amable y formal", "padre o madre comprando para sus hijos",
    "vigilante o portero del edificio", "persona de Pereira o el Eje Cafetero",
]

# Negativos difíciles: mensajes ajenos a NATIVO que se parecen a intenciones válidas
# (Li, Larson y Leach, LREC-COLING 2024). Listas DISJUNTAS entre prueba y entrenamiento.
TEMAS_FDA = {
    "entrenamiento": [
        "horario o precios de OTRO supermercado (D1, Ara, Éxito, Olímpica)",
        "problema con la app de Nequi o Daviplata que no tiene que ver con una compra en NATIVO",
        "pedir un domicilio de comida a un restaurante",
        "preguntar por el clima, un partido de fútbol o noticias",
        "pedir trabajo o preguntar por vacantes de empleo",
        "mensaje enviado por error que era para un familiar o amigo",
        "pedir una receta de cocina o un consejo de salud",
        "falla del internet o del plan de celular del operador",
        "cadenas, publicidad o spam",
        "pedir ayuda con una tarea escolar o una pregunta de cultura general",
    ],
    "prueba": [
        "factura de servicios públicos (agua, luz, gas) o la empresa de energía",
        "citas médicas, la EPS o medicamentos de farmacia",
        "transporte: bus, taxi, Uber, parqueadero",
        "arriendo del apartamento o la administración del conjunto (cuotas, portería, zonas comunes)",
        "ofrecer una rifa, un préstamo o una inversión",
        "bromas, coqueteo o preguntas personales a la asistente",
        "una compra en otra tienda o app de autopago o de domicilios (Rappi, Merqueo, OXXO)",
        "reclamos a su empleador: nómina, casino del trabajo, turnos",
        "política, religión o temas de opinión",
        "tarjeta bloqueada o cobro raro del banco en otro comercio que no es NATIVO",
    ],
}

ESQUEMA = {"type": "object", "properties": {"mensajes": {"type": "array", "items": {"type": "string"}}},
           "required": ["mensajes"]}


def contexto_negocio(defs):
    return ("NATIVO es una cadena de minimercados de autoservicio en Colombia, instalados dentro de "
            "empresas, conjuntos residenciales y universidades: el cliente escoge, escanea en una "
            "pantalla de autopago y paga sin cajero. Nati es la asistente de WhatsApp de NATIVO. "
            "Estas son TODAS las intenciones que Nati distingue:\n"
            + "\n".join(f"- {k}: {v}" for k, v in defs.items()))


def prompt_lote(defs, etiqueta, estilo, persona, n, tema=None):
    base = contexto_negocio(defs)
    if tema:
        objetivo = (f"Escribe {n} mensajes distintos que un cliente le mandaría POR ERROR o por curiosidad "
                    f"a Nati sobre este tema ajeno a NATIVO: {tema}. Deben ser NEGATIVOS DIFÍCILES: "
                    "que usen palabras que suenan a una intención válida (pago, horario, precio, "
                    "factura, tarjeta, cobro, producto, nevera, persona…) pero que en realidad NO "
                    "sean sobre los minimercados NATIVO, así que su intención es fuera_de_alcance.")
    else:
        objetivo = (f"Escribe {n} mensajes distintos de clientes cuya intención PRINCIPAL sea "
                    f"«{etiqueta}» ({defs[etiqueta]}). Que se distingan claramente de las demás "
                    "intenciones de la lista; incluye casos cercanos a la frontera con otras "
                    "intenciones parecidas, pero que sigan siendo inequívocamente de esta.")
    return (f"{base}\n\n{objetivo}\n\nEstilo: {ESTILOS[estilo]}.\nQuién escribe: {persona}.\n"
            "Reglas: varía productos, situaciones, longitud y forma de empezar (no todos con «hola» ni "
            "con «Nati»); no copies las palabras de la definición; no escribas el nombre de la "
            "etiqueta; no numeres; cada mensaje es un texto completo como llegaría a WhatsApp. "
            'Responde solo JSON {"mensajes": [...]}.')


def lotes(rol, defs, n_por_lote, semilla):
    rng = random.Random(semilla)
    out = []
    for e in defs:
        for estilo in ESTILOS:
            out.append({"etiqueta": e, "estilo": estilo, "persona": rng.choice(PERSONAS), "tema": None})
    for tema in TEMAS_FDA[rol]:
        estilo = rng.choice(list(ESTILOS))
        out.append({"etiqueta": "fuera_de_alcance", "estilo": estilo, "persona": rng.choice(PERSONAS),
                    "tema": tema})
    for i, l in enumerate(out):
        l["lote"] = i
        l["n"] = n_por_lote
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rol", choices=["prueba", "entrenamiento"], required=True)
    ap.add_argument("--n", type=int, default=0, help="mensajes por lote (por defecto 6 prueba, 10 entren.)")
    ap.add_argument("--hilos", type=int, default=3)
    ap.add_argument("--semilla", type=int, default=0)
    ap.add_argument("--limite-lotes", type=int, default=0)
    args = ap.parse_args()
    modelo = "gpt-oss:20b" if args.rol == "prueba" else "qwen3:14b"
    n = args.n or (6 if args.rol == "prueba" else 10)
    think = "low" if modelo.startswith("gpt-oss") else False
    defs = definiciones()
    ruta = DATOS / f"crudo_{args.rol}.json"
    hechos = json.load(open(ruta)) if ruta.exists() else {"modelo": modelo, "lotes": {}}
    pend = [l for l in lotes(args.rol, defs, n, args.semilla) if str(l["lote"]) not in hechos["lotes"]]
    if args.limite_lotes:
        pend = pend[:args.limite_lotes]
    print(f"{modelo}: {len(pend)} lotes pendientes", flush=True)

    def uno(l):
        p = prompt_lote(defs, l["etiqueta"], l["estilo"], l["persona"], l["n"], l["tema"])
        for intento in range(3):
            try:
                txt = chat(modelo, [{"role": "user", "content": p}], formato=ESQUEMA, think=think,
                           opciones={"temperature": 1.0, "top_p": 0.95, "seed": 1000 * args.semilla
                                     + 17 * l["lote"] + intento, "num_ctx": 8192},
                           etapa=f"generar-{args.rol}")
                ms = json.loads(txt)["mensajes"]
                ms = [m.strip() for m in ms if isinstance(m, str) and 2 <= len(m.strip()) <= 600]
                if ms:
                    return l, ms
            except Exception as ex:  # noqa: BLE001
                print(f"  lote {l['lote']} intento {intento}: {ex}", file=sys.stderr, flush=True)
        return l, []

    with ThreadPoolExecutor(args.hilos) as pool:
        futs = [pool.submit(uno, l) for l in pend]
        for k, f in enumerate(as_completed(futs), 1):
            l, ms = f.result()
            hechos["lotes"][str(l["lote"])] = {**l, "mensajes": ms}
            if k % 5 == 0 or k == len(pend):
                guardar(hechos, ruta)
                print(f"  {k}/{len(pend)}", flush=True)
    guardar(hechos, ruta)
    descargar(modelo)
    total = sum(len(x["mensajes"]) for x in hechos["lotes"].values())
    print(f"listo: {total} mensajes en {ruta}", flush=True)


if __name__ == "__main__":
    main()
