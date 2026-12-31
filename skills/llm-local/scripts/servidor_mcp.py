#!/usr/bin/env python3
"""Servidor MCP local (stdio): los modelos de Ollama del Mac como herramientas de Claude Code.

Herramientas: local_resumir, local_clasificar, local_extraer, local_cuentas,
local_segunda_opinion. Reutiliza `skills/agentes/scripts/agentes.py` (registro, ranuras,
verificador y escalado a Haiku) y suma un repartidor que aprende del registro. Con Claude apagado
por cupo, la escalada va a Codex (ver `intento_nube`).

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
import socket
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
    ocupada = agentes.recursos.ocupada(modelo, OLLAMA)
    if ocupada:
        raise ErrorLocal(f"No se carga {modelo}: {ocupada}. Repite cuando termine, o sigue la escalera.")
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
    """Escalera Nemotron → nube con repartidor. `local(tid)` y `nube(tid, previa, motivo)`
    devuelven (ok, valor, nota); `nube` puede agregar un cuarto valor, el nivel que respondió
    (sin él se entiende Haiku), y devuelve ok=None si ni Claude ni Codex estuvieron disponibles.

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
    ok, valor, nota_n, *resto = nube(tid, previa, nota)
    if ok is not None:
        nivel = resto[0] if resto else "haiku"
        historial.anotar(nivel, ok, tid)
        return {"ok": ok, "valor": valor, "nivel": nivel, "nota": nota_n if not ok else "",
                "tarea_id": tid, "reparto": motivo_rep}
    if inicial != "nemotron":  # la nube no respondió: último recurso, Nemotron
        ok, valor, nota = local(tid)
        historial.anotar("nemotron", ok, tid)
        return {"ok": ok, "valor": valor, "nivel": "nemotron",
                "nota": nota if not ok else "", "tarea_id": tid, "reparto": motivo_rep}
    return {"ok": False, "valor": previa, "nivel": "nemotron",
            "nota": (nota + " | la escalada no estuvo disponible: " + nota_n).strip(" |"),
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


# Relevo a Codex: con el interruptor de Claude apagado (cupo agotado), la escalada va a Codex.
NIVEL_RELEVO = "terra-medium"
REGLAS_RELEVO = ("Todo lo que necesitas está en este mensaje: no abras archivos, no ejecutes comandos ni "
                 "llames herramientas (tampoco las del MCP local: ya fallaron con esta tarea). "
                 "Responde solo con el resultado pedido, sin preámbulo, sin lista de archivos y sin "
                 "campos que no se pidieron.")


def claude_disponible():
    """(bool, motivo) del interruptor de cupos. Lo desconocido no apaga: sin cupos.py o si falla,
    se sigue con Claude como siempre."""
    try:
        cupos = cargar_cupos()
        if cupos is None:
            return True, ""
        ok = cupos.disponible("claude", cupos.costo_estimado(MODELO_HAIKU))
        return (True, "") if ok else (False, "sin cupo")
    except Exception:
        return True, ""


def intento_codex(tipo, tid, tarea, previa, motivo, validar):
    """Un intento en Codex (terra-medium, solo lectura, carpeta temporal vacía) con el mismo
    `validar` que Haiku. Devuelve (ok|None, valor, nota); None si Codex no respondió. Quien llama
    garantiza que la tarea no es privada: `resolver_tarea` no llega a la nube con privado."""
    mod = cargar_codex()
    if mod is None:
        return None, "", "falta herramientas/codex_delegar.py"
    prompt = tarea
    if previa or motivo:
        prompt += (f"\n\nRESPUESTA ANTERIOR (no aceptada):\n{str(previa)[:4000]}"
                   f"\n\nMOTIVO DEL RECHAZO: {motivo}")
    modelo = mod.NIVELES[NIVEL_RELEVO][0]
    with intento(tipo, NIVEL_RELEVO, modelo, tid) as res:
        res["exito"] = False
        with tempfile.TemporaryDirectory(prefix="relevo_codex_") as carpeta:
            r = mod.delegar_codex(prompt, carpeta, NIVEL_RELEVO, privado=False, escribir=False,
                                  registrar=agentes.registrar, tarea_id=tid,
                                  reglas_extra=REGLAS_RELEVO, sin_config=True)
        if r.get("resultado") != "ok":
            detalle = r.get("motivo") or r.get("error") or r.get("resultado")
            return None, "", f"Codex no respondió ({str(detalle)[:200]})"
        ok, valor, nota = validar(r.get("respuesta") or "")
        res["exito"] = ok
        return ok, valor, nota


def intento_nube(tipo, tid, tarea, previa, motivo, validar, tarea_codex=None):
    """Escalada: Haiku si Claude está encendido; si está apagado, Codex. Con los dos apagados
    devuelve ok=None y la tarea se queda en el modelo local. Devuelve (ok|None, valor, nota, nivel).
    `tarea_codex`: versión autocontenida, para tareas que a Haiku le piden abrir archivos."""
    encendido, por_que = claude_disponible()
    if encendido:
        return (*intento_haiku(tipo, tid, tarea, previa, motivo, validar), "haiku")
    ok, valor, nota = intento_codex(tipo, tid, tarea_codex or tarea, previa, motivo, validar)
    if ok is None:
        nota = f"Claude apagado ({por_que}); {nota}"
    return ok, valor, nota, NIVEL_RELEVO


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


def solo_declarado(valor, esquema):
    """Quita los campos que el esquema no declara. Al modelo local se lo impide la gramática; un
    modelo de la nube puede agregar notas suyas («fallo», «comentario») que no son datos."""
    if isinstance(valor, dict) and esquema.get("properties") and not esquema.get("additionalProperties"):
        return {k: solo_declarado(v, esquema["properties"][k])
                for k, v in valor.items() if k in esquema["properties"]}
    if isinstance(valor, list) and isinstance(esquema.get("items"), dict):
        return [solo_declarado(v, esquema["items"]) for v in valor]
    return valor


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
        pedido = (f"Resume en español, máximo {max_pal} palabras, copiando cifras, fechas y rutas "
                  f"textualmente (sin calcular ni redondear). PREGUNTA: {pregunta}\n")
        tarea = pedido + origen + (f"TEXTO:\n{cuerpo[:60000]}" if cuerpo else "")
        # Codex corre en una carpeta vacía: recibe el texto ya leído, no las rutas.
        return intento_nube("resumir", tid, tarea, previa, motivo,
                            lambda t: _validar_resumen_nube(t, fuente_total),
                            tarea_codex=f"{pedido}TEXTO:\n{fuente_total[:60000]}")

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
    cola = ("Modo privado: no se escaló a la nube. " if privado else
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
            return intento_nube("clasificar", tid, t, "", motivo, lambda x: _validar_json(x, esquema))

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
                           (" (modo privado: no se escaló a la nube)." if privado else ".")
                           + " Clasifícalos tú o reintenta.")
    return {"texto": json.dumps(cuerpo, ensure_ascii=False, indent=1), "error": fallos == len(textos)}


def _validar_json(texto, esquema):
    datos = json_de_texto(texto)
    if datos is None:
        return False, None, "no devolvió JSON"
    datos = solo_declarado(datos, esquema)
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
        return intento_nube("extraer", tid, tarea, previa if isinstance(previa, str) else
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
# La lógica vive en herramientas/codex_delegar.py (delegar_codex), que también importa agentes.py
# (E3). Aquí solo se envuelve como herramienta MCP.

_codex_mod = None


def _firma_kit(ruta):
    """Fechas de los archivos que mandan en la delegación: si el kit se actualiza con el servidor
    abierto, la próxima llamada usa los topes nuevos sin reiniciar la app."""
    base = os.path.dirname(ruta)
    return tuple(os.stat(p).st_mtime_ns if os.path.isfile(p) else 0
                 for p in (ruta, os.path.join(base, "cupos.py"), os.path.join(base, "uso_real.py")))


def cargar_codex():
    """Importa herramientas/codex_delegar.py del kit (no es paquete). None si no está o no carga."""
    global _codex_mod
    ruta = os.path.realpath(os.environ.get("CODEX_DELEGAR_PY") or os.path.join(
        AQUI, "..", "..", "..", "herramientas", "codex_delegar.py"))
    firma = _firma_kit(ruta)
    if _codex_mod is not None and getattr(_codex_mod, "__file__", None) == ruta \
            and getattr(_codex_mod, "_firma", firma) == firma:
        return _codex_mod
    if not os.path.isfile(ruta):
        return None
    try:
        spec = importlib.util.spec_from_file_location("codex_delegar", ruta)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception:  # un módulo roto no tumba el servidor: se niega la delegación
        return None
    mod._firma = firma
    _codex_mod = mod
    return mod


# Valores del esquema MCP: del módulo si carga; si no, los mismos fijos (la herramienta se negará).
_cm = cargar_codex()
CODEX_NIVELES = list(_cm.NIVELES) if _cm else ["terra-medium", "sol-medium", "astra-high"]
CODEX_MODOS = list(_cm.MODOS) if _cm else ["read-only", "workspace-write"]
CODEX_TIMEOUT = _cm.TIMEOUT if _cm else 600
CODEX_TIMEOUT_MAX = _cm.TIMEOUT_MAX if _cm else 1800
del _cm


def cargar_cupos():
    mod = cargar_codex()
    return mod.cargar_cupos() if mod else None


def h_codex_delegar(args):
    privado = _flag_privado(args)
    nivel = args.get("nivel") or "terra-medium"
    modo = args.get("modo") or "read-only"
    mod = cargar_codex()
    if mod is None:
        agentes.registrar("codex", nivel, 0, 0, 0, f"codex_delegar-{uuid.uuid4().hex[:8]}", extra={
            "evento": "delegar", "tipo": "codex_delegar", "proveedor": "codex",
            "resultado": "negado", "exito": False, "motivo": "sin_modulo", "privado": privado})
        return {"texto": "NEGADO (codex_delegar · sin_modulo): no se encontró "
                         "herramientas/codex_delegar.py del kit.", "error": True}
    if modo not in mod.MODOS and not privado:
        res = mod.negado("modo", f"modo {modo!r} no permitido; solo {' o '.join(mod.MODOS)}.",
                         nivel=nivel, modo=str(modo), registrar=agentes.registrar)
    else:
        res = mod.delegar_codex(args.get("tarea"), args.get("carpeta"), nivel, privado=privado,
                                escribir=modo == "workspace-write", timeout_s=args.get("timeout_s"),
                                registrar=agentes.registrar)
    if res["resultado"] == "invalido":
        raise ErrorLocal(res["error"])
    if res["resultado"] == "negado":
        return {"texto": f"NEGADO (codex_delegar · {res['motivo']}): {res['error']}", "error": True}
    return {"texto": json.dumps(res, ensure_ascii=False, indent=1), "error": not res["exito"]}


# ---------------------------------------------------------------- definición de herramientas MCP

_PRIV = {"type": "boolean", "default": False,
         "description": "Solo si el usuario pide que no salga del Mac; no lo deduzcas del contenido. true = nunca sale a Claude ni a Codex; si el modelo "
                        "local falla, devuelve el fallo."}

HERRAMIENTAS = {
    "local_resumir": (h_resumir, {
        "description": (
            "Resume archivos o salidas largas con el modelo local (Nemotron, gratis y en el Mac) y "
            "devuelve un resumen corto con las cifras y rutas textuales. USA ESTA HERRAMIENTA en vez "
            "de leer archivos enteros, logs, volcados o resultados de comandos cuando solo necesitas "
            "saber qué dicen o responder una pregunta sobre ellos: así no entran al contexto. Verifica "
            "que cada cifra y ruta del resumen exista en la fuente; si no, escala a Haiku, o a "
            "Codex si Claude está sin cupo (salvo privado). No sirve para citar texto exacto ni para editar código: ahí lee el archivo."),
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
            "pasa por un verificador; lo que no verifica sube a Haiku, o a Codex si Claude "
            "está sin cupo (salvo privado). Devuelve JSON con la etiqueta, el nivel que resolvió y si quedó verificada."),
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
            "falla, sube a Haiku, o a Codex si Claude está sin cupo (salvo privado). Entiende cifras "
            "colombianas (punto de miles, coma decimal). Úsala en lugar de extraer a mano con tu propio contexto."),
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
            "respuesta final, los archivos tocados, tokens y créditos, y `estado` (completa, parcial con "
            "`falta`, o `resultado: rechazo` si no la hizo: sube de escalón). Un `ok` es lo que dice "
            "Codex, no prueba: revisa el diff y las líneas «DESVÍO:» antes de integrar. Se niega sin llamar a Codex "
            "si va con `privado: true`, si Codex está apagado o al 98 % de cupo, o si menciona "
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
                        "description": "Solo si el usuario pide que no salga del Mac; no lo deduzcas del contenido. true = se niega."}}}}),
}

INSTRUCCIONES = (
    "Modelos locales del Mac (Ollama), sin costo de API. Para ahorrar contexto de Opus: "
    "local_resumir en vez de leer archivos o salidas largas enteros; local_clasificar y "
    "local_extraer para lotes y datos estructurados; local_cuentas para aritmética larga en pesos; "
    "local_segunda_opinion para desempatar. Usa privado: true solo si el usuario lo pide. Si Ollama "
    "está apagado devuelven un error claro. codex_delegar manda una tarea de código a Codex "
    "cuando Claude no conviene o está sin cupo.")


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
