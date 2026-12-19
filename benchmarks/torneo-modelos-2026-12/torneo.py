"""Torneo de modelos locales (Ollama) con tareas reales de Ingenio.

  python3 torneo.py preparar            arma tareas/*.jsonl (deterministas, semilla fija)
  python3 torneo.py correr <modelo>     corre las 4 tareas con un modelo y lo descarga al final
  python3 torneo.py informe             califica y escribe informe.md + redaccion_a_ciegas.md
"""
import csv, json, os, random, re, sys, time, unicodedata, urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
TAREAS, RES = AQUI / "tareas", Path(os.environ.get("TORNEO_RES", AQUI / "resultados"))
LIMITE = int(os.environ.get("TORNEO_LIMITE", "100000"))
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
# Protocolo corregido tras la auditoría (AUDITORIA.md): muestreo recomendado por el fabricante,
# razonamiento libre en las cuentas (sin JSON forzado) y más margen de tiempo y contexto.
V2 = os.environ.get("TORNEO_V2") == "1"
SOLO = set(filter(None, os.environ.get("TORNEO_TAREAS", "").split(",")))
NATI = Path("/Users/jj/Developer/JM y GF Café/nativo-minimarket/.claude/worktrees/compassionate-davinci-6ee619/herramientas/nati")
BENCH = AQUI.parent
APU_CSV = Path("/Users/jj/EyA-Herramientas/.claude/worktrees/casa-lolo-dxf-plano-9077ac/base-costos-eya/apu_componentes.csv")


# ---------------------------------------------------------------- utilidades
def post(ruta, cuerpo, espera=900):
    req = urllib.request.Request(OLLAMA + ruta, json.dumps(cuerpo).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=espera) as r:
        return json.loads(r.read())


def pesos(x):  # 182850 -> "$182.850"
    return "$" + f"{round(x):,}".replace(",", ".")


def dec(x):  # 0.025 -> "0,025"
    s = f"{x:.4f}".rstrip("0").rstrip(".")
    return s.replace(".", ",")


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def escribir(nombre, filas):
    TAREAS.mkdir(parents=True, exist_ok=True)
    with open(TAREAS / nombre, "w") as f:
        for i, x in enumerate(filas):
            f.write(json.dumps({"id": i, **x}, ensure_ascii=False) + "\n")


def leer(p):
    return [json.loads(l) for l in open(p)] if Path(p).exists() else []


# ---------------------------------------------------------------- preparar
def apus():
    grupos = {}
    for r in csv.DictReader(open(APU_CSV)):
        c = num(r["consumo_original"]) or num(r["consumo_cacheado"])
        d = num(r["desperdicio_original"]) or 0.0
        p = num(r["precio_unitario_original"]) or num(r["precio_cacheado"])
        s = num(r["subtotal_original"]) or num(r["subtotal_cacheado"])
        if not (c and p and s) or abs(c * (1 + d) * p - s) > max(1, 0.002 * s):
            continue
        k = (r["id_documento"], r["codigo_actividad"])
        grupos.setdefault(k, {"actividad": r["descripcion_actividad"], "comp": []})
        c, d, p = round(c, 4), round(d, 4), round(p)  # lo mismo que se muestra en el texto
        grupos[k]["comp"].append({"descripcion": r["descripcion_componente"], "tipo": r["tipo_componente"],
                                  "consumo": c, "desperdicio": d, "precio": p, "subtotal": c * (1 + d) * p})
    return [g for g in grupos.values() if 3 <= len(g["comp"]) <= 6 and len({x["descripcion"] for x in g["comp"]}) == len(g["comp"])]


def preparar():
    rnd = random.Random(7)
    # 1. Clasificación de Nati
    piloto = json.load(open(NATI / "piloto.json"))["intenciones"]
    intenciones = {i["id"]: i["descripcion"] for i in piloto}
    intenciones["fuera_de_alcance"] = "El mensaje no tiene que ver con NATIVO o pide algo que Nati no atiende."
    filas = []
    for gen in ("nemotron-3.5-bolt_e4b", "qwen3_14b"):
        ms = [m for m in leer(BENCH / gen / "mensajes.jsonl") if m.get("texto")]
        for m in rnd.sample(ms, 60):
            filas.append({"origen": gen, "texto": m["texto"], "verdadera": m["verdadera"]})
    escribir("clasificacion.jsonl", filas)
    json.dump(intenciones, open(TAREAS / "intenciones.json", "w"), ensure_ascii=False, indent=1)

    # 2. Cuentas (respuesta numérica conocida)
    grupos = apus()
    rnd.shuffle(grupos)
    cuentas = []
    for g in grupos[:5]:
        x = rnd.choice(g["comp"])
        cuentas.append({"tipo": "apu_componente", "respuesta": x["subtotal"], "enunciado":
            f"En el APU de «{g['actividad']}», el componente «{x['descripcion']}» tiene un consumo de {dec(x['consumo'])} por unidad de actividad, "
            f"un desperdicio de {dec(x['desperdicio'] * 100)} % y un precio unitario de {pesos(x['precio'])}. "
            "¿Cuánto cuesta ese componente por unidad de actividad, incluido el desperdicio? Responde en pesos."})
    for g in grupos[5:10]:
        lineas = "\n".join(f"- {x['descripcion']}: consumo {dec(x['consumo'])}, desperdicio {dec(x['desperdicio'] * 100)} %, precio {pesos(x['precio'])}" for x in g["comp"])
        cuentas.append({"tipo": "apu_total", "respuesta": sum(x["subtotal"] for x in g["comp"]), "enunciado":
            f"APU de «{g['actividad']}» (cantidades por unidad de actividad):\n{lineas}\n"
            "El costo de cada componente es consumo por (1 + desperdicio) por precio. ¿Cuál es el costo directo total por unidad de actividad? Responde en pesos."})
    for _ in range(5):
        cd = rnd.randrange(20, 900) * 1_000_000 + rnd.randrange(0, 999) * 1000
        cuentas.append({"tipo": "aiu", "respuesta": cd * 1.25 + 0.19 * 0.05 * cd, "enunciado":
            f"Una obra tiene un costo directo de {pesos(cd)}. Se le suma AIU: administración 15 %, imprevistos 5 % y utilidad 5 %, todos sobre el costo directo. "
            "El IVA del 19 % se cobra únicamente sobre la utilidad. ¿Cuál es el valor total de la cotización? Responde en pesos."})
    for i in range(5):
        v = rnd.randrange(80, 600) * 1_000_000
        p = rnd.choice([3, 4, 5, 6, 8])
        m = round(v * p / 100 * (0.8 if i % 2 else 1.25), -5)
        cuentas.append({"tipo": "canon", "respuesta": max(m, v * p / 100), "enunciado":
            f"El contrato con el centro comercial dice: «el arrendatario pagará como canon mensual {pesos(m)} o el {p} % de sus ventas brutas del mes, el que resulte mayor». "
            f"Este mes las ventas brutas fueron {pesos(v)}. ¿Cuánto es el canon del mes? Responde en pesos."})
    for _ in range(5):
        n, f = rnd.randrange(200, 1500), rnd.choice([1500, 2000, 2500, 3000])
        g, fg = rnd.randrange(30, 300), rnd.choice([2000, 3000, 3500])
        flete = g * rnd.randrange(9000, 18000)
        costo = round(flete * rnd.choice([0.78, 0.82, 0.85, 0.9]))
        cuentas.append({"tipo": "ingreso_propio", "respuesta": n * f + g * fg + (flete - costo), "enunciado":
            f"En el mes, un nodo logístico recibió {n} paquetes con guía existente, cobrando un fee de {pesos(f)} por paquete. "
            f"Además generó {g} guías propias, por las que cobró un fee de {pesos(fg)} cada una y cobró a los clientes un flete total de {pesos(flete)}; "
            f"la transportadora le facturó {pesos(costo)} por esos fletes. El flete que se le paga a la transportadora no es ingreso propio. "
            "¿Cuál es el ingreso propio del nodo en el mes (fees más margen de flete)? Responde en pesos."})
    for _ in range(5):
        l, a, e = rnd.randrange(40, 200) / 10, rnd.randrange(30, 120) / 10, rnd.choice([10, 12, 15, 17, 20])
        p = rnd.randrange(520, 780) * 1000
        cuentas.append({"tipo": "concreto", "respuesta": l * a * e / 100 * 1.05 * p, "enunciado":
            f"Una losa mide {dec(l)} m por {dec(a)} m y tiene {e} cm de espesor. Se compra concreto con 5 % de desperdicio a {pesos(p)} el metro cúbico. "
            "¿Cuánto cuesta el concreto? Responde en pesos."})
    escribir("cuentas.jsonl", cuentas)

    # 3. Extracción de un APU pegado como texto de proveedor
    ext = []
    for g in grupos[10:22]:
        lineas = []
        for x in g["comp"]:
            lineas.append(rnd.choice([
                f"{x['descripcion']} .... cant {dec(x['consumo'])}  desp {dec(x['desperdicio'] * 100)}%  vr unit {pesos(x['precio'])}",
                f"* {x['descripcion'].upper()} | {dec(x['consumo'])} | {dec(x['desperdicio'] * 100)} % | $ {pesos(x['precio'])[1:]}",
                f"{x['descripcion']}: se usan {dec(x['consumo'])} con merma del {dec(x['desperdicio'] * 100)} por ciento, a {pesos(x['precio'])} c/u",
            ]))
        ext.append({"actividad": g["actividad"], "componentes": g["comp"], "texto":
            f"Buenas, le comparto el análisis de «{g['actividad']}» como lo tenemos:\n" + "\n".join(lineas) + "\nQuedo atento. Precios antes de IVA."})
    escribir("extraccion.jsonl", ext)

    # 4. Redacción en español (calificación a ciegas por Juan)
    escribir("redaccion.jsonl", [
        {"tema": "Nati (WhatsApp)", "pedido": "Eres Nati, la asistente por WhatsApp de NATIVO, minimercados autogestionados dentro de edificios en Colombia. Un cliente escribe: «nati hay tinto? a como?». En la sede Torre Central el tinto cuesta $2.500 y se paga con QR en la caja. Responde como Nati: corto, cálido, natural, español colombiano, máximo 2 frases."},
        {"tema": "FULTR (comercial)", "pedido": "Escribe un mensaje de WhatsApp de unas 80 palabras para el administrador de una tienda del centro comercial Parque Arboleda (Pereira) presentando FULTR: recibimos, custodiamos y despachamos sus paquetes desde el muelle del centro comercial con la transportadora que el local elija. FULTR no es una transportadora ni un e-commerce. Tono profesional y cercano."},
        {"tema": "EyA (correo formal)", "pedido": "Redacta un correo breve y formal de EyA Constructores y Consultores a un cliente que preguntó por qué su cotización trae un AIU del 25 % y por qué el IVA no se cobra sobre todo el valor. Explica: administración 15 %, imprevistos 5 %, utilidad 5 %, y que en contratos de obra con AIU el IVA del 19 % se liquida solo sobre la utilidad. Máximo 120 palabras."},
        {"tema": "Marketing (Instagram)", "pedido": "Escribe 3 opciones de texto corto para un anuncio de Instagram de NATIVO: un minimercado autogestionado abierto 24 horas en el primer piso del edificio, donde el residente entra, toma lo que necesita y paga con el celular. Cada opción: un título de máximo 8 palabras y una línea de apoyo. Español colombiano, sin exagerar."},
        {"tema": "TUNOM (aviso a empleados)", "pedido": "Redacta un aviso para los empleados de una cafetería informando que por el festivo del lunes el turno de la mañana empieza a las 8:00 a. m. en vez de las 6:00 a. m. y que quien no pueda debe avisar por la app TUNOM antes del viernes a las 6:00 p. m. Claro, amable, máximo 70 palabras."},
    ])
    print({p.name: sum(1 for _ in open(p)) for p in sorted(TAREAS.glob("*.jsonl"))})


# ---------------------------------------------------------------- correr
def capacidades(modelo):
    return post("/api/show", {"model": modelo}).get("capabilities", [])


def a_numero(s):
    s = s.strip().rstrip(".")
    if "," in s and "." in s:
        d = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if d == "," else ",", "").replace(d, ".")
    elif "," in s:
        partes = s.split(",")
        s = s.replace(",", "") if all(len(x) == 3 for x in partes[1:]) else s.replace(",", ".")
    return float(s)


def preguntar(modelo, caps, sistema, usuario, esquema, pensar, num_predict, libre=False):
    msgs = ([{"role": "system", "content": sistema}] if sistema else []) + [{"role": "user", "content": usuario}]
    opciones = {"temperature": 0, "num_ctx": 12288, "num_predict": num_predict}
    if V2:
        opciones = {"num_ctx": 16384, "num_predict": num_predict}  # muestreo por defecto del modelo (Modelfile del fabricante)
        if modelo.startswith("phi4"):
            opciones.update(temperature=0.8, top_p=0.95, top_k=50)  # recomendación de Microsoft; Ollama no trae valores
    cuerpo = {"model": modelo, "messages": msgs, "stream": False, "keep_alive": "10m", "options": opciones}
    razona_en_texto = "thinking" not in caps and "reasoning" in modelo
    if "thinking" in caps:
        cuerpo["think"] = ("medium" if pensar else "low") if modelo.startswith("gpt-oss") else bool(pensar)
    if libre:
        msgs[-1]["content"] += ("\n\nRazona lo que necesites. Termina con una última línea exactamente así:\n"
                                "RESPUESTA: <número en pesos, solo dígitos, sin puntos de miles ni signo $; punto solo para decimales>")
    elif esquema and not razona_en_texto:
        cuerpo["format"] = esquema
    elif esquema:
        msgs[-1]["content"] += "\n\nAl final, responde SOLO con un objeto JSON con esta forma: " + json.dumps(esquema["properties"], ensure_ascii=False)
    t = time.time()
    try:
        r = post("/api/chat", cuerpo, 1800 if V2 else 900)
    except Exception as e:
        return {"error": str(e)[:200], "segundos": round(time.time() - t, 1)}
    texto = r["message"].get("content", "")
    out = {"segundos": round(time.time() - t, 1), "tokens_entrada": r.get("prompt_eval_count"),
           "tokens_salida": r.get("eval_count"), "ns_salida": r.get("eval_duration"), "texto": texto,
           "pensamiento_chars": len(r["message"].get("thinking") or "")}
    if libre:
        limpio = re.sub(r"<think>.*?</think>", "", texto, flags=re.S)
        m = re.findall(r"RESPUESTA:\s*\**\s*\$?\s*(-?[\d.,]*\d)", limpio)
        try:
            out["json"] = {"respuesta": a_numero(m[-1])} if m else None
        except ValueError:
            out["json"] = None
    elif esquema:
        limpio = re.sub(r"<think>.*?</think>", "", texto, flags=re.S)
        bloques = re.findall(r"\{.*\}", limpio, flags=re.S)
        try:
            out["json"] = json.loads(bloques[-1] if bloques else limpio)
        except Exception:
            out["json"] = None
    return out


def correr(modelo):
    caps = capacidades(modelo)
    dest = RES / modelo.replace(":", "_").replace("/", "_")
    dest.mkdir(parents=True, exist_ok=True)
    largo = 3000 if "reasoning" in modelo or "deepseek" in modelo else 1200
    intenciones = json.load(open(TAREAS / "intenciones.json"))
    lista = "\n".join(f"- {k}: {v}" for k, v in intenciones.items())
    trabajos = {
        "clasificacion": (lambda x: ("Eres el clasificador de intenciones de Nati, asistente de WhatsApp de minimercados NATIVO. Intenciones posibles:\n" + lista,
                                     "Mensaje del usuario:\n" + x["texto"] + "\n\n¿Cuál es la intención principal?",
                                     {"type": "object", "properties": {"intencion": {"type": "string", "enum": list(intenciones)}}, "required": ["intencion"]}, False, largo)),
        "cuentas": (lambda x: ("Resuelve el problema con cuidado. Da el resultado numérico exacto, sin redondear a miles.", x["enunciado"],
                               {"type": "object", "properties": {"respuesta": {"type": "number"}}, "required": ["respuesta"]}, True, 8000)),
        "extraccion": (lambda x: ("Extrae los componentes de un APU que un proveedor pegó como texto. Los números vienen en formato colombiano: el punto separa miles y la coma separa decimales. "
                                  "El desperdicio va como fracción (8 % = 0.08).", x["texto"],
                                  {"type": "object", "properties": {"componentes": {"type": "array", "items": {"type": "object", "properties": {
                                      "descripcion": {"type": "string"}, "consumo": {"type": "number"}, "desperdicio": {"type": "number"}, "precio": {"type": "number"}},
                                      "required": ["descripcion", "consumo", "desperdicio", "precio"]}}}, "required": ["componentes"]}, False, max(largo, 1500))),
        "redaccion": (lambda x: (None, x["pedido"], None, False, max(largo, 700))),
    }
    if V2:
        c = trabajos["cuentas"]
        trabajos["cuentas"] = lambda x, c=c: (*c(x)[:4], 12000, True)
        razonador = modelo.startswith(("phi4", "deepseek"))  # que el razonamiento vaya aparte y no se cuele en el texto
        # Phi-4 en Ollama no separa su razonamiento (no emite <think>): se le pide marcar el texto final.
        marca = "\n\nPuedes razonar antes, pero escribe el texto final después de una línea que diga exactamente: TEXTO FINAL:" if modelo.startswith("phi4") else ""
        trabajos["redaccion"] = lambda x: (None, x["pedido"] + marca, None, razonador, 6000 if razonador else 1500)
    if SOLO:
        trabajos = {k: v for k, v in trabajos.items() if k in SOLO}
    # memoria: cargar el modelo y leer /api/ps
    post("/api/generate", {"model": modelo, "prompt": "", "keep_alive": "10m"})
    ps = json.loads(urllib.request.urlopen(OLLAMA + "/api/ps").read())
    mem = next((m.get("size") for m in ps.get("models", []) if m["name"] == modelo), None)
    json.dump({"modelo": modelo, "capacidades": caps, "memoria_bytes": mem}, open(dest / "meta.json", "w"))
    for tarea, fn in trabajos.items():
        hechos = {r["id"] for r in leer(dest / f"{tarea}.jsonl")}
        with open(dest / f"{tarea}.jsonl", "a") as f:
            for x in leer(TAREAS / f"{tarea}.jsonl")[:LIMITE]:
                if x["id"] in hechos:
                    continue
                r = preguntar(modelo, caps, *fn(x))
                f.write(json.dumps({"id": x["id"], **r}, ensure_ascii=False) + "\n")
                f.flush()
        print(modelo, tarea, "listo", flush=True)
    post("/api/generate", {"model": modelo, "prompt": "", "keep_alive": 0})


# ---------------------------------------------------------------- informe
def norm(s):
    s = unicodedata.normalize("NFKD", str(s).lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in s if not unicodedata.combining(c))).strip()


def cerca(a, b, tol):
    return a is not None and isinstance(a, (int, float)) and abs(a - b) <= max(tol * abs(b), 1e-9 if b < 1 else 1.0)


def informe():
    tareas = {t: {x["id"]: x for x in leer(TAREAS / f"{t}.jsonl")} for t in ("clasificacion", "cuentas", "extraccion", "redaccion")}
    filas, ciegas = [], {}
    for d in sorted(p for p in RES.iterdir() if p.is_dir()):
        meta = json.load(open(d / "meta.json"))
        fila = {"modelo": meta["modelo"], "memoria_gb": round((meta["memoria_bytes"] or 0) / 1e9, 1)}
        seg, tok, ns = [], 0, 0
        for t in ("clasificacion", "cuentas", "extraccion"):
            rs = leer(d / f"{t}.jsonl")
            ok = total = 0
            for r in rs:
                v = tareas[t][r["id"]]
                seg.append(r.get("segundos", 0)); tok += r.get("tokens_salida") or 0; ns += r.get("ns_salida") or 0
                j = r.get("json") or {}
                if t == "clasificacion":
                    total += 1; ok += j.get("intencion") == v["verdadera"]
                elif t == "cuentas":
                    total += 1; ok += cerca(j.get("respuesta"), v["respuesta"], 0.002)
                else:
                    comps = j.get("componentes") or []
                    for c in v["componentes"]:
                        total += 4
                        m = max(comps, key=lambda e: len(set(norm(e.get("descripcion", "")).split()) & set(norm(c["descripcion"]).split())), default={})
                        ok += bool(m) and len(set(norm(m.get("descripcion", "")).split()) & set(norm(c["descripcion"]).split())) >= 1
                        ok += cerca(m.get("consumo"), c["consumo"], 0.001)
                        ok += cerca(m.get("desperdicio"), c["desperdicio"], 0.001)
                        ok += cerca(m.get("precio"), c["precio"], 0.0005)
            fila[t] = f"{100 * ok / total:.1f} %" if total else "—"
            fila[t + "_n"] = len(rs)
        fila["s_por_tarea"] = round(sum(seg) / len(seg), 1) if seg else None
        fila["tok_s"] = round(tok / (ns / 1e9), 1) if ns else None
        filas.append(fila)
        for r in leer(d / "redaccion.jsonl"):
            ciegas.setdefault(r["id"], []).append((meta["modelo"], re.sub(r"<think>.*?</think>", "", r.get("texto", ""), flags=re.S).strip()))
    # por tipo de cuenta
    tipos = {}
    for d in sorted(p for p in RES.iterdir() if p.is_dir()):
        mod = json.load(open(d / "meta.json"))["modelo"]
        for r in leer(d / "cuentas.jsonl"):
            v = tareas["cuentas"][r["id"]]
            tipos.setdefault(v["tipo"], {}).setdefault(mod, [0, 0])
            tipos[v["tipo"]][mod][1] += 1
            tipos[v["tipo"]][mod][0] += cerca((r.get("json") or {}).get("respuesta"), v["respuesta"], 0.002)
    json.dump({"filas": filas, "cuentas_por_tipo": tipos}, open(AQUI / "informe.json", "w"), ensure_ascii=False, indent=1)
    # redacción a ciegas, con clave aparte
    rnd, clave, md = random.Random(3), {}, ["# Redacción a ciegas\n", "Califica cada texto de 1 a 5. La clave de letras está en clave_redaccion.json.\n"]
    for i, textos in sorted(ciegas.items()):
        rnd.shuffle(textos)
        md.append(f"\n## {i + 1}. {tareas['redaccion'][i]['tema']}\n\n> {tareas['redaccion'][i]['pedido']}\n")
        for k, (mod, tx) in enumerate(textos):
            letra = "ABCDEFGHIJ"[k]
            clave[f"{i + 1}{letra}"] = mod
            md.append(f"\n**{letra}.**\n\n{tx}\n")
    (AQUI / "redaccion_a_ciegas.md").write_text("\n".join(md))
    json.dump(clave, open(AQUI / "clave_redaccion.json", "w"), indent=1)
    for f in filas:
        print(f)
    print(json.dumps(tipos))


if __name__ == "__main__":
    {"preparar": preparar, "informe": informe}.get(sys.argv[1], lambda: correr(sys.argv[2]))()
