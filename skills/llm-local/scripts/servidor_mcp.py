#!/usr/bin/env python3
"""Servidor MCP local (stdio): los modelos de Ollama del Mac como herramientas de Claude Code.

Herramientas: local_resumir, local_clasificar, local_extraer, local_cuentas,
local_segunda_opinion. Reutiliza `skills/agentes/scripts/agentes.py` (registro, ranuras,
verificador y escalado a Haiku) y suma un repartidor que aprende del registro.

Solo biblioteca estándar de Python 3 (JSON-RPC por stdio escrito a mano, sin el paquete `mcp`).
Registro (nivel usuario):
  claude mcp add --transport stdio --scope user local -- python3 <ruta>/servidor_mcp.py
"""
import contextlib
import fcntl
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

VERSION = "1.0.0"
AQUI = os.path.dirname(os.path.realpath(__file__))


def _cargar_agentes():
    ruta = os.environ.get("AGENTES_PY") or os.path.join(
        AQUI, "..", "..", "agentes", "scripts", "agentes.py")
    spec = importlib.util.spec_from_file_location("agentes", os.path.realpath(ruta))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["agentes"] = mod
    spec.loader.exec_module(mod)
    return mod


agentes = _cargar_agentes()
sys.path.insert(0, AQUI)
import memoria  # noqa: E402  (memoria de ejemplos, Etapa 3)

# Para pruebas: aísla registro y candados del registro real del usuario.
if os.environ.get("LOCAL_MCP_CACHE"):
    agentes.CACHE = os.environ["LOCAL_MCP_CACHE"]
    agentes.REGISTRO = os.path.join(agentes.CACHE, "registro.jsonl")

OLLAMA = agentes.OLLAMA_URL
MODELOS = {
    "nemotron": agentes.MODELO,
    "qwen3": os.environ.get("LOCAL_MODELO_CUENTAS", "qwen3:14b"),
    "gpt-oss": os.environ.get("LOCAL_MODELO_DESEMPATE", "gpt-oss:20b"),
}
KEEP_ALIVE = os.environ.get("LOCAL_KEEP_ALIVE", "60s")
MODELO_HAIKU = agentes.MODELOS_CLAUDE["haiku"]

VENTANA = 20          # últimas tareas de Nemotron que mira el repartidor
UMBRAL = 0.5          # por debajo de esta tasa de éxito, el tipo empieza en Haiku
SONDEO_CADA = 10      # cada tantas tareas vuelve a probar Nemotron
MAX_TROZO = 18000     # caracteres por trozo al resumir
MAX_TROZOS = 40
MAX_BYTES_ARCHIVO = 5_000_000
MAX_ITEMS = 200
MAX_MEM_ENTRADA = 6000  # una entrada más larga no se guarda ni busca en la memoria de ejemplos
MAX_MEM_UNO = 4000      # caracteres (entrada + salida) de un ejemplo que entra al prompt
MAX_MEM_TOTAL = 9000    # caracteres de todos los ejemplos juntos en un prompt

SENSIBLES = re.compile(
    r"(/\.ssh/|/\.gnupg/|/\.aws/|/Library/Keychains/|(^|/)\.env(\.[^/]*)?$|"
    r"(^|/)id_(rsa|ed25519|ecdsa)|\.pem$|\.p12$|\.key$|(^|/)credentials(\.json)?$)", re.I)


class ErrorLocal(Exception):
    """Fallo esperado del servidor o del modelo; el mensaje se muestra tal cual."""


class OllamaApagado(ErrorLocal):
    pass


# ---------------------------------------------------------------- números colombianos

def a_numero(s):
    """Lector de números de `benchmarks/torneo-modelos-2026-12/torneo.py` (a_numero), con dos
    ampliaciones: «1.234.567» (varios puntos, sin coma) se lee como miles, y «0,025» (parte
    entera que empieza en 0) como decimal, no como 25."""
    s = s.strip().rstrip(".").replace(" ", "")
    if "," in s and "." in s:
        d = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if d == "," else ",", "").replace(d, ".")
    elif "," in s:
        partes = s.split(",")
        miles = all(len(x) == 3 for x in partes[1:]) and not partes[0].lstrip("-").startswith("0")
        s = s.replace(",", "") if miles else s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    return float(s)


def extraer_respuesta(texto):
    """Última línea «RESPUESTA: <número>» del texto, como float; None si no hay o no se lee."""
    limpio = re.sub(r"<think>.*?</think>", "", texto or "", flags=re.S)
    m = re.findall(r"RESPUESTA:\s*\**\s*\$?\s*(-?[\d.,]*\d)", limpio)
    if not m:
        return None
    try:
        return a_numero(m[-1])
    except ValueError:
        return None


# ---------------------------------------------------------------- Ollama: un modelo a la vez

def _slug(modelo):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", modelo)


def _abrir_candado(nombre):
    os.makedirs(agentes.CACHE, exist_ok=True)
    return open(os.path.join(agentes.CACHE, nombre), "a")


def _http(ruta, cuerpo=None, timeout=900):
    url = OLLAMA + ruta
    try:
        if cuerpo is None:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        return agentes._post_json(url, cuerpo, timeout)
    except urllib.error.HTTPError as e:
        detalle = ""
        with contextlib.suppress(Exception):
            detalle = e.read().decode("utf-8", "replace")[:200]
        if e.code == 404 and "model" in detalle.lower():
            nombre = (cuerpo or {}).get("model", "")
            raise ErrorLocal(f"Falta el modelo {nombre} en Ollama. Instálalo con: ollama pull {nombre}")
        raise ErrorLocal(f"Ollama respondió HTTP {e.code}: {detalle}")
    except (socket.timeout, TimeoutError):
        raise ErrorLocal(f"Ollama no respondió a tiempo ({timeout} s).")
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)):
            raise ErrorLocal(f"Ollama no respondió a tiempo ({timeout} s).")
        raise OllamaApagado(
            f"Ollama no responde en {OLLAMA}: abre la app Ollama (/Applications/Ollama.app) y "
            "reintenta. Sin Ollama no hay modelos locales; si la tarea no es privada, hazla con "
            "los agentes de Claude (Haiku).")
    except ConnectionError:
        raise OllamaApagado(f"Ollama no responde en {OLLAMA}: abre la app Ollama y reintenta.")


def exigir_ollama():
    _http("/api/tags", timeout=5)


def _mismo_modelo(a, b):
    return a == b or a.split(":latest")[0] == b.split(":latest")[0]


@contextlib.contextmanager
def uso_modelo(modelo):
    """Garantiza un solo modelo cargado en Ollama entre todos los procesos del Mac.

    cambio.lock serializa los cambios; uso-<modelo>.lock (compartido mientras se usa) hace que el
    cambio espere a que terminen las llamadas en curso del modelo viejo antes de descargarlo."""
    cambio = _abrir_candado("cambio.lock")
    fcntl.flock(cambio, fcntl.LOCK_EX)
    uso = None
    try:
        cargados = [m.get("name") or m.get("model") for m in _http("/api/ps", timeout=10).get("models", [])]
        for otro in cargados:
            if not otro or _mismo_modelo(otro, modelo):
                continue
            c = _abrir_candado(f"uso-{_slug(otro)}.lock")
            try:
                fcntl.flock(c, fcntl.LOCK_EX)  # espera a quienes aún usan `otro`
                _http("/api/generate", {"model": otro, "keep_alive": 0}, timeout=30)
            finally:
                c.close()
        uso = _abrir_candado(f"uso-{_slug(modelo)}.lock")
        fcntl.flock(uso, fcntl.LOCK_SH)
    finally:
        cambio.close()
    try:
        yield
    finally:
        if uso is not None:
            uso.close()


_tl = threading.local()


def _acumular(modelo, data):
    acum = getattr(_tl, "acum", None)
    if acum is not None:
        a = acum.setdefault(modelo, [0, 0])
        a[0] += int(data.get("prompt_eval_count") or 0)
        a[1] += int(data.get("eval_count") or 0)


def llamar(modelo, mensajes, think=False, formato=None, opciones=None, timeout=300, logprobs=0):
    """Una llamada a /api/chat respetando un solo modelo en memoria. Devuelve el mensaje.
    Con logprobs=N (>0) pide las probabilidades por token y las deja en msg["_logprobs"]."""
    cuerpo = {"model": modelo, "messages": mensajes, "stream": False, "think": think,
              "keep_alive": KEEP_ALIVE,
              "options": opciones or {"temperature": 0, "num_ctx": 12288}}
    if formato:
        cuerpo["format"] = formato
    if logprobs:
        cuerpo["logprobs"] = True
        cuerpo["top_logprobs"] = int(logprobs)
    with uso_modelo(modelo):
        with agentes.ranura():
            data = _http("/api/chat", cuerpo, timeout=timeout)
    _acumular(modelo, data)
    msg = data.get("message", {}) or {}
    if logprobs:
        msg = dict(msg, _logprobs=data.get("logprobs") or [])
    return msg


def umbral_clasificar():
    """LOCAL_CLASIFICAR_UMBRAL (0–1): si la confianza de Nemotron en la etiqueta queda por debajo,
    el texto escala a Haiku (o se devuelve como fallo en modo privado). Sin la variable, apagado.
    Valor y método: benchmarks/intenciones-2026-12/README.md."""
    v = os.environ.get("LOCAL_CLASIFICAR_UMBRAL", "").strip()
    if not v:
        return None
    try:
        u = float(v)
    except ValueError:
        return None
    return u if 0 < u < 1 else None


def modelo_clasificar():
    """LOCAL_CLASIFICAR_MODELO: modelo de Ollama para local_clasificar (p. ej. nemotron-intenciones:int8,
    el LoRA de intenciones de Nati fusionado). Sin la variable, apagado: se usa el Nemotron base.
    Ese LoRA está afinado para las etiquetas de Nati; con otras listas, mídelo antes de dejarlo puesto.
    Cómo se crea: benchmarks/intenciones-2026-12/README.md, §5.6."""
    return os.environ.get("LOCAL_CLASIFICAR_MODELO", "").strip() or MODELOS["nemotron"]


def confianza_etiqueta(contenido, etiqueta, logprobs):
    """Probabilidad conjunta de los tokens que escriben la etiqueta dentro del JSON
    (exp de la suma de sus logprobs). Sin logprobs utilizables devuelve None."""
    if not logprobs or not contenido or not etiqueta:
        return None
    k = contenido.find("etiqueta")
    ini = contenido.find(etiqueta, k + 8 if k >= 0 else 0)
    if ini < 0:
        return None
    fin, pos, suma, n = ini + len(etiqueta), 0, 0.0, 0
    for t in logprobs:
        tok = t.get("token") or ""
        a, b = pos, pos + len(tok)
        pos = b
        if b > ini and a < fin:
            suma += float(t.get("logprob") or 0.0)
            n += 1
    return math.exp(suma) if n else None


def _chat_nemotron(mensajes, herramientas=None, json_fmt=False, tarea_id=""):
    """Sustituye a agentes.chat para que el verificador de agentes.py pase por el candado de
    un-modelo-a-la-vez y por la cuenta de tokens del intento."""
    return llamar(MODELOS["nemotron"], mensajes, formato="json" if json_fmt else None)


agentes.chat = _chat_nemotron


# ---------------------------------------------------------------- memoria de ejemplos (embeddings)

_embed_visto = {"t": 0.0, "ok": False}


def _embed_disponible():
    """¿Está instalado el modelo de embeddings? Se consulta /api/tags a lo sumo cada 5 min."""
    if time.time() - _embed_visto["t"] < 300:
        return _embed_visto["ok"]
    ok = False
    with contextlib.suppress(ErrorLocal):
        nombres = [m.get("name") or m.get("model") or "" for m in _http("/api/tags", timeout=5).get("models", [])]
        ok = any(_mismo_modelo(n, memoria.MODELO_EMBED) for n in nombres)
        if not ok:
            print(f"[memoria] sin modelo de embeddings {memoria.MODELO_EMBED}: se trabaja sin ejemplos",
                  file=sys.stderr)
    _embed_visto.update(t=time.time(), ok=ok)
    return ok


def embeber(textos, tipo=""):
    """Vectores de los textos con el modelo de embeddings (un solo modelo en memoria, keep_alive 0).
    Devuelve una lista de vectores, o None si la memoria está apagada o el modelo no está."""
    if not textos or not (memoria.LEER or memoria.GUARDAR) or not _embed_disponible():
        return None
    modelo = memoria.MODELO_EMBED
    t0 = time.time()
    try:
        with uso_modelo(modelo):
            data = _http("/api/embed", {"model": modelo, "keep_alive": 0, "truncate": True,
                                        "input": [t[:memoria.MAX_CHARS_EMBED] for t in textos]},
                         timeout=300)
    except ErrorLocal as e:
        print(f"[memoria] embeddings no disponibles: {e}", file=sys.stderr)
        return None
    vectores = data.get("embeddings") or []
    if len(vectores) != len(textos):
        return None
    agentes.registrar(modelo, "local", data.get("prompt_eval_count") or 0, 0, time.time() - t0,
                      f"embed-{uuid.uuid4().hex[:8]}",
                      extra={"evento": "embed", "tipo": tipo, "textos": len(textos)})
    return vectores


def pares(ejemplos, usuario, asistente=lambda e: e["salida"]):
    """Ejemplos como turnos previos de la conversación (usuario → respuesta verificada)."""
    msgs = []
    for e in ejemplos:
        msgs += [{"role": "user", "content": usuario(e)},
                 {"role": "assistant", "content": asistente(e)}]
    return msgs


def recortar(ejemplos, max_uno, max_total):
    """Descarta ejemplos largos y corta la lista para que quepan en el contexto del modelo."""
    salida, total = [], 0
    for e in ejemplos:
        largo = len(e["entrada"]) + len(e["salida"])
        if largo > max_uno or total + largo > max_total:
            continue
        salida.append(e)
        total += largo
    return salida


def recordar(tipo, clave, entradas, privado):
    """Vectores de las entradas y, por cada una, sus ejemplos verificados más parecidos.
    Un ejemplo privado solo entra en una tarea privada, que nunca escala a la API."""
    if not memoria.activa(tipo):  # tipo sin memoria: ni siquiera se carga el modelo de embeddings
        return [None] * len(entradas), [[] for _ in entradas]
    vectores = embeber(entradas, tipo) or [None] * len(entradas)
    ejemplos = [memoria.buscar(tipo, clave, e, v, permitir_privados=privado) if v else []
                for e, v in zip(entradas, vectores)]
    return vectores, ejemplos


def memorizar(tipo, clave, entrada, salida, vector, privado, nivel):
    """Guarda un resultado que YA pasó la verificación determinista (nunca uno fallido)."""
    if vector is not None and salida:
        memoria.guardar(tipo, clave, entrada, salida, vector, privado, nivel)


def _nota_mem(n):
    return f" · {n} ejemplo{'s' if n != 1 else ''} de memoria" if n else ""


# ---------------------------------------------------------------- registro e intentos

@contextlib.contextmanager
def intento(tipo, nivel, modelo, tarea_id, privado=False):
    """Registra un intento (una fila con tokens, segundos, nivel, éxito y tipo).

    El cuerpo pone res["exito"]. Un fallo de infraestructura (Ollama apagado) no cuenta."""
    _tl.acum = {}
    res = {"exito": False}
    t0 = time.time()
    omitir = False
    try:
        yield res
    except OllamaApagado:
        omitir = True
        raise
    finally:
        acum, _tl.acum = _tl.acum, None
        if not omitir:
            propio = acum.pop(modelo, [0, 0])
            extra = {"evento": "intento", "tipo": tipo, "exito": bool(res["exito"]),
                     "privado": bool(privado)}
            if res.get("ejemplos") is not None:
                extra["ejemplos"] = res["ejemplos"]
            if res.get("confianza") is not None:
                extra["confianza"] = res["confianza"]
            agentes.registrar(modelo, nivel, propio[0], propio[1], time.time() - t0, tarea_id,
                              extra=extra)
            for otro, (p, e) in acum.items():  # p. ej. Nemotron verificando a Haiku
                agentes.registrar(otro, "nemotron", p, e, 0, tarea_id,
                                  extra={"evento": "apoyo", "tipo": tipo})


def leer_intentos(tipo, ruta=None, max_bytes=3_000_000):
    """Filas de intentos de `tipo` en la cola del registro, en orden cronológico."""
    ruta = ruta or agentes.REGISTRO
    if not os.path.exists(ruta):
        return []
    filas = []
    with open(ruta, "rb") as f:
        f.seek(0, os.SEEK_END)
        tam = f.tell()
        f.seek(max(0, tam - max_bytes))
        crudo = f.read().decode("utf-8", "replace")
    lineas = crudo.splitlines()
    if tam > max_bytes:
        lineas = lineas[1:]  # la primera puede venir cortada
    for linea in lineas:
        try:
            fila = json.loads(linea)
        except json.JSONDecodeError:
            continue
        if fila.get("evento") == "intento" and fila.get("tipo") == tipo:
            filas.append(fila)
    return filas


# ---------------------------------------------------------------- repartidor que aprende

def decidir_nivel(intentos, ventana=VENTANA, umbral=UMBRAL, sondeo=SONDEO_CADA):
    """Devuelve (nivel_inicial, motivo) para un tipo de tarea a partir de sus intentos.

    - Con menos de `ventana` intentos de Nemotron no hay historial: empieza en Nemotron.
    - Si Nemotron resolvió menos de `umbral` de sus últimos `ventana` intentos, empieza en Haiku.
    - Cada `sondeo` tareas empezadas fuera de Nemotron vuelve a probarlo.
    - Si sus 3 últimos intentos (sondeos) salieron bien, se le devuelve el tipo."""
    nem = [f for f in intentos if f.get("nivel") == "nemotron"]
    if len(nem) < ventana:
        return "nemotron", f"historial corto ({len(nem)}/{ventana})"
    tasa = sum(1 for f in nem[-ventana:] if f.get("exito")) / ventana
    if tasa >= umbral:
        return "nemotron", f"tasa {tasa:.0%} en las últimas {ventana}"
    if all(f.get("exito") for f in nem[-3:]):
        return "nemotron", f"recuperado: sus 3 últimos intentos salieron bien (tasa {tasa:.0%})"
    ultimo = nem[-1].get("tarea_id")
    despues, vistas = 0, set()
    pos = max(i for i, f in enumerate(intentos) if f.get("tarea_id") == ultimo)
    for f in intentos[pos + 1:]:
        if f.get("tarea_id") not in vistas:
            vistas.add(f.get("tarea_id"))
            despues += 1
    if despues >= sondeo:
        return "nemotron", f"sondeo: {despues} tareas desde su último intento (tasa {tasa:.0%})"
    return "haiku", f"Nemotron resolvió {tasa:.0%} de las últimas {ventana}"


class Historial:
    """Intentos de un tipo, leídos una vez por llamada y puestos al día en memoria."""

    def __init__(self, tipo):
        self.tipo = tipo
        self.filas = leer_intentos(tipo)

    def nivel_inicial(self):
        return decidir_nivel(self.filas)

    def anotar(self, nivel, exito, tarea_id):
        self.filas.append({"evento": "intento", "tipo": self.tipo, "nivel": nivel,
                           "exito": exito, "tarea_id": tarea_id})


def resolver_tarea(tipo, historial, privado, local, nube):
    """Escalera Nemotron → Haiku con repartidor. `local(tid)` y `nube(tid, previa, motivo)`
    devuelven (ok, valor, nota); `nube` devuelve ok=None si Claude no estuvo disponible.

    Devuelve dict: ok, valor, nivel, nota, verificado, tarea_id."""
    tid = f"{tipo}-{uuid.uuid4().hex[:8]}"
    inicial, motivo_rep = ("nemotron", "privado: nunca sale a la API") if privado else historial.nivel_inicial()
    previa, nota = "", ""
    if inicial == "nemotron":
        ok, valor, nota = local(tid)
        historial.anotar("nemotron", ok, tid)
        if ok:
            return {"ok": True, "valor": valor, "nivel": "nemotron", "nota": "", "tarea_id": tid,
                    "reparto": motivo_rep}
        previa = valor
        if privado:
            return {"ok": False, "valor": valor, "nivel": "nemotron", "nota": nota,
                    "tarea_id": tid, "reparto": motivo_rep}
    ok, valor, nota_n = nube(tid, previa, nota)
    if ok is not None:
        historial.anotar("haiku", ok, tid)
        return {"ok": ok, "valor": valor, "nivel": "haiku", "nota": nota_n if not ok else "",
                "tarea_id": tid, "reparto": motivo_rep}
    if inicial != "nemotron":  # Claude no respondió: último recurso, Nemotron
        ok, valor, nota = local(tid)
        historial.anotar("nemotron", ok, tid)
        return {"ok": ok, "valor": valor, "nivel": "nemotron",
                "nota": nota if not ok else "", "tarea_id": tid, "reparto": motivo_rep}
    return {"ok": False, "valor": previa, "nivel": "nemotron",
            "nota": (nota + " | Claude (Haiku) no estuvo disponible: " + nota_n).strip(" |"),
            "tarea_id": tid, "reparto": motivo_rep}


def intento_haiku(tipo, tid, tarea, previa, motivo, validar):
    """Un intento en Haiku vía agentes.escalar_claude. `validar(texto)` → (ok, valor, nota).
    Devuelve (ok|None, valor, nota); None si Claude no respondió."""
    with intento(tipo, "haiku", MODELO_HAIKU, tid) as res:
        texto = agentes.escalar_claude("haiku", tarea, previa, motivo, tid,
                                       extra={"evento": "llamada_claude", "tipo": tipo})
        if texto is None:
            res["exito"] = False
            return None, "", "la llamada a Claude falló"
        ok, valor, nota = validar(texto)
        res["exito"] = ok
        return ok, valor, nota


# ---------------------------------------------------------------- validación de esquemas JSON

_TIPOS = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def validar_esquema(valor, esquema, ruta="$"):
    """Validador mínimo de JSON Schema (type, enum, properties, required, items)."""
    errores = []
    t = esquema.get("type")
    if t:
        tipos = t if isinstance(t, list) else [t]
        def coincide(x):
            if x == "number":
                return isinstance(valor, (int, float)) and not isinstance(valor, bool)
            if x == "integer":
                return isinstance(valor, int) and not isinstance(valor, bool)
            return isinstance(valor, _TIPOS.get(x, object)) and not (x != "boolean" and isinstance(valor, bool))
        if not any(coincide(x) for x in tipos):
            return [f"{ruta}: se esperaba {t}"]
    if "enum" in esquema and valor not in esquema["enum"]:
        errores.append(f"{ruta}: {valor!r} no está entre {esquema['enum']}")
    if isinstance(valor, dict):
        for k in esquema.get("required", []):
            if k not in valor:
                errores.append(f"{ruta}: falta «{k}»")
        for k, sub in (esquema.get("properties") or {}).items():
            if k in valor:
                errores += validar_esquema(valor[k], sub, f"{ruta}.{k}")
    if isinstance(valor, list) and isinstance(esquema.get("items"), dict):
        for i, v in enumerate(valor):
            errores += validar_esquema(v, esquema["items"], f"{ruta}[{i}]")
    return errores


def normalizar_esquema(esq):
    """Acepta un JSON Schema o un mapa simple {campo: "string"|"number"|...}."""
    if not isinstance(esq, dict) or not esq:
        raise ErrorLocal("«esquema» debe ser un objeto JSON (JSON Schema, o un mapa campo → tipo).")
    if "type" in esq or "properties" in esq:
        return esq
    if all(isinstance(v, str) for v in esq.values()):
        return {"type": "object", "properties": {k: {"type": v} for k, v in esq.items()},
                "required": list(esq)}
    raise ErrorLocal("«esquema» no es un JSON Schema válido ni un mapa campo → tipo.")


def json_de_texto(texto):
    limpio = re.sub(r"<think>.*?</think>", "", texto or "", flags=re.S)
    for candidato in ([limpio.strip()] + re.findall(r"\{.*\}", limpio, flags=re.S)
                      + re.findall(r"\[.*\]", limpio, flags=re.S)):
        with contextlib.suppress(json.JSONDecodeError):
            return json.loads(candidato)
    return None


# ---------------------------------------------------------------- entradas de archivos

def leer_fuentes(rutas, texto):
    """Devuelve [(nombre, contenido)] a partir de rutas y/o texto directo."""
    fuentes = []
    for r in rutas or []:
        p = os.path.expanduser(str(r))
        if not os.path.isabs(p):
            p = os.path.join(os.getcwd(), p)
        p = os.path.realpath(p)
        if SENSIBLES.search(p):
            raise ErrorLocal(f"Ruta rechazada por posible secreto: {r}")
        if not os.path.isfile(p):
            raise ErrorLocal(f"No existe el archivo: {r}")
        if os.path.getsize(p) > MAX_BYTES_ARCHIVO:
            raise ErrorLocal(f"Archivo de más de {MAX_BYTES_ARCHIVO // 1_000_000} MB: {r}. "
                             "Filtra antes con grep o divídelo.")
        with open(p, encoding="utf-8", errors="replace") as f:
            fuentes.append((r, f.read()))
    if texto:
        fuentes.append(("texto", str(texto)))
    if not fuentes:
        raise ErrorLocal("Falta «rutas» o «texto».")
    return fuentes


def trocear(fuentes, maximo=MAX_TROZO):
    """Parte las fuentes en trozos de ≤ `maximo` caracteres, cortando por líneas."""
    trozos = []
    for nombre, contenido in fuentes:
        actual, largo = [], 0
        for linea in contenido.splitlines(keepends=True):
            while len(linea) > maximo:  # línea gigante
                if actual:
                    trozos.append((nombre, "".join(actual)))
                    actual, largo = [], 0
                trozos.append((nombre, linea[:maximo]))
                linea = linea[maximo:]
            if largo + len(linea) > maximo and actual:
                trozos.append((nombre, "".join(actual)))
                actual, largo = [], 0
            actual.append(linea)
            largo += len(linea)
        if actual:
            trozos.append((nombre, "".join(actual)))
    return trozos


_NUM = re.compile(r"\d[\d.,]*\d|\d")
_RUTA = re.compile(r"(?:~|\.{0,2})?/[\w.\-]+(?:/[\w.\-]+)+|[\w\-]+(?:/[\w.\-]+)+\.\w+")


def _digitos(s):
    return re.sub(r"\D", "", s)


def verificar_cifras(resumen, fuente):
    """Cada cifra (≥3 dígitos) y cada ruta del resumen deben estar en la fuente.
    Devuelve (ok, motivo)."""
    en_fuente = {_digitos(n) for n in _NUM.findall(fuente)}
    sueltas = []
    for n in _NUM.findall(resumen):
        d = _digitos(n)
        if len(d) >= 3 and d not in en_fuente and d.lstrip("0") not in en_fuente:
            sueltas.append(n)
    rutas = [r for r in _RUTA.findall(resumen) if r not in fuente]
    if sueltas or rutas:
        return False, f"cifras o rutas que no están en la fuente: {sueltas[:5] + rutas[:5]}"
    return True, ""


def _numeros(valor):
    if isinstance(valor, bool):
        return
    if isinstance(valor, (int, float)):
        yield valor
    elif isinstance(valor, dict):
        for v in valor.values():
            yield from _numeros(v)
    elif isinstance(valor, list):
        for v in valor:
            yield from _numeros(v)


def _textos(valor):
    if isinstance(valor, str):
        yield valor
    elif isinstance(valor, dict):
        for v in valor.values():
            yield from _textos(v)
    elif isinstance(valor, list):
        for v in valor:
            yield from _textos(v)


def verificar_extraccion(datos, fuente):
    """Anclaje a la fuente: cada número de ≥3 dígitos debe aparecer en el texto (también como
    fracción de un porcentaje: 0.08 ↔ «8 %») y cada texto extraído debe compartir una palabra de ≥4
    letras con la fuente. Devuelve (ok, motivo)."""
    en_fuente = {_digitos(n) for n in _NUM.findall(fuente)}
    base = _sin_tildes(fuente)
    sueltos = []
    for x in _numeros(datos):
        cand = {_digitos(repr(float(x)).rstrip("0").rstrip(".")), _digitos(str(x)),
                _digitos(f"{x * 100:.6f}".rstrip("0").rstrip("."))}
        cand = {c.lstrip("0") or "0" for c in cand}
        en_f = {c.lstrip("0") or "0" for c in en_fuente}
        if len(_digitos(str(x))) >= 3 and not (cand & en_f):
            sueltos.append(x)
    huerfanos = []
    for t in _textos(datos):
        palabras = [w for w in re.findall(r"[a-z0-9]{4,}", _sin_tildes(t))]
        if palabras and not any(w in base for w in palabras):
            huerfanos.append(t[:40])
    if sueltos or huerfanos:
        return False, f"valores que no están en el texto: {sueltos[:4] + huerfanos[:4]}"
    return True, ""


def _sin_tildes(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(t).lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _s(x):
    return f"{x:.1f}".replace(".", ",")


# ---------------------------------------------------------------- herramientas

def _flag_privado(args):
    return bool(args.get("privado", False))


def _pie(nivel, seg, nota=""):
    return f"\n\n[local · {nivel} · {_s(seg)} s{' · ' + nota if nota else ''}]"


def h_resumir(args):
    privado = _flag_privado(args)
    pregunta = (args.get("pregunta") or "Resume lo esencial.").strip()
    max_pal = int(args.get("max_palabras") or 250)
    fuentes = leer_fuentes(args.get("rutas"), args.get("texto"))
    # Los nombres de archivo también cuentan como fuente: el modelo los ve en los encabezados.
    fuente_total = "\n".join([n for n, _ in fuentes] + [c for _, c in fuentes])
    trozos = trocear(fuentes)
    if len(trozos) > MAX_TROZOS:
        raise ErrorLocal(f"Fuente demasiado grande ({len(trozos)} trozos de {MAX_TROZO} caracteres, "
                         f"máximo {MAX_TROZOS}). Filtra antes con grep o resume por partes.")
    exigir_ollama()
    t0 = time.time()
    sistema = ("Resumes en español para un lector que no verá el original. Reglas: usa solo lo que "
               "dice el texto; copia cifras, fechas, nombres y rutas TEXTUALMENTE, sin redondear, "
               "convertir ni calcular nada; si lo que se pregunta no está, dilo; sin relleno. "
               f"Máximo {max_pal} palabras.")
    # Memoria de ejemplos: solo fuentes de un trozo y cortas (un ejemplo largo no cabe en el prompt).
    clave = memoria.clave_de("resumir")
    entrada_mem = (f"PREGUNTA: {pregunta}\n\nTEXTO:\n{trozos[0][1]}"
                   if len(trozos) == 1 and len(trozos[0][1]) <= MAX_MEM_ENTRADA else None)
    vectores, ejemplos = recordar("resumir", clave, [entrada_mem] if entrada_mem else [], privado)
    vector = vectores[0] if vectores else None
    ejemplos = recortar(ejemplos[0], MAX_MEM_UNO, MAX_MEM_TOTAL) if ejemplos else []

    def resumir_nemotron():
        parciales = []
        for i, (nombre, trozo) in enumerate(trozos, 1):
            cab = f"[{nombre}" + (f", parte {i}/{len(trozos)}" if len(trozos) > 1 else "") + "]"
            msg = llamar(MODELOS["nemotron"], [
                {"role": "system", "content": sistema}, *pares(ejemplos, lambda e: e["entrada"]),
                {"role": "user", "content": f"PREGUNTA: {pregunta}\n\nTEXTO {cab}:\n{trozo}"}],
                opciones={"temperature": 0, "num_ctx": 12288})
            parciales.append(f"{cab}\n{(msg.get('content') or '').strip()}")
        while len(parciales) > 1:  # reducir
            grupo, resto, largo = [], [], 0
            nuevos = []
            for p in parciales:
                if largo + len(p) > MAX_TROZO and grupo:
                    nuevos.append(grupo)
                    grupo, largo = [], 0
                grupo.append(p)
                largo += len(p)
            nuevos.append(grupo)
            parciales = []
            for g in nuevos:
                if len(g) == 1:
                    parciales.append(g[0])
                    continue
                msg = llamar(MODELOS["nemotron"], [
                    {"role": "system", "content": sistema},
                    {"role": "user", "content": f"PREGUNTA: {pregunta}\n\nResúmenes parciales para "
                                                "combinar en uno solo (conserva cifras y rutas "
                                                "textuales):\n\n" + "\n\n".join(g)}],
                    opciones={"temperature": 0, "num_ctx": 12288})
                parciales.append((msg.get("content") or "").strip())
        return parciales[0] if parciales else ""

    def local(tid):
        with intento("resumir", "nemotron", MODELOS["nemotron"], tid, privado) as res:
            res["ejemplos"] = len(ejemplos)
            texto = resumir_nemotron()
            if not texto:
                res["exito"] = False
                return False, "", "resumen vacío"
            ok, motivo = verificar_cifras(texto, fuente_total)
            res["exito"] = ok
            return ok, texto, motivo

    def nube(tid, previa, motivo):
        origen = ("Lee estos archivos con la herramienta Read: " + ", ".join(r for r, _ in fuentes
                  if r != "texto") + "\n") if args.get("rutas") else ""
        cuerpo = args.get("texto") or ""
        tarea = (f"Resume en español, máximo {max_pal} palabras, copiando cifras, fechas y rutas "
                 f"textualmente (sin calcular ni redondear). PREGUNTA: {pregunta}\n{origen}"
                 + (f"TEXTO:\n{cuerpo[:60000]}" if cuerpo else ""))
        return intento_haiku("resumir", tid, tarea, previa, motivo,
                             lambda t: _validar_resumen_nube(t, fuente_total))

    r = resolver_tarea("resumir", Historial("resumir"), privado, local, nube)
    seg = time.time() - t0
    if not r["ok"]:
        return _fallo(r, privado, seg, "resumen")
    memorizar("resumir", clave, entrada_mem, r["valor"], vector, privado, r["nivel"])
    usados = len(ejemplos) if r["nivel"] == "nemotron" else 0
    return {"texto": r["valor"] + _pie(r["nivel"], seg, "cifras verificadas contra la fuente"
                                       + _nota_mem(usados))}


def _validar_resumen_nube(texto, fuente):
    if not texto.strip():
        return False, "", "respuesta vacía"
    ok, motivo = verificar_cifras(texto, fuente)
    return ok, texto.strip(), motivo


def _fallo(r, privado, seg, que):
    cola = ("Modo privado: no se escaló a la API de Claude. " if privado else
            "También falló la escalada. ")
    msg = (f"FALLO_LOCAL ({que}, {r['nivel']}, {_s(seg)} s): {r['nota']}. {cola}"
           "Haz esta parte tú o ajusta la entrada.")
    if r.get("valor"):
        msg += "\nÚltimo intento (NO verificado):\n" + (
            r["valor"] if isinstance(r["valor"], str) else json.dumps(r["valor"], ensure_ascii=False))
    return {"texto": msg, "error": True}


def h_clasificar(args):
    privado = _flag_privado(args)
    textos = args.get("textos")
    etiquetas = args.get("etiquetas")
    if isinstance(textos, str):
        textos = [textos]
    if not isinstance(textos, list) or not textos or not all(isinstance(t, str) for t in textos):
        raise ErrorLocal("«textos» debe ser una lista de cadenas no vacía.")
    if len(textos) > MAX_ITEMS:
        raise ErrorLocal(f"Máximo {MAX_ITEMS} textos por llamada; recibí {len(textos)}.")
    if (not isinstance(etiquetas, list) or len(etiquetas) < 2
            or not all(isinstance(e, str) and e for e in etiquetas)
            or len(set(etiquetas)) != len(etiquetas)):
        raise ErrorLocal("«etiquetas» debe ser una lista de 2 o más cadenas distintas.")
    instruccion = (args.get("instruccion") or "").strip()
    exigir_ollama()
    esquema = {"type": "object", "properties": {"etiqueta": {"type": "string", "enum": etiquetas}},
               "required": ["etiqueta"]}
    lista = ", ".join(etiquetas)
    sistema = ("Clasificas textos en español. Responde solo JSON {\"etiqueta\": ...} con exactamente "
               f"una de estas etiquetas: {lista}." + (f" {instruccion}" if instruccion else ""))
    historial = Historial("clasificar")
    umbral = umbral_clasificar()
    modelo = modelo_clasificar()
    t0 = time.time()
    clave = memoria.clave_de("clasificar", json.dumps(sorted(etiquetas), ensure_ascii=False), instruccion)
    vectores, ejemplos_por = recordar("clasificar", clave, textos, privado)
    salida, niveles, fallos, con_memoria = [], {}, 0, 0
    for i, texto in enumerate(textos):
        tarea = f"Clasifica el texto en una de estas etiquetas: {lista}. {instruccion}\n\nTEXTO:\n{texto}"
        ejemplos = recortar(ejemplos_por[i], MAX_MEM_UNO, MAX_MEM_TOTAL)

        def local(tid, texto=texto, ejemplos=ejemplos):
            with intento("clasificar", "nemotron", modelo, tid, privado) as res:
                res["ejemplos"] = len(ejemplos)
                pregunta = lambda t: f"TEXTO:\n{t}\n\n¿Cuál es la etiqueta?"  # noqa: E731
                msg = llamar(modelo, [
                    {"role": "system", "content": sistema},
                    *pares(ejemplos, lambda e: pregunta(e["entrada"])),
                    {"role": "user", "content": pregunta(texto)}],
                    formato=esquema, logprobs=5 if umbral else 0)
                datos = json_de_texto(msg.get("content"))
                errores = validar_esquema(datos, esquema) if datos is not None else ["JSON inválido"]
                if errores:
                    res["exito"] = False
                    return False, datos, "; ".join(errores)
                if umbral:
                    conf = confianza_etiqueta(msg.get("content"), datos.get("etiqueta"),
                                              msg.get("_logprobs"))
                    if conf is not None:
                        res["confianza"] = round(conf, 4)
                        if conf < umbral:
                            res["exito"] = False
                            return False, datos, f"confianza baja ({conf:.2f} < {umbral:g})"
                # Verificación determinista: la etiqueta debe estar en la lista (enum).
                # El juez LLM de Nemotron rechazaba aciertos (7 de 30), así que no se usa.
                res["exito"] = True
                return True, datos, ""

        def nube(tid, previa, motivo, tarea=tarea):
            t = (tarea + f"\n\nResponde SOLO con JSON {{\"etiqueta\": \"...\"}}, con una etiqueta de la lista.")
            return intento_haiku("clasificar", tid, t, "", motivo, lambda x: _validar_json(x, esquema))

        r = resolver_tarea("clasificar", historial, privado, local, nube)
        niveles[r["nivel"]] = niveles.get(r["nivel"], 0) + 1
        item = {"indice": i, "etiqueta": (r["valor"] or {}).get("etiqueta") if r["ok"] else None,
                "nivel": r["nivel"], "verificado": r["ok"]}
        if r["ok"]:
            memorizar("clasificar", clave, texto, json.dumps({"etiqueta": item["etiqueta"]},
                                                             ensure_ascii=False),
                      vectores[i], privado, r["nivel"])
            if r["nivel"] == "nemotron" and ejemplos:
                con_memoria += 1
        if not r["ok"]:
            fallos += 1
            item["fallo"] = r["nota"]
        salida.append(item)
    seg = time.time() - t0
    cuerpo = {"resultados": salida, "niveles": niveles, "fallos": fallos,
              "segundos": round(seg, 1), "privado": privado}
    if con_memoria:
        cuerpo["con_ejemplos_de_memoria"] = con_memoria
    if fallos:
        cuerpo["aviso"] = ("Hay textos sin clasificar verificado" +
                           (" (modo privado: no se escaló a Claude)." if privado else ".")
                           + " Clasifícalos tú o reintenta.")
    return {"texto": json.dumps(cuerpo, ensure_ascii=False, indent=1), "error": fallos == len(textos)}


def _validar_json(texto, esquema):
    datos = json_de_texto(texto)
    if datos is None:
        return False, None, "no devolvió JSON"
    errores = validar_esquema(datos, esquema)
    return (not errores), datos, "; ".join(errores)


def h_extraer(args):
    privado = _flag_privado(args)
    texto = args.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise ErrorLocal("Falta «texto».")
    esquema = normalizar_esquema(args.get("esquema"))
    instruccion = (args.get("instruccion") or "").strip()
    exigir_ollama()
    sistema = ("Extraes datos de un texto y respondes SOLO con un objeto JSON que cumpla el esquema. "
               "Los números vienen en formato colombiano: el punto separa miles y la coma los "
               "decimales; devuélvelos como números JSON (sin separador de miles, punto decimal). "
               "Los porcentajes van como fracción (8 % = 0.08). No inventes: si un dato no aparece, "
               "omítelo o usa null si el esquema lo permite." + (f" {instruccion}" if instruccion else ""))
    tarea = ("Extrae del texto los datos que pide este esquema JSON y responde solo con el JSON.\n"
             f"ESQUEMA:\n{json.dumps(esquema, ensure_ascii=False)}\n\nTEXTO:\n{texto}")
    t0 = time.time()
    clave = memoria.clave_de("extraer", json.dumps(esquema, sort_keys=True, ensure_ascii=False),
                             instruccion)
    usar_mem = len(texto) <= MAX_MEM_ENTRADA
    vectores, ejemplos = recordar("extraer", clave, [texto] if usar_mem else [], privado)
    vector = vectores[0] if vectores else None
    ejemplos = recortar(ejemplos[0], MAX_MEM_UNO, MAX_MEM_TOTAL) if ejemplos else []

    def local(tid):
        with intento("extraer", "nemotron", MODELOS["nemotron"], tid, privado) as res:
            res["ejemplos"] = len(ejemplos)
            msg = llamar(MODELOS["nemotron"], [
                {"role": "system", "content": sistema}, *pares(ejemplos, lambda e: e["entrada"]),
                {"role": "user", "content": texto}], formato=esquema, timeout=600,
                opciones={"temperature": 0, "num_ctx": 16384})
            datos = json_de_texto(msg.get("content"))
            if datos is None:
                res["exito"] = False
                return False, None, "no devolvió JSON"
            errores = validar_esquema(datos, esquema)
            if errores:
                res["exito"] = False
                return False, datos, "; ".join(errores[:5])
            ok, motivo = verificar_extraccion(datos, texto)
            res["exito"] = ok
            return ok, datos, motivo

    def nube(tid, previa, motivo):
        return intento_haiku("extraer", tid, tarea, previa if isinstance(previa, str) else
                             json.dumps(previa, ensure_ascii=False), motivo,
                             lambda x: _validar_json(x, esquema))

    r = resolver_tarea("extraer", Historial("extraer"), privado, local, nube)
    seg = time.time() - t0
    if not r["ok"]:
        return _fallo(r, privado, seg, "extracción")
    memorizar("extraer", clave, texto, json.dumps(r["valor"], ensure_ascii=False), vector, privado,
              r["nivel"])
    usados = len(ejemplos) if r["nivel"] == "nemotron" else 0
    return {"texto": json.dumps(r["valor"], ensure_ascii=False, indent=1)
            + _pie(r["nivel"], seg, "validado contra el esquema" + _nota_mem(usados))}


def h_cuentas(args):
    enunciado = args.get("enunciado")
    if not isinstance(enunciado, str) or not enunciado.strip():
        raise ErrorLocal("Falta «enunciado».")
    exigir_ollama()
    privado = _flag_privado(args)
    modelo = MODELOS["qwen3"]
    t0 = time.time()
    enunciado = enunciado.strip()

    def usuario(e):
        return (e + "\n\nRazona lo que necesites. Termina con una última línea "
                "exactamente así:\nRESPUESTA: <número en pesos, solo dígitos, sin puntos de miles ni "
                "signo $; punto solo para decimales>")
    clave = memoria.clave_de("cuentas")
    usar_mem = len(enunciado) <= MAX_MEM_ENTRADA
    vectores, ejemplos = recordar("cuentas", clave, [enunciado] if usar_mem else [], privado)
    vector = vectores[0] if vectores else None
    ejemplos = recortar(ejemplos[0], MAX_MEM_UNO, MAX_MEM_TOTAL) if ejemplos else []
    tid = f"cuentas-{uuid.uuid4().hex[:8]}"
    with intento("cuentas", "qwen3", modelo, tid, privado) as res:
        res["ejemplos"] = len(ejemplos)
        msg = llamar(modelo, [
            {"role": "system", "content": "Resuelve el problema con cuidado. Da el resultado "
                                          "numérico exacto, sin redondear a miles."},
            *pares(ejemplos, lambda e: usuario(e["entrada"])),
            {"role": "user", "content": usuario(enunciado)}], think=True,
            opciones={"num_ctx": 16384, "num_predict": 12000}, timeout=1800)
        texto = (msg.get("content") or "").strip()
        valor = extraer_respuesta(texto)
        res["exito"] = valor is not None
    seg = time.time() - t0
    if valor is not None:
        memorizar("cuentas", clave, enunciado, cola_cuentas(texto), vector, privado, "qwen3")
    if valor is None:
        return {"texto": f"FALLO_LOCAL (cuentas, qwen3, {_s(seg)} s): el modelo no cerró con una línea "
                         "«RESPUESTA: <número>». Resuélvelo tú o pide una segunda opinión.\n"
                         "Cola de su texto:\n" + texto[-600:], "error": True}
    entero = int(valor) if valor == int(valor) else valor
    cuerpo = {"respuesta": entero, "modelo": modelo, "segundos": round(seg, 1),
              "razonamiento_final": texto[-700:]}
    if ejemplos:
        cuerpo["ejemplos_de_memoria"] = len(ejemplos)
    return {"texto": json.dumps(cuerpo, ensure_ascii=False, indent=1)
            + "\n\n[Cifra de un modelo local: verifica con una cuenta propia si el valor es crítico.]"}


def cola_cuentas(texto, maximo=1500):
    """Lo que se guarda como ejemplo de cuentas: el final del razonamiento, que cierra con
    la línea RESPUESTA (el razonamiento entero no cabría como ejemplo)."""
    texto = texto.strip()
    if len(texto) <= maximo:
        return texto
    corte = texto[-maximo:]
    return "…" + corte[corte.find("\n") + 1:] if "\n" in corte[:-1] else corte


def h_segunda_opinion(args):
    pregunta, a, b = (args.get(k) for k in ("pregunta", "respuesta_a", "respuesta_b"))
    if not all(isinstance(x, str) and x.strip() for x in (pregunta, a, b)):
        raise ErrorLocal("Faltan «pregunta», «respuesta_a» o «respuesta_b».")
    exigir_ollama()
    modelo = MODELOS["gpt-oss"]
    t0 = time.time()
    tid = f"segunda_opinion-{uuid.uuid4().hex[:8]}"
    sistema = ("Eres un árbitro técnico. Recibes una pregunta y dos respuestas, A y B. Rehaz tú "
               "el razonamiento y los cálculos antes de decidir. En Colombia el punto separa miles y la "
               "coma los decimales: $22.106 son veintidós mil ciento seis pesos, no 22,106. Da un "
               "análisis breve y termina con una última línea exactamente así:\n"
               "VEREDICTO: A | B | AMBAS | NINGUNA")
    with intento("segunda_opinion", "gpt-oss", modelo, tid, _flag_privado(args)) as res:
        msg = llamar(modelo, [{"role": "system", "content": sistema},
                              {"role": "user", "content": f"PREGUNTA:\n{pregunta}\n\nRESPUESTA A:\n{a}"
                                                          f"\n\nRESPUESTA B:\n{b}"}],
                     think="medium", opciones={"num_ctx": 16384, "num_predict": 8000}, timeout=900)
        texto = (msg.get("content") or "").strip()
        m = re.findall(r"VEREDICTO:\s*\**\s*(AMBAS|NINGUNA|A|B)\b", texto, flags=re.I)
        veredicto = m[-1].upper() if m else None
        res["exito"] = veredicto is not None
    seg = time.time() - t0
    if veredicto is None:
        return {"texto": f"FALLO_LOCAL (segunda_opinion, gpt-oss, {_s(seg)} s): sin línea «VEREDICTO». "
                         "Cola de su texto:\n" + texto[-600:], "error": True}
    return {"texto": json.dumps({"veredicto": veredicto, "modelo": modelo, "segundos": round(seg, 1),
                                 "analisis": texto[-1500:]}, ensure_ascii=False, indent=1)
            + "\n\n[gpt-oss falla con el punto de miles colombiano: si el desacuerdo es de cifras, "
              "recalcula tú.]"}


# ---------------------------------------------------------------- codex_delegar (enrutador E2)

# Escalera medida el 20-dic-2026 (benchmarks/codex-vs-claude-2026-12/medir.py): nivel → (modelo, esfuerzo).
CODEX_NIVELES = {
    "terra-medium": ("gpt-6.1-terra", "medium"),
    "sol-medium": ("gpt-6.2-sol", "medium"),
    "astra-high": ("gpt-6.3-astra", "high"),
}
# USD por millón de tokens (entrada, caché, salida) y créditos por USD, como en medir.py.
CODEX_PRECIOS = {"gpt-6.1-terra": (1, 0.05, 5), "gpt-6.2-sol": (2, 0.10, 10),
                 "gpt-6.3-astra": (8, 0.40, 40)}
CODEX_CREDITOS_POR_USD = 25
CODEX_MODOS = ("read-only", "workspace-write")  # nunca danger-full-access ni el bypass
CODEX_TIMEOUT = 600
CODEX_TIMEOUT_MAX = 1800
CODEX_MAX_RESPUESTA = 4000
# Lo que nunca se delega, aunque el sandbox lo frenara: acceso remoto y producción (siempre) y,
# cuando Codex puede escribir, además borrados, producción, VPS y dinero.
CODEX_PROHIBIDO = re.compile(
    r"\bssh\b|\bscp\b|\brsync\b|ingenio-vps|\bremoto\s+--produccion|docker\s+exec|"
    r"\bkubectl\b|git\s+push\b", re.I)
CODEX_PROHIBIDO_ESCRITURA = re.compile(
    r"producci[oó]n|\bvps\b|\bremoto\b|\brm\s+-[a-z]*[rf]|\bbranch\s+-D\b|"
    r"\b(drop|truncate)\s+(table|database)\b|\bborr(a|ar|alo|alos|ala|alas|es)\b|"
    r"\belimin(a|ar|alo|alos|ala|alas|es)\b|\bdelete\b|\bpag(a|ar|o|os)\b|"
    r"\btransfer(encia|encias|ir)\b|\bdinero\b|\bwallet\b|\bcripto", re.I)
CODEX_CARPETAS_VEDADAS = ("~/.ssh", "~/.codex", "~/.gnupg", "~/.aws", "~/Library/Keychains")
CODEX_REGLAS = ("\n\n---\nReglas de esta delegación: no uses red, SSH ni servicios remotos; no toques "
                "producción, VPS, dinero ni credenciales; no borres archivos ni ramas. Si la tarea lo "
                "exige, detente y explica por qué. Responde en español y al final lista los archivos "
                "que cambiaste.")

_cupos_mod = None


def cargar_cupos():
    """Importa herramientas/cupos.py del mismo kit (no es paquete). None si no está o no carga."""
    global _cupos_mod
    ruta = os.environ.get("CUPOS_PY") or os.path.join(AQUI, "..", "..", "..", "herramientas", "cupos.py")
    ruta = os.path.realpath(ruta)
    if _cupos_mod is not None and getattr(_cupos_mod, "__file__", None) == ruta:
        return _cupos_mod
    if not os.path.isfile(ruta):
        return None
    try:
        spec = importlib.util.spec_from_file_location("cupos_kit", ruta)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception:  # un cupos.py roto no tumba el servidor: se niega la delegación
        return None
    _cupos_mod = mod
    return mod


def _cupo_codex(cupos):
    """% semanal usado de Codex (lectura de rollouts, gratis) o None si no se sabe."""
    try:
        lec = cupos.leer("codex")
        if not lec.get("conocido"):
            return None
        return max(v["usado"] for v in lec["ventanas"].values()) if lec.get("ventanas") else None
    except Exception:
        return None


def _binario_codex():
    return (os.environ.get("LOCAL_CODEX_BIN") or shutil.which("codex")
            or ("/opt/homebrew/bin/codex" if os.path.exists("/opt/homebrew/bin/codex") else None))


def _usage_codex(stdout):
    """Suma la usage de los turn.completed del --json (como parsear_codex de medir.py) y
    junta los archivos de los eventos file_change."""
    turnos, otros, archivos = [], [], []
    for linea in stdout.splitlines():
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
        if item.get("type") == "file_change":
            for c in item.get("changes") or []:
                if isinstance(c, dict) and c.get("path") and c["path"] not in archivos:
                    archivos.append(c["path"])
        u = ev.get("usage") if isinstance(ev.get("usage"), dict) else None
        if u and "input_tokens" in u and "output_tokens" in u:
            (turnos if ev.get("type") == "turn.completed" else otros).append(u)
    suma = {}
    for u in turnos or otros[:1]:
        for k, v in u.items():
            if isinstance(v, (int, float)):
                suma[k] = suma.get(k, 0) + v
    if not suma:
        return None, archivos
    inp, cac = int(suma.get("input_tokens", 0)), int(suma.get("cached_input_tokens", 0))
    out, rea = int(suma.get("output_tokens", 0)), int(suma.get("reasoning_output_tokens", 0))
    tot = suma.get("total_tokens")
    salida = out + rea if (tot is not None and tot == inp + out + rea and tot != inp + out) else out
    return {"entrada": inp, "cacheada": cac, "salida": salida, "razonamiento": rea,
            "total": inp + salida}, archivos


def _costo_codex(tok, modelo):
    pin, pcac, pout = CODEX_PRECIOS[modelo]
    usd = (max(0, tok["entrada"] - tok["cacheada"]) * pin + tok["cacheada"] * pcac
           + tok["salida"] * pout) / 1e6
    return round(usd, 5), round(usd * CODEX_CREDITOS_POR_USD, 3)


def _git_sucios(carpeta):
    """Archivos con cambios según git (None si no es repo)."""
    try:
        p = subprocess.run(["git", "-C", carpeta, "status", "--porcelain", "--untracked-files=all"],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return {l[3:].strip() for l in p.stdout.splitlines() if len(l) > 3}


def _registrar_delegar(modelo, nivel, seg, tid, resultado, motivo="", tok=None, usd=None,
                       creditos=None, modo="", privado=False, extra=None):
    fila = {"evento": "delegar", "tipo": "codex_delegar", "proveedor": "codex",
            "resultado": resultado, "exito": resultado == "ok", "modo": modo,
            "privado": bool(privado)}
    if motivo:
        fila["motivo"] = motivo
    if creditos is not None:
        fila["creditos"] = creditos
    if tok:
        fila["tokens"] = tok
    if extra:
        fila.update(extra)
    agentes.registrar(modelo or "codex", nivel or "codex", (tok or {}).get("entrada", 0),
                      (tok or {}).get("salida", 0), seg, tid, costo=usd, extra=fila)


def _negar(motivo, detalle, modelo, nivel, tid, t0, modo="", privado=False):
    _registrar_delegar(modelo, nivel, time.time() - t0, tid, "negado", motivo=motivo, modo=modo,
                       privado=privado)
    return {"texto": f"NEGADO (codex_delegar · {motivo}): {detalle}", "error": True}


def h_codex_delegar(args):
    t0 = time.time()
    tid = f"codex_delegar-{uuid.uuid4().hex[:8]}"
    privado = _flag_privado(args)
    nivel = args.get("nivel") or "terra-medium"
    modelo, esfuerzo = CODEX_NIVELES.get(nivel, (None, None))
    modo = args.get("modo") or "read-only"
    # Regla 1: privado nunca va a Codex (OpenAI). Va antes que todo, sin mirar nada más.
    if privado:
        return _negar("privado", "los datos privados nunca van a Codex (OpenAI). Usa los modelos "
                      "locales (local_*) o Claude.", modelo, nivel, tid, t0, modo, True)
    tarea = args.get("tarea")
    if not isinstance(tarea, str) or not tarea.strip():
        raise ErrorLocal("Falta «tarea».")
    if modelo is None:
        raise ErrorLocal(f"Nivel desconocido: {nivel!r}. Usa uno de {', '.join(CODEX_NIVELES)}.")
    if modo not in CODEX_MODOS:
        return _negar("modo", f"modo {modo!r} no permitido; solo {' o '.join(CODEX_MODOS)}.",
                      modelo, nivel, tid, t0, str(modo))
    carpeta = os.path.realpath(os.path.expanduser(args.get("carpeta") or os.getcwd()))
    if not os.path.isdir(carpeta):
        raise ErrorLocal(f"La carpeta no existe: {carpeta}")
    casa = os.path.realpath(os.path.expanduser("~"))
    vedadas = [os.path.realpath(os.path.expanduser(c)) for c in CODEX_CARPETAS_VEDADAS]
    if carpeta in ("/", casa) or any(carpeta == v or carpeta.startswith(v + os.sep) for v in vedadas) \
            or SENSIBLES.search(carpeta + "/"):
        return _negar("carpeta", f"no se delega en {carpeta}: usa la carpeta de un repo.",
                      modelo, nivel, tid, t0, modo)
    m = CODEX_PROHIBIDO.search(tarea) or (
        CODEX_PROHIBIDO_ESCRITURA.search(tarea) if modo == "workspace-write" else None)
    if m:
        return _negar("prohibido", f"la tarea menciona «{m.group(0)}». Producción, VPS, SSH, dinero y "
                      "borrados no se delegan a Codex: hazlo en Claude, con Juan.", modelo, nivel, tid,
                      t0, modo)
    # Regla 2: interruptor de cupo. Sin cupos.py no se delega; «desconocido» sí deja pasar.
    cupos = cargar_cupos()
    if cupos is None:
        return _negar("sin_cupos", "no se encontró herramientas/cupos.py del kit; sin interruptor no "
                      "se delega a Codex.", modelo, nivel, tid, t0, modo)
    try:
        costo = cupos.costo_estimado(modelo)
        libre = cupos.disponible("codex", costo)
    except Exception as e:
        return _negar("sin_cupos", f"cupos.py falló ({type(e).__name__}: {e}).", modelo, nivel, tid,
                      t0, modo)
    if not libre:
        return _negar("cupo", "Codex está apagado o sin cupo (corte al 98 %, reserva de "
                      f"{costo} punto(s) para {modelo}). Mira `cupos.py estado`; sigue con Claude.",
                      modelo, nivel, tid, t0, modo)
    binario = _binario_codex()
    if not binario:
        return _negar("sin_codex", "no se encontró el binario `codex`.", modelo, nivel, tid, t0, modo)
    try:
        limite = int(args.get("timeout_s") or os.environ.get("LOCAL_CODEX_TIMEOUT") or CODEX_TIMEOUT)
    except (TypeError, ValueError):
        limite = CODEX_TIMEOUT
    limite = max(1, min(limite, CODEX_TIMEOUT_MAX))
    cupo_antes = _cupo_codex(cupos)
    sucios_antes = _git_sucios(carpeta) if modo == "workspace-write" else None
    with tempfile.TemporaryDirectory(prefix="codex_delegar_") as tmp:
        ultimo = os.path.join(tmp, "ultimo.txt")
        # La tarea va por stdin («-»): así nunca se lee como opción de la línea de comandos.
        cmd = [binario, "exec", "-m", modelo, "-c", f'model_reasoning_effort="{esfuerzo}"',
               "-s", modo, "-C", carpeta, "--skip-git-repo-check", "--json", "-o", ultimo, "-"]
        if modo == "workspace-write":
            cmd[-1:-1] = ["-c", "sandbox_workspace_write.network_access=false"]
        try:
            p = subprocess.Popen(cmd, cwd=carpeta, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                                 start_new_session=True)
        except OSError as e:
            return _negar("sin_codex", f"no se pudo lanzar codex ({e}).", modelo, nivel, tid, t0, modo)
        expiro = False
        try:
            out, err = p.communicate(tarea + CODEX_REGLAS, timeout=limite)
        except subprocess.TimeoutExpired:
            expiro = True
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(p.pid, signal.SIGKILL)
            out, err = p.communicate()
        respuesta = ""
        if os.path.exists(ultimo):
            with open(ultimo, encoding="utf-8", errors="replace") as f:
                respuesta = f.read().strip()
    seg = time.time() - t0
    tok, archivos = _usage_codex(out or "")
    if sucios_antes is not None:
        despues = _git_sucios(carpeta) or set()
        archivos += sorted(a for a in despues - sucios_antes if a not in archivos)
    usd, creditos = _costo_codex(tok, modelo) if tok else (None, None)
    resultado = "timeout" if expiro else ("ok" if p.returncode == 0 and respuesta else "error")
    cupo_despues = _cupo_codex(cupos)
    _registrar_delegar(modelo, nivel, seg, tid, resultado, tok=tok, usd=usd, creditos=creditos,
                       modo=modo, motivo="" if resultado == "ok" else f"codigo {p.returncode}",
                       extra={"archivos": archivos[:50], "cupo_antes": cupo_antes,
                              "cupo_despues": cupo_despues})
    resumen = {"resultado": resultado, "nivel": nivel, "modelo": modelo, "modo": modo,
               "segundos": round(seg, 1), "archivos": archivos[:50],
               "tokens": tok, "usd_equivalente": usd, "creditos": creditos,
               "cupo_codex_pct": {"antes": cupo_antes, "despues": cupo_despues},
               "respuesta": respuesta[-CODEX_MAX_RESPUESTA:]}
    if resultado == "timeout":
        resumen["error"] = f"pasó el tiempo máximo ({limite} s): se mató el proceso."
    elif resultado == "error":
        resumen["error"] = f"codex salió con código {p.returncode}: {(err or '').strip()[-600:]}"
    return {"texto": json.dumps(resumen, ensure_ascii=False, indent=1), "error": resultado != "ok"}


# ---------------------------------------------------------------- definición de herramientas MCP

_PRIV = {"type": "boolean", "default": False,
         "description": "true = dato confidencial: nunca se escala a la API de Claude; si el modelo "
                        "local falla, devuelve el fallo."}

HERRAMIENTAS = {
    "local_resumir": (h_resumir, {
        "description": (
            "Resume archivos o salidas largas con el modelo local (Nemotron, gratis y en el Mac) y "
            "devuelve un resumen corto con las cifras y rutas textuales. USA ESTA HERRAMIENTA en vez "
            "de leer archivos enteros, logs, volcados o resultados de comandos cuando solo necesitas "
            "saber qué dicen o responder una pregunta sobre ellos: así no entran al contexto. Verifica "
            "que cada cifra y ruta del resumen exista en la fuente; si no, escala a Haiku (salvo "
            "privado). No sirve para citar texto exacto ni para editar código: ahí lee el archivo."),
        "inputSchema": {"type": "object", "properties": {
            "rutas": {"type": "array", "items": {"type": "string"},
                      "description": "Archivos de texto del Mac (ruta absoluta, ~ o relativa)."},
            "texto": {"type": "string", "description": "Texto directo (salida de un comando, etc.)."},
            "pregunta": {"type": "string", "description": "Qué quieres saber del contenido."},
            "max_palabras": {"type": "integer", "default": 250},
            "privado": _PRIV}}}),
    "local_clasificar": (h_clasificar, {
        "description": (
            "Clasifica uno o muchos textos en etiquetas que tú defines, con el modelo local "
            "(Nemotron, ~1 s por texto, sin costo de API). Ideal para lotes: triage de mensajes, "
            "tickets, documentos, filas de una hoja. Cada etiqueta devuelta es una de las dadas y "
            "pasa por un verificador; lo que no verifica sube a Haiku (salvo privado). Devuelve JSON "
            "con la etiqueta, el nivel que resolvió y si quedó verificada."),
        "inputSchema": {"type": "object", "required": ["textos", "etiquetas"], "properties": {
            "textos": {"type": "array", "items": {"type": "string"}, "description": "Hasta 200 textos."},
            "etiquetas": {"type": "array", "items": {"type": "string"},
                          "description": "Etiquetas posibles (2 o más)."},
            "instruccion": {"type": "string",
                            "description": "Criterios o definiciones de las etiquetas, si hacen falta."},
            "privado": _PRIV}}}),
    "local_extraer": (h_extraer, {
        "description": (
            "Extrae datos estructurados de un texto libre (correos, cotizaciones, APU pegados, "
            "facturas, actas) con el modelo local (Nemotron, ~98 % en extracción de APU). El "
            "resultado cumple el esquema JSON que indiques (validado) y pasa por un verificador; si "
            "falla, sube a Haiku (salvo privado). Entiende cifras colombianas (punto de miles, coma "
            "decimal). Úsala en lugar de extraer a mano con tu propio contexto."),
        "inputSchema": {"type": "object", "required": ["texto", "esquema"], "properties": {
            "texto": {"type": "string", "description": "Texto del que se extrae."},
            "esquema": {"type": "object",
                        "description": "JSON Schema del resultado (o mapa simple campo → tipo)."},
            "instruccion": {"type": "string", "description": "Aclaraciones sobre qué extraer."},
            "privado": _PRIV}}}),
    "local_cuentas": (h_cuentas, {
        "description": (
            "Resuelve una cuenta o problema numérico en pesos (APU, AIU, cánones, retenciones, "
            "liquidaciones) con Qwen3 14B local, que razona libre y cierra con «RESPUESTA: <número>» "
            "(acertó 29 de 30 cuentas reales de EyA; ~1 min por cuenta). Usa el lector de números "
            "colombianos. Úsala para cuentas largas que no quieres gastar en Opus; si el valor es "
            "crítico, contrástalo con local_segunda_opinion o con una cuenta propia. Siempre local."),
        "inputSchema": {"type": "object", "required": ["enunciado"], "properties": {
            "enunciado": {"type": "string", "description": "El problema completo, con todos sus datos."},
            "privado": _PRIV}}}),
    "local_segunda_opinion": (h_segunda_opinion, {
        "description": (
            "Desempata entre dos respuestas a la misma pregunta (p. ej. la tuya y la de local_cuentas, "
            "o dos cifras distintas) con gpt-oss 20B local, que rehace el razonamiento y emite un "
            "veredicto A, B, AMBAS o NINGUNA. Limitación conocida: confunde el punto de miles "
            "colombiano; si el desacuerdo es de formato de cifras, recalcula tú. Siempre local."),
        "inputSchema": {"type": "object", "required": ["pregunta", "respuesta_a", "respuesta_b"],
                        "properties": {
            "pregunta": {"type": "string"}, "respuesta_a": {"type": "string"},
            "respuesta_b": {"type": "string"}, "privado": _PRIV}}}),
    "codex_delegar": (h_codex_delegar, {
        "description": (
            "Delega una tarea de código a Codex CLI (ChatGPT Pro) como respaldo de los agentes de "
            "Claude, según la escalera medida: terra-medium (≈ Haiku), sol-medium (≈ Sonnet) y "
            "astra-high (antes de Opus). Corre `codex exec` en la carpeta dada, en solo lectura por "
            "defecto; `modo: workspace-write` deja que edite esa carpeta (sin red). Devuelve la "
            "respuesta final, los archivos tocados, tokens y créditos. Se niega sin llamar a Codex "
            "si la tarea es privada, si Codex está apagado o al 98 % de cupo, o si menciona "
            "producción, VPS, SSH, dinero o borrados."),
        "inputSchema": {"type": "object", "required": ["tarea", "carpeta"], "properties": {
            "tarea": {"type": "string", "description": "Instrucción completa para Codex."},
            "carpeta": {"type": "string", "description": "Carpeta de trabajo (repo), ruta absoluta o ~."},
            "nivel": {"type": "string", "enum": list(CODEX_NIVELES), "default": "terra-medium"},
            "modo": {"type": "string", "enum": list(CODEX_MODOS), "default": "read-only",
                     "description": "read-only (por defecto) o workspace-write, que se pide explícito."},
            "timeout_s": {"type": "integer", "default": CODEX_TIMEOUT,
                          "description": f"Tiempo máximo en segundos (tope {CODEX_TIMEOUT_MAX})."},
            "privado": {"type": "boolean", "default": False,
                        "description": "true = dato confidencial: se niega siempre (nunca va a OpenAI)."}}}}),
}

INSTRUCCIONES = (
    "Modelos locales del Mac (Ollama), sin costo de API. Para ahorrar contexto de Opus: "
    "local_resumir en vez de leer archivos o salidas largas enteros; local_clasificar y "
    "local_extraer para lotes y datos estructurados; local_cuentas para aritmética larga en pesos; "
    "local_segunda_opinion para desempatar. Con datos confidenciales usa privado: true. Si Ollama "
    "está apagado devuelven un error claro. codex_delegar manda una tarea de código a Codex "
    "(nunca datos privados) cuando Claude no conviene o está sin cupo.")


def ejecutar_herramienta(nombre, args):
    if nombre not in HERRAMIENTAS:
        raise ErrorLocal(f"Herramienta desconocida: {nombre}")
    if not isinstance(args, dict):
        args = {}
    r = HERRAMIENTAS[nombre][0](args)
    return {"content": [{"type": "text", "text": r["texto"]}], "isError": bool(r.get("error"))}


# ---------------------------------------------------------------- JSON-RPC por stdio

def respuesta_error(rid, codigo, mensaje):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": codigo, "message": mensaje}}


def manejar(msg, enviar):
    """Procesa un mensaje JSON-RPC. Las llamadas a herramientas corren en su propio hilo."""
    metodo, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if metodo is None:  # respuesta a algo que no pedimos
        return
    if rid is None:  # notificación
        return
    if metodo == "initialize":
        pedida = params.get("protocolVersion")
        soportadas = ("2025-06-18", "2025-03-26", "2024-11-05")
        enviar({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": pedida if pedida in soportadas else soportadas[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "local", "version": VERSION},
            "instructions": INSTRUCCIONES}})
    elif metodo == "ping":
        enviar({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif metodo == "tools/list":
        enviar({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": n, **meta} for n, (_, meta) in HERRAMIENTAS.items()]}})
    elif metodo == "tools/call":
        def trabajo():
            try:
                res = ejecutar_herramienta(params.get("name"), params.get("arguments"))
            except ErrorLocal as e:
                res = {"content": [{"type": "text", "text": f"ERROR: {e}"}], "isError": True}
            except Exception as e:  # nunca tumbar el servidor por una herramienta
                res = {"content": [{"type": "text",
                                    "text": f"ERROR interno ({type(e).__name__}): {e}"}], "isError": True}
            enviar({"jsonrpc": "2.0", "id": rid, "result": res})
        threading.Thread(target=trabajo, daemon=True).start()
    elif metodo in ("resources/list", "prompts/list", "resources/templates/list"):
        clave = metodo.split("/")[0] if metodo != "resources/templates/list" else "resourceTemplates"
        enviar({"jsonrpc": "2.0", "id": rid, "result": {clave: []}})
    else:
        enviar(respuesta_error(rid, -32601, f"Método no soportado: {metodo}"))


def servir(entrada=None, salida=None):
    entrada = entrada or sys.stdin
    salida = salida or sys.stdout
    candado = threading.Lock()

    def enviar(obj):
        with candado:
            salida.write(json.dumps(obj, ensure_ascii=False) + "\n")
            salida.flush()

    for linea in entrada:
        linea = linea.strip()
        if not linea:
            continue
        try:
            msg = json.loads(linea)
        except json.JSONDecodeError:
            enviar(respuesta_error(None, -32700, "JSON inválido"))
            continue
        if not isinstance(msg, dict):
            enviar(respuesta_error(None, -32600, "Solicitud inválida"))
            continue
        manejar(msg, enviar)


if __name__ == "__main__":
    servir()
