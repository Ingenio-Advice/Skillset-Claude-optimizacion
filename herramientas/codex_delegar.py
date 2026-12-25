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
REGLAS = ("\n\n---\nReglas de esta delegación: no uses SSH ni servicios remotos; no toques "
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
            "privado": bool(privado)}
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

    resultado: "ok" | "rechazo" | "error" | "timeout" | "negado" | "invalido". Siempre trae "exito"
    (bool); "rechazo" es Codex que respondió sin hacer la tarea (ESTADO: NO HECHA): no es éxito y
    quien llama debe subir de escalón. "estado" trae completa | parcial | no_hecha | sin_declarar;
    "negado" trae "motivo" (privado, modo, carpeta, prohibido, sin_cupos, cupo, sin_codex) y
    "error"; "invalido" (entrada mal formada, no se registra) trae "error"; los demás traen
    nivel, modelo, modo, segundos, archivos, tokens, usd_equivalente, creditos,
    cupo_codex_pct {antes, despues}, respuesta y, si falló, "error".
    """
    t0 = time.time()
    tid = tarea_id or f"codex_delegar-{uuid.uuid4().hex[:8]}"
    nivel = nivel or "terra-medium"
    modelo, esfuerzo = NIVELES.get(nivel, (None, None))
    modo = MODOS[1] if escribir is True else MODOS[0]
    neg = dict(nivel=nivel, modo=modo, registrar=registrar, tarea_id=tid, t0=t0)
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
    try:
        limite = int(timeout_s or os.environ.get("CODEX_DELEGAR_TIMEOUT")
                     or os.environ.get("LOCAL_CODEX_TIMEOUT") or TIMEOUT)
    except (TypeError, ValueError):
        limite = TIMEOUT
    limite = max(1, min(limite, TIMEOUT_MAX))
    cupo_antes = cupo_codex(cupos)
    sucios_antes = _git_sucios(carpeta) if escribir else None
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
        # Sin subagentes: gastan cupo que `usage` no cuenta y cambian el modelo que se pidió.
        cmd[-1:-1] = ["-c", "agents.enabled=false"]
        if sin_config:
            # Sin ~/.codex/config.toml: ni servidores MCP ni complementos (el inicio de sesión se
            # conserva). Modelo, esfuerzo y sandbox ya van explícitos en la línea de comandos.
            cmd[-1:-1] = ["--ignore-user-config"]
        try:
            p = subprocess.Popen(cmd, cwd=carpeta, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE if on_thread_started is None else subprocess.DEVNULL,
                                 encoding="utf-8", errors="replace",
                                 start_new_session=True,
                                 env={**os.environ, **(env_extra or {})})
        except OSError as e:
            return negado("sin_codex", f"no se pudo lanzar codex ({e}).", **neg)
        entrada = tarea + REGLAS + (reglas_extra or REGLA_ESTADO)
        expiro = False
        thread_id = reanudar or None
        if reanudar and on_thread_started is not None:
            # `resume` no siempre repite «thread.started»: la sesión ya existe.
            with contextlib.suppress(Exception):
                on_thread_started(reanudar)
        if on_thread_started is None:
            try:
                out, err = p.communicate(entrada, timeout=limite)
            except subprocess.TimeoutExpired:
                expiro = True
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(p.pid, signal.SIGKILL)
                out, err = p.communicate()
        else:
            # El callback permite confirmar una sesión real antes de que termine el trabajo.
            lineas = []
            def leer_eventos():
                nonlocal thread_id
                for linea in p.stdout:
                    lineas.append(linea)
                    try:
                        evento = json.loads(linea)
                        if evento.get("type") == "thread.started":
                            identificador = str(uuid.UUID(evento.get("thread_id", "")))
                            thread_id = identificador
                            on_thread_started(identificador)
                    except Exception:
                        # Ningún fallo del aviso puede dejar de vaciar la salida de Codex.
                        pass
            lector = threading.Thread(target=leer_eventos, daemon=True)
            lector.start()
            try:
                p.stdin.write(entrada)
                p.stdin.close()
                p.wait(timeout=limite)
            except subprocess.TimeoutExpired:
                expiro = True
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            lector.join(timeout=2)
            out, err = "".join(lineas), ""
        respuesta = ""
        if os.path.exists(ultimo):
            with open(ultimo, encoding="utf-8", errors="replace") as f:
                respuesta = f.read().strip()
    seg = time.time() - t0
    tok, archivos = usage_codex(out or "")
    if sucios_antes is not None:
        despues = _git_sucios(carpeta) or set()
        archivos += sorted(a for a in despues - sucios_antes if a not in archivos)
    usd, creditos = costo_codex(tok, modelo) if tok else (None, None)
    resultado = "timeout" if expiro else ("ok" if p.returncode == 0 and respuesta else "error")
    estado, detalle = "", ""
    if resultado == "ok" and not reglas_extra:
        respuesta, estado, detalle = separar_estado(respuesta)
        if estado == "no_hecha":
            resultado = "rechazo"
    motivo = {"ok": "", "rechazo": detalle[:200] or "no hecha"}.get(resultado, f"codigo {p.returncode}")
    cupo_despues = cupo_codex(cupos)
    _registrar(registrar, modelo, nivel, seg, tid, resultado, tok=tok, usd=usd, creditos=creditos,
               modo=modo, motivo=motivo,
               extra={"archivos": archivos[:50], **({"estado": estado} if estado else {}), "cupo_antes": cupo_antes,
                      "cupo_despues": cupo_despues})
    res = {"resultado": resultado, "exito": resultado == "ok", "nivel": nivel, "modelo": modelo,
           "modo": modo, "segundos": round(seg, 1), "archivos": archivos[:50], "tokens": tok,
           "usd_equivalente": usd, "creditos": creditos,
           "cupo_codex_pct": {"antes": cupo_antes, "despues": cupo_despues},
           "respuesta": respuesta[-MAX_RESPUESTA:], "tarea_id": tid}
    if thread_id:
        res["thread_id"] = thread_id
    if estado:
        res["estado"] = estado
    if estado == "parcial":
        res["falta"] = detalle
    if resultado == "timeout":
        res["error"] = f"pasó el tiempo máximo ({limite} s): se mató el proceso."
    elif resultado == "rechazo":
        res["error"] = f"Codex no hizo la tarea: {detalle or 'sin motivo'}. Sube de escalón."
    elif resultado == "error":
        res["error"] = f"codex salió con código {p.returncode}: {(err or '').strip()[-600:]}"
    return res
