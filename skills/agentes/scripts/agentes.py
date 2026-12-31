#!/usr/bin/env python3
"""Orquestador de agentes: Nemotron local (Ollama) primero; escala por la escalera medida
(Haiku, Codex terra, Codex sol, Sonnet, Codex astra) solo cuando la verificación falla, y salta
cada peldaño cuyo proveedor esté apagado por el interruptor de cupos. Nunca llama a Opus: lo que
nadie resuelve vuelve como PARA_OPUS.

Solo biblioteca estándar de Python 3.
"""
import argparse
import concurrent.futures
import contextlib
import datetime
import fcntl
import html.parser
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

OLLAMA_URL = "http://127.0.0.1:11434"
SEARX_URL = "http://127.0.0.1:8888"
MODELO = os.environ.get("AGENTES_MODELO", "nemotron-3.5-bolt:e4b")
CACHE = os.path.expanduser("~/Library/Caches/agentes")
REGISTRO = os.path.join(CACHE, "registro.jsonl")
MODELOS_CLAUDE = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5"}
NIVELES = ["nemotron", "haiku", "sonnet"]  # escalera de antes; se conserva por compatibilidad
# Escalera medida (docs/ENRUTADOR-CUPOS.md, 20-dic-2026), después de Nemotron. Opus no es un
# peldaño: es la conversación principal, que recibe lo que nadie resolvió (PARA_OPUS).
# Luna no entra (falló al corregir código) y Astra «ultra» no se usa por defecto.
ESCALERA = [
    ("haiku", "claude", MODELOS_CLAUDE["haiku"]),
    ("terra-medium", "codex", "gpt-6.1-terra"),
    ("sol-medium", "codex", "gpt-6.2-sol"),
    ("sonnet", "claude", MODELOS_CLAUDE["sonnet"]),
    ("astra-high", "codex", "gpt-6.3-astra"),
]
PELDANOS = ["nemotron"] + [p for p, _, _ in ESCALERA]
AQUI = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, AQUI)
import aritmetica  # noqa: E402  (vive al lado de este archivo)
import busqueda  # noqa: E402
import preparar  # noqa: E402
import recursos  # noqa: E402
# Motivo de un encargo de programar que el modelo local dejó listo: no es un fracaso, es su parte.
PREPARADO = "programar le toca a Claude; el modelo local ubicó los archivos y los tramos"
MIN_BUSQUEDAS = 3  # patrones distintos antes de aceptar un «NO_TERMINÓ»
MAX_SUBTAREAS = 6
LIMITE_TEXTO = 12000
LIMITE_SALIDA_CMD = 8000
PROHIBIDOS = ["rm -rf", "sudo", "ssh", "git push", "curl|sh", "mkfs", "shutdown", ">/dev/"]

CFG = {
    "dir": os.getcwd(),
    "paralelo": int(os.environ.get("OLLAMA_NUM_PARALLEL", "2") or 2),
    "max_pasos": 12,
    "hasta": "astra-high",
    "escribir": False,
    "ejecutar": False,
    "privado": False,
}

_lock_log = threading.Lock()
_lock_registro = threading.Lock()
_lock_uso = threading.Lock()
USO_CORRIDA = {}
# Tokens de Nemotron de la tarea en curso, por hilo (cada subtarea corre en su propio hilo).
_tl = threading.local()
# Segundo intento local, antes de gastar cupo: Qwen en cuentas, GPT-OSS en lo demás.
SEGUNDOS = {"qwen3": (os.environ.get("LOCAL_MODELO_CUENTAS", "qwen3:14b"), True),
            "gpt-oss": (os.environ.get("LOCAL_MODELO_DESEMPATE", "gpt-oss:20b"), "low")}
CUENTAS = re.compile(r"\b(cuentas?|calcul\w*|sum(?:a|as|ar|e)|total(?:es|iza\w*)?|liquida\w*|presupuest\w*|costos?|precios?"
                     r"|cantidad(?:es)?|porcentajes?|intereses|iva|aiu|apus?|promedios?|aritm\w*)\b|\$\s?\d|\d\s?%", re.I)
LIMITE_SEGUNDO_S = 240
PIDE_CUENTA = re.compile(r"\b(calcul\w*|liquid(?:a|ar|e|en)|sum(?:a|ar|e|en)|totaliz\w*|promedi(?:a|ar|e)|cu[aá]nto)\b", re.I)
# Un intento que se declara sin terminar: el marcador al comienzo de una línea o la confesión en
# la frase inicial. «No existe el archivo X» a secas no cuenta: puede ser la respuesta correcta.
SIN_TERMINAR = re.compile(
    r"^[\s*_#>`«\"]*NO[_ ]TERMIN[ÓO]\b", re.M)
CONFIESA = re.compile(
    r"\b(?:sub)?tarea\s+no\s+(?:se\s+(?:complet[óo]|termin[óo]|pudo|puede)|fue\s+(?:completada|terminada|posible))"
    r"|\bno\s+(?:se\s+pudo|se\s+puede|pude|puedo|fue\s+posible|es\s+posible|logr[ée])\s+"
    r"(?:completar|terminar|realizar|resolver|hacer|ejecutar)\b", re.I)
MAX_CALCULOS = 25  # usos de la calculadora por intento: son instantáneos y no gastan pasos
LIMITE_VERIFICAR_S = 60  # Ollama se cuelga a veces al cambiar de modelo: se corta y se repite una vez
_lock_segundo = threading.Lock()  # estos modelos no caben de a dos en memoria
LIMITE_BOLETA_S = 150  # tope total del comando `boleta`; pasado, la causa es local_ocupado


def log(msg):
    with _lock_log:
        print(msg, file=sys.stderr, flush=True)


def recortar(texto, limite):
    if len(texto) <= limite:
        return texto
    return texto[:limite] + "\n[... recortado ...]"


# ---------------------------------------------------------------- registro y candado

def registrar(modelo, nivel, prompt_n, eval_n, segundos, tarea_id, costo=None, extra=None):
    os.makedirs(CACHE, exist_ok=True)
    fila = {
        "fecha": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "modelo": modelo,
        "nivel": nivel,
        "prompt_eval_count": int(prompt_n or 0),
        "eval_count": int(eval_n or 0),
        "segundos": round(segundos, 2),
        "tarea_id": str(tarea_id),
        "sesion": os.environ.get("CLAUDE_CODE_SESSION_ID", ""),
    }
    if costo is not None:
        fila["costo_usd"] = costo
    if extra:  # campos adicionales (p. ej. tipo, exito, evento del servidor MCP local)
        fila.update(extra)
    with _lock_registro:
        with open(REGISTRO, "a", encoding="utf-8") as f:
            f.write(json.dumps(fila, ensure_ascii=False) + "\n")
    with _lock_uso:
        u = USO_CORRIDA.setdefault(modelo, {"prompt": 0, "eval": 0, "llamadas": 0})
        u["prompt"] += fila["prompt_eval_count"]
        u["eval"] += fila["eval_count"]
        u["llamadas"] += 1


@contextlib.contextmanager
def ranura():
    """Reserva una de las ranuras (flock) compartidas por todos los procesos."""
    os.makedirs(CACHE, exist_ok=True)
    n = max(1, CFG["paralelo"])
    while True:
        for i in range(n):
            f = open(os.path.join(CACHE, f"ranura{i}.lock"), "w")
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                f.close()
                f = None
        if f is not None:
            break
        time.sleep(0.2)  # espera activa corta: todas las ranuras están ocupadas
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


# ---------------------------------------------------------------- Nemotron (Ollama)

def _post_json(url, cuerpo, timeout):
    req = urllib.request.Request(
        url, data=json.dumps(cuerpo).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def chat(mensajes, herramientas=None, json_fmt=False, tarea_id=""):
    nivel, (modelo, piensa) = getattr(_tl, "segundo", None) or ("nemotron", (MODELO, False))
    cuerpo = {
        "model": modelo,
        "messages": mensajes,
        "stream": False,
        "think": piensa,
        "options": {"temperature": 0, "num_ctx": 16384 if nivel == "qwen3" else 8192},
    }
    if herramientas:
        cuerpo["tools"] = herramientas
    if json_fmt:
        cuerpo["format"] = "json"
    timeout = 600
    limite = getattr(_tl, "limite_t", None) or CFG.get("limite_t")
    if limite:  # comando `boleta` y segundo intento: el tiempo total no pasa del límite
        restante = limite - time.time()
        if restante <= 0:
            raise TimeoutError("límite de tiempo de la boleta")
        timeout = min(600, restante)
    t0 = time.time()
    with ranura():
        data = _post_json(OLLAMA_URL + "/api/chat", cuerpo, timeout=timeout)
    registrar(modelo, nivel, data.get("prompt_eval_count"),
              data.get("eval_count"), time.time() - t0, tarea_id)
    if nivel == "nemotron":
        _tl.eval = _tokens_hilo() + int(data.get("eval_count") or 0)
    return data.get("message", {}) or {}


def _tokens_hilo():
    """eval_count de Nemotron acumulado en este hilo (las llamadas a chat de la tarea en curso)."""
    return getattr(_tl, "eval", 0)


def chat_json(mensajes, tarea_id=""):
    """Devuelve el JSON parseado o None si el modelo no devolvió JSON válido."""
    msg = chat(mensajes, json_fmt=True, tarea_id=tarea_id)
    try:
        return json.loads(msg.get("content", "") or "")
    except (json.JSONDecodeError, TypeError):
        return None


# ---------------------------------------------------------------- herramientas del subagente

class _Texto(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.partes = []
        self._omitir = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._omitir += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._omitir:
            self._omitir -= 1

    def handle_data(self, data):
        if not self._omitir:
            self.partes.append(data)


def _ruta(ruta):
    p = os.path.expanduser(str(ruta))
    return p if os.path.isabs(p) else os.path.join(CFG["dir"], p)


def t_listar(ruta):
    p = _ruta(ruta)
    if not os.path.isdir(p):
        return f"ERROR: no es un directorio: {ruta}"
    entradas = sorted(os.listdir(p))
    lineas = [e + ("/" if os.path.isdir(os.path.join(p, e)) else "") for e in entradas[:300]]
    if len(entradas) > 300:
        lineas.append(f"[... {len(entradas) - 300} más ...]")
    return "\n".join(lineas) or "(vacío)"


def t_leer_archivo(ruta, desde=1, lineas=200):
    p = _ruta(ruta)
    if not os.path.isfile(p):
        return f"ERROR: no es un archivo: {ruta}"
    desde = max(1, int(desde))
    lineas = max(1, int(lineas))
    with open(p, encoding="utf-8", errors="replace") as f:
        todas = f.readlines()
    trozo = todas[desde - 1: desde - 1 + lineas]
    texto = "".join(f"{desde + i}: {l}" for i, l in enumerate(trozo))
    if desde - 1 + lineas < len(todas):
        texto += f"[... quedan {len(todas) - (desde - 1 + lineas)} líneas; usa desde={desde + lineas} ...]\n"
    return recortar(texto, LIMITE_TEXTO) or "(archivo vacío en ese rango)"


def t_buscar_texto(patron, ruta="."):
    salida = busqueda.buscar(patron, _ruta(ruta))
    base = os.path.join(CFG["dir"], "")  # rutas cortas: caben más resultados en el mismo espacio
    salida = "\n".join(l[len(base):].removeprefix("./") if l.startswith(base) else l for l in salida.splitlines())
    return recortar(salida, LIMITE_TEXTO)


SOLO_LEEN = ("listar", "leer_archivo", "buscar_texto", "buscar_web", "leer_web")
COMO_TEXTO = re.compile(r"^\W*(?:call:)?(\w+)\{(.*)\}\W*$", re.S)
ARGUMENTO = re.compile(r"""(\w+)"?\s*:\s*(?:<\|"\|>(.*?)<\|"\|>|"([^"]*)"|(\d+))""", re.S)


def llamada_en_texto(contenido, funciones):
    """Nemotron a veces escribe la llamada (`buscar_texto{patron:<|"|>x<|"|>}`) como respuesta. Si eso es todo
    lo que dijo y la herramienta solo lee, se devuelve como llamada de verdad; si no, []."""
    m = COMO_TEXTO.match((contenido or "").strip())
    if not m or m.group(1) not in SOLO_LEEN or m.group(1) not in funciones:
        return []
    args = {k: int(n) if n else a or b for k, a, b, n in ARGUMENTO.findall(m.group(2))}
    return [{"function": {"name": m.group(1), "arguments": args}}] if args else []


def anotar_hallazgos(resultado, hallazgos):
    """Guarda en `hallazgos` {ruta: [líneas]} lo que devolvió una búsqueda."""
    for ruta, linea in re.findall(r"^([^:\n]+):(\d+):", resultado, re.M):
        hallazgos.setdefault(os.path.realpath(_ruta(ruta)), []).append(int(linea))


def aviso_de_tramo(args, hallazgos):
    """Nemotron busca bien y luego lee el archivo desde la línea 1 hasta quedarse sin pasos. Si el tramo
    leído no trae nada de lo que encontró en ese archivo, se le dice en qué línea está."""
    try:
        desde, cuantas = max(1, int(args.get("desde", 1))), int(args.get("lineas", 200))
    except (TypeError, ValueError):
        return ""
    lineas = hallazgos.get(os.path.realpath(_ruta(args.get("ruta", ""))), [])
    if not lineas or any(desde <= n < desde + cuantas for n in lineas):
        return ""
    return (f"\n[Tu búsqueda encontró este archivo en las líneas {', '.join(map(str, lineas[:6]))}, y no están en este "
            f"tramo: lee con desde={max(1, lineas[0] - 5)}]")


def _get_json(url, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def t_buscar_web(consulta):
    url = SEARX_URL + "/search?" + urllib.parse.urlencode({"q": str(consulta), "format": "json"})
    datos = _get_json(url)
    res = datos.get("results", [])[:5]
    if not res:
        return "(sin resultados)"
    bloques = [f"{r.get('title', '')}\n{r.get('url', '')}\n{r.get('content', '')}" for r in res]
    return recortar("\n\n".join(bloques), LIMITE_TEXTO)


def t_leer_web(url):
    req = urllib.request.Request(str(url), headers={"User-Agent": "agentes-local/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        charset = r.headers.get_content_charset() or "utf-8"
        crudo = r.read(3_000_000).decode(charset, errors="replace")
    parser = _Texto()
    parser.feed(crudo)
    texto = "\n".join(l.strip() for l in "".join(parser.partes).splitlines() if l.strip())
    return recortar(texto, LIMITE_TEXTO)


def t_escribir_archivo(ruta, contenido):
    if not CFG["escribir"]:
        return "ERROR: escritura deshabilitada (falta --escribir)"
    base = os.path.realpath(CFG["dir"])
    destino = os.path.realpath(_ruta(ruta))
    if not (destino == base or destino.startswith(base + os.sep)):
        return f"ERROR: ruta fuera de --dir: {ruta}"
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    with open(destino, "w", encoding="utf-8") as f:
        f.write(str(contenido))
    return f"OK: escrito {len(str(contenido))} caracteres en {ruta}"


def t_ejecutar(comando):
    if not CFG["ejecutar"]:
        return "ERROR: ejecución deshabilitada (falta --ejecutar)"
    norm = str(comando).lower()
    sin_espacios = re.sub(r"\s", "", norm)
    for p in PROHIBIDOS + ["curl|bash"]:
        if p in norm or p.replace(" ", "") in sin_espacios:
            return f"ERROR: comando rechazado por seguridad ({p})"
    try:
        r = subprocess.run(str(comando), shell=True, cwd=CFG["dir"], capture_output=True,
                           text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "ERROR: tiempo agotado (120 s)"
    salida = (r.stdout or "") + (r.stderr or "")
    return recortar(f"[código de salida {r.returncode}]\n{salida}", LIMITE_SALIDA_CMD)


def herramientas_disponibles():
    """Devuelve (esquemas para Ollama, funciones) según las banderas activas."""
    def prop(tipo, desc):
        return {"type": tipo, "description": desc}

    catalogo = {
        "listar": (t_listar, "Lista los archivos y carpetas de una ruta.",
                   {"ruta": prop("string", "Ruta de la carpeta")}, ["ruta"]),
        "leer_archivo": (t_leer_archivo, "Lee líneas de un archivo de texto.",
                         {"ruta": prop("string", "Ruta del archivo"),
                          "desde": prop("integer", "Línea inicial (1 = primera)"),
                          "lineas": prop("integer", "Cuántas líneas leer")}, ["ruta"]),
        "buscar_texto": (t_buscar_texto, "Busca un texto o expresión en archivos; si no aparece, prueba raíces y sinónimos.",
                         {"patron": prop("string", "Texto o expresión a buscar"),
                          "ruta": prop("string", "Carpeta o archivo donde buscar")}, ["patron"]),
        "buscar_web": (t_buscar_web, "Busca en la web; devuelve 5 resultados.",
                       {"consulta": prop("string", "Términos de búsqueda")}, ["consulta"]),
        "calcular": (aritmetica.calcular, "Calculadora exacta: + - * / y paréntesis.",
                     {"expresion": prop("string", "Números sin separador de miles y con punto "
                                        "decimal, p. ej. 48.489*612500")}, ["expresion"]),
        "leer_web": (t_leer_web, "Descarga una página web y devuelve su texto.",
                     {"url": prop("string", "Dirección completa http(s)://")}, ["url"]),
    }
    if CFG["escribir"]:
        catalogo["escribir_archivo"] = (
            t_escribir_archivo, "Escribe un archivo dentro de la carpeta de trabajo.",
            {"ruta": prop("string", "Ruta dentro de la carpeta de trabajo"),
             "contenido": prop("string", "Contenido completo del archivo")},
            ["ruta", "contenido"])
    if CFG["ejecutar"]:
        catalogo["ejecutar"] = (
            t_ejecutar, "Ejecuta un comando de shell en la carpeta de trabajo (120 s máx.).",
            {"comando": prop("string", "Comando de shell")}, ["comando"])
    esquemas, funciones = [], {}
    for nombre, (fn, desc, props, req) in catalogo.items():
        esquemas.append({"type": "function", "function": {
            "name": nombre, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": req}}})
        funciones[nombre] = fn
    return esquemas, funciones


def ejecutar_herramienta(nombre, args, funciones):
    if nombre not in funciones:
        return f"ERROR: herramienta desconocida: {nombre}"
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    if not isinstance(args, dict):
        args = {}
    try:
        salida = funciones[nombre](**args)
    except TypeError as e:
        salida = f"ERROR: argumentos inválidos: {e}"
    except Exception as e:  # la herramienta falla; el modelo lo ve y puede reaccionar
        salida = f"ERROR: {type(e).__name__}: {e}"
    return recortar(str(salida), LIMITE_TEXTO)


# ---------------------------------------------------------------- subagente, verificador, escalado

def sistema_subagente(esquemas):
    nombres = ", ".join(e["function"]["name"] for e in esquemas)
    return (
        f"Eres un subagente que resuelve una subtarea en español. Hoy es "
        f"{time.strftime('%Y-%m-%d')} (hora de Colombia): los datos con esta fecha son de hoy. "
        f"Carpeta de trabajo: {CFG['dir']} (las rutas relativas parten de ahí). "
        f"Herramientas: {nombres}. Úsalas para obtener datos reales de archivos o de la web. "
        "Si la subtarea pide cambiar archivos o correr comandos, HAZLO con escribir_archivo y "
        "ejecutar (lee antes el archivo, escribe el contenido completo, y vuelve a correr la "
        "prueba hasta que pase); no respondas que se requiere hacerlo. No inventes. Si una búsqueda "
        "no da, prueba otras palabras (sinónimos, la raíz, el término en inglés) o lista la carpeta; si "
        "aun así no lo encuentras, dilo. Si no puedes completar la subtarea, empieza la respuesta con NO_TERMINÓ "
        "y di qué faltó. Toda operación se hace con calcular, nunca de memoria, y se escribe "
        "en la respuesta en una línea como «a × b = c». Cuando termines, contesta con el resultado y la evidencia "
        "(salida de comandos, líneas leídas, URL) sin llamar más herramientas."
    )


def con_cifras(tarea):
    """Una cuenta cuyos datos vienen en el encargo: pasa por la calculadora y la hacen dos modelos.
    En `lote` no aplica (sin segundo modelo): ahí solo se rehacen las operaciones escritas."""
    return bool(CFG.get("segundo_local") and PIDE_CUENTA.search(tarea)) and len(re.findall(r"\d[\d.,]*", tarea)) >= 2


def subagente(tarea, tarea_id, funciones, esquemas):
    mensajes = [{"role": "system", "content": sistema_subagente(esquemas)},
                {"role": "user", "content": tarea}]
    evidencia, pasos, calculos, avisado, patrones, insistio = [], 0, 0, False, set(), False
    hallazgos = {}
    while pasos < CFG["max_pasos"]:
        msg = chat(mensajes, herramientas=esquemas, tarea_id=tarea_id)
        if not msg.get("tool_calls") and (hecha := llamada_en_texto(msg.get("content"), funciones)):
            msg = {**msg, "content": "", "tool_calls": hecha}
        mensajes.append(msg)
        llamadas = msg.get("tool_calls") or []
        escritas = aritmetica.llamadas_en_texto(msg.get("content")) if not llamadas and con_cifras(tarea) else []
        if escritas and calculos < MAX_CALCULOS:  # Nemotron a veces escribe la llamada como texto: se hace igual
            calculos += len(escritas)
            hechas = "\n".join(aritmetica.calcular(e) for e in escritas[:MAX_CALCULOS])
            evidencia.append(f"[calcular]\n{hechas}")
            mensajes.append({"role": "user", "content": f"Resultados de calcular:\n{hechas}\nSigue con lo que falte "
                             "de la cuenta; si ya está completa, contesta con el resultado final en una frase."})
            continue
        if not llamadas and con_cifras(tarea) and "calcular" in funciones and not calculos and not avisado:
            avisado = True
            mensajes.append({"role": "user", "content": "Haz cada operación llamando la herramienta calcular "
                             "(no la escribas como texto) y contesta después con el resultado final."})
            pasos += 1
            continue
        if (not llamadas and not insistio and patrones and len(patrones) < MIN_BUSQUEDAS
                and sin_terminar(msg.get("content"))):
            insistio = True  # buscó una o dos frases y se rindió: se le pide insistir una vez
            mensajes.append({"role": "user", "content": (
                f"Solo buscaste: {', '.join(sorted(patrones))}. Antes de rendirte haz al menos dos búsquedas más con "
                "otras palabras (sinónimos, la raíz, el término en inglés) o lista la carpeta y lee lo que se "
                "parezca. Después contesta.")})
            pasos += 1
            continue
        if not llamadas:
            return (msg.get("content") or "").strip(), recortar("\n\n".join(evidencia), 7000)
        de_calculo = sum(c.get("function", {}).get("name") == "calcular" for c in llamadas)
        calculos += de_calculo
        pasos += not (de_calculo == len(llamadas) and calculos <= MAX_CALCULOS)
        for c in llamadas:
            fn = c.get("function", {})
            nombre = fn.get("name", "")
            if nombre == "buscar_texto" and isinstance(fn.get("arguments"), dict):
                patrones.add(str(fn["arguments"].get("patron", "")).strip().lower())
            resultado = ejecutar_herramienta(nombre, fn.get("arguments", {}), funciones)
            if nombre == "buscar_texto":
                anotar_hallazgos(resultado, hallazgos)
            elif nombre == "leer_archivo" and isinstance(fn.get("arguments"), dict):
                resultado += aviso_de_tramo(fn["arguments"], hallazgos)
            mensajes.append({"role": "tool", "content": resultado, "tool_name": nombre})
            evidencia.append(f"[{nombre} {json.dumps(fn.get('arguments', {}), ensure_ascii=False)[:200]}]\n{recortar(resultado, 1500)}")
    return "NO_TERMINÓ", recortar("\n\n".join(evidencia), 7000)


def sin_terminar(respuesta):
    """True si la respuesta está vacía o ella misma dice que la subtarea quedó sin hacer."""
    r = (respuesta or "").strip()
    return not r or bool(SIN_TERMINAR.search(r) or CONFIESA.search(r[:300]))


def verificar(tarea, respuesta, tarea_id, evidencia=""):
    """La aritmética la revisa el código; lo demás lo juzga Nemotron. Devuelve (ok, motivo)."""
    if sin_terminar(respuesta):  # lo decide el código: el modelo llegó a aprobar un «NO_TERMINÓ»
        return False, "el intento quedó sin terminar: " + " ".join((respuesta or "respuesta vacía").split())[:300]
    if CUENTAS.search(tarea):
        errores, _ = aritmetica.revisar(respuesta)
        if errores:
            return False, "aritmética equivocada: " + "; ".join(errores[:5])
        calculado = aritmetica.ultimo_calculado(evidencia)
        if calculado is None and con_cifras(tarea):
            return False, "hizo la cuenta de memoria, sin la calculadora"
        if calculado is not None and not aritmetica.aparece(calculado, respuesta):
            return False, f"la calculadora dio {aritmetica._decimal(calculado)} y la respuesta no trae ese valor"
    mensajes = [
        {"role": "system", "content": (
            f"Hoy es {time.strftime('%Y-%m-%d')}. Eres un verificador estricto. Decides si la RESPUESTA cumple la SUBTAREA "
            "sin inventar datos. La EVIDENCIA es lo que el agente leyó con sus herramientas: "
            "si la respuesta se apoya en ella, no la rechaces por falta de acceso. Rechaza si "
            "falta algo que la subtarea pide, si contradice la evidencia o si afirma datos que no "
            "están en ella. Responde solo JSON: {\"ok\": true|false, \"motivo\": \"...\"}.")},
        {"role": "user", "content": f"SUBTAREA:\n{tarea}\n\nEVIDENCIA:\n{evidencia or '(ninguna)'}\n\nRESPUESTA:\n{respuesta}"},
    ]
    previo = getattr(_tl, "limite_t", None)
    tope = previo or CFG.get("limite_t") or float("inf")
    for intento in (1, 2):
        _tl.limite_t = min(tope, time.time() + LIMITE_VERIFICAR_S)
        try:
            datos = chat_json(mensajes, tarea_id=f"verif-{tarea_id}")
            break
        except OSError:  # incluye el tiempo agotado
            if intento == 2 or time.time() >= tope:
                raise
        finally:
            _tl.limite_t = previo
    if not isinstance(datos, dict):
        return False, "verificador devolvió JSON inválido"
    ok = datos.get("ok") is True or str(datos.get("ok")).lower() == "true"
    return ok, str(datos.get("motivo", ""))


def en_local(tarea, tarea_id, funciones, esquemas):
    """Nemotron y, si hace falta, el segundo modelo local. (respuesta, ok, motivo, segundo|None).

    Una cuenta con cifras siempre la hacen los dos por separado y solo vale si coinciden: la
    calculadora asegura las operaciones, pero no que el planteamiento esté completo."""
    if (CFG.get("segundo_local") and preparar.es_programar(tarea, CFG["dir"])
            and not (CFG["escribir"] and preparar.es_pequena(tarea, CFG["dir"]))):
        listo = preparar_local(tarea, tarea_id)
        if listo:
            return listo, False, PREPARADO, None
    if con_cifras(tarea):
        tarea = aritmetica.sin_miles(tarea) + "\n(Las cifras ya van sin separador de miles y con punto decimal.)"
    respuesta, evidencia = subagente(tarea, tarea_id, funciones, esquemas)
    ok, motivo = verificar(tarea, respuesta, tarea_id, evidencia)
    if not CFG.get("segundo_local") or (ok and not con_cifras(tarea)):
        return respuesta, ok, motivo, None
    CFG.pop("limite_t", None)  # el tope de `boleta` es para Nemotron; el segundo trae el suyo
    cuenta = con_cifras(tarea)
    otro = segundo_local(tarea, "" if cuenta else respuesta, "" if cuenta else motivo, tarea_id, funciones, esquemas)
    if not cuenta:
        return (otro[1] or respuesta, otro[2], otro[3] or motivo, otro) if otro else (respuesta, ok, motivo, None)
    ambas = f"Nemotron:\n{respuesta}" + (f"\n\nQwen:\n{otro[1]}" if otro else "")
    if not otro:
        return ambas, False, "la cuenta la hizo un solo modelo local; falta una segunda que coincida", None
    valor = aritmetica.ultimo_calculado(evidencia)
    # Si los dos coinciden y las operaciones dan, el modelo verificador no tiene veto.
    if valor is not None and not sin_terminar(otro[1]) and aritmetica.aparece(valor, otro[1]) and not aritmetica.revisar(otro[1])[0]:
        return otro[1], True, "", otro
    return ambas, False, (otro[3] if not otro[2] else "los dos modelos locales llegaron a valores distintos"), otro


def preparar_local(tarea, tarea_id):
    """Paquete de lectura para quien programe, o "" si el encargo no nombra nada que exista. Si Ollama
    no alcanzó a contestar ni una vez, lanza el error y deja en _tl.preparado lo que sacó el código."""
    antes = _tokens_hilo()
    texto, error = preparar.paquete(tarea, CFG["dir"], lambda m: chat_json(m, tarea_id=f"preparar-{tarea_id}"))
    if error is not None and _tokens_hilo() == antes:
        _tl.preparado = texto
        raise error
    return texto


def segundo_local(tarea, previa, motivo, tarea_id, funciones, esquemas):
    """Otro modelo local intenta lo que Nemotron no pudo. (nombre, respuesta, ok, motivo), o None
    si no pudo correr (no está instalado, Ollama caído o se pasó de tiempo)."""
    nombre = "qwen3" if CUENTAS.search(tarea) else "gpt-oss"
    _tl.sin_segundo = recursos.ocupada(SEGUNDOS[nombre][0], OLLAMA_URL)
    if _tl.sin_segundo:  # cargarlo tumbaría el render o el programa que tiene la tarjeta
        log(f"[{tarea_id}] no se carga {nombre}: {_tl.sin_segundo}")
        return None
    encargo = tarea if not previa else (
        f"{tarea}\n\nUn intento anterior fue rechazado. Motivo: {motivo[:600]}\n"
               f"Respuesta rechazada (puede tener errores):\n{previa[:2000]}")
    if con_cifras(tarea):
        encargo += "\n\nAntes de calcular, enumera cada dato del enunciado y di dónde entra en la cuenta."
    with _lock_segundo:
        _tl.segundo, _tl.limite_t = (nombre, SEGUNDOS[nombre]), time.time() + LIMITE_SEGUNDO_S
        try:
            respuesta, evidencia = subagente(encargo, f"{tarea_id}-{nombre}", funciones, esquemas)
            errores = aritmetica.revisar(respuesta)[0] if nombre == "qwen3" else []
            if errores:  # el código ya sabe el resultado correcto: se le devuelve una vez
                with contextlib.suppress(OSError, ValueError):
                    respuesta, evidencia = subagente(
                        f"{tarea}\n\nTu respuesta anterior:\n{respuesta[:2000]}\n\nTiene estas operaciones mal: "
                        f"{'; '.join(errores[:5])}. Corrígelas y rehaz todo lo que dependa de ellas.",
                        f"{tarea_id}-{nombre}", funciones, esquemas)
        except (OSError, ValueError) as e:
            log(f"[{tarea_id}] {nombre} no pudo intentarlo: {type(e).__name__}")
            return None
        finally:
            _tl.segundo = _tl.limite_t = None
            with contextlib.suppress(Exception):  # libera la memoria para lo que sigue
                _post_json(OLLAMA_URL + "/api/generate", {"model": SEGUNDOS[nombre][0], "keep_alive": 0}, timeout=10)
    try:
        ok, nuevo = verificar(tarea, respuesta, tarea_id, evidencia)
    except OSError:
        ok, nuevo = False, "no se pudo verificar"
    return nombre, respuesta, ok, nuevo


def _antecedente(previa, motivo):
    if motivo == PREPARADO:
        return previa
    return (f"RESPUESTA ANTERIOR (no aceptada):\n{previa or '(ninguna)'}\n\n"
            f"MOTIVO DEL RECHAZO:\n{motivo or '(sin motivo)'}")


def escalar_claude(nivel, tarea, previa, motivo, tarea_id, extra=None):
    """Llama a Claude Code en modo no interactivo. Devuelve el texto o None si falla."""
    modelo = MODELOS_CLAUDE[nivel]
    prompt = (
        "Resuelve esta subtarea en español. Puedes usar las herramientas disponibles sobre "
        "la carpeta de trabajo. Responde solo con la respuesta final.\n\n"
        f"SUBTAREA:\n{tarea}\n\n{_antecedente(previa, motivo)}"
    )
    # Claude Code liviano: sin MCP, sin skills, sin reglas de usuario y con instrucciones cortas.
    # Baja la entrada de ~157.000 a ~9.000 tokens por llamada (medido el 13-dic-2026).
    herramientas = ["Read", "Grep", "Glob", "WebSearch", "WebFetch"]
    if CFG["escribir"]:
        herramientas += ["Edit", "Write"]
    if CFG["ejecutar"]:
        herramientas += ["Bash"]
    lista = ",".join(herramientas)
    sin_mcp = os.path.join(CACHE, "sin_mcp.json")
    os.makedirs(CACHE, exist_ok=True)
    if not os.path.exists(sin_mcp):
        with open(sin_mcp, "w") as f:
            f.write('{"mcpServers": {}}')
    cmd = ["claude", "-p", prompt, "--model", modelo, "--output-format", "json",
           "--tools", lista, "--allowedTools", lista, "--max-turns", "15",
           "--strict-mcp-config", "--mcp-config", sin_mcp, "--disable-slash-commands",
           "--setting-sources", "project", "--no-session-persistence",
           "--system-prompt", ("Resuelves subtareas en español con las herramientas disponibles, "
                               f"sobre la carpeta {CFG['dir']}. Responde solo con el resultado y su "
                               "evidencia (líneas citadas, salida de comandos o URL).")]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=CFG["dir"], capture_output=True, text=True, timeout=900)
    except (subprocess.TimeoutExpired, OSError) as e:
        log(f"  [{nivel}] fallo al invocar Claude: {type(e).__name__}")
        return None
    try:
        datos = json.loads(r.stdout)
    except json.JSONDecodeError:
        log(f"  [{nivel}] salida no JSON (código {r.returncode})")
        return None
    if r.returncode != 0 or datos.get("is_error"):
        log(f"  [{nivel}] Claude devolvió error: {str(datos.get('result') or datos.get('terminal_reason'))[:160]}")
        return None
    uso = datos.get("usage") or {}
    entrada = (uso.get("input_tokens", 0) + uso.get("cache_creation_input_tokens", 0)
               + uso.get("cache_read_input_tokens", 0))
    registrar(modelo, nivel, entrada, uso.get("output_tokens", 0), time.time() - t0,
              tarea_id, costo=datos.get("total_cost_usd"), extra=extra)
    return (datos.get("result") or "").strip()


# ---------------------------------------------------------------- enrutador de cupos (E3)

_cupos_mod = None
_codex_mod = None
_codex_ruta = None
_lock_carga = threading.Lock()


def cargar_cupos():
    """Carga herramientas/cupos.py (E1) con importlib. None si no está o no carga."""
    global _cupos_mod
    ruta = (os.environ.get("AGENTES_CUPOS_PY") or os.environ.get("CUPOS_PY")
            or os.path.join(AQUI, "..", "..", "..", "herramientas", "cupos.py"))
    ruta = os.path.realpath(ruta)
    with _lock_carga:
        if _cupos_mod is not None and getattr(_cupos_mod, "__file__", None) == ruta:
            return _cupos_mod
        if not os.path.isfile(ruta):
            return None
        try:
            spec = importlib.util.spec_from_file_location("cupos_agentes", ruta)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception:
            return None
        _cupos_mod = mod
        return mod


_escalera_mod = None


def cargar_escalera():
    """Carga herramientas/escalera.py (boletas) con importlib. None si no está o no carga."""
    global _escalera_mod
    ruta = (os.environ.get("AGENTES_ESCALERA_PY") or os.environ.get("ESCALERA_PY")
            or os.path.join(AQUI, "..", "..", "..", "herramientas", "escalera.py"))
    ruta = os.path.realpath(ruta)
    with _lock_carga:
        if _escalera_mod is not None and getattr(_escalera_mod, "__file__", None) == ruta:
            return _escalera_mod
        if not os.path.isfile(ruta):
            return None
        try:
            spec = importlib.util.spec_from_file_location("escalera_agentes", ruta)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception:
            return None
        _escalera_mod = mod
        return mod


def peldano_disponible(proveedor, modelo):
    """(disponible, motivo). Pregunta a cupos.disponible(proveedor, costo_estimado(modelo)).
    Sin cupos.py o si falla, el cupo es desconocido y desconocido nunca apaga."""
    cupos = cargar_cupos()
    if cupos is None:
        return True, "cupo desconocido (sin cupos.py)"
    try:
        costo = cupos.costo_estimado(modelo)
        libre = cupos.disponible(proveedor, costo)
    except Exception as e:
        return True, f"cupo desconocido (cupos.py falló: {type(e).__name__})"
    if libre:
        return True, ""
    return False, f"{proveedor} apagado o sin cupo (corte 98 %, costo estimado {costo})"


def anotar_ruta(tarea_id, peldano, proveedor, modelo, accion, motivo=""):
    """Fila de decisión de ruta en el registro. Usa evento «ruta» (sin «modelo» de tokens):
    no cuenta como llamada ni como «intento» del despachador por tipo del MCP local."""
    os.makedirs(CACHE, exist_ok=True)
    fila = {
        "fecha": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "evento": "ruta",
        "tarea_id": str(tarea_id),
        "peldano": peldano,
        "proveedor": proveedor,
        "modelo_ruta": modelo,
        "accion": accion,  # salto | intento | preparado | rechazo | resuelto | fin
        "privado": bool(CFG.get("privado")),
        "sesion": os.environ.get("CLAUDE_CODE_SESSION_ID", ""),
    }
    if motivo:
        fila["motivo"] = str(motivo)[:300]
    with _lock_registro:
        with open(REGISTRO, "a", encoding="utf-8") as f:
            f.write(json.dumps(fila, ensure_ascii=False) + "\n")


def cargar_codex_delegar():
    """Carga herramientas/codex_delegar.py (etapa E2), dueño de `codex exec`: revisa privado,
    carpeta, palabras vedadas y cupo, corre Codex y registra tokens. None si no está, no carga o
    no trae delegar_codex (E2 sin fusionar). El resultado, bueno o malo, queda en caché por ruta."""
    global _codex_mod, _codex_ruta
    ruta = (os.environ.get("AGENTES_CODEX_DELEGAR_PY")
            or os.path.join(AQUI, "..", "..", "..", "herramientas", "codex_delegar.py"))
    ruta = os.path.realpath(ruta)
    with _lock_carga:
        if _codex_ruta == ruta:
            return _codex_mod
        _codex_ruta, _codex_mod = ruta, None
        if not os.path.isfile(ruta):
            return None
        try:
            spec = importlib.util.spec_from_file_location("codex_delegar_agentes", ruta)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception as e:
            log(f"  [codex] no cargó codex_delegar.py: {type(e).__name__}")
            return None
        if not callable(getattr(mod, "delegar_codex", None)):
            return None
        _codex_mod = mod
        return mod


def conector_codex():
    """True si herramientas/codex_delegar.py (E2) está y trae delegar_codex."""
    return cargar_codex_delegar() is not None


def delegar_codex(nivel, tarea, previa, motivo, tarea_id):
    """Único punto de enganche con Codex: llama a codex_delegar.delegar_codex (E2). Este script
    nunca arma su propio `codex exec`. Devuelve el texto de la respuesta o None si falla o se niega."""
    if CFG.get("privado"):  # doble guarda: los datos privados nunca van a Codex
        return None
    cd = cargar_codex_delegar()
    if cd is None:
        log(f"  [{nivel}] sin conector Codex (codex_delegar.py no disponible)")
        return None
    prompt = (
        "Resuelve esta subtarea en español sobre la carpeta de trabajo. Responde solo con el "
        "resultado y su evidencia (líneas citadas, salida de comandos o URL).\n\n"
        f"SUBTAREA:\n{tarea}\n\n{_antecedente(previa, motivo)}"
    )
    try:
        r = cd.delegar_codex(prompt, CFG["dir"], nivel=nivel, privado=False,
                             escribir=bool(CFG.get("escribir")), registrar=registrar,
                             tarea_id=str(tarea_id))
    except Exception as e:  # delegar_codex no debería lanzar; si lo hace, el peldaño se rechaza
        log(f"  [{nivel}] codex_delegar falló: {type(e).__name__}: {str(e)[:120]}")
        return None
    r = r if isinstance(r, dict) else {}
    if r.get("resultado") != "ok":
        log(f"  [{nivel}] codex_delegar: {r.get('resultado')} {r.get('motivo', '')} "
            f"{str(r.get('error', ''))[:120]}")
        return None
    return (r.get("respuesta") or "").strip() or None


def escalera_activa():
    """Peldaños de ESCALERA hasta CFG['hasta']."""
    hasta = CFG.get("hasta") or PELDANOS[-1]
    if hasta not in PELDANOS:
        hasta = PELDANOS[-1]
    return [p for p in ESCALERA if PELDANOS.index(p[0]) <= PELDANOS.index(hasta)]


def resolver(sub_id, tarea, esquemas, funciones):
    """Nemotron primero; si la verificación falla, sube por la escalera medida. Antes de cada
    peldaño pregunta al interruptor de cupos y salta el que esté apagado. Cada decisión queda
    en el registro (evento «ruta»)."""
    privado = bool(CFG.get("privado"))
    _tl.eval = 0  # tokens de Nemotron de esta subtarea (el hilo puede venir de otra subtarea)
    respuesta, ok, motivo, otro = en_local(tarea, sub_id, funciones, esquemas)
    log(f"[{sub_id}] intento local: {'resuelto' if ok else 'rechazado'}")
    if ok and not otro:
        anotar_ruta(sub_id, "nemotron", "local", MODELO, "resuelto")
        anotar_ruta(sub_id, "nemotron", "local", MODELO, "fin", "resuelta")
        return {"id": sub_id, "tarea": tarea, "nivel_que_resolvió": "nemotron",
                "proveedor": "local", "ok": True, "respuesta": respuesta}
    anotar_ruta(sub_id, "nemotron", "local", MODELO, "resuelto" if ok and con_cifras(tarea)
                else "preparado" if motivo == PREPARADO else "rechazo", motivo)
    previa, saltos = respuesta, []
    intentados = ["nemotron"]  # peldaños que de verdad rechazaron o corrieron (para la boleta)
    if otro:
        nombre = otro[0]
        anotar_ruta(sub_id, nombre, "local", SEGUNDOS[nombre][0], "resuelto" if ok else "rechazo", motivo)
        if ok:
            return {"id": sub_id, "tarea": tarea, "nivel_que_resolvió": nombre,
                    "proveedor": "local", "ok": True, "respuesta": respuesta}
        intentados.append(nombre)
    for peldano, proveedor, modelo in escalera_activa():
        if privado and proveedor == "codex":
            anotar_ruta(sub_id, peldano, proveedor, modelo, "salto", "privado: nunca va a Codex")
            saltos.append(f"{peldano}: privado")
            continue
        libre, por_que = peldano_disponible(proveedor, modelo)
        if not libre:
            log(f"[{sub_id}] salta {peldano}: {por_que}")
            anotar_ruta(sub_id, peldano, proveedor, modelo, "salto", por_que)
            saltos.append(f"{peldano}: {proveedor} apagado")
            continue
        if proveedor == "codex" and not conector_codex():
            anotar_ruta(sub_id, peldano, proveedor, modelo, "salto", "sin conector Codex (E2)")
            saltos.append(f"{peldano}: sin conector")
            continue
        log(f"[{sub_id}] verificación falló ({motivo[:80]}); escala a {peldano}")
        anotar_ruta(sub_id, peldano, proveedor, modelo, "intento", por_que or motivo)
        intentados.append(peldano)
        if proveedor == "claude":
            nueva = escalar_claude(peldano, tarea, previa, motivo, sub_id)
        else:
            nueva = delegar_codex(peldano, tarea, previa, motivo, sub_id)
        if nueva is None:
            anotar_ruta(sub_id, peldano, proveedor, modelo, "rechazo", "sin respuesta")
            continue
        ok, motivo = verificar(tarea, nueva, sub_id, (
            f"(Respuesta de {peldano}, que leyó los archivos y la web con sus propias herramientas; "
            "sus citas cuentan como evidencia. Rechaza solo si no cubre lo que pide la subtarea, "
            "si se contradice o si reconoce que no encontró lo pedido.)"))
        previa = nueva
        if ok:
            anotar_ruta(sub_id, peldano, proveedor, modelo, "resuelto")
            anotar_ruta(sub_id, peldano, proveedor, modelo, "fin", "resuelta")
            return {"id": sub_id, "tarea": tarea, "nivel_que_resolvió": peldano,
                    "proveedor": proveedor, "ok": True, "respuesta": nueva}
        anotar_ruta(sub_id, peldano, proveedor, modelo, "rechazo", motivo)
    if saltos:
        motivo = f"{motivo} [peldaños saltados: {'; '.join(saltos)}]".strip()
        if privado and not any(p == "claude" and peldano_disponible(p, m)[0]
                               for _, p, m in escalera_activa()):
            motivo = ("tarea privada con Claude apagado: no se manda a Codex. "
                      "Resuélvela en la conversación principal o espera el reinicio de Claude. "
                      + motivo)
    log(f"[{sub_id}] sin verificación; marcada PARA_OPUS")
    anotar_ruta(sub_id, "opus", "claude", "opus", "fin", motivo)
    boleta = _boleta_de_fallo(tarea, motivo, intentados)
    return {"id": sub_id, "tarea": tarea, "nivel_que_resolvió": "PARA_OPUS",
            "proveedor": "opus", "ok": False, "respuesta": previa, "motivo": motivo,
            "boleta": boleta}


def _boleta_de_fallo(tarea, motivo, peldanos):
    """Boleta «fallo_local» para que un agente de Claude pueda correr tras el rechazo real de
    Nemotron. Usa los tokens de Nemotron medidos en esta subtarea. None si no se puede emitir."""
    E = cargar_escalera()
    if E is None:
        log("  sin boleta: escalera.py no carga")
        return None
    try:
        causa = "preparado_local" if motivo.startswith(PREPARADO) and tuple(peldanos) == ("nemotron",) else "fallo_local"
        return E.emitir(tarea, os.environ.get("CLAUDE_CODE_SESSION_ID", ""), causa,
                        motivo=motivo, eval_count=_tokens_hilo(), peldanos=tuple(peldanos))
    except (ValueError, OSError) as e:
        log(f"  sin boleta: {type(e).__name__}: {str(e)[:120]}")
        return None


# ---------------------------------------------------------------- comandos

def planificar(texto):
    mensajes = [
        {"role": "system", "content": (
            "Descompones tareas en subtareas concretas y verificables. Responde solo JSON con la "
            "forma {\"subtareas\":[{\"id\":1,\"tarea\":\"...\"}]}. Máximo 6 subtareas. Si la tarea "
            "es simple, usa una sola subtarea con el texto completo.")},
        {"role": "user", "content": texto},
    ]
    datos = chat_json(mensajes, tarea_id="plan")
    subs = []
    if isinstance(datos, dict) and isinstance(datos.get("subtareas"), list):
        for i, s in enumerate(datos["subtareas"][:MAX_SUBTAREAS], start=1):
            if isinstance(s, dict) and str(s.get("tarea", "")).strip():
                subs.append({"id": i, "tarea": str(s["tarea"]).strip()})
    return subs or [{"id": 1, "tarea": texto}]


def integrar(texto, resultados):
    bloques = []
    for r in resultados:
        estado = r["respuesta"] if r["ok"] else (
            f"[NO VERIFICADA, marcada PARA_OPUS: {r.get('motivo', '')}]\n{r['respuesta']}")
        bloques.append(f"Subtarea {r['id']}: {r['tarea']}\nResultado:\n{estado}")
    mensajes = [
        {"role": "system", "content": (
            "Integra los resultados de subtareas en una única respuesta clara en español. "
            "No añadas datos que no estén en los resultados. Si alguna subtarea no está "
            "verificada, indícalo.")},
        {"role": "user", "content": f"TAREA:\n{texto}\n\n" + "\n\n".join(bloques)},
    ]
    return (chat(mensajes, tarea_id="integracion").get("content") or "").strip()


def exigir_nemotron():
    """Sin Ollama (Mac apagado, sesión en la nube o desde el celular) no hay escalón 1:
    sale con código 3 para que la sesión use directamente Haiku y Sonnet."""
    try:
        _get_json(OLLAMA_URL + "/api/tags", timeout=5)
    except Exception:
        print("NEMOTRON_NO_DISPONIBLE: Ollama no responde. Usa los agentes de Claude "
              "(Haiku, luego Sonnet) para esta tarea; vuelve a /agentes cuando el Mac esté arriba.",
              file=sys.stderr)
        sys.exit(3)


def cmd_tarea(args):
    exigir_nemotron()
    subs = planificar(args.texto)
    if len(subs) == 1:
        subs = [{"id": 1, "tarea": args.texto}]
    else:
        subs = [{"id": x["id"], "tarea": f"{x['tarea']}\n\n(Contexto, tarea general: {args.texto})"}
                for x in subs]
    log(f"plan: {len(subs)} subtarea(s)")
    CFG["segundo_local"] = True  # en `lote` no: cambiar de modelo por cada ítem costaría minutos
    esquemas, funciones = herramientas_disponibles()
    with concurrent.futures.ThreadPoolExecutor(max_workers=CFG["paralelo"]) as ex:
        resultados = list(ex.map(lambda s: resolver(s["id"], s["tarea"], esquemas, funciones), subs))
    final = integrar(args.texto, resultados)
    if args.json:
        informe = {
            "final": final,
            "subtareas": [{"id": r["id"], "tarea": r["tarea"],
                           "nivel_que_resolvió": r["nivel_que_resolvió"],
                           "proveedor": r.get("proveedor"),
                           "ok": r["ok"], "respuesta": r["respuesta"],
                           "boleta": r.get("boleta")} for r in resultados],
            "tokens_por_modelo": USO_CORRIDA,
        }
        print(json.dumps(informe, ensure_ascii=False, indent=2))
    else:
        print(final)


def cmd_boleta(args):
    """Solo modelos locales: Nemotron y, si falla, Qwen (cuentas) o GPT-OSS (lo demás), sin planificar
    ni subir. Si resuelve alguno, no hace falta agente (código 0). Si no,
    emite una boleta que el hook de agentes exige para lanzar un agente de Claude (código 10)."""
    E = cargar_escalera()
    if E is None:
        print("escalera.py no carga: no se puede emitir boleta", file=sys.stderr)
        return 1
    encargo = args.texto
    if len(E.palabras_significativas(encargo)) < E.MIN_PALABRAS:
        print(f"Encargo demasiado corto: necesita al menos {E.MIN_PALABRAS} palabras de 5 letras "
              "o más para que la boleta se pueda verificar.", file=sys.stderr)
        return 2
    CFG["max_pasos"], CFG["segundo_local"] = 6, True
    CFG["limite_t"] = time.time() + LIMITE_BOLETA_S
    sesion = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    _tl.eval, _tl.preparado, _tl.sin_segundo = 0, "", None
    respuesta, motivo, ok, causa, segundo = "", "", False, None, None
    try:
        esquemas, funciones = herramientas_disponibles()
        respuesta, ok, motivo, segundo = en_local(encargo, "boleta", funciones, esquemas)
    except (TimeoutError, socket.timeout):
        causa = "local_ocupado"
    except urllib.error.URLError as e:
        causa = "local_ocupado" if isinstance(e.reason, (TimeoutError, socket.timeout)) else "local_caido"
    except OSError:
        causa = "local_caido"
    finally:
        CFG.pop("limite_t", None)
    peldanos = ["nemotron"] + ([segundo[0]] if segundo else [])
    if causa is None and ok:
        print(respuesta)
        print("Resuelto en local: no hace falta agente")
        return 0
    causa = causa or ("preparado_local" if motivo == PREPARADO else "fallo_local")
    hallazgos = {"fallo_local": respuesta[:3000], "preparado_local": respuesta}.get(causa, _tl.preparado)
    try:
        bid = E.emitir(encargo, sesion, causa, motivo=motivo, hallazgos=hallazgos,
                       eval_count=_tokens_hilo(), peldanos=tuple(peldanos))
    except (ValueError, OSError) as e:
        print(f"No se emitió boleta: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"boleta": bid, "causa": causa, "motivo": motivo, "hallazgos": hallazgos,
                          "intentaron": peldanos if causa == "fallo_local" else []},
                         ensure_ascii=False, indent=2))
    else:
        print(f"Boleta: {bid} (causa: {causa})")
        if causa == "fallo_local":
            print("Intentaron: " + ", ".join(peldanos) + ("" if segundo else
                  f" (el segundo modelo local no pudo correr{': ' + _tl.sin_segundo if _tl.sin_segundo else ''})"))
        if motivo:
            print(f"Motivo: {motivo}")
        if hallazgos:
            print(hallazgos if hallazgos.startswith("PAQUETE LOCAL") else f"Hallazgos del intento local:\n{hallazgos}")
        print(f"Pega {bid} y estos hallazgos en el prompt del agente.")
    return 10


def cmd_leer(args):
    """Resume archivos o la salida de un comando (`… | agentes.py leer - --pregunta "…"`) con el mismo
    código de `local_resumir`: Nemotron, verificación de cifras y rutas, y Haiku si falla."""
    ruta = os.path.realpath(os.path.join(AQUI, "..", "..", "llm-local", "scripts", "servidor_mcp.py"))
    spec = importlib.util.spec_from_file_location("servidor_mcp_leer", ruta)
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    rutas = [_ruta(r) for r in args.rutas if r != "-"]
    for r in rutas:  # el mapa del archivo sale del código, con líneas exactas y sin gastar modelo
        piezas = preparar.esquema(r) if os.path.isfile(r) else []
        if piezas:
            print(f"{r}\n" + "\n".join(f"  {a}-{b} {n}" for a, b, n in piezas[:40])
                  + (f"\n  … y {len(piezas) - 40} más" if len(piezas) > 40 else ""))
    try:
        r = mcp.h_resumir({"rutas": rutas, "texto": sys.stdin.read() if "-" in args.rutas else None,
                           "pregunta": args.pregunta, "max_palabras": args.palabras,
                           "privado": bool(CFG.get("privado"))})
    except mcp.ErrorLocal as e:
        print(f"No se pudo resumir: {e}", file=sys.stderr)
        return 1
    print(r["texto"])
    return 1 if r.get("error") else 0


def _leer_jsonl(ruta):
    with open(ruta, encoding="utf-8") as f:
        for n, linea in enumerate(f, start=1):
            linea = linea.strip()
            if linea:
                yield n, json.loads(linea)


def cmd_lote(args):
    exigir_nemotron()
    if not args.instruccion:
        sys.exit("ERROR: lote requiere --instruccion")
    hechos = set()
    if os.path.exists(args.salida):
        with open(args.salida, encoding="utf-8") as f:
            for linea in f:
                if linea.strip():
                    hechos.add(json.dumps(json.loads(linea).get("id"), sort_keys=True))
    pendientes = []
    for n, item in _leer_jsonl(args.archivo):
        iid = item.get("id", n) if isinstance(item, dict) else n
        if json.dumps(iid, sort_keys=True) in hechos:
            continue
        texto = item.get("texto", json.dumps(item, ensure_ascii=False)) if isinstance(item, dict) else json.dumps(item, ensure_ascii=False)
        pendientes.append((iid, texto))
    log(f"lote: {len(pendientes)} pendiente(s), {len(hechos)} ya hechos")
    esquemas, funciones = herramientas_disponibles()

    def procesar(par):
        iid, texto = par
        prompt = f"{args.instruccion}\n\nÍtem:\n{texto}"
        r = resolver(iid, prompt, esquemas, funciones)
        return {"id": iid, "nivel_que_resolvió": r["nivel_que_resolvió"],
                "proveedor": r.get("proveedor"), "ok": r["ok"], "respuesta": r["respuesta"]}

    os.makedirs(os.path.dirname(os.path.abspath(args.salida)), exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=CFG["paralelo"]) as ex:
        futuros = [ex.submit(procesar, p) for p in pendientes]
        for fut in concurrent.futures.as_completed(futuros):
            linea = json.dumps(fut.result(), ensure_ascii=False)
            with _lock_registro:
                with open(args.salida, "a", encoding="utf-8") as f:
                    f.write(linea + "\n")
    log("lote terminado")


def es_codex(fila):
    return fila.get("proveedor") == "codex" or str(fila.get("modelo", "")).startswith("gpt-6")


def cmd_ahorro(args):
    corte = datetime.datetime.now().astimezone() - datetime.timedelta(days=args.dias)
    tot, codex, rutas = {}, set(), {"salto": 0, "por_proveedor": {}}
    escalera = {}  # proyecto -> {sesiones, agentes}: agentes de Claude lanzados sin pasar por /agentes
    if os.path.exists(REGISTRO):
        with open(REGISTRO, encoding="utf-8") as f:
            for linea in f:
                if not linea.strip():
                    continue
                try:
                    fila = json.loads(linea)
                    if datetime.datetime.fromisoformat(fila["fecha"]) < corte:
                        continue
                except (ValueError, KeyError, TypeError):
                    continue
                if fila.get("evento") == "ruta":
                    if fila.get("accion") == "salto":
                        rutas["salto"] += 1
                    elif fila.get("accion") == "fin":
                        p = fila.get("proveedor", "?")
                        rutas["por_proveedor"][p] = rutas["por_proveedor"].get(p, 0) + 1
                    continue
                if fila.get("evento") == "escalera" and fila.get("accion") == "sin_agentes":
                    e = escalera.setdefault(os.path.basename(fila.get("cwd") or "") or "?",
                                            {"agentes": 0, "sesiones": set()})
                    e["agentes"] += 1
                    e["sesiones"].add(fila.get("sesion", ""))
                    continue
                if "modelo" not in fila:  # filas de evento sin tokens (p. ej. «cupo» de cupos.py)
                    continue
                if es_codex(fila):
                    codex.add(fila["modelo"])
                m = tot.setdefault(fila["modelo"], {"llamadas": 0, "prompt": 0, "eval": 0})
                m["llamadas"] += 1
                m["prompt"] += fila.get("prompt_eval_count", 0)
                m["eval"] += fila.get("eval_count", 0)
    for modelo, m in sorted(tot.items()):
        print(f"{modelo}: {m['llamadas']} llamadas, entrada {m['prompt']}, salida {m['eval']}")
    # Local = modelos de Ollama (nemotron, qwen3, gpt-oss); Claude = claude-*; Codex = gpt-6.x.
    def suma(cond):
        return sum(m["prompt"] + m["eval"] for k, m in tot.items() if cond(k))
    tokens_local = suma(lambda k: not k.startswith("claude") and k not in codex)
    gastado_claude = suma(lambda k: k.startswith("claude"))
    gastado_codex = suma(lambda k: k in codex)
    print(f"Tokens locales (Ollama): {tokens_local}")
    print(f"Tokens Claude gastados: {gastado_claude}")
    print(f"Tokens Codex gastados: {gastado_codex}")
    print(f"Tokens de Claude evitados (estimado, = tokens locales): {tokens_local}")
    if rutas["salto"] or rutas["por_proveedor"]:
        fin = ", ".join(f"{k} {v}" for k, v in sorted(rutas["por_proveedor"].items()))
        print(f"Enrutador: {rutas['salto']} peldaños saltados por cupo o privacidad; "
              f"subtareas terminadas por proveedor: {fin or 'ninguna'}")
    if escalera:
        n = sum(v["agentes"] for v in escalera.values())
        det = ", ".join(f"{k} {v['agentes']} ({len(v['sesiones'])} sesiones)"
                        for k, v in sorted(escalera.items(), key=lambda kv: -kv[1]["agentes"]))
        print(f"Escalera: {n} agentes de Claude lanzados sin pasar por /agentes: {det}")


def cmd_estado(args):
    fallos = []
    try:
        tags = _get_json(OLLAMA_URL + "/api/tags", timeout=5)
        nombres = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
        print("Ollama: OK")
        if MODELO in nombres or (MODELO + ":latest") in nombres:
            print(f"Modelo {MODELO}: OK")
        else:
            print(f"Modelo {MODELO}: FALTA")
            fallos.append("modelo")
    except Exception as e:
        print(f"Ollama: FALLA ({type(e).__name__}: {e})")
        fallos.append("ollama")
    try:
        _get_json(SEARX_URL + "/search?" + urllib.parse.urlencode({"q": "test", "format": "json"}), timeout=10)
        print("SearXNG: OK")
    except Exception as e:
        print(f"SearXNG: FALLA ({type(e).__name__}: {e})")
        fallos.append("searxng")
    if not shutil.which("rg"):
        print("ripgrep (rg): no instalado, se usará grep")
    return 1 if fallos else 0


def opciones_comunes(parser, suprimir=False):
    d = (lambda v: argparse.SUPPRESS) if suprimir else (lambda v: v)
    parser.add_argument("--dir", default=d(os.getcwd()), help="carpeta de trabajo")
    parser.add_argument("--paralelo", type=int, default=d(CFG["paralelo"]),
                        help="llamadas simultáneas a Ollama (OLLAMA_NUM_PARALLEL)")
    parser.add_argument("--max-pasos", type=int, default=d(12), help="pasos máximos del subagente")
    parser.add_argument("--hasta", choices=PELDANOS, default=d("astra-high"),
                        help="escalada máxima (sonnet = sin Astra)")
    parser.add_argument("--privado", action="store_true", default=d(False),
                        help="datos privados: nunca van a Codex")
    parser.add_argument("--escribir", action="store_true", default=d(False),
                        help="habilita escribir_archivo")
    parser.add_argument("--ejecutar", action="store_true", default=d(False),
                        help="habilita ejecutar")
    return parser


def construir_parser():
    p = opciones_comunes(argparse.ArgumentParser(
        description="Orquestador de agentes (Nemotron -> Haiku -> Codex terra/sol -> Sonnet -> Codex astra)"))
    sub = p.add_subparsers(dest="cmd", required=True)
    # Las mismas opciones también después del subcomando; el valor del subcomando prevalece.
    comun = opciones_comunes(argparse.ArgumentParser(add_help=False), suprimir=True)

    t = sub.add_parser("tarea", parents=[comun], help="planifica, ejecuta y verifica una tarea")
    t.add_argument("texto")
    t.add_argument("--json", action="store_true", help="informe JSON por stdout")
    t.set_defaults(fn=cmd_tarea)

    b = sub.add_parser("boleta", parents=[comun],
                       help="solo modelos locales; si no resuelve, emite la boleta para un agente de Claude")
    b.add_argument("texto")
    b.add_argument("--json", action="store_true", help="resultado JSON por stdout")
    b.set_defaults(fn=cmd_boleta)

    le = sub.add_parser("leer", parents=[comun], help="resume archivos o una salida larga sin traerlos al contexto")
    le.add_argument("rutas", nargs="+", help="archivos, o - para leer la entrada estándar")
    le.add_argument("--pregunta", default="Resume lo esencial.")
    le.add_argument("--palabras", type=int, default=250)
    le.set_defaults(fn=cmd_leer)

    lo = sub.add_parser("lote", parents=[comun], help="procesa un JSONL ítem por ítem")
    lo.add_argument("archivo")
    lo.add_argument("--instruccion", required=True)
    lo.add_argument("--salida", required=True)
    lo.set_defaults(fn=cmd_lote)

    a = sub.add_parser("ahorro", parents=[comun], help="tokens y ahorro estimado")
    a.add_argument("--dias", type=int, default=7)
    a.set_defaults(fn=cmd_ahorro)

    e = sub.add_parser("estado", parents=[comun], help="verifica Ollama, modelo y SearXNG")
    e.set_defaults(fn=cmd_estado)
    return p


def main(argv=None):
    args = construir_parser().parse_args(argv)
    carpeta = os.path.abspath(os.path.expanduser(args.dir))
    if not os.path.isdir(carpeta):  # con la carpeta mal escrita, el modelo solo puede fallar
        print(f"No existe la carpeta de trabajo: {carpeta}. Corrige --dir.", file=sys.stderr)
        return 2
    CFG.update({
        "dir": carpeta,
        "paralelo": max(1, args.paralelo),
        "max_pasos": max(1, args.max_pasos),
        "hasta": args.hasta,
        "escribir": args.escribir,
        "ejecutar": args.ejecutar,
        "privado": args.privado,
    })
    resultado = args.fn(args)
    return resultado if isinstance(resultado, int) else 0


if __name__ == "__main__":
    sys.exit(main())
