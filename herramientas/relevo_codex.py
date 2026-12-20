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
    r"\b(?:ssh|scp|rsync|kubectl|docker\s+exec|"
    r"rm\s+-[a-z]*[rf]|drop\s+(?:table|database)|git\s+push)\b", re.I)
CONFIDENCIAL = re.compile(r"\b(?:n[oó]mina|c[eé]dula|expediente\s+de\s+cliente|confidencial)\b", re.I)
FINALES = ("completado", "error")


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
                rama.stdout.strip().startswith(("codex/", "claude/")))
    except (OSError, subprocess.TimeoutExpired):
        return False


def _segura(carpeta, tarea):
    if not isinstance(tarea, str) or not tarea.strip() or len(tarea) > 16000:
        return False
    if VEDADO.search(tarea) or VEDADO.search(carpeta) or CONFIDENCIAL.search(tarea):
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


def _base():
    cupos = codex_delegar.cargar_cupos()
    return os.path.join(cupos._dir_estado() if cupos else os.path.expanduser("~/.local/state/cupos"),
                        "sesiones-codex")


def _ruta_mapa(base, sesion):
    if not isinstance(sesion, str) or not sesion.strip():
        return None
    return os.path.join(base, "sesion-" + hashlib.sha256(sesion.encode("utf-8")).hexdigest() + ".json")


@contextlib.contextmanager
def _mapa(ruta):
    """Lee y guarda, bajo bloqueo, el hilo de Codex que corresponde a una sesión de Claude."""
    fd = os.open(ruta[:-5] + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        datos = _leer(ruta) or {}
        datos.setdefault("pendientes", [])
        yield datos
        datos.pop("ruta", None)
        _estado(ruta, estado="mapa", motivo="sesion", **{k: v for k, v in datos.items()
                                                         if k not in ("estado", "motivo", "actualizado")})
    finally:
        os.close(fd)


def lanzar(carpeta, tarea, clave, escribir=False, sesion=None):
    """Reserva una clave y confirma el hilo real de Codex antes de informar lanzado."""
    cupos = codex_delegar.cargar_cupos()
    base = _base()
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
    mapa = _ruta_mapa(base, sesion)
    bloqueo = os.open(os.path.join(base, clave + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(bloqueo, fcntl.LOCK_EX)
        previo = _leer(ruta)
        if previo and (previo.get("estado") in ("lanzado", "completado") or
                       previo.get("thread_id")):
            return {"ruta": ruta, **previo}
        if previo and previo.get("estado") in ("reservado", "en_curso") and _pid_vivo(previo.get("pid")):
            return {"estado": "en_curso", "motivo": "reservado", "ruta": ruta}
        # Este bloqueo pasa al trabajador y se suelta solo cuando ese proceso termina:
        # quien espere el resultado duerme en el kernel, sin revisar una y otra vez.
        hecho = os.open(ruta[:-5] + ".hecho.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(hecho, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(hecho)
            return {"estado": "en_curso", "motivo": "reservado", "ruta": ruta}
        if mapa:
            with _mapa(mapa) as datos:
                if clave not in datos["pendientes"]:
                    datos["pendientes"] = (datos["pendientes"] + [clave])[-20:]
        entrada_r, entrada_w = os.pipe()
        aviso_r, aviso_w = os.pipe()
        try:
            _estado(ruta, estado="reservado", motivo="arrancando", pid=os.getpid())
            hijo = subprocess.Popen([sys.executable, os.path.realpath(__file__), "--worker", ruta,
                                     carpeta, "1" if escribir else "0", str(entrada_r), str(aviso_w),
                                     mapa or "-", str(hecho)],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, pass_fds=(entrada_r, aviso_w, hecho),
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
            for fd in (entrada_r, entrada_w, aviso_r, aviso_w, hecho):
                try:
                    os.close(fd)
                except OSError:
                    pass
    finally:
        os.close(bloqueo)


def esperar(ruta, segundos):
    """Espera a que termine el trabajador (o a que se agote el tiempo) y devuelve su estado."""
    actual = _leer(ruta) or {}
    if actual.get("estado") in FINALES or not ruta:
        return actual
    try:
        fd = os.open(ruta[:-5] + ".hecho.lock", os.O_RDWR)
    except OSError:
        return actual
    hilo = threading.Thread(target=fcntl.flock, args=(fd, fcntl.LOCK_EX), daemon=True)
    hilo.start()
    hilo.join(max(0.0, float(segundos)))
    if not hilo.is_alive():
        os.close(fd)
    return _leer(ruta) or {}


def entregado(sesion, clave):
    """Marca un resultado como ya mostrado en Claude, para no repetirlo."""
    mapa = _ruta_mapa(_base(), sesion)
    if mapa and os.path.exists(mapa):
        with _mapa(mapa) as datos:
            datos["pendientes"] = [c for c in datos["pendientes"] if c != clave]


def pendientes(sesion):
    """Resultados terminados de esta sesión que Claude todavía no mostró; quedan entregados."""
    base = _base()
    mapa = _ruta_mapa(base, sesion)
    if not mapa or not os.path.exists(mapa):
        return []
    listos = []
    with _mapa(mapa) as datos:
        quedan = []
        for clave in datos["pendientes"]:
            estado = _leer(os.path.join(base, clave + ".json")) if CLAVE.fullmatch(str(clave)) else None
            if estado and estado.get("estado") in FINALES:
                listos.append({"clave": clave, **estado})
            elif estado:
                quedan.append(clave)
        datos["pendientes"] = quedan
    return listos


def _worker(ruta, carpeta, escribir, entrada, aviso, mapa=None):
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
        avisado = []

        def iniciada(thread_id):
            _estado(ruta, estado="lanzado", motivo="sesion_iniciada", thread_id=thread_id,
                    pid=os.getpid(), **({"checkout": destino} if destino != carpeta else {}))
            if not avisado:
                avisado.append(thread_id)
                with contextlib.suppress(OSError):
                    os.write(aviso, ("OK:" + thread_id).encode("ascii"))
        try:
            # El permiso y el cupo pueden haber cambiado mientras esperaba el bloqueo.
            cupos = codex_delegar.cargar_cupos()
            if not _segura(carpeta, tarea) or not cupos or not cupos.disponible(
                    "codex", cupos.costo_estimado("gpt-6.1-terra")):
                _estado(ruta, estado="error", motivo="no_disponible_al_retomar")
                return
            # La misma conversación de Claude sigue en el mismo hilo de Codex, que ya
            # tiene el contexto de los pedidos anteriores. Se lee después del bloqueo
            # del checkout para que dos pedidos seguidos no abran dos hilos.
            previo = {}
            if mapa:
                with _mapa(mapa) as datos:
                    previo = dict(datos)
            reanudar = previo.get("thread_id")
            anterior = previo.get("checkout")
            if anterior and anterior != carpeta and os.path.isdir(anterior) and \
                    os.path.realpath(anterior) == anterior and _segura(anterior, tarea):
                destino = anterior
            if escribir and not _apta_escritura(destino):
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
                      "Si los necesitas, detente y explica el motivo. Tu respuesta final se "
                      "muestra tal cual en la ventana de Claude: en español sencillo, breve, "
                      "con lo que hiciste y lo que falta. ")
            reglas += ("Edita únicamente en la rama actual de esta carpeta, sin subir nada." if escribir
                       else "Estás en solo lectura. Si se pidieron cambios, indica la corrección pendiente.")
            parametros = dict(nivel="terra-medium", escribir=escribir, on_thread_started=iniciada,
                              env_extra={"CUPOS_RELEVO_ACTIVO": "1"}, reglas_extra=reglas)
            resultado = codex_delegar.delegar_codex(tarea, destino, reanudar=reanudar, **parametros)
            if reanudar and not resultado.get("exito") and not resultado.get("respuesta"):
                # El hilo viejo puede estar abierto en la app de Codex o ya no existir.
                resultado = codex_delegar.delegar_codex(tarea, destino, **parametros)
        finally:
            fcntl.flock(repo_lock, fcntl.LOCK_UN)
            os.close(repo_lock)
        tid = resultado.get("thread_id")
        exito = bool(tid and resultado.get("exito"))
        _estado(ruta, estado="completado" if exito else "error",
                motivo="finalizado" if exito else ("fallo_codex" if tid else "sin_sesion"),
                **({"thread_id": tid} if tid else {}), segundos=resultado.get("segundos"), tokens=resultado.get("tokens"),
                respuesta=str(resultado.get("respuesta") or "")[:4000],
                archivos=list(resultado.get("archivos") or [])[:50],
                error=str(resultado.get("error") or "")[:500], escribio=bool(escribir),
                **({"checkout": destino} if destino != carpeta else {}))
        if tid and mapa:
            with _mapa(mapa) as datos:
                datos["thread_id"] = tid
                datos["checkout"] = destino
        if tid and os.environ.get("CUPOS_SIN_AVISOS") != "1":
            cupos = codex_delegar.cargar_cupos()
            if cupos:
                with contextlib.suppress(Exception):
                    cupos.avisar("Codex", "Relevo terminado: escribe en Claude para ver el resultado"
                                 if exito else "El relevo de Codex terminó con un error")
    except Exception:
        anterior = _leer(ruta) or {}
        _estado(ruta, estado="error", motivo="fallo_worker",
                **({"thread_id": anterior["thread_id"]} if anterior.get("thread_id") else {}))
    finally:
        os.close(aviso)


if __name__ == "__main__" and len(sys.argv) == 9 and sys.argv[1] == "--worker":
    # sys.argv[8] es el bloqueo heredado de «terminado»: basta con no cerrarlo;
    # el sistema lo suelta cuando este proceso sale, aunque sea por un fallo.
    _worker(sys.argv[2], sys.argv[3], sys.argv[4] == "1", int(sys.argv[5]), int(sys.argv[6]),
            None if sys.argv[7] == "-" else sys.argv[7])
