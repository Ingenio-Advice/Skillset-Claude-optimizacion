#!/usr/bin/env python3
"""Kit de cupos (E5): actualizar la copia, registrar los componentes E2–E4 y revisar todo.

  kit.py actualizar [--forzar]   refresca la copia desde origin/main con git fetch + git archive
                                 (no toca el checkout principal; respalda la copia anterior)
  kit.py instalar ver|aplicar|quitar [--codex] [--reiniciar-mcp]
                                 registra lo que el manifiesto marca como presente; lo llama
                                 instalar-cupos.sh después de la parte de E1
  kit.py doctor [--json]         solo lectura: una línea por punto (✓ ⚠ ✗) con qué hacer

La lista de archivos y componentes sale de herramientas/kit-manifiesto.json, no de este script.
Variables: KIT_DIR (copia; por defecto ~/.local/share/kit-cupos), KIT_REPO (checkout; por defecto
~/Developer/skills-optimizacion), KIT_REF (origin/main), KIT_SIN_FETCH=1, KIT_RESPALDOS,
CLAUDE_CONFIG_DIR, KIT_CLAUDE_JSON, KIT_LAUNCHAGENTS_DIR, KIT_SIN_LAUNCHCTL=1, KIT_CODEX_HOME,
KIT_OLLAMA_URL, CUPOS_DIR, CUPOS_CODEX_BIN.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

AQUI = os.path.dirname(os.path.realpath(__file__))
MANIFIESTO = "herramientas/kit-manifiesto.json"
ESTADO = "kit-instalacion.json"
GUARDAR_RESPALDOS = 3
OK, AV, MAL = "✓", "⚠", "✗"


# ── rutas ─────────────────────────────────────────────────────────────────────
def _exp(ruta):
    return os.path.abspath(os.path.expanduser(ruta))


def _kit():
    return _exp(os.environ.get("KIT_DIR") or "~/.local/share/kit-cupos")


def _repo():
    return _exp(os.environ.get("KIT_REPO") or "~/Developer/skills-optimizacion")


def _ref():
    return os.environ.get("KIT_REF") or "origin/main"


def _respaldos():
    return _exp(os.environ.get("KIT_RESPALDOS") or _kit() + ".respaldos")


def _claude_dir():
    return _exp(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")


def _claude_json():
    if os.environ.get("KIT_CLAUDE_JSON"):
        return _exp(os.environ["KIT_CLAUDE_JSON"])
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        return os.path.join(_claude_dir(), ".claude.json")
    return _exp("~/.claude.json")


def _codex_home():
    return _exp(os.environ.get("KIT_CODEX_HOME") or "~/.codex")


def _cupos_dir():
    return _exp(os.environ.get("CUPOS_DIR") or "~/.local/state/cupos")


def _launchagents():
    return _exp(os.environ.get("KIT_LAUNCHAGENTS_DIR") or "~/Library/LaunchAgents")


def _sin_launchctl():
    return os.environ.get("KIT_SIN_LAUNCHCTL", "0") == "1"


def _python():
    return shutil.which("python3") or sys.executable


def _sustituir(texto, kit):
    return (texto.replace("{KIT}", kit).replace("{CLAUDE}", _claude_dir())
            .replace("{CODEX_HOME}", _codex_home()).replace("{PYTHON}", _python()))


# ── utilidades ────────────────────────────────────────────────────────────────
def _correr(cmd, timeout=20, **kw):
    """subprocess.run que nunca lanza: devuelve (código, salida+error)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except FileNotFoundError:
        return 127, "no existe: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "tardó más de %d s" % timeout
    except OSError as e:
        return 126, str(e)


def _git(*args, timeout=60):
    return _correr(["git", "-C", _repo(), *args], timeout=timeout)


def _leer_json(ruta):
    with open(ruta, encoding="utf-8") as fh:
        return json.load(fh)


def _escribir_json(ruta, datos, indent=2):
    """Escritura atómica que conserva los permisos del archivo."""
    carpeta = os.path.dirname(ruta)
    os.makedirs(carpeta, exist_ok=True)
    permisos = os.stat(ruta).st_mode & 0o777 if os.path.exists(ruta) else 0o600
    fd, tmp = tempfile.mkstemp(dir=carpeta, prefix="." + os.path.basename(ruta) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(datos, fh, ensure_ascii=False, indent=indent)
            fh.write("\n")
        os.chmod(tmp, permisos)
        os.replace(tmp, ruta)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _editar_json(ruta, cambiar):
    """Relee justo antes de escribir, respalda (.bak-cupos-<fecha>) y escribe de forma atómica."""
    datos = _leer_json(ruta) if os.path.exists(ruta) else {}
    cambiar(datos)
    respaldo = None
    if os.path.exists(ruta):
        respaldo = "%s.bak-cupos-%s" % (ruta, time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(ruta, respaldo)
    _escribir_json(ruta, datos)
    return respaldo


def _version(kit):
    try:
        with open(os.path.join(kit, "VERSION")) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _misma(a, b):
    a, b = (a or "").strip(), (b or "").strip()
    return len(a) >= 7 and len(b) >= 7 and (a.startswith(b) or b.startswith(a))


def _hace(segundos):
    s = int(max(0, segundos))
    if s < 90:
        return "%d s" % s
    if s < 5400:
        return "%d min" % (s // 60)
    if s < 172800:
        return "%d h" % (s // 3600)
    return "%d días" % (s // 86400)


def _sha(ruta):
    try:
        with open(ruta, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


# ── manifiesto ────────────────────────────────────────────────────────────────
def leer_manifiesto(kit=None):
    """El de la copia; si no hay, el que acompaña a este script."""
    for base in ([kit] if kit else []) + [os.path.dirname(AQUI)]:
        ruta = os.path.join(base, MANIFIESTO)
        if os.path.exists(ruta):
            return _leer_json(ruta)
    raise SystemExit("No encuentro %s" % MANIFIESTO)


def presente(kit, comp):
    """El componente está en la copia si existen sus marcas (y contienen su texto)."""
    marcas = comp.get("marca") or []
    for m in marcas:
        ruta = os.path.join(kit, m["archivo"])
        if not os.path.isfile(ruta):
            return False
        if m.get("contiene"):
            try:
                with open(ruta, encoding="utf-8", errors="replace") as fh:
                    if m["contiene"] not in fh.read():
                        return False
            except OSError:
                return False
    return bool(marcas)


def _parado_en(carpeta):
    try:
        aqui, base = os.path.realpath(os.getcwd()), os.path.realpath(carpeta)
    except OSError:
        return False
    return aqui == base or aqui.startswith(base + os.sep)


# ── actualizar ────────────────────────────────────────────────────────────────
def actualizar(forzar=False):
    kit, ref = _kit(), _ref()
    remoto, _, rama = ref.partition("/")
    if not os.path.isdir(os.path.join(_repo(), ".git")) and _git("rev-parse", "--git-dir")[0]:
        print("✗ %s no es un repo git (fija KIT_REPO)." % _repo())
        return 1
    if os.environ.get("KIT_SIN_FETCH") != "1":
        cod, sal = _git("fetch", "-q", remoto, rama, timeout=120)  # solo mueve refs remotas
        if cod:
            print("⚠ git fetch falló (%s); sigo con el %s que ya hay." % (sal.strip()[:120], ref))
    cod, sal = _git("rev-parse", "--verify", ref + "^{commit}")
    if cod:
        print("✗ No encuentro %s en %s." % (ref, _repo()))
        return 1
    commit = sal.strip()
    previa = _version(kit)
    if os.path.isdir(kit) and _misma(previa, commit) and not forzar:
        print("Kit al día (%s): no hay nada que hacer." % commit[:7])
        return 0

    cod, texto = _git("show", "%s:%s" % (commit, MANIFIESTO))
    if cod == 0:
        man = json.loads(texto)
    else:
        man = leer_manifiesto()
        print("⚠ %s aún no tiene %s; uso el de %s." % (ref, MANIFIESTO, os.path.dirname(AQUI)))
    rutas, faltan = [], []
    for r in man["archivos"]:
        r = r.rstrip("/")
        (rutas if _git("ls-tree", "--name-only", commit, "--", r)[1].strip() else faltan).append(r)
    if not rutas:
        print("✗ Ninguna ruta del manifiesto existe en %s." % ref)
        return 1

    padre = os.path.dirname(kit)
    os.makedirs(padre, exist_ok=True)
    nuevo = tempfile.mkdtemp(dir=padre, prefix="." + os.path.basename(kit) + ".nuevo-")
    respaldo = None
    parado_en_kit = _parado_en(kit)
    try:
        arch = subprocess.run(["git", "-C", _repo(), "archive", "--format=tar", commit, "--", *rutas],
                              capture_output=True, timeout=120)
        if arch.returncode:
            raise RuntimeError("git archive: " + arch.stderr.decode(errors="replace")[:200])
        tar = subprocess.run(["tar", "-x", "-C", nuevo], input=arch.stdout, capture_output=True, timeout=120)
        if tar.returncode:
            raise RuntimeError("tar: " + tar.stderr.decode(errors="replace")[:200])
        with open(os.path.join(nuevo, "VERSION"), "w") as fh:
            fh.write(commit + "\n")
        os.chmod(nuevo, 0o755)
        if os.path.exists(kit):
            os.makedirs(_respaldos(), exist_ok=True)
            respaldo = os.path.join(_respaldos(), "%s-%s" % (time.strftime("%Y%m%d-%H%M%S"),
                                                             (previa or "sin-version")[:7]))
            shutil.move(kit, respaldo)
        try:
            os.rename(nuevo, kit)
        except OSError:
            if respaldo:
                shutil.move(respaldo, kit)  # deja la copia como estaba
            raise
    except BaseException:
        shutil.rmtree(nuevo, ignore_errors=True)
        raise
    _podar_respaldos()

    print("Kit actualizado: %s → %s en %s" % ((previa or "nada")[:7], commit[:7], kit))
    if respaldo:
        print("   copia anterior en %s" % respaldo)
    if faltan:
        print("   aún no están en %s: %s" % (ref, ", ".join(faltan)))
    for c in man.get("componentes", []):
        print("   %s %s %s" % (OK if presente(kit, c) else "·", c["etapa"], c["nombre"]
                               + ("" if presente(kit, c) else ": pendiente")))
    script = os.path.join("skills", "llm-local", "scripts", "servidor_mcp.py")
    if respaldo and _sha(os.path.join(respaldo, script)) != _sha(os.path.join(kit, script)):
        print("   cambió el MCP local: toma efecto en sesiones nuevas (en las abiertas, /mcp → reconectar).")
    # Ruta completa: una relativa se resolvería dentro del respaldo si la terminal estaba en el kit.
    print("   Siguiente: %s (vista previa) y, si está bien, --aplicar."
          % shlex.quote(os.path.join(kit, "herramientas", "instalar-cupos.sh")))
    if respaldo and parado_en_kit:
        print("   %s esta terminal quedó en la copia anterior; vuelve al kit: cd %s" % (AV, shlex.quote(kit)))
    return 0


def _podar_respaldos():
    carpeta = _respaldos()
    if not os.path.isdir(carpeta):
        return
    viejos = sorted(d for d in os.listdir(carpeta) if os.path.isdir(os.path.join(carpeta, d)))
    for d in viejos[:-GUARDAR_RESPALDOS]:
        shutil.rmtree(os.path.join(carpeta, d), ignore_errors=True)


# ── instalar (componentes E2–E4) ──────────────────────────────────────────────
def _cargar_estado():
    ruta = os.path.join(_cupos_dir(), ESTADO)
    try:
        return _leer_json(ruta)
    except (OSError, ValueError):
        return {}


def _guardar_estado(est):
    ruta = os.path.join(_cupos_dir(), ESTADO)
    if est:
        _escribir_json(ruta, est, indent=1)
    elif os.path.exists(ruta):
        os.unlink(ruta)


def _mcp_script(entrada, nombre_script):
    """Posición del argumento que es el script del servidor (por su nombre de archivo)."""
    for i, a in enumerate((entrada or {}).get("args") or []):
        if isinstance(a, str) and os.path.basename(a) == nombre_script:
            return i
    return None


def _mcp_apunta(entrada, script):
    i = _mcp_script(entrada, os.path.basename(script))
    return i is not None and _exp(entrada["args"][i]) == _exp(script)


def _procesos_con(texto):
    cod, sal = _correr(["ps", "-axo", "pid=,command="])
    pids = []
    for linea in sal.splitlines() if cod == 0 else []:
        pid, _, cmd = linea.strip().partition(" ")
        if texto in cmd and pid.isdigit() and int(pid) != os.getpid():
            pids.append(int(pid))
    return pids


def _reg_mcp(comp, reg, modo, kit, est, opc):
    ruta, nombre = _claude_json(), reg["servidor"]
    script = os.path.join(kit, reg["script"])
    clave = "mcp_claude:" + nombre
    datos = _leer_json(ruta) if os.path.exists(ruta) else {}
    actual = (datos.get("mcpServers") or {}).get(nombre)
    if modo == "quitar":
        if clave not in est:
            print("   nada que deshacer")
        elif not _mcp_apunta(actual, script):
            print("   mcpServers.%s ya no apunta al kit; no lo toco" % nombre)
            est.pop(clave)
        else:
            anterior = est.pop(clave).get("anterior")

            def restaurar(d):
                srv = d.setdefault("mcpServers", {})
                if anterior is None:
                    srv.pop(nombre, None)
                else:
                    srv[nombre] = anterior
            _editar_json(ruta, restaurar)
            print("   mcpServers.%s restaurado en %s (respaldo .bak-cupos-*)" % (nombre, ruta))
        return 0
    if _mcp_apunta(actual, script):
        print("   ya registrado: mcpServers.%s → %s" % (nombre, script))
        return 0
    if actual is None:
        nuevo = {"type": "stdio", "command": "python3", "args": [script], "env": {}}
    else:
        i = _mcp_script(actual, os.path.basename(script))
        if i is None:
            print("   %s: mcpServers.%s no corre %s; no lo toco" % (ruta, nombre, os.path.basename(script)))
            return 1
        nuevo = json.loads(json.dumps(actual))
        nuevo["args"][i] = script
    if modo == "ver":
        print("   %s → mcpServers.%s" % (ruta, nombre))
        print("     hoy:      %s" % (" ".join((actual or {}).get("args") or []) or "(no existe)"))
        print("     quedaría: %s (el env se conserva)" % " ".join(nuevo["args"]))
        print("     Codex ([mcp_servers.%s] de ~/.codex/config.toml) no se toca." % nombre)
        return 0
    if clave not in est:
        est[clave] = {"archivo": ruta, "anterior": actual}
    viejo = (actual or {}).get("args", [None])[_mcp_script(actual, os.path.basename(script)) or 0] \
        if actual else None

    def poner(d):
        d.setdefault("mcpServers", {})[nombre] = nuevo
    respaldo = _editar_json(ruta, poner)
    print("   registrado: mcpServers.%s → %s%s" % (nombre, script, " (respaldo %s)" % respaldo if respaldo else ""))
    if opc.get("reiniciar_mcp"):
        pids = _procesos_con(viejo) if viejo else []
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        print("   MCP reiniciado: %d proceso(s) del servidor viejo detenidos; en las sesiones abiertas, "
              "/mcp → reconectar." % len(pids))
    else:
        print("   toma efecto en sesiones nuevas (en las abiertas: /mcp → reconectar, o --reiniciar-mcp)")
    return 0


def _reg_enlace(comp, reg, modo, kit, est, opc):
    enlace = _exp(_sustituir(reg["enlace"], kit))
    destino = os.path.join(kit, reg["destino"])
    clave = "enlace:" + enlace
    es_enlace = os.path.islink(enlace)
    hoy = os.readlink(enlace) if es_enlace else ("carpeta real" if os.path.exists(enlace) else None)
    apunta = es_enlace and os.path.realpath(enlace) == os.path.realpath(destino)
    if modo == "quitar":
        if clave not in est:
            print("   nada que deshacer")
            return 0
        anterior = est.pop(clave).get("anterior")
        if not apunta:
            print("   %s ya no apunta al kit; no lo toco" % enlace)
        elif anterior:
            tmp = enlace + ".tmp-cupos"
            os.symlink(anterior, tmp)
            os.replace(tmp, enlace)
            print("   %s → %s (restaurado)" % (enlace, anterior))
        else:
            os.unlink(enlace)
            print("   %s quitado" % enlace)
        return 0
    if apunta:
        print("   ya enlazado: %s → %s" % (enlace, destino))
        return 0
    if os.path.exists(enlace) and not es_enlace:
        print("   %s es una carpeta real; no la reemplazo" % enlace)
        return 1
    if modo == "ver":
        print("   %s\n     hoy:      %s\n     quedaría: %s" % (enlace, hoy or "(no existe)", destino))
        return 0
    if clave not in est:
        est[clave] = {"anterior": hoy}
    os.makedirs(os.path.dirname(enlace), exist_ok=True)
    tmp = enlace + ".tmp-cupos"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(destino, tmp)
    os.replace(tmp, enlace)
    print("   enlazado: %s → %s (antes: %s)" % (enlace, destino, hoy or "no existía"))
    return 0


def _reg_comando(comp, reg, modo, kit, est, opc):
    clave = "comando:" + comp["id"]
    toca = reg.get("toca_codex")
    if toca and modo != "ver" and not opc.get("codex"):
        print("   omitido: toca %s; repite con --%s --codex" % (_codex_home(), modo))
        return 0
    orden = reg.get(modo if modo != "ver" else "aplicar")
    if modo == "ver":
        print("   correría: %s%s" % (" ".join(_sustituir(a, kit) for a in orden or []),
                                    " (toca ~/.codex: exige --aplicar --codex)" if toca else ""))
        return 0
    if modo == "quitar" and (clave not in est or not orden):
        est.pop(clave, None)
        print("   nada que deshacer" if not orden else "   no se había aplicado")
        return 0
    cod, sal = _correr([_sustituir(a, kit) for a in orden], timeout=120, env=_env_comando(kit))
    print("   %s (código %d)%s" % (" ".join(orden[1:2]) or orden[0], cod,
                                 (": " + sal.strip().splitlines()[-1]) if sal.strip() else ""))
    if cod == 0:
        if modo == "aplicar":
            est[clave] = {"aplicado": int(time.time())}
        else:
            est.pop(clave, None)
    return 1 if cod else 0


def _env_comando(kit):
    """Los comandos de E4 reciben las mismas rutas que el kit (CODEX_HOME, KIT_DIR, CLAUDE_CONFIG_DIR)."""
    return dict(os.environ, CODEX_HOME=_codex_home(), KIT_DIR=kit, CLAUDE_CONFIG_DIR=_claude_dir())


REGISTRADORES = {"mcp_claude": _reg_mcp, "enlace": _reg_enlace, "comando": _reg_comando}


def instalar(modo, codex=False, reiniciar_mcp=False):
    kit = _kit()
    if not os.path.isdir(kit):
        print("✗ No hay copia del kit en %s: corre kit.py actualizar." % kit)
        return 1
    man = leer_manifiesto(kit)
    est = _cargar_estado()
    opc = {"codex": codex, "reiniciar_mcp": reiniciar_mcp}
    fallos = 0
    for c in man.get("componentes", []):
        reg = c.get("registro") or {}
        fn = REGISTRADORES.get(reg.get("tipo"))
        if not fn:
            continue  # statusline y launchagent los hace instalar-cupos.sh; «ninguno» no se registra
        print("→ %s %s" % (c["etapa"], c["nombre"]))
        if modo != "quitar" and not presente(kit, c):
            print("   pendiente: aún no está en la copia (llega con kit.py actualizar cuando esté en main)")
            continue
        try:
            fallos += fn(c, reg, modo, kit, est, opc)
        except (OSError, ValueError) as e:
            print("   ✗ %s" % e)
            fallos += 1
    if modo != "ver":
        _guardar_estado(est)
    return 1 if fallos else 0


# ── doctor (solo lectura) ─────────────────────────────────────────────────────
def doctor(como_json=False):
    filas = []

    def fila(sim, punto, detalle, hacer=""):
        filas.append({"estado": sim, "punto": punto, "detalle": detalle, "hacer": hacer})

    kit = _kit()
    version = _version(kit)
    if not os.path.isdir(kit):
        fila(MAL, "Copia del kit", "no existe %s" % kit, "kit.py actualizar")
    elif not version:
        fila(AV, "Copia del kit", "%s sin VERSION" % kit, "kit.py actualizar --forzar")
    else:
        fila(OK, "Copia del kit", "%s (%s)" % (kit, version[:7]))
    _doctor_al_dia(fila, version)
    try:
        man = leer_manifiesto(kit if os.path.isdir(kit) else None)
    except SystemExit:
        man = {"componentes": []}
    for c in man.get("componentes", []):
        _doctor_componente(fila, kit, c)
    _doctor_copias_viejas(fila, kit)
    _doctor_escalera(fila, kit)
    _doctor_barra_viva(fila)
    inter_ok = _doctor_interruptor(fila)
    _doctor_codex(fila, kit, inter_ok)
    _doctor_ollama(fila)

    if como_json:
        print(json.dumps(filas, ensure_ascii=False, indent=1))
    else:
        for f in filas:
            print("%s %s: %s%s" % (f["estado"], f["punto"], f["detalle"], " → " + f["hacer"] if f["hacer"] else ""))
        n = {s: sum(f["estado"] == s for f in filas) for s in (OK, AV, MAL)}
        print("— %d bien, %d avisos, %d fallas" % (n[OK], n[AV], n[MAL]))
    return 1 if any(f["estado"] == MAL for f in filas) else 0


def _doctor_al_dia(fila, version):
    if not version:
        return
    remoto, _, rama = _ref().partition("/")
    cod, sal = _git("ls-remote", remoto, "refs/heads/" + rama, timeout=15)
    fuente = "GitHub"
    if cod or not sal.strip():
        cod, sal = _git("rev-parse", "--verify", _ref() + "^{commit}")
        fuente = "%s local (sin red)" % _ref()
    if cod or not sal.strip():
        fila(AV, "Kit al día", "no pude leer %s en %s" % (_ref(), _repo()), "fija KIT_REPO")
        return
    main = sal.split()[0]
    if _misma(version, main):
        fila(OK, "Kit al día", "igual a %s (%s)" % (_ref(), fuente))
    else:
        fila(AV, "Kit al día", "copia %s, %s va en %s (%s)" % (version[:7], _ref(), main[:7], fuente),
             "kit.py actualizar")


def _doctor_componente(fila, kit, c):
    punto = "%s %s" % (c["etapa"], c["nombre"])
    if not presente(kit, c):
        fila(AV, punto, "pendiente: aún no está en la copia", "llega con kit.py actualizar cuando se fusione")
        return
    reg = c.get("registro") or {}
    tipo = reg.get("tipo")
    if tipo == "statusline":
        barra = os.path.join(kit, reg["comando"])
        ruta = os.path.join(_claude_dir(), "settings.json")
        try:
            sl = (_leer_json(ruta) if os.path.exists(ruta) else {}).get("statusLine") or {}
        except (OSError, ValueError) as e:
            fila(MAL, punto, "%s ilegible (%s)" % (ruta, e), "revisa el JSON a mano")
            return
        if sl.get("command") == barra:
            fila(OK, punto, "registrada en %s" % ruta)
        elif sl:
            fila(AV, punto, "settings.json tiene otra statusLine (%s)" % sl.get("command"),
                 "quítala a mano si quieres la de cupos")
        else:
            fila(MAL, punto, "no está en %s" % ruta, "instalar-cupos.sh --aplicar")
    elif tipo == "launchagent":
        _doctor_launchd(fila, punto, reg["etiqueta"])
    elif tipo == "mcp_claude":
        ruta, script = _claude_json(), os.path.join(kit, reg["script"])
        try:
            actual = (_leer_json(ruta).get("mcpServers") or {}).get(reg["servidor"]) if os.path.exists(ruta) else None
        except (OSError, ValueError):
            actual = None
        if _mcp_apunta(actual, script):
            fila(OK, punto, "Claude usa %s" % script)
        else:
            i = _mcp_script(actual, os.path.basename(script))
            hoy = actual["args"][i] if i is not None else "(sin registrar)"
            fila(AV, punto, "Claude usa %s, sin codex_delegar fijo a main" % hoy, "instalar-cupos.sh --aplicar")
        _doctor_codex_mcp(fila, reg["servidor"])
    elif tipo == "enlace":
        enlace, destino = _exp(_sustituir(reg["enlace"], kit)), os.path.join(kit, reg["destino"])
        if os.path.islink(enlace) and os.path.realpath(enlace) == os.path.realpath(destino):
            fila(OK, punto, "%s → copia del kit" % enlace)
        else:
            hoy = os.readlink(enlace) if os.path.islink(enlace) else ("carpeta" if os.path.exists(enlace) else "no existe")
            fila(AV, punto, "%s → %s" % (enlace, hoy), "instalar-cupos.sh --aplicar")
    elif tipo == "comando":
        orden = reg.get("chequear")
        if not orden:
            fila(OK, punto, "presente")
            return
        cod, sal = _correr([_sustituir(a, kit) for a in orden], timeout=30, env=_env_comando(kit))
        ult = sal.strip().splitlines()[-1] if sal.strip() else ""
        if cod == 0:
            fila(OK, punto, ult or "sincronizado")
        elif cod == 1:
            fila(AV, punto, ult or "no sincronizado",
                 "instalar-cupos.sh --aplicar --codex" if reg.get("toca_codex") else "instalar-cupos.sh --aplicar")
        else:  # 2 = marcadores ambiguos u otro error; 124/127 = no corrió
            fila(MAL, punto, ult or "error (código %d)" % cod, "revisa a mano; --aplicar no lo arregla")
    elif reg.get("compila"):
        # Solo compila en memoria (sin ejecutarlo ni escribir __pycache__): correrlo gastaría cupo de Codex.
        ruta = os.path.join(kit, reg["compila"])
        try:
            with open(ruta, encoding="utf-8") as fh:
                compile(fh.read(), ruta, "exec")
            fila(OK, punto, "presente y compila (se corre a mano: python3 %s)" % reg["compila"])
        except (OSError, SyntaxError, ValueError) as e:
            fila(MAL, punto, "no compila: %s" % e, "kit.py actualizar --forzar o revisa el PR de E4")
    else:
        fila(OK, punto, "presente")


def _doctor_launchd(fila, punto, etiqueta):
    plist = os.path.join(_launchagents(), etiqueta + ".plist")
    if not os.path.exists(plist):
        fila(MAL, punto, "falta %s" % plist, "instalar-cupos.sh --aplicar")
        return
    if _sin_launchctl():
        fila(OK, punto, "plist en %s (launchctl no consultado)" % plist)
        return
    cod, sal = _correr(["launchctl", "print", "gui/%d/%s" % (os.getuid(), etiqueta)])
    if cod:
        fila(MAL, punto, "el plist existe pero launchd no lo tiene cargado",
             "launchctl bootstrap gui/%d %s" % (os.getuid(), plist))
        return
    m = re.search(r"last exit code = ([^\n]+)", sal)
    salida = m.group(1).strip() if m else "?"
    if salida == "0" or "never exited" in salida:
        fila(OK, punto, "cargado en launchd, última salida %s" % salida)
    else:
        fila(MAL, punto, "cargado, pero la última salida fue %s" % salida,
             "mira /tmp/vigilante-cupos.launchd.log")


def _doctor_codex_mcp(fila, servidor):
    ruta = os.path.join(_codex_home(), "config.toml")
    try:
        with open(ruta, encoding="utf-8") as fh:
            texto = fh.read()
    except OSError:
        return
    m = re.search(r"^\[mcp_servers\.%s\]\s*$(.*?)(?=^\[|\Z)" % re.escape(servidor), texto, re.M | re.S)
    if not m:
        return
    rutas = re.findall(r"""["']([^"']*servidor_mcp\.py)["']""", m.group(1))
    if rutas and all(os.path.exists(r) for r in rutas):
        fila(OK, "Codex MCP %s" % servidor, "usa %s (no se toca)" % rutas[0])
    elif rutas:
        fila(AV, "Codex MCP %s" % servidor, "apunta a %s, que no existe" % rutas[0],
             "corrígelo a mano en %s (este kit no lo toca)" % ruta)


def _doctor_copias_viejas(fila, kit):
    """Hooks que apuntan a un respaldo del kit: correrían dos veces, y con código viejo."""
    try:
        hooks = _leer_json(os.path.join(_claude_dir(), "settings.json")).get("hooks") or {}
        comandos = [str(h.get("command") or "") for grupos in hooks.values()
                    for g in grupos for h in g.get("hooks") or []]
    except (OSError, ValueError, AttributeError, TypeError):
        return
    casa = os.path.expanduser("~")
    carpetas = {_respaldos() + os.sep, os.path.realpath(_respaldos()) + os.sep}
    n = sum(any(c in cmd.replace("${HOME}", casa).replace("$HOME", casa).replace("~/", casa + "/")
                for c in carpetas) for cmd in comandos)
    if n:
        fila(MAL, "Hooks duplicados", "%d apuntan a una copia vieja del kit" % n,
             "python3 %s --aplicar" % shlex.quote(os.path.join(kit, "herramientas", "instalar_relevo.py")))


def _doctor_escalera(fila, kit):
    """Modo del control de la escalera y repositorio de trabajo atrasado frente al kit."""
    try:
        modo = _leer_json(os.path.join(_cupos_dir(), "escalera.json")).get("modo")
    except (OSError, ValueError, AttributeError):
        modo = None
    exige = "python3 %s modo exigir" % shlex.quote(os.path.join(kit, "herramientas", "escalera.py"))
    if modo == "exigir":
        fila(OK, "Escalera obligatoria", "exigir: sin boleta local no se abre un agente de Claude")
    else:
        fila(AV, "Escalera obligatoria", "observar: anota los saltos, pero no los bloquea", exige)
    apagados = [n for n in ("cupos-agente", "escalera-agentes", "escalera-guardia")
                if os.path.exists(os.path.join(_claude_dir(), "apagar-hooks", n))]
    if apagados:
        fila(MAL, "Escalera apagada", "hay archivo de apagado: %s" % ", ".join(apagados),
             "bórralo de %s" % os.path.join(_claude_dir(), "apagar-hooks"))
    # El 25-dic-2026 un lanzador usó este repositorio, 21 cambios atrás, y Codex corrió sin topes.
    repo = _repo()
    viejos = []
    for rel in ("herramientas/codex_delegar.py", "herramientas/cupos.py", "skills/agentes/scripts/agentes.py"):
        try:
            with open(os.path.join(repo, rel), "rb") as a, open(os.path.join(kit, rel), "rb") as b:
                if a.read() != b.read():
                    viejos.append(os.path.basename(rel))
        except OSError:
            continue
    if viejos:
        fila(AV, "Repositorio distinto del kit", "%s: %s" % (repo, ", ".join(viejos)),
             "ponlo al día con main; nada debe ejecutarse desde ahí")


def _doctor_barra_viva(fila):
    ruta = os.path.join(_cupos_dir(), "claude.json")
    punto = "Barra ejecutándose"
    if not os.path.exists(ruta):
        fila(AV, punto, "nunca escribió %s: Claude Desktop no corre la statusLine o no le pasa rate_limits. "
                        "El cupo de Claude queda «desconocido»: nada se apaga, pero no se mide" % ruta,
             "abre `claude` en la terminal una vez para comprobar que la barra mide")
        return
    try:
        escrito = float(_leer_json(ruta).get("escrito") or 0)
    except (OSError, ValueError, AttributeError):
        fila(AV, punto, "%s ilegible" % ruta, "se rehace solo en la próxima lectura de la barra")
        return
    edad = time.time() - escrito
    if edad <= 900:
        fila(OK, punto, "leyó el cupo de Claude hace %s" % _hace(edad))
    else:
        fila(AV, punto, "última lectura hace %s; el cupo de Claude se toma como «desconocido»" % _hace(edad),
             "normal si no hay sesión abierta; si la hay, Desktop no corre la barra")


def _doctor_interruptor(fila):
    carpeta, ok = _cupos_dir(), True
    ruta = os.path.join(carpeta, "interruptor.json")
    if os.path.exists(ruta):
        try:
            datos = _leer_json(ruta)
            if not isinstance(datos, dict):
                raise ValueError("no es un objeto")
            fila(OK, "Interruptor", "legible (%s)" % ruta)
        except (OSError, ValueError) as e:
            ok = False
            fila(MAL, "Interruptor", "%s ilegible: %s" % (ruta, e),
                 "bórralo o corrígelo; cupos.py lo apartará como .roto y tomará todo como encendido")
    else:
        fila(OK, "Interruptor", "sin archivo todavía (todo encendido)")
    rotos = sorted(f for f in (os.listdir(carpeta) if os.path.isdir(carpeta) else []) if f.endswith(".roto"))
    if rotos:
        fila(AV, "Archivos .roto", ", ".join(rotos), "revísalos y bórralos de %s" % carpeta)
    return ok


def _doctor_codex(fila, kit, inter_ok):
    binario = os.environ.get("CUPOS_CODEX_BIN") or shutil.which("codex")
    if not binario or not os.path.exists(binario):
        fila(MAL, "Codex CLI", "no está en el PATH", "instala Codex CLI (npm i -g @openai/codex) e inicia sesión")
        return
    cod, sal = _correr([binario, "--version"], timeout=15)
    fila(OK if cod == 0 else AV, "Codex CLI", "%s (%s)" % (binario, sal.strip().splitlines()[0] if sal.strip() else "?"),
         "" if cod == 0 else "reinstala Codex CLI")
    cod, sal = _correr([binario, "login", "status"], timeout=20)
    texto = re.sub(r"\S+@\S+", "<correo>", sal.strip().splitlines()[0] if sal.strip() else "")
    if cod == 0:
        fila(OK, "Codex sesión", texto or "iniciada")
    else:
        fila(MAL, "Codex sesión", texto or "sin sesión", "codex login")
    cupos = os.path.join(kit, "herramientas", "cupos.py")
    if not inter_ok:
        fila(AV, "Cupo Codex", "no lo leo: el interruptor está roto y cupos.py lo apartaría",
             "arregla el interruptor y vuelve a correr el doctor")
        return
    if not os.path.exists(cupos):
        fila(AV, "Cupo Codex", "falta %s" % cupos, "kit.py actualizar")
        return
    cod, sal = _correr([_python(), cupos, "estado", "--json"], timeout=30)
    try:
        lec = json.loads(sal)["proveedores"]["codex"]["lectura"]
    except (ValueError, KeyError, TypeError):
        fila(AV, "Cupo Codex", "cupos.py estado falló (código %d)" % cod, "corre cupos.py estado a mano")
        return
    if lec.get("conocido"):
        partes = ["%s %d %%" % (n, round(float(v.get("usado", 0)))) for n, v in (lec.get("ventanas") or {}).items()]
        fila(OK, "Cupo Codex", "%s (%s)" % (", ".join(partes) or "sin ventanas", lec.get("fuente", "?")))
    else:
        fila(AV, "Cupo Codex", "desconocido: %s" % lec.get("motivo", "?"),
             "usa Codex una vez para que deje una sesión con rate_limits")


def _doctor_ollama(fila):
    url = (os.environ.get("KIT_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
    try:
        with urllib.request.urlopen(url + "/api/tags", timeout=3) as r:
            modelos = [m.get("name", "") for m in json.load(r).get("models", [])]
    except Exception:
        fila(MAL, "Ollama", "no responde en %s" % url, "abre Ollama (o `ollama serve`)")
        return
    nemo = [m for m in modelos if "nemotron" in m.lower()]
    if nemo:
        fila(OK, "Ollama y Nemotron", "%s (%d modelos)" % (", ".join(nemo[:3]), len(modelos)))
    else:
        fila(AV, "Ollama y Nemotron", "Ollama responde pero no tiene Nemotron", "ollama pull nemotron-3.5-bolt:e4b")


# ── CLI ───────────────────────────────────────────────────────────────────────
def main(argv=None):
    ap = argparse.ArgumentParser(description="Kit de cupos: actualizar, instalar y doctor.")
    sub = ap.add_subparsers(dest="orden", required=True)
    pa = sub.add_parser("actualizar", help="refresca la copia desde origin/main")
    pa.add_argument("--forzar", action="store_true", help="rehace la copia aunque esté al día")
    pi = sub.add_parser("instalar", help="registra los componentes E2–E4")
    pi.add_argument("modo", choices=("ver", "aplicar", "quitar"))
    pi.add_argument("--codex", action="store_true", help="permite tocar ~/.codex (E4)")
    pi.add_argument("--reiniciar-mcp", action="store_true", help="detiene el servidor MCP viejo")
    pd = sub.add_parser("doctor", help="revisión de solo lectura")
    pd.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.orden == "actualizar":
        return actualizar(a.forzar)
    if a.orden == "instalar":
        if a.modo == "ver" and (a.codex or a.reiniciar_mcp):
            print("(--codex y --reiniciar-mcp solo actúan con aplicar/quitar)")
        return instalar(a.modo, a.codex, a.reiniciar_mcp)
    return doctor(a.json)


if __name__ == "__main__":
    sys.exit(main())
