#!/usr/bin/env python3
"""cupos: medidor e interruptor de cupo de Claude y Codex (etapa E1 de docs/ENRUTADOR-CUPOS.md).

Fuentes (todas gratis):
  - Codex: último evento `token_count` con `rate_limits.primary` en los rollouts
    ~/.codex/sessions/AAAA/MM/DD/rollout-*.jsonl. Para la lectura fresca tras un reinicio usa
    `codex app-server` → `account/rateLimits/read` (medido el 20-dic-2026: 12 llamadas, sin
    turno de modelo, sin rollout nuevo y el cupo siguió en 2 %).
  - Claude: ~/.local/state/cupos/claude.json, que escribe la barra de estado (hooks/barra-cupos.sh).
    La app de escritorio no la refresca; por eso, cuando Claude rechaza un turno por cupo, el hook
    guarda el límite y su reinicio en claude-agotado.json y esa ventana cuenta como 100 % hasta entonces.

Interruptor (~/.local/state/cupos/interruptor.json, escritura atómica):
  - Se apaga si usado ≥ 98, o si usado + costo_estimado ≥ 98 (Astra cuesta 1 punto; el resto 0).
  - Pasados resets_at + 2 min pasa a «prueba»: con una lectura fresca enciende solo si quedó por
    debajo de 98 y resets_at avanzó; si no, sigue apagado con el resets_at nuevo.
  - Claude no espera esa lectura fresca (en la app no llega): pasado el reinicio enciende solo, salvo
    que otra ventana siga agotada. Si el cupo no volvió, el siguiente rechazo lo apaga de nuevo.
  - Un dato desconocido (archivo roto, ausente o con formato cambiado) nunca apaga y avisa una vez.
  - `forzar <proveedor> off` queda apagado hasta `forzar <proveedor> on`. `forzar on` aguanta
    hasta que se reinicie la ventana vigente; después vuelven las reglas normales.
Cada cambio se anota en ~/Library/Caches/agentes/registro.jsonl (evento "cupo").

Uso:
  cupos.py estado [--json] [--vivo]     # --vivo pregunta a codex app-server
  cupos.py vigilar                      # lo corre launchd cada 300 s
  cupos.py forzar codex|claude on|off [motivo]
  cupos.py barra < json                 # statusLine de Claude Code
Variables para pruebas: CUPOS_DIR, CUPOS_CODEX_SESSIONS, CUPOS_REGISTRO, CUPOS_CODEX_BIN,
CUPOS_SIN_AVISOS=1 (no llama a osascript), CUPOS_SIN_APPSERVER=1.
Solo biblioteca estándar.
"""
import argparse
import fcntl
import glob
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

UMBRAL = 98
NIVELES_AVISO = (70, 85, 95)
MARGEN_REINICIO = 120  # segundos después de resets_at antes de probar
PROVEEDORES = ("claude", "codex")
MESES = "ene feb mar abr may jun jul ago sep oct nov dic".split()
AVISOS_ENVIADOS = []  # (titulo, texto) de esta corrida; lo usan las pruebas
TOPE_DIA = {"codex": 20, "claude": 20}  # puntos semanales que se pueden gastar en 24 h (ritmo)
VENTANA_RITMO = 86400  # segundos
TOLERANCIA_RITMO = 3600  # segundos: resets_at de la misma ventana
HISTORIA_DIAS = 8


# ── rutas ─────────────────────────────────────────────────────────────────────
def _dir_estado():
    return os.environ.get("CUPOS_DIR") or os.path.expanduser("~/.local/state/cupos")


def _ruta(nombre):
    return os.path.join(_dir_estado(), nombre)


def _dir_sesiones():
    return os.environ.get("CUPOS_CODEX_SESSIONS") or os.path.expanduser("~/.codex/sessions")


def _registro():
    return os.environ.get("CUPOS_REGISTRO") or os.path.expanduser("~/Library/Caches/agentes/registro.jsonl")


# ── archivos ──────────────────────────────────────────────────────────────────
def _escribir_json(ruta, datos):
    """Escritura atómica: temporal en la misma carpeta y luego os.replace."""
    carpeta = os.path.dirname(ruta)
    os.makedirs(carpeta, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=carpeta, prefix="." + os.path.basename(ruta) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(datos, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, ruta)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _leer_json(ruta):
    """Devuelve (datos, None) o (None, motivo)."""
    try:
        with open(ruta) as fh:
            return json.load(fh), None
    except FileNotFoundError:
        return None, "ausente"
    except (OSError, ValueError) as e:
        return None, "roto (%s)" % e.__class__.__name__


class _Candado:
    """Candado de proceso para leer-modificar-escribir el interruptor."""

    def __enter__(self):
        os.makedirs(_dir_estado(), exist_ok=True)
        self.fh = open(_ruta(".candado"), "w")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def _anotar(**campos):
    linea = {"fecha": datetime.now().astimezone().isoformat(timespec="seconds"), "evento": "cupo"}
    linea.update(campos)
    try:
        os.makedirs(os.path.dirname(_registro()), exist_ok=True)
        with open(_registro(), "a") as fh:
            fh.write(json.dumps(linea, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _applescript(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def avisar(titulo, texto):
    AVISOS_ENVIADOS.append((titulo, texto))
    if os.environ.get("CUPOS_SIN_AVISOS") == "1":
        return
    try:
        subprocess.run(["osascript", "-e", "display notification %s with title %s" % (_applescript(texto), _applescript(titulo))],
                       capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


# ── fechas y números ──────────────────────────────────────────────────────────
def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _epoch(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v / 1000) if v > 1e11 else int(v)
    if isinstance(v, str):
        try:
            return int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return None
    return None


def fecha_corta(epoch, hora=False):
    d = datetime.fromtimestamp(epoch)
    s = "%d-%s" % (d.day, MESES[d.month - 1])
    return s + d.strftime(" %H:%M") if hora else s


def _hace(segundos):
    if segundos < 90:
        return "%d s" % segundos
    if segundos < 5400:
        return "%d min" % (segundos // 60)
    if segundos < 2 * 86400:
        return "%.0f h" % (segundos / 3600)
    return "%.0f d" % (segundos / 86400)


def _pct(u):
    return "%d%%" % u if float(u).is_integer() else "%.1f%%" % u


# ── lecturas ──────────────────────────────────────────────────────────────────
def _nombre_ventana(minutos):
    return {10080: "sem", 300: "5h"}.get(minutos, "%dmin" % minutos)


def _ventana(usado, resets_at, minutos):
    u, r = _num(usado), _epoch(resets_at)
    if u is None or r is None or not (0 <= u <= 1000) or not isinstance(minutos, int) or isinstance(minutos, bool):
        return None
    return {"usado": u, "resets_at": r, "minutos": minutos}


def _desconocido(proveedor, motivo):
    return {"proveedor": proveedor, "conocido": False, "motivo": motivo}


def _lectura_codex(rl, fuente, leido_en, origen=None, extra=None):
    ventanas = {}
    for clave in ("primary", "secondary"):
        v = rl.get(clave)
        if v is None and clave == "secondary":
            continue
        if not isinstance(v, dict):
            return _desconocido("codex", "formato cambiado: rate_limits.%s" % clave)
        minutos = v.get("window_minutes", v.get("windowDurationMins"))
        ven = _ventana(v.get("used_percent", v.get("usedPercent")), v.get("resets_at", v.get("resetsAt")), minutos)
        if ven is None:
            return _desconocido("codex", "formato cambiado: rate_limits.%s" % clave)
        ventanas[_nombre_ventana(minutos)] = ven
    lec = {"proveedor": "codex", "conocido": True, "fuente": fuente, "leido_en": leido_en,
           "plan": rl.get("plan_type", rl.get("planType")), "ventanas": ventanas}
    if origen:
        lec["origen"] = origen
    if extra:
        lec.update(extra)
    return lec


def _ultimo_token_count(ruta, cola=512 * 1024):
    """Último evento token_count con rate_limits.primary; lee primero la cola del archivo."""
    tam = os.path.getsize(ruta)
    for desde in ([tam - cola] if tam > cola else []) + [0]:
        with open(ruta, "rb") as fh:
            fh.seek(desde)
            lineas = fh.read().splitlines()
        if desde:
            lineas = lineas[1:]  # la primera puede venir cortada
        for linea in reversed(lineas):
            if b'"token_count"' not in linea or b'"rate_limits"' not in linea:
                continue
            try:
                ev = json.loads(linea)
            except ValueError:
                continue
            p = ev.get("payload") if isinstance(ev, dict) else None
            if (isinstance(p, dict) and p.get("type") == "token_count" and isinstance(p.get("rate_limits"), dict)
                    and p["rate_limits"].get("primary") is not None):
                return ev
    return None


def leer_codex(max_archivos=20):
    """Cupo de Codex desde los rollouts. Nunca devuelve 0 % por defecto: si falla, desconocido."""
    base = _dir_sesiones()
    archivos = []
    for ruta in glob.glob(os.path.join(base, "*", "*", "*", "rollout-*.jsonl")):
        try:
            archivos.append((os.path.getmtime(ruta), ruta))
        except OSError:
            pass
    if not archivos:
        return _desconocido("codex", "sin rollouts en %s" % base)
    for _, ruta in sorted(archivos, reverse=True)[:max_archivos]:
        try:
            ev = _ultimo_token_count(ruta)
        except OSError:
            continue
        if ev is not None:
            return _lectura_codex(ev["payload"]["rate_limits"], "rollout", _epoch(ev.get("timestamp")), ruta)
    return _desconocido("codex", "ningún token_count con rate_limits en los %d rollouts más recientes" % min(len(archivos), max_archivos))


def leer_codex_vivo(timeout=25):
    """Lectura fresca con `codex app-server` → account/rateLimits/read. None si no responde."""
    if os.environ.get("CUPOS_SIN_APPSERVER") == "1":
        return None
    binario = os.environ.get("CUPOS_CODEX_BIN") or shutil.which("codex") or "/opt/homebrew/bin/codex"
    try:
        p = subprocess.Popen([binario, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
    except OSError:
        return None
    limite = time.time() + timeout
    buf = b""

    def enviar(o):
        p.stdin.write((json.dumps(o) + "\n").encode())
        p.stdin.flush()

    def esperar(id_):
        nonlocal buf
        while time.time() < limite:
            while b"\n" in buf:
                linea, buf = buf.split(b"\n", 1)
                try:
                    m = json.loads(linea)
                except ValueError:
                    continue
                if isinstance(m, dict) and m.get("id") == id_:
                    return m
            listos, _, _ = select.select([p.stdout], [], [], max(0.0, limite - time.time()))
            if not listos:
                return None
            trozo = os.read(p.stdout.fileno(), 65536)
            if not trozo:
                return None
            buf += trozo
        return None

    try:
        enviar({"id": 0, "method": "initialize", "params": {"clientInfo": {"name": "cupos", "version": "1"}}})
        if esperar(0) is None:
            return None
        enviar({"method": "initialized"})
        enviar({"id": 1, "method": "account/rateLimits/read", "params": None})
        r = esperar(1)
    except (OSError, ValueError):
        return None
    finally:
        try:
            p.stdin.close()
            p.terminate()
            p.wait(5)
        except (OSError, subprocess.SubprocessError):
            p.kill()
    res = (r or {}).get("result")
    if not isinstance(res, dict) or not isinstance(res.get("rateLimits"), dict):
        return None
    lec = _lectura_codex(res["rateLimits"], "app-server", int(time.time()),
                         extra={"uso_permitido": res.get("ordinaryUsageAllowed")})
    return lec if lec["conocido"] else None


VENTANAS_CLAUDE = {"5h": 300, "sem": 10080}  # nombre -> minutos
LECTURA_VIEJA = 3600  # segundos; la barra de una terminal abierta escribe mucho más seguido
_TIPOS_LIMITE = {"five_hour": "5h", "seven_day": "sem"}
_MESES_EN = "jan feb mar apr may jun jul aug sep oct nov dec".split()
# «your session limit · resets 9:30pm (America/Bogota)», «your weekly limit resets Sep 26 at 1am (…)».
# Exige «your session|weekly limit»: «your Fable limit» es de un solo modelo y no agota el plan.
_RE_LIMITE = re.compile(
    r"\byour\s+(session|weekly)\s+limit\b\W{0,5}resets\s+(?:([a-z]{3})[a-z]*\s+(\d{1,2})(?:\s+at|,)?\s+)?"
    r"(\d{1,2})(?::(\d{2}))?\s*([ap])m\b(?:\s*\(([\w+\-/]+)\))?", re.I)


def _reinicio_escrito(m, visto):
    """Epoch de la hora escrita en el aviso: la primera posterior a cuando se vio."""
    mes, dia, hora, minuto, ap, zona = m.groups()[1:]
    tz = ZoneInfo(zona) if zona else datetime.now().astimezone().tzinfo
    base = datetime.fromtimestamp(visto, tz)
    if not 1 <= int(hora) <= 12:
        return None
    d = base.replace(hour=int(hora) % 12 + (12 if ap.lower() == "p" else 0), minute=int(minuto or 0),
                     second=0, microsecond=0)
    if mes:
        d = d.replace(month=_MESES_EN.index(mes.lower()) + 1, day=int(dia))
        if d.timestamp() <= visto:
            d = d.replace(year=d.year + 1)
    elif d.timestamp() <= visto:
        d += timedelta(days=1)
    return int(d.timestamp())


def leer_limite(texto, info=None, api_error=None, visto=None):
    """(ventana, resets_at) del plan que agotó un error rate_limit de Claude, o None.

    None también si el límite es de un solo modelo o si la hora no es creíble: ante la duda no se apaga."""
    visto = visto or time.time()
    if api_error == "model_requires_usage_credits":
        return None
    ventana = ra = None
    tipo = info.get("rateLimitType") if isinstance(info, dict) else None
    if isinstance(tipo, str) and tipo in _TIPOS_LIMITE:
        if info.get("status") not in (None, "rejected"):
            return None
        ventana, ra = _TIPOS_LIMITE[tipo], _epoch(info.get("resetsAt"))
    elif isinstance(tipo, str) and tipo.startswith("seven_day_"):
        return None  # semanal de un modelo
    if ra is None:
        m = _RE_LIMITE.search(texto) if isinstance(texto, str) else None
        if m is None:
            return None
        ventana = "5h" if m.group(1).lower() == "session" else "sem"
        try:
            ra = _reinicio_escrito(m, visto)
        except (KeyError, ValueError, OverflowError, OSError):  # incluye mes, fecha o zona inexistentes
            return None
    if ra is None or not visto < ra <= visto + VENTANAS_CLAUDE[ventana] * 60 + 600:
        return None
    return ventana, int(ra)


def _leer_agotado():
    """{ventana: {resets_at, visto_en, origen}} de claude-agotado.json; ilegible cuenta como vacío."""
    datos, _ = _leer_json(_ruta("claude-agotado.json"))
    ventanas = datos.get("ventanas") if isinstance(datos, dict) else None
    if not isinstance(ventanas, dict):
        return {}
    return {n: v for n, v in ventanas.items() if n in VENTANAS_CLAUDE and isinstance(v, dict)
            and _num(v.get("resets_at")) is not None and _num(v.get("visto_en")) is not None}


def registrar_agotado(texto, info=None, api_error=None, visto=None, ahora=None, origen="hook"):
    """Guarda que Claude rechazó un turno por cupo. True si queda (o ya estaba) registrado y vigente."""
    ahora = ahora or time.time()
    visto = visto or ahora
    limite = leer_limite(texto, info, api_error, visto)
    if limite is None or limite[1] <= ahora:
        return False
    ventana, ra = limite
    with _Candado():
        ventanas = _leer_agotado()
        if ventanas.get(ventana, {}).get("resets_at") == ra:
            return True
        ventanas = {n: v for n, v in ventanas.items() if v["resets_at"] > ahora}
        ventanas[ventana] = {"resets_at": ra, "visto_en": int(visto), "origen": origen}
        _escribir_json(_ruta("claude-agotado.json"), {"ventanas": ventanas})
        _anotar(accion="agotado", proveedor="claude", ventana=ventana, resets_at=ra,
                motivo="Claude rechazó un turno por cupo (%s)" % origen)
    return True


def _limpiar_agotado(ahora):
    ventanas = _leer_agotado()
    vivas = {n: v for n, v in ventanas.items() if v["resets_at"] + MARGEN_REINICIO > ahora}
    if len(vivas) != len(ventanas):
        _escribir_json(_ruta("claude-agotado.json"), {"ventanas": vivas})


def leer_claude():
    """Cupo de Claude: la barra de estado más los rechazos por cupo que registró el hook.

    El rechazo manda sobre la barra salvo que ella ya muestre una ventana posterior: una terminal
    quieta puede reescribir un porcentaje viejo con hora nueva."""
    lec = _leer_barra()
    ventanas = dict(lec["ventanas"]) if lec["conocido"] else {}
    vistos = []
    for n, a in _leer_agotado().items():
        if n in ventanas and ventanas[n]["resets_at"] > a["resets_at"] + 300:
            continue
        ventanas[n] = {"usado": 100.0, "resets_at": a["resets_at"], "minutos": VENTANAS_CLAUDE[n]}
        vistos.append(a["visto_en"])
    if not vistos:
        return lec
    return {"proveedor": "claude", "conocido": True, "fuente": "rechazo de Claude por cupo",
            "leido_en": max(vistos), "ventanas": ventanas}


def _leer_barra():
    """Cupo de Claude desde claude.json (lo escribe la barra de estado)."""
    datos, error = _leer_json(_ruta("claude.json"))
    if datos is None:
        return _desconocido("claude", "claude.json %s" % error)
    try:
        rl = datos["rate_limits"]
        ventanas = {}
        for clave, nombre, minutos in (("five_hour", "5h", 300), ("seven_day", "sem", 10080)):
            v = rl.get(clave)
            if v is None:
                continue
            ven = _ventana(v.get("used_percentage"), v.get("resets_at"), minutos)
            if ven is None:
                raise ValueError(clave)
            ventanas[nombre] = ven
        if not ventanas:
            raise ValueError("sin ventanas")
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        return _desconocido("claude", "formato cambiado en claude.json (%s)" % e)
    return {"proveedor": "claude", "conocido": True, "fuente": "barra", "leido_en": _epoch(datos.get("escrito")),
            "ventanas": ventanas}


def leer(proveedor):
    _validar(proveedor)
    return leer_codex() if proveedor == "codex" else leer_claude()


def _validar(proveedor):
    if proveedor not in PROVEEDORES:
        raise ValueError("proveedor desconocido: %r (usa %s)" % (proveedor, " o ".join(PROVEEDORES)))


def usado_efectivo(ventana, ahora):
    """Una ventana cuyo resets_at ya pasó se da por reiniciada."""
    return 0.0 if ventana["resets_at"] <= ahora else ventana["usado"]


def _peor(lectura, ahora):
    """(nombre, ventana, usado_efectivo) de la ventana más gastada."""
    return max(((n, v, usado_efectivo(v, ahora)) for n, v in lectura["ventanas"].items()), key=lambda t: t[2])


def costo_estimado(modelo):
    """Puntos de cupo que se reservan antes de lanzar una tarea (medición del 20-dic-2026)."""
    return 1 if "astra" in (modelo or "").lower() else 0


def agotaria_antes(ventana, ahora):
    """True si al ritmo medio desde que abrió la ventana el cupo se acaba antes de resets_at."""
    inicio = ventana["resets_at"] - ventana["minutos"] * 60
    transcurrido = ahora - inicio
    if transcurrido <= 0 or ventana["usado"] <= 0 or ventana["resets_at"] <= ahora:
        return False
    ritmo = ventana["usado"] / transcurrido  # % por segundo
    return ahora + (100 - ventana["usado"]) / ritmo < ventana["resets_at"]


# ── ritmo: puntos gastados en 24 h ────────────────────────────────────────────
def _semanal(lec):
    """Ventana de mayor duración (la semanal en Codex y en Claude)."""
    return max(lec["ventanas"].values(), key=lambda v: v["minutos"])


def _tope_dia(proveedor):
    try:
        return float(os.environ.get("CUPOS_TOPE_DIA_%s" % proveedor.upper()) or TOPE_DIA[proveedor])
    except ValueError:
        return TOPE_DIA[proveedor]


def _historia():
    datos, _ = _leer_json(_ruta("historia.json"))
    return datos if isinstance(datos, dict) else {}


def _entradas_historia(historia, proveedor):
    return [p for p in historia.get(proveedor, [])
            if isinstance(p, list) and len(p) == 3 and all(isinstance(x, (int, float)) for x in p)]


def _anotar_historia(lecturas, ahora):
    """Suma [epoch, usado, resets_at] de la ventana semanal por proveedor y purga lo viejo."""
    historia = _historia()
    corte = ahora - HISTORIA_DIAS * 86400
    for proveedor in PROVEEDORES:
        lista = [p for p in _entradas_historia(historia, proveedor) if p[0] >= corte]
        lec = lecturas.get(proveedor)
        if lec and lec["conocido"] and lec["ventanas"]:
            v = _semanal(lec)
            lista.append([int(ahora), v["usado"], v["resets_at"]])
        historia[proveedor] = lista
    _escribir_json(_ruta("historia.json"), historia)


def _permiso_vigente(proveedor, ahora):
    """Permiso de Juan («permiso codex») en cualquier sesión, con su vencimiento en permisos.json."""
    datos, _ = _leer_json(_ruta("permisos.json"))
    if not isinstance(datos, dict):
        return False
    return any(isinstance(p, dict) and isinstance(p.get(proveedor), (int, float)) and p[proveedor] > ahora
               for p in datos.values())


def _ritmo(proveedor, ahora, lec):
    """(ok, detalle): ok False si la ventana semanal gastó el tope del día. Sin dato, ok."""
    if proveedor == "codex" and _permiso_vigente(proveedor, ahora):
        return True, "permiso de Juan vigente"
    if not lec["conocido"] or not lec["ventanas"]:
        return True, "desconocido"
    tope = _tope_dia(proveedor)
    v = _semanal(lec)
    actual = usado_efectivo(v, ahora)
    inicio = v["resets_at"] - v["minutos"] * 60
    if ahora - inicio < VENTANA_RITMO:
        base = 0.0  # la ventana empezó hace menos de 24 h: todo lo gastado es de hoy
    else:
        puntos = [p for p in _entradas_historia(_historia(), proveedor)
                  if ahora - VENTANA_RITMO <= p[0] <= ahora and abs(p[2] - v["resets_at"]) <= TOLERANCIA_RITMO]
        if not puntos:
            return True, "sin historia para la ventana"
        base = min(puntos, key=lambda p: p[0])[1]
    gastado = max(0.0, actual - base)
    detalle = "gastó %.1f de %g puntos en 24 h" % (gastado, tope)
    if gastado >= tope:
        return False, detalle + " (tope del día alcanzado)"
    return True, detalle


def ritmo(proveedor, ahora=None):
    """(ok, detalle): ¿se puede seguir mandando trabajo según lo gastado en las últimas 24 h?"""
    _validar(proveedor)
    ahora = ahora or time.time()
    return _ritmo(proveedor, ahora, leer(proveedor))


# ── interruptor ───────────────────────────────────────────────────────────────
def _cargar_interruptor():
    datos, error = _leer_json(_ruta("interruptor.json"))
    if datos is None:
        return {"proveedores": {}}, (None if error == "ausente" else "interruptor.json " + error)
    if not isinstance(datos, dict) or not isinstance(datos.get("proveedores"), dict):
        return {"proveedores": {}}, "interruptor.json con formato cambiado"
    return datos, None


def _estado_prov(inter, proveedor):
    st = inter["proveedores"].get(proveedor)
    if not isinstance(st, dict) or st.get("estado") not in ("encendido", "apagado", "prueba"):
        return {"estado": "encendido"}
    return st


def _poner(inter, proveedor, estado, motivo, accion, **extra):
    """Cambia el estado en memoria y lo anota si cambió algo."""
    previo = _estado_prov(inter, proveedor)
    nuevo = {"estado": estado, "motivo": motivo, "desde": int(time.time()),
             "resets_at": extra.pop("resets_at", None), "ventana": extra.pop("ventana", None),
             "forzado": extra.pop("forzado", False)}
    nuevo.update(extra)
    if (previo.get("estado"), previo.get("resets_at"), previo.get("forzado", False)) == \
            (nuevo["estado"], nuevo["resets_at"], nuevo["forzado"]):
        return False
    inter["proveedores"][proveedor] = nuevo
    _anotar(accion=accion, proveedor=proveedor, de=previo.get("estado"), a=estado, motivo=motivo,
            resets_at=nuevo["resets_at"], forzado=nuevo["forzado"])
    return True


def _guardar_interruptor(inter):
    inter["actualizado"] = int(time.time())
    _escribir_json(_ruta("interruptor.json"), inter)


def apagar(proveedor, motivo, resets_at=None, ventana=None, forzado=False):
    _validar(proveedor)
    with _Candado():
        inter, _ = _cargar_interruptor()
        if _poner(inter, proveedor, "apagado", motivo, "forzar" if forzado else "apagar",
                  resets_at=resets_at, ventana=ventana, forzado=forzado):
            _guardar_interruptor(inter)


def encender(proveedor, motivo, forzado=False, resets_at=None, ventana=None):
    _validar(proveedor)
    with _Candado():
        inter, _ = _cargar_interruptor()
        if _poner(inter, proveedor, "encendido", motivo, "forzar" if forzado else "encender",
                  resets_at=resets_at, ventana=ventana, forzado=forzado):
            _guardar_interruptor(inter)


def forzar(proveedor, encendido, motivo="a mano"):
    """Encendido o apagado manual. Queda anotado en el registro."""
    _validar(proveedor)
    if encendido:
        lec = leer(proveedor)
        ra = ven = None
        if lec["conocido"]:
            ven, v, _ = _peor(lec, time.time())
            ra = v["resets_at"]
        encender(proveedor, "forzado: " + motivo, forzado=True, resets_at=ra, ventana=ven)
    else:
        apagar(proveedor, "forzado: " + motivo, forzado=True)


def disponible(proveedor, costo_estimado_pct=0, ahora=None, lectura=None):
    """¿Se puede mandar trabajo a este proveedor ahora? Desconocido nunca apaga."""
    _validar(proveedor)
    ahora = ahora or time.time()
    st = _estado_prov(_cargar_interruptor()[0], proveedor)
    if st["estado"] != "encendido":
        return False
    if st.get("forzado"):
        return True
    lec = lectura or leer(proveedor)
    if proveedor == "codex" and not _ritmo(proveedor, ahora, lec)[0]:
        return False
    if not lec["conocido"]:
        return True
    return _peor(lec, ahora)[2] + costo_estimado_pct < UMBRAL


# ── vigilante ─────────────────────────────────────────────────────────────────
def _cargar_avisos():
    datos, _ = _leer_json(_ruta("avisos.json"))
    if not isinstance(datos, dict):
        datos = {}
    for clave in ("niveles", "desconocido", "ritmo"):
        if not isinstance(datos.get(clave), dict):
            datos[clave] = {}
    return datos


def _lectura_fresca(proveedor, lec, st):
    """Lectura posterior al reinicio, o None si todavía no hay."""
    ra = st.get("resets_at") or 0
    if proveedor == "codex":
        vivo = leer_codex_vivo()
        if vivo is not None:
            return vivo
    if lec["conocido"] and (lec.get("leido_en") or 0) >= ra:
        return lec
    return None


def _nombre(proveedor):
    return proveedor.capitalize()


def _vigilar_uno(proveedor, lec, inter, avisos, ahora):
    st = _estado_prov(inter, proveedor)
    if not lec["conocido"]:
        if proveedor not in avisos["desconocido"]:
            avisos["desconocido"][proveedor] = lec["motivo"]
            avisar("Cupos: %s sin dato" % _nombre(proveedor),
                   "No pude leer el cupo (%s). No apago nada." % lec["motivo"])
            _anotar(accion="desconocido", proveedor=proveedor, motivo=lec["motivo"])
    elif avisos["desconocido"].pop(proveedor, None) is not None:
        _anotar(accion="conocido", proveedor=proveedor, motivo="se volvió a leer el cupo")

    if st["estado"] in ("apagado", "prueba"):
        ra = st.get("resets_at")
        if (st.get("forzado") and st["estado"] == "apagado") or ra is None or ahora < ra + MARGEN_REINICIO:
            return
        if proveedor == "claude":
            nombre, peor, usado = _peor(lec, ahora) if lec["conocido"] else (None, None, 0)
            if usado >= UMBRAL:
                _poner(inter, proveedor, "apagado", "sigue alto tras el reinicio (%s %s)" % (nombre, _pct(usado)),
                       "apagar", resets_at=peor["resets_at"], ventana=nombre)
            else:
                _poner(inter, proveedor, "encendido", "pasó el reinicio", "encender")
                avisar("Cupos: Claude de vuelta", "Se reinició el cupo de Claude.")
            return
        fresca = _lectura_fresca(proveedor, lec, st)
        if fresca is None:
            _poner(inter, proveedor, "prueba", "pasó el reinicio; espero una lectura fresca", "prueba",
                   resets_at=ra, ventana=st.get("ventana"))
            return
        ventana = st.get("ventana") if st.get("ventana") in fresca["ventanas"] else _peor(fresca, ahora)[0]
        nuevo_ra = fresca["ventanas"][ventana]["resets_at"]
        nombre, peor, usado = _peor(fresca, ahora)
        if usado < UMBRAL and nuevo_ra > ra:
            _poner(inter, proveedor, "encendido", "reinicio confirmado (%s %s)" % (nombre, _pct(usado)), "encender")
            avisar("Cupos: %s de vuelta" % _nombre(proveedor), "Se reinició el cupo: %s %s." % (nombre, _pct(usado)))
        else:
            ventana_alta = nombre if usado >= UMBRAL else ventana
            ra_alta = fresca["ventanas"][ventana_alta]["resets_at"]
            _poner(inter, proveedor, "apagado", "sigue alto tras el reinicio (%s %s)" % (nombre, _pct(usado)),
                   "apagar", resets_at=ra_alta, ventana=ventana_alta)
        return

    if not lec["conocido"]:
        return
    if st.get("forzado"):
        v = lec["ventanas"].get(st.get("ventana") or "")
        if v is None or st.get("resets_at") is None or v["resets_at"] <= st["resets_at"]:
            return  # forzado a mano dentro de la misma ventana
        st["forzado"] = False
        _anotar(accion="fin_forzado", proveedor=proveedor, motivo="se reinició la ventana forzada")
    nombre, peor, usado = _peor(lec, ahora)
    if usado >= UMBRAL:
        _poner(inter, proveedor, "apagado", "%s %s ≥ %d %%" % (nombre, _pct(usado), UMBRAL), "apagar",
               resets_at=peor["resets_at"], ventana=nombre)
        avisar("Cupos: %s apagado" % _nombre(proveedor),
               "%s en %s. Vuelve tras el reinicio (%s)." % (nombre, _pct(usado), fecha_corta(peor["resets_at"], True)))
        return
    for n, v in lec["ventanas"].items():
        u = usado_efectivo(v, ahora)
        nivel = max([x for x in NIVELES_AVISO if u >= x], default=None)
        clave = "%s:%s:%d" % (proveedor, n, v["resets_at"])
        if nivel is None or nivel <= avisos["niveles"].get(clave, 0):
            continue
        if nivel == 70 and not agotaria_antes(v, ahora):
            continue  # a este ritmo alcanza hasta el reinicio
        avisos["niveles"][clave] = nivel
        extra = " Al ritmo actual se agota antes del reinicio." if nivel == 70 else ""
        avisar("Cupos: %s %s %s" % (_nombre(proveedor), n, _pct(u)),
               "Reinicia el %s.%s" % (fecha_corta(v["resets_at"], True), extra))
        _anotar(accion="aviso", proveedor=proveedor, ventana=n, nivel=nivel, usado=u, resets_at=v["resets_at"])


def _vigilar_ritmo(proveedor, lec, avisos, ahora):
    """Avisa una sola vez al alcanzar el tope del día y anota cuando vuelve a bajar."""
    ok, detalle = _ritmo(proveedor, ahora, lec)
    if ok:
        if avisos["ritmo"].pop(proveedor, None) is not None:
            _anotar(accion="ritmo_ok", proveedor=proveedor, motivo=detalle)
        return
    if proveedor not in avisos["ritmo"]:
        avisos["ritmo"][proveedor] = detalle
        avisar("Cupos: %s en tope del día" % _nombre(proveedor),
               "Tope de ritmo: %s. No se manda más trabajo a %s hasta que baje." % (detalle, _nombre(proveedor)))
        _anotar(accion="ritmo", proveedor=proveedor, motivo=detalle)


def vigilar(ahora=None):
    """Una pasada del vigilante: lee, avisa, apaga y enciende."""
    ahora = ahora or time.time()
    with _Candado():
        inter, error = _cargar_interruptor()
        avisos = _cargar_avisos()
        if error:
            if avisos.get("interruptor_roto") != error:
                avisos["interruptor_roto"] = error
                avisar("Cupos: interruptor ilegible", "%s. Lo aparto y sigo con todo encendido." % error)
                _anotar(accion="desconocido", proveedor="interruptor", motivo=error)
            try:
                os.replace(_ruta("interruptor.json"), _ruta("interruptor.json.roto"))
            except OSError:
                pass
        else:
            avisos.pop("interruptor_roto", None)
        _limpiar_agotado(ahora)
        lecturas = {p: leer(p) for p in PROVEEDORES}
        _anotar_historia(lecturas, ahora)
        for proveedor in PROVEEDORES:
            _vigilar_ritmo(proveedor, lecturas[proveedor], avisos, ahora)
            _vigilar_uno(proveedor, lecturas[proveedor], inter, avisos, ahora)
        avisos["niveles"] = {k: v for k, v in avisos["niveles"].items() if int(k.rsplit(":", 1)[1]) > ahora - 86400}
        _guardar_interruptor(inter)
        _escribir_json(_ruta("avisos.json"), avisos)


# ── consulta ──────────────────────────────────────────────────────────────────
def estado(ahora=None, vivo=False):
    ahora = ahora or time.time()
    inter, error = _cargar_interruptor()
    salida = {"interruptor_error": error, "proveedores": {}}
    for proveedor in PROVEEDORES:
        lec = leer(proveedor)
        if vivo and proveedor == "codex":
            lec = leer_codex_vivo() or lec
        ritmo_ok, ritmo_detalle = _ritmo(proveedor, ahora, lec)
        salida["proveedores"][proveedor] = {"interruptor": _estado_prov(inter, proveedor), "lectura": lec,
                                            "ritmo": ritmo_detalle, "ritmo_ok": ritmo_ok,
                                            "disponible": disponible(proveedor, ahora=ahora, lectura=lec)}
    return salida


def _texto_estado(e, ahora):
    lineas = []
    for proveedor, d in e["proveedores"].items():
        st, lec = d["interruptor"], d["lectura"]
        cab = "%-7s %-10s" % (_nombre(proveedor), st["estado"] + (" (forzado)" if st.get("forzado") else ""))
        if not lec["conocido"]:
            lineas.append("%s desconocido: %s" % (cab, lec["motivo"]))
            continue
        partes = []
        for n, v in lec["ventanas"].items():
            u = usado_efectivo(v, ahora)
            nota = "" if u == v["usado"] else " (ya se reinició; último dato %s)" % _pct(v["usado"])
            partes.append("%s %s, reinicia %s%s" % (n, _pct(u), fecha_corta(v["resets_at"], True), nota))
        fuente = lec["fuente"]
        if lec.get("leido_en"):
            fuente += " hace " + _hace(max(0, ahora - lec["leido_en"]))
            if lec["fuente"] == "barra" and ahora - lec["leido_en"] > LECTURA_VIEJA:
                fuente += " (dato viejo: la app de escritorio no lo actualiza)"
        if lec.get("plan"):
            fuente += ", plan " + str(lec["plan"])
        lineas.append("%s %s · %s" % (cab, " · ".join(partes), fuente))
        lineas.append("        ritmo: %s" % d["ritmo"])
        if st["estado"] != "encendido" and st.get("motivo"):
            lineas.append("        motivo: %s" % st["motivo"])
    if e["interruptor_error"]:
        lineas.append("Aviso: %s (se toma todo como encendido)" % e["interruptor_error"])
    return "\n".join(lineas)


# ── barra de estado ───────────────────────────────────────────────────────────
def _color(u):
    return "\033[31m" if u >= 95 else "\033[33m" if u >= 70 else "\033[32m"


def _tramo(etiqueta, u):
    return "%s %s%s\033[0m" % (etiqueta, _color(u), _pct(u))


def barra(texto, ahora=None):
    """Guarda rate_limits en claude.json y devuelve la línea del semáforo."""
    ahora = ahora or time.time()
    try:
        datos = json.loads(texto) if texto.strip() else {}
    except ValueError:
        datos = {}
    rl = datos.get("rate_limits") if isinstance(datos, dict) else None
    if isinstance(rl, dict) and rl:
        try:
            _escribir_json(_ruta("claude.json"), {"escrito": int(ahora), "rate_limits": rl})
        except OSError:
            pass
    inter = _cargar_interruptor()[0]
    trozos = []
    for proveedor, lec in (("claude", leer_claude()), ("codex", leer_codex())):
        st = _estado_prov(inter, proveedor)
        if not lec["conocido"]:
            trozos.append("%s ?" % _nombre(proveedor))
            continue
        t = " · ".join(_tramo(n, usado_efectivo(v, ahora)) for n, v in sorted(lec["ventanas"].items(), key=lambda kv: kv[1]["minutos"]))
        if proveedor == "codex":
            t += " (%s)" % fecha_corta(_peor(lec, ahora)[1]["resets_at"])
        if st["estado"] != "encendido":
            t += " \033[31m%s\033[0m" % ("OFF" if st["estado"] == "apagado" else "prueba")
        trozos.append("%s %s" % (_nombre(proveedor), t))
    return " │ ".join(trozos)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Medidor e interruptor de cupo de Claude y Codex.")
    sub = ap.add_subparsers(dest="orden", required=True)
    pe = sub.add_parser("estado")
    pe.add_argument("--json", action="store_true")
    pe.add_argument("--vivo", action="store_true", help="lee Codex en vivo con codex app-server")
    sub.add_parser("vigilar")
    pf = sub.add_parser("forzar")
    pf.add_argument("proveedor", choices=PROVEEDORES)
    pf.add_argument("valor", choices=("on", "off"))
    pf.add_argument("motivo", nargs="*")
    sub.add_parser("barra")
    a = ap.parse_args(argv)
    if a.orden == "barra":
        try:
            print(barra(sys.stdin.read()))
        except Exception:  # la barra nunca debe fallar
            print("cupos ?")
        return 0
    if a.orden == "estado":
        e = estado(vivo=a.vivo)
        print(json.dumps(e, ensure_ascii=False, indent=1) if a.json else _texto_estado(e, time.time()))
    elif a.orden == "vigilar":
        vigilar()
    elif a.orden == "forzar":
        forzar(a.proveedor, a.valor == "on", " ".join(a.motivo) or "a mano")
        print("%s %s (forzado)" % (_nombre(a.proveedor), "encendido" if a.valor == "on" else "apagado"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
