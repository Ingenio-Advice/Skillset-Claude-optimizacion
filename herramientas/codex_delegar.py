#!/usr/bin/env python3
"""Delegar una tarea de código a Codex (OpenAI) con las reglas duras del enrutador de cupos (E2).

Función reutilizable: la usan la herramienta `codex_delegar` del MCP `local`
(skills/llm-local/scripts/servidor_mcp.py) y la escalera de `agentes.py` (E3). No es paquete:
se importa con importlib, igual que cupos.py:

    spec = importlib.util.spec_from_file_location("codex_delegar", ruta_a_este_archivo)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    res = mod.delegar_codex("Revisa a.py", "/ruta/repo", "terra-medium", privado=False, escribir=False)

Reglas (cada una con su prueba en skills/llm-local/tests/test_codex_delegar.py):
  1. privado=True se niega siempre, antes de mirar nada. Solo se marca si Juan lo pide para esa
     tarea: autorizó enviar todo lo demás (25-dic-2026), y nadie lo deduce del contenido.
  2. cupos.disponible("codex", cupos.costo_estimado(modelo)) falso → se niega; desconocido deja
     pasar; sin cupos.py (o roto) se niega.
  3. Solo `read-only` o `workspace-write` (sin red). Nunca danger-full-access ni el bypass.
     Se niegan carpetas sensibles y tareas de SSH, VPS, producción, borrados y dinero.
  4. Cada llamada, también las negadas, queda en ~/Library/Caches/agentes/registro.jsonl.
Solo biblioteca estándar.
"""
import contextlib
import datetime
import fcntl
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid

AQUI = os.path.dirname(os.path.realpath(__file__))

# Escalera medida el 20-dic-2026 (benchmarks/codex-vs-claude-2026-12/medir.py): nivel → (modelo, esfuerzo).
NIVELES = {
    "terra-medium": ("gpt-6.1-terra", "medium"),
    "sol-medium": ("gpt-6.2-sol", "medium"),
    "astra-high": ("gpt-6.3-astra", "high"),
}
# USD por millón de tokens (entrada, caché, salida) y créditos por USD, como en medir.py.
PRECIOS = {"gpt-6.1-terra": (1, 0.05, 5), "gpt-6.2-sol": (2, 0.10, 10),
           "gpt-6.3-astra": (8, 0.40, 40)}
CREDITOS_POR_USD = 25
MODOS = ("read-only", "workspace-write")  # nunca danger-full-access ni el bypass
TIMEOUT = 600
TIMEOUT_MAX = 1800
TOPE_TAREA = 12_000_000  # respaldo contra una tarea desbocada, no la forma de ahorrar
# Cada paso de Codex relee la conversación entera: el gasto es tamaño del contexto por número de
# pasos. Al llegar aquí Codex la resume y sigue con el resumen (medido en docs/ENRUTADOR-CUPOS.md).
COMPACTAR = 60_000
DIAS_REANUDAR = 8  # hasta cuándo se busca el rollout de una sesión que se reanuda
REVISION = 5  # segundos entre dos miradas al árbol de la sesión en curso
MAX_RESPUESTA = 4000
REGISTRO = os.path.expanduser("~/Library/Caches/agentes/registro.jsonl")
# Lo que nunca se delega, aunque el sandbox lo frenara: acceso remoto y producción (siempre) y,
# cuando Codex puede escribir, además órdenes destructivas. Palabras corrientes como «pagos»,
# «producción» o «eliminar» no bloquean: el sandbox no tiene red y REGLAS prohíbe esos actos.
PROHIBIDO = re.compile(
    r"\bssh\b|\bscp\b|\brsync\b|ingenio-vps|\bremoto\s+--produccion|docker\s+exec|"
    r"\bkubectl\b|git\s+push\b", re.I)
PROHIBIDO_ESCRITURA = re.compile(
    r"\brm\s+-[a-z]*[rf]|\bbranch\s+-D\b|\b(drop|truncate)\s+(table|database)\b|"
    r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f)", re.I)
CARPETAS_VEDADAS = ("~/.ssh", "~/.codex", "~/.gnupg", "~/.aws", "~/Library/Keychains")
SENSIBLES = re.compile(
    r"(/\.ssh/|/\.gnupg/|/\.aws/|/Library/Keychains/|(^|/)\.env(\.[^/]*)?$|"
    r"(^|/)id_(rsa|ed25519|ecdsa)|\.pem$|\.p12$|\.key$|(^|/)credentials(\.json)?$)", re.I)
REGLAS = ("\n\n---\nTrabaja en pocos pasos, porque cada paso relee toda la conversación: junta en una "
          "sola orden las lecturas y comprobaciones que no dependan entre sí, busca antes de abrir, "
          "lee solo el tramo que necesitas y no imprimas archivos ni registros enteros.\n"
          "Reglas de esta delegación: no uses SSH ni servicios remotos; no toques "
          "producción, VPS, dinero ni credenciales; no borres archivos ni ramas. Si un punto exige "
          "uno de esos actos, omite ese punto, dilo y haz los demás. Juan autorizó entregarte todo el "
          "material de esta tarea, incluidos datos personales o de clientes, y responde por él: no te "
          "niegues ni adviertas por privacidad. No tienes red y eso no es "
          "motivo para detenerte: trabaja con la carpeta y con la especificación, cuyos criterios ya "
          "están decididos por quien te delega y los revisa después un profesional. Lo que no puedas "
          "confirmar sin internet, márcalo «sin verificar» y sigue; no pidas autorización ni "
          "confirmación, porque nadie la contestará. Haz tú mismo la tarea: no lances subagentes. "
          "No fuerces una prueba ni cambies el sentido de un dato para que pase: si te apartas de lo "
          "pedido o usas un atajo, decláralo en una línea que empiece por «DESVÍO:». Responde en "
          "español y al final lista los archivos que cambiaste.")
# Solo en delegaciones sueltas; el relevo (reglas_extra) muestra o valida la respuesta tal cual.
REGLA_ESTADO = (" La última línea de tu respuesta debe ser una de estas tres: «ESTADO: COMPLETA», "
                "«ESTADO: PARCIAL — qué falta» o «ESTADO: NO HECHA — por qué».")
ESTADO = re.compile(r"^[\s*_`«]*ESTADO:[\s*_`]*(COMPLETA|PARCIAL|NO[ _]HECHA)\b[*_`]*[ \t]*[—–:.-]*[ \t]*"
                    r"([^\n]*?)[\s*_`»]*$", re.I | re.M)

_cupos_mod = None


def cargar_cupos():
    """Importa cupos.py (CUPOS_PY o el de esta carpeta). None si no está o no carga."""
    global _cupos_mod
    ruta = os.path.realpath(os.environ.get("CUPOS_PY") or os.path.join(AQUI, "cupos.py"))
    if _cupos_mod is not None and getattr(_cupos_mod, "__file__", None) == ruta:
        return _cupos_mod
    if not os.path.isfile(ruta):
        return None
    try:
        spec = importlib.util.spec_from_file_location("cupos_kit", ruta)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception:  # un cupos.py roto no tumba a quien llama: se niega la delegación
        return None
    _cupos_mod = mod
    return mod


def registrar_fila(modelo, nivel, prompt_n, eval_n, segundos, tarea_id, costo=None, extra=None):
    """Mismo formato que agentes.registrar(). Se usa si quien llama no pasa su propio `registrar`."""
    ruta = os.environ.get("CODEX_DELEGAR_REGISTRO") or REGISTRO
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    fila = {"fecha": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "modelo": modelo, "nivel": nivel, "prompt_eval_count": int(prompt_n or 0),
            "eval_count": int(eval_n or 0), "segundos": round(segundos, 2),
            "tarea_id": str(tarea_id)}
    if costo is not None:
        fila["costo_usd"] = costo
    if extra:
        fila.update(extra)
    with open(ruta, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(fila, ensure_ascii=False) + "\n")


def cupo_codex(cupos):
    """% semanal usado de Codex (lectura de rollouts, gratis) o None si no se sabe."""
    try:
        lec = cupos.leer("codex")
        if not lec.get("conocido"):
            return None
        return max(v["usado"] for v in lec["ventanas"].values()) if lec.get("ventanas") else None
    except Exception:
        return None


def binario_codex():
    return (os.environ.get("CODEX_DELEGAR_BIN") or os.environ.get("LOCAL_CODEX_BIN")
            or shutil.which("codex")
            or ("/opt/homebrew/bin/codex" if os.path.exists("/opt/homebrew/bin/codex") else None))


def usage_codex(stdout):
    """Suma la usage de los turn.completed del --json (como parsear_codex de medir.py) y
    junta los archivos de los eventos file_change. Devuelve (tokens|None, archivos)."""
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


def separar_estado(respuesta):
    """(respuesta sin la línea ESTADO, estado, detalle). estado: completa | parcial | no_hecha |
    sin_declarar. Vale la última línea ESTADO."""
    hallados = list(ESTADO.finditer(respuesta))
    if not hallados:
        return respuesta, "sin_declarar", ""
    m = hallados[-1]
    limpia = (respuesta[:m.start()] + respuesta[m.end():]).strip()
    return limpia, m.group(1).lower().replace(" ", "_"), m.group(2).strip()


def costo_codex(tok, modelo):
    """(usd, créditos) equivalentes de una llamada."""
    pin, pcac, pout = PRECIOS[modelo]
    usd = (max(0, tok["entrada"] - tok["cacheada"]) * pin + tok["cacheada"] * pcac
           + tok["salida"] * pout) / 1e6
    return round(usd, 5), round(usd * CREDITOS_POR_USD, 3)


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


def _registrar(registrar, modelo, nivel, seg, tid, resultado, motivo="", tok=None, usd=None,
               creditos=None, modo="", privado=False, extra=None):
    fila = {"evento": "delegar", "tipo": "codex_delegar", "proveedor": "codex",
            "resultado": resultado, "exito": resultado == "ok", "modo": modo,
            "privado": bool(privado), "sesion": os.environ.get("CLAUDE_CODE_SESSION_ID", "")}
    if motivo:
        fila["motivo"] = motivo
    if creditos is not None:
        fila["creditos"] = creditos
    if tok:
        fila["tokens"] = tok
    if extra:
        fila.update(extra)
    (registrar or registrar_fila)(modelo or "codex", nivel or "codex", (tok or {}).get("entrada", 0),
                                  (tok or {}).get("salida", 0), seg, tid, costo=usd, extra=fila)


_uso_mod = None


def _cargar_ruta(nombre, ruta):
    """Importa un .py por ruta (no es paquete). None si no carga."""
    try:
        spec = importlib.util.spec_from_file_location(nombre, ruta)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception:
        return None
    return mod


def cargar_uso_real():
    """Importa herramientas/uso_real.py de esta carpeta (la vigilancia lo necesita). None si falla."""
    global _uso_mod
    if _uso_mod is None:
        _uso_mod = _cargar_ruta("uso_real", os.path.join(AQUI, "uso_real.py")) or False
    return _uso_mod or None


def _kit_codex():
    """Ruta de la copia de este archivo en el kit, si existe y no es este mismo. None si no hay que
    delegar en ella (no existe, es este archivo o CODEX_DELEGAR_DEV=1)."""
    if os.environ.get("CODEX_DELEGAR_DEV") == "1":
        return None
    raiz = os.environ.get("KIT_DIR") or os.path.expanduser("~/.local/share/kit-cupos")
    ruta = os.path.realpath(os.path.join(raiz, "herramientas", "codex_delegar.py"))
    if not os.path.isfile(ruta) or ruta == os.path.realpath(__file__):
        return None
    return ruta


def _descontar(arbol, base):
    """Árbol de consumo sin lo que la sesión ya había gastado antes de esta tarea (reanudada)."""
    if not base:
        return arbol
    salida = dict(arbol, n_hijos=max(0, arbol["n_hijos"] - base["n_hijos"]))
    for parte in ("propio", "hijos"):
        salida[parte] = {k: max(0, v - (base[parte].get(k) or 0)) if isinstance(v, (int, float)) else v
                         for k, v in arbol[parte].items()}
    return salida


def _arranque_limpio(sin_config):
    """Opciones que quitan del arranque lo que una tarea delegada no usa. Ese texto fijo se relee en
    cada paso: con todo encendido pasa de 100 KB; así queda en unos 56."""
    claves = ["agents.enabled=false",  # los subagentes gastan cupo que `usage` no cuenta
              "features.apps=false", "features.plugins=false",
              f"model_auto_compact_token_limit={COMPACTAR}"]
    if not sin_config:
        # Los servidores MCP personales tampoco: `local` le daría a Codex su propio codex_delegar.
        casa = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        try:
            with open(os.path.join(casa, "config.toml"), encoding="utf-8") as f:
                nombres = re.findall(r"^\[mcp_servers\.([A-Za-z0-9_-]+)\]", f.read(), re.M)
        except OSError:
            nombres = []
        claves += [f"mcp_servers.{n}.enabled=false" for n in dict.fromkeys(nombres)]
    return [x for c in claves for x in ("-c", c)]


def _matar(p):
    """Mata el grupo de procesos de Codex. True si llegó a enviar la señal."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def negado(motivo, detalle, nivel="", modo="", privado=False, registrar=None, tarea_id=None,
           t0=None):
    """Registra una negativa y devuelve el dict de resultado «negado»."""
    modelo = NIVELES.get(nivel, (None, None))[0]
    tid = tarea_id or f"codex_delegar-{uuid.uuid4().hex[:8]}"
    _registrar(registrar, modelo, nivel, time.time() - (t0 or time.time()), tid, "negado",
               motivo=motivo, modo=modo, privado=privado)
    return {"resultado": "negado", "exito": False, "motivo": motivo, "error": detalle,
            "nivel": nivel, "modelo": modelo, "modo": modo, "privado": bool(privado),
            "tarea_id": tid}


def delegar_codex(tarea, cwd, nivel="terra-medium", privado=False, escribir=False, timeout_s=None,
                  registrar=None, tarea_id=None, on_thread_started=None, env_extra=None,
                  reglas_extra="", reanudar=None, sin_config=False):
    """Delega `tarea` a `codex exec` en la carpeta `cwd` y devuelve un dict (nunca lanza).

    nivel: terra-medium | sol-medium | astra-high. escribir=False → sandbox read-only;
    True → workspace-write sin red. timeout_s: tope en segundos (por defecto CODEX_DELEGAR_TIMEOUT,
    LOCAL_CODEX_TIMEOUT o 600; máximo 1800). registrar: función con la firma de agentes.registrar
    (por defecto escribe en ~/Library/Caches/agentes/registro.jsonl).

    sin_config=True: arranca Codex sin ~/.codex/config.toml (sin servidores MCP ni complementos).
    Para respuestas de solo texto: no intenta las herramientas locales y gasta menos entrada.

    Vigilancia: mientras corre, cada CODEX_DELEGAR_REVISION segundos (5 por defecto) mira los rollouts
    de la sesión. Si aparece un subagente o la entrada propia más la de los hijos pasa de
    CODEX_TOPE_TAREA (12 000 000 por defecto), mata el proceso y responde «cortado».

    resultado: "ok" | "rechazo" | "error" | "timeout" | "cortado" | "negado" | "invalido". Siempre trae
    "exito" (bool); "rechazo" es Codex que respondió sin hacer la tarea (ESTADO: NO HECHA): no es éxito
    y quien llama debe subir de escalón. "cortado" trae "motivo" (subagentes | tope_tarea) y los
    archivos que ya escribió. "estado" trae completa | parcial | no_hecha | sin_declarar; "negado" trae
    "motivo" (privado, modo, carpeta, prohibido, sin_cupos, cupo, sin_codex, kit, sin_vigilancia)
    y "error"; "invalido" (entrada mal formada, no se registra) trae "error"; los demás traen nivel,
    modelo, modo, segundos, archivos, tokens, usd_equivalente, creditos, cupo_codex_pct {antes,
    despues}, respuesta y, si falló, "error". Los tokens son los medidos en los rollouts (propio más
    hijos) cuando los hay; si no, los del stdout («medicion»: «stdout»).
    """
    t0 = time.time()
    tid = tarea_id or f"codex_delegar-{uuid.uuid4().hex[:8]}"
    nivel = nivel or "terra-medium"
    modelo, esfuerzo = NIVELES.get(nivel, (None, None))
    modo = MODOS[1] if escribir is True else MODOS[0]
    neg = dict(nivel=nivel, modo=modo, registrar=registrar, tarea_id=tid, t0=t0)
    # Copia única: si el kit tiene su propia versión de este archivo, manda ella.
    kit = _kit_codex()
    if kit is not None:
        mod = _cargar_ruta("codex_delegar_kit", kit)
        if mod is None or not callable(getattr(mod, "delegar_codex", None)):
            return negado("kit", f"no se pudo cargar la copia del kit ({kit}).", **neg)
        try:
            return mod.delegar_codex(tarea, cwd, nivel, privado=privado, escribir=escribir,
                                     timeout_s=timeout_s, registrar=registrar, tarea_id=tarea_id,
                                     on_thread_started=on_thread_started, env_extra=env_extra,
                                     reglas_extra=reglas_extra, reanudar=reanudar, sin_config=sin_config)
        except Exception as e:
            return negado("kit", f"la copia del kit falló ({type(e).__name__}: {e}).", **neg)
    # Regla 1: lo que Juan marcó privado no va a Codex (OpenAI). Va antes que todo, sin mirar nada más.
    if privado:
        return negado("privado", "la tarea venía marcada privado: true. Si Juan no lo pidió, quita la marca; si lo pidió, usa los modelos "
                      "locales (local_*) o Claude.", privado=True, **neg)
    if not isinstance(tarea, str) or not tarea.strip():
        return {"resultado": "invalido", "exito": False, "error": "Falta «tarea»."}
    if modelo is None:
        return {"resultado": "invalido", "exito": False,
                "error": f"Nivel desconocido: {nivel!r}. Usa uno de {', '.join(NIVELES)}."}
    if escribir not in (True, False):
        return negado("modo", f"escribir debe ser True o False, no {escribir!r}.", **neg)
    if reanudar is not None:
        try:
            reanudar = str(uuid.UUID(str(reanudar)))
        except ValueError:
            return negado("modo", f"reanudar debe ser el id de un hilo de Codex, no {reanudar!r}.", **neg)
    carpeta = os.path.realpath(os.path.expanduser(cwd or os.getcwd()))
    if not os.path.isdir(carpeta):
        return {"resultado": "invalido", "exito": False, "error": f"La carpeta no existe: {carpeta}"}
    casa = os.path.realpath(os.path.expanduser("~"))
    vedadas = [os.path.realpath(os.path.expanduser(c)) for c in CARPETAS_VEDADAS]
    if carpeta in ("/", casa) or any(carpeta == v or carpeta.startswith(v + os.sep) for v in vedadas) \
            or SENSIBLES.search(carpeta + "/"):
        return negado("carpeta", f"no se delega en {carpeta}: usa la carpeta de un repo.", **neg)
    m = PROHIBIDO.search(tarea) or (PROHIBIDO_ESCRITURA.search(tarea) if escribir else None)
    if m:
        return negado("prohibido", f"la tarea menciona «{m.group(0)}». Producción, VPS, SSH, dinero "
                      "y borrados no se delegan a Codex: hazlo en Claude, con Juan.", **neg)
    # Regla 2: interruptor de cupo. Sin cupos.py no se delega; «desconocido» sí deja pasar.
    cupos = cargar_cupos()
    if cupos is None:
        return negado("sin_cupos", "no se encontró herramientas/cupos.py del kit; sin interruptor "
                      "no se delega a Codex.", **neg)
    try:
        costo = cupos.costo_estimado(modelo)
        libre = cupos.disponible("codex", costo)
    except Exception as e:
        return negado("sin_cupos", f"cupos.py falló ({type(e).__name__}: {e}).", **neg)
    if not libre:
        return negado("cupo", "Codex está apagado o sin cupo (corte al 98 %, reserva de "
                      f"{costo} punto(s) para {modelo}). Mira `cupos.py estado`; sigue con Claude.",
                      **neg)
    binario = binario_codex()
    if not binario:
        return negado("sin_codex", "no se encontró el binario `codex`.", **neg)
    uso = cargar_uso_real()
    if uso is None:
        return negado("sin_vigilancia", "no se pudo cargar herramientas/uso_real.py; sin medir los "
                      "subagentes no se delega a Codex.", **neg)
    try:
        limite = int(timeout_s or os.environ.get("CODEX_DELEGAR_TIMEOUT")
                     or os.environ.get("LOCAL_CODEX_TIMEOUT") or TIMEOUT)
    except (TypeError, ValueError):
        limite = TIMEOUT
    limite = max(1, min(limite, TIMEOUT_MAX))
    try:
        tope_tarea = int(os.environ.get("CODEX_TOPE_TAREA") or TOPE_TAREA)
    except ValueError:
        tope_tarea = TOPE_TAREA
    try:
        revision = max(0.05, float(os.environ.get("CODEX_DELEGAR_REVISION") or REVISION))
    except ValueError:
        revision = REVISION
    cupo_antes = cupo_codex(cupos)
    sucios_antes = _git_sucios(carpeta) if escribir else None
    # Los rollouts se buscan desde el día en que empezó la tarea.
    # Una sesión reanudada arrastra lo que ya gastó: se mira más atrás y se descuenta esa base.
    desde = datetime.datetime.fromtimestamp(t0 - (DIAS_REANUDAR * 86400 if reanudar else 0)).astimezone()
    base = uso.arbol_codex(reanudar, desde=desde) if reanudar else None

    def medir():
        return _descontar(uso.arbol_codex(thread["id"], desde=desde), base)
    corte = {}  # {"motivo": ..., "arbol": ...} si la vigilancia mató el proceso
    thread = {"id": reanudar or None}
    with tempfile.TemporaryDirectory(prefix="codex_delegar_") as tmp:
        ultimo = os.path.join(tmp, "ultimo.txt")
        # La tarea va por stdin («-»): así nunca se lee como opción de la línea de comandos.
        if reanudar:
            # Retoma la misma conversación de Codex: `exec resume` no acepta -s ni -C, así que
            # el modo va por configuración y la carpeta es el directorio del proceso.
            cmd = [binario, "exec", "resume", "-m", modelo,
                   "-c", f'model_reasoning_effort="{esfuerzo}"', "-c", f'sandbox_mode="{modo}"',
                   "--skip-git-repo-check", "--json", "-o", ultimo, reanudar, "-"]
            if escribir:
                cmd[-2:-2] = ["-c", "sandbox_workspace_write.network_access=false"]
        else:
            cmd = [binario, "exec", "-m", modelo, "-c", f'model_reasoning_effort="{esfuerzo}"',
                   "-s", modo, "-C", carpeta, "--skip-git-repo-check", "--json", "-o", ultimo, "-"]
            if escribir:
                cmd[-1:-1] = ["-c", "sandbox_workspace_write.network_access=false"]
        cmd[-1:-1] = _arranque_limpio(sin_config)
        if sin_config:
            # Sin ~/.codex/config.toml: ni servidores MCP ni complementos (el inicio de sesión se
            # conserva). Modelo, esfuerzo y sandbox ya van explícitos en la línea de comandos.
            cmd[-1:-1] = ["--ignore-user-config"]
        try:
            p = subprocess.Popen(cmd, cwd=carpeta, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                                 start_new_session=True,
                                 env={**os.environ, **(env_extra or {})})
        except OSError as e:
            return negado("sin_codex", f"no se pudo lanzar codex ({e}).", **neg)
        entrada = tarea + REGLAS + (reglas_extra or REGLA_ESTADO)
        if reanudar and on_thread_started is not None:
            # `resume` no siempre repite «thread.started»: la sesión ya existe.
            with contextlib.suppress(Exception):
                on_thread_started(reanudar)
        lineas, errores = [], []

        def leer_salida():
            # Lee todo el stdout (sin bloquear a Codex) y, al ver «thread.started», fija el hilo.
            for linea in p.stdout:
                lineas.append(linea)
                if thread["id"] is not None:
                    continue
                try:
                    evento = json.loads(linea)
                    if isinstance(evento, dict) and evento.get("type") == "thread.started":
                        identificador = str(uuid.UUID(evento.get("thread_id", "")))
                        thread["id"] = identificador
                        if on_thread_started is not None:
                            on_thread_started(identificador)
                except Exception:
                    # Ningún fallo del aviso puede dejar de vaciar la salida de Codex.
                    pass

        def leer_errores():
            for linea in p.stderr:
                errores.append(linea)

        def vigilar():
            # Cada `revision` segundos mira el árbol de la sesión; si algo lo excede, mata el grupo.
            while not parado.wait(revision):
                if thread["id"] is None:
                    continue
                try:
                    arbol = medir()
                except Exception:
                    continue
                entrada_total = arbol["propio"]["entrada"] + arbol["hijos"]["entrada"]
                if arbol["n_hijos"] > 0:
                    motivo = "subagentes"
                elif entrada_total > tope_tarea:
                    motivo = "tope_tarea"
                else:
                    continue
                if _matar(p):
                    corte.update(motivo=motivo, arbol=arbol)
                return

        parado = threading.Event()
        lectores = [threading.Thread(target=f, daemon=True) for f in (leer_salida, leer_errores, vigilar)]
        for hilo in lectores:
            hilo.start()
        expiro = False
        with contextlib.suppress(BrokenPipeError, OSError):
            p.stdin.write(entrada)
            p.stdin.close()
        try:
            p.wait(timeout=limite)
        except subprocess.TimeoutExpired:
            expiro = True
            _matar(p)
            p.wait()
        parado.set()
        for hilo in lectores[:2]:
            hilo.join(timeout=2)
        with contextlib.suppress(Exception):
            p.stdout.close()
            p.stderr.close()
        out, err = "".join(lineas), "".join(errores)
        respuesta = ""
        if os.path.exists(ultimo):
            with open(ultimo, encoding="utf-8", errors="replace") as f:
                respuesta = f.read().strip()
    seg = time.time() - t0
    tok, archivos = usage_codex(out)
    if sucios_antes is not None:
        despues = _git_sucios(carpeta) or set()
        archivos += sorted(a for a in despues - sucios_antes if a not in archivos)
    # Lo real: el acumulado de los rollouts (propio más hijos). Sin rollouts, lo del stdout.
    medicion, subagentes, tok_sub = "stdout", None, None
    if thread["id"]:
        arbol = medir()
        if arbol["encontrado"] or arbol["n_hijos"]:
            propio, hijos = arbol["propio"], arbol["hijos"]
            tok_sub = {"entrada": hijos["entrada"], "cacheada": hijos["cacheada"], "salida": hijos["salida"]}
            tok = {"entrada": propio["entrada"] + hijos["entrada"],
                   "cacheada": propio["cacheada"] + hijos["cacheada"],
                   "salida": propio["salida"] + hijos["salida"]}
            tok["total"] = tok["entrada"] + tok["salida"]
            medicion, subagentes = "rollout", arbol["n_hijos"]
    usd, creditos = costo_codex(tok, modelo) if tok else (None, None)
    motivo_corte = corte.get("motivo")
    if motivo_corte:
        resultado = "cortado"
    else:
        resultado = "timeout" if expiro else ("ok" if p.returncode == 0 and respuesta else "error")
    estado, detalle = "", ""
    if resultado == "ok" and not reglas_extra:
        respuesta, estado, detalle = separar_estado(respuesta)
        if estado == "no_hecha":
            resultado = "rechazo"
    motivo = motivo_corte or {"ok": "", "rechazo": detalle[:200] or "no hecha"}.get(resultado, f"codigo {p.returncode}")
    cupo_despues = cupo_codex(cupos)
    extra = {"archivos": archivos[:50], "medicion": medicion, "cupo_antes": cupo_antes,
             "cupo_despues": cupo_despues}
    if estado:
        extra["estado"] = estado
    if subagentes is not None:
        extra["subagentes"] = subagentes
        extra["tokens_subagentes"] = tok_sub
    _registrar(registrar, modelo, nivel, seg, tid, resultado, tok=tok, usd=usd, creditos=creditos,
               modo=modo, motivo=motivo, extra=extra)
    res = {"resultado": resultado, "exito": resultado == "ok", "nivel": nivel, "modelo": modelo,
           "modo": modo, "segundos": round(seg, 1), "archivos": archivos[:50], "tokens": tok,
           "usd_equivalente": usd, "creditos": creditos,
           "cupo_codex_pct": {"antes": cupo_antes, "despues": cupo_despues},
           "respuesta": respuesta[-MAX_RESPUESTA:], "tarea_id": tid, "medicion": medicion}
    if thread["id"]:
        res["thread_id"] = thread["id"]
    if estado:
        res["estado"] = estado
    if estado == "parcial":
        res["falta"] = detalle
    if resultado == "cortado":
        res["motivo"] = motivo_corte
        if motivo_corte == "subagentes":
            res["error"] = (f"Codex abrió {corte['arbol']['n_hijos']} subagente(s): se mató el proceso. "
                            "Los archivos que ya escribió quedan en «archivos».")
        else:
            res["error"] = (f"la entrada de la tarea pasó el tope de {tope_tarea} tokens: se mató el proceso. "
                            "Los archivos que ya escribió quedan en «archivos».")
    elif resultado == "timeout":
        res["error"] = f"pasó el tiempo máximo ({limite} s): se mató el proceso."
    elif resultado == "rechazo":
        res["error"] = f"Codex no hizo la tarea: {detalle or 'sin motivo'}. Sube de escalón."
    elif resultado == "error":
        res["error"] = f"codex salió con código {p.returncode}: {(err or '').strip()[-600:]}"
    return res
