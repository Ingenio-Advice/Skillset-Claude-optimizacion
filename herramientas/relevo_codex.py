#!/usr/bin/env python3
"""Arranque idempotente de una sesión local de Codex para el relevo de Claude."""
import fcntl
import hashlib
import json
import os
import re
import select
import subprocess
import sys
import time
import threading
import uuid
import contextlib

import codex_delegar


CLAVE = re.compile(r"[0-9a-f]{64}\Z")
VEDADO = re.compile(
    r"(^|[/\\])(?:\.env(?:\.[^/\\]*)?|\.ssh|\.aws|\.gnupg|\.codex|"
    r"credentials(?:\.json)?|id_(?:rsa|ed25519|ecdsa)|\.claude\.json)(?:[/\\]|$)|"
    r"\b(?:ssh|scp|rsync|vps|producci[oó]n|production|kubectl|docker\s+exec|"
    r"remoto|dinero|pago|transferencia|wallet|cripto|borra\w*|elimina\w*|"
    r"destruy\w*|suprim\w*|quita\w*|remove|delete|"
    r"rm\s+-[a-z]*[rf]|drop\s+(?:table|database)|git\s+push)\b", re.I)


def _estado(ruta, **campos):
    datos = {"estado": campos.pop("estado"), "motivo": campos.pop("motivo"),
             "actualizado": int(time.time()), **campos}
    temporal = ruta + "." + uuid.uuid4().hex + ".tmp"
    fd = os.open(temporal, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporal, ruta)
    finally:
        if os.path.exists(temporal):
            os.unlink(temporal)
    return {"ruta": ruta, **datos}


def _leer(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _pid_vivo(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (ValueError, TypeError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def _apta_escritura(carpeta):
    try:
        raiz = subprocess.run(["git", "-C", carpeta, "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=2)
        rama = subprocess.run(["git", "-C", carpeta, "symbolic-ref", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=2)
        return (raiz.returncode == rama.returncode == 0 and
                os.path.realpath(raiz.stdout.strip()) == carpeta and
                rama.stdout.strip().startswith("codex/") and
                "/.claude/worktrees/" not in carpeta + "/")
    except (OSError, subprocess.TimeoutExpired):
        return False


def _segura(carpeta, tarea):
    if not isinstance(tarea, str) or not tarea.strip() or len(tarea) > 16000:
        return False
    if VEDADO.search(tarea) or VEDADO.search(carpeta) or re.search(
            r"\b(?:n[oó]mina|c[eé]dula|expediente\s+de\s+cliente|confidencial|privad[oa])\b", tarea, re.I):
        return False
    if "/.claude/worktrees/" in carpeta + "/":
        return False
    actual = carpeta
    while True:
        if os.path.exists(os.path.join(actual, ".sin-codex")):
            return False
        padre = os.path.dirname(actual)
        if padre == actual:
            break
        actual = padre
    return True


def lanzar(carpeta, tarea, clave, escribir=False):
    """Reserva una clave y confirma el hilo real de Codex antes de informar lanzado."""
    cupos = codex_delegar.cargar_cupos()
    base = os.path.join(cupos._dir_estado() if cupos else os.path.expanduser("~/.local/state/cupos"),
                        "sesiones-codex")
    if not isinstance(clave, str) or not CLAVE.fullmatch(clave):
        return {"estado": "omitido", "motivo": "clave_invalida", "ruta": ""}
    ruta = os.path.join(base, clave + ".json")
    if os.environ.get("CUPOS_SIN_RELEVO_CODEX") == "1":
        return {"estado": "omitido", "motivo": "deshabilitado", "ruta": ruta}
    original = os.path.abspath(os.path.expanduser(carpeta or ""))
    if original != os.path.realpath(original):
        return {"estado": "omitido", "motivo": "enlace_simbolico", "ruta": ruta}
    carpeta = os.path.realpath(original)
    if not os.path.isdir(carpeta) or not _segura(carpeta, tarea):
        return {"estado": "omitido", "motivo": "contenido_o_carpeta_vedada", "ruta": ruta}
    if cupos is None:
        return {"estado": "omitido", "motivo": "sin_cupos", "ruta": ruta}
    try:
        if not cupos.disponible("codex", cupos.costo_estimado("gpt-6.1-terra")):
            return {"estado": "omitido", "motivo": "sin_cupo", "ruta": ruta}
    except Exception:
        return {"estado": "omitido", "motivo": "sin_cupos", "ruta": ruta}
    escribir = bool(escribir)
    os.makedirs(base, mode=0o700, exist_ok=True)
    os.chmod(base, 0o700)
    bloqueo = os.open(os.path.join(base, clave + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(bloqueo, fcntl.LOCK_EX)
        previo = _leer(ruta)
        if previo and (previo.get("estado") in ("lanzado", "completado") or
                       previo.get("thread_id")):
            return {"ruta": ruta, **previo}
        if previo and previo.get("estado") in ("reservado", "en_curso") and _pid_vivo(previo.get("pid")):
            return {"estado": "en_curso", "motivo": "reservado", "ruta": ruta}
        entrada_r, entrada_w = os.pipe()
        aviso_r, aviso_w = os.pipe()
        try:
            _estado(ruta, estado="reservado", motivo="arrancando", pid=os.getpid())
            hijo = subprocess.Popen([sys.executable, os.path.realpath(__file__), "--worker", ruta,
                                     carpeta, "1" if escribir else "0", str(entrada_r), str(aviso_w)],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, pass_fds=(entrada_r, aviso_w),
                                    start_new_session=True, cwd="/")
            # El hook puede terminar inmediatamente. Si sigue vivo, recoge al hijo.
            threading.Thread(target=hijo.wait, daemon=True).start()
            if (_leer(ruta) or {}).get("estado") == "reservado":
                _estado(ruta, estado="reservado", motivo="arrancando", pid=hijo.pid)
            os.close(entrada_r)
            os.close(aviso_w)
            with os.fdopen(entrada_w, "wb") as destino:
                destino.write(tarea.encode("utf-8"))
            fcntl.flock(bloqueo, fcntl.LOCK_UN)
            listo, _, _ = select.select([aviso_r], [], [], 4)
            if listo:
                senal = os.read(aviso_r, 128).decode("ascii", "replace").strip()
                if senal.startswith("OK:"):
                    try:
                        thread_id = str(uuid.UUID(senal[3:]))
                        return {"estado": "lanzado", "motivo": "sesion_iniciada", "ruta": ruta,
                                "thread_id": thread_id}
                    except ValueError:
                        pass
            actual = _leer(ruta)
            if actual and actual.get("estado") == "error":
                return {"ruta": ruta, **actual}
            return {"estado": "en_curso", "motivo": "sin_confirmacion_aun", "ruta": ruta}
        except (OSError, ValueError):
            return _estado(ruta, estado="error", motivo="fallo_arranque")
        finally:
            for fd in (entrada_r, entrada_w, aviso_r, aviso_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
    finally:
        os.close(bloqueo)


def _worker(ruta, carpeta, escribir, entrada, aviso):
    try:
        with os.fdopen(entrada, "r", encoding="utf-8") as f:
            tarea = f.read(16001)
        if not _segura(carpeta, tarea):
            _estado(ruta, estado="error", motivo="contenido_o_carpeta_vedada")
            return
        # Una sola ejecución sobre un checkout, incluyendo tareas de análisis que lean
        # archivos mientras otro Codex escribe. flock duerme en el kernel sin sondeos.
        base = os.path.dirname(ruta)
        repo_id = hashlib.sha256(carpeta.encode("utf-8")).hexdigest()
        repo_lock = os.open(os.path.join(base, "repo-" + repo_id + ".lock"),
                            os.O_CREAT | os.O_RDWR, 0o600)
        _estado(ruta, estado="en_curso", motivo="esperando_checkout", pid=os.getpid())
        fcntl.flock(repo_lock, fcntl.LOCK_EX)
        destino = carpeta
        def iniciada(thread_id):
            _estado(ruta, estado="lanzado", motivo="sesion_iniciada", thread_id=thread_id,
                    **({"checkout": destino} if destino != carpeta else {}))
            with contextlib.suppress(OSError):
                os.write(aviso, ("OK:" + thread_id).encode("ascii"))
        try:
            # El permiso y el cupo pueden haber cambiado mientras esperaba el bloqueo.
            cupos = codex_delegar.cargar_cupos()
            if not _segura(carpeta, tarea) or not cupos or not cupos.disponible(
                    "codex", cupos.costo_estimado("gpt-6.1-terra")):
                _estado(ruta, estado="error", motivo="no_disponible_al_retomar")
                return
            if escribir and not _apta_escritura(carpeta):
                try:
                    import carpeta_relevo
                    candidato = carpeta_relevo.preparar(carpeta, os.path.basename(ruta).split('.')[0])
                    if candidato and os.path.abspath(candidato) == os.path.realpath(candidato) and \
                            _segura(os.path.realpath(candidato), tarea) and \
                            _apta_escritura(os.path.realpath(candidato)):
                        destino = os.path.realpath(candidato)
                    else:
                        escribir = False
                except Exception:
                    escribir = False
            reglas = ("\n\nTrabaja solo en esta carpeta. No proceses material confidencial, "
                      "adjuntos, archivos de credenciales ni directorios marcados .sin-codex. "
                      "Si los necesitas, detente y explica el motivo. ")
            reglas += ("Edita únicamente en la rama codex/ actual." if escribir else
                       "Estás en solo lectura. Si se pidieron cambios, indica la corrección pendiente.")
            resultado = codex_delegar.delegar_codex(tarea, destino, nivel="terra-medium",
                           escribir=escribir, on_thread_started=iniciada,
                           env_extra={"CUPOS_RELEVO_ACTIVO": "1"}, reglas_extra=reglas)
        finally:
            fcntl.flock(repo_lock, fcntl.LOCK_UN)
            os.close(repo_lock)
        tid = resultado.get("thread_id")
        if tid:
            _estado(ruta, estado="completado" if resultado.get("exito") else "error",
                    motivo="finalizado" if resultado.get("exito") else "fallo_codex",
                    thread_id=tid, segundos=resultado.get("segundos"), tokens=resultado.get("tokens"),
                    **({"checkout": destino} if destino != carpeta else {}))
            if os.environ.get("CUPOS_SIN_AVISOS") != "1" or os.environ.get("CUPOS_ABRIR_CODEX") == "1":
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run(["/usr/bin/open", "-g", "codex://threads/" + tid],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                                   check=False)
            if os.environ.get("CUPOS_SIN_AVISOS") != "1":
                cupos = codex_delegar.cargar_cupos()
                if cupos:
                    with contextlib.suppress(Exception):
                        cupos.avisar("Codex", "Sesión de relevo terminada" if resultado.get("exito")
                                     else "La sesión de relevo terminó con un error")
        else:
            _estado(ruta, estado="error", motivo="sin_sesion" if resultado.get("exito") else
                    "fallo_codex")
    except Exception:
        anterior = _leer(ruta) or {}
        _estado(ruta, estado="error", motivo="fallo_worker",
                **({"thread_id": anterior["thread_id"]} if anterior.get("thread_id") else {}))
    finally:
        os.close(aviso)


if __name__ == "__main__" and len(sys.argv) == 7 and sys.argv[1] == "--worker":
    _worker(sys.argv[2], sys.argv[3], sys.argv[4] == "1", int(sys.argv[5]), int(sys.argv[6]))
