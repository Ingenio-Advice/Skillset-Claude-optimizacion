#!/usr/bin/env python3
"""Boletas de la escalera: un agente de Claude solo se admite si trae una boleta emitida por un
intento local real (Nemotron) que falló o no pudo correr.

Estado en CUPOS_DIR o ~/.local/state/cupos:
  - escalera.json: {"modo": "observar" | "exigir"}. Sin archivo o ilegible, «observar».
  - boletas.json: {id: boleta}. Escritura atómica (tempfile + os.replace, modo 600) bajo flock
    (boletas.lock). Las boletas de más de 48 h se purgan al escribir.
  - permisos.json: {sesion: {clase: epoch_vencimiento}}. Lo escribe otra herramienta; aquí solo se lee.

Solo biblioteca estándar de Python 3. CLI: `escalera.py estado` y `escalera.py modo exigir|observar`.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
import unicodedata

MODOS = ("observar", "exigir")
CAUSAS = ("fallo_local", "preparado_local", "local_caido", "local_ocupado")
VIGENCIA_S = 12 * 3600          # una boleta se consume dentro de 12 h
PURGA_S = 48 * 3600             # y se borra a las 48 h
ESPERA_HAIKU_S = 120  # un Sonnet lanzado a la vez que Haiku no es escalar
# Peldaño que la boleta debe traer antes. Que Codex vaya antes que Sonnet lo mira el hook, porque
# depende de si Codex tiene cupo.
PREVIO = {"codex-terra": "haiku", "codex-sol": "codex-terra", "sonnet": "haiku", "codex-astra": "sonnet"}
UMBRAL_PARECIDO = 0.5           # fracción de palabras del encargo que debe traer el prompt
MIN_PALABRAS = 6                # encargos con menos palabras significativas no dan boleta
LARGO_MOTIVO = 300
# El encargo también puede venir en un archivo que el prompt manda leer.
EXTENSIONES_ENCARGO = (".md", ".txt")
MAX_ARCHIVO_ENCARGO = 64 * 1024
MAX_ARCHIVOS_ENCARGO = 4


def _dir():
    return os.environ.get("CUPOS_DIR") or os.path.expanduser("~/.local/state/cupos")


def _ruta(nombre):
    return os.path.join(_dir(), nombre)


def _escribir(ruta, datos):
    """Escritura atómica: archivo temporal de modo 600 y reemplazo con os.replace."""
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ruta), prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(datos, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, ruta)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _candado():
    os.makedirs(_dir(), exist_ok=True)
    fh = open(_ruta("boletas.lock"), "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def _leer_boletas():
    try:
        with open(_ruta("boletas.json"), encoding="utf-8") as fh:
            datos = json.load(fh)
    except (OSError, ValueError):
        return {}
    return datos if isinstance(datos, dict) else {}


def _purgar(boletas, ahora):
    return {k: v for k, v in boletas.items()
            if isinstance(v, dict) and ahora - float(v.get("creada", 0)) <= PURGA_S}


def modo():
    """«exigir» solo si escalera.json lo dice; si falta o es ilegible, «observar»."""
    try:
        with open(_ruta("escalera.json"), encoding="utf-8") as fh:
            datos = json.load(fh)
    except (OSError, ValueError):
        return "observar"
    return "exigir" if isinstance(datos, dict) and datos.get("modo") == "exigir" else "observar"


def poner_modo(m):
    if m not in MODOS:
        raise ValueError(f"modo desconocido: {m!r} (usa {' o '.join(MODOS)})")
    _escribir(_ruta("escalera.json"), {"modo": m})


def palabras_significativas(texto):
    """Palabras distintas de al menos 5 letras, en minúsculas y sin tildes."""
    limpio = unicodedata.normalize("NFD", str(texto or "").lower())
    limpio = "".join(c for c in limpio if unicodedata.category(c) != "Mn")
    return {p for p in re.findall(r"[a-z]+", limpio) if len(p) >= 5}


def parecido(tarea, prompt):
    """Fracción de las palabras significativas del encargo que aparecen en el prompt.
    0 si el encargo tiene menos de 6 palabras significativas."""
    t = palabras_significativas(tarea)
    if len(t) < MIN_PALABRAS:
        return 0.0
    return len(t & palabras_significativas(prompt)) / len(t)


def _archivos_nombrados(prompt, carpeta=""):
    """Archivos .md o .txt que el prompt nombra y existen. Una ruta relativa se busca en la carpeta
    de la sesión y en las carpetas absolutas que el mismo prompt nombra."""
    texto = str(prompt or "")
    trozos = re.findall(r"`([^`\n]+)`|\"([^\"\n]+)\"|'([^'\n]+)'|([^\s`\"'()<>,;]+)", texto)
    nombres = [next(x for x in t if x).strip().rstrip(".:") for t in trozos if any(t)]
    # Lo entrecomillado puede ser una orden con la ruta adentro: también se mira palabra por palabra.
    nombres += [x.strip("`\"'()<>,;:").rstrip(".") for x in texto.split()]
    nombres = [os.path.expanduser(n) for n in dict.fromkeys(nombres) if n]
    bases = [carpeta] if carpeta else []
    bases += [n for n in nombres if os.path.isabs(n) and os.path.isdir(n)][:MAX_ARCHIVOS_ENCARGO]
    hallados = []
    for n in nombres:
        if not n.lower().endswith(EXTENSIONES_ENCARGO):
            continue
        for ruta in ([n] if os.path.isabs(n) else [os.path.join(b, n) for b in bases]):
            ruta = os.path.realpath(ruta)
            if ruta not in hallados and os.path.isfile(ruta):
                hallados.append(ruta)
        if len(hallados) >= MAX_ARCHIVOS_ENCARGO:
            break
    return hallados[:MAX_ARCHIVOS_ENCARGO]


def encargo_en_archivo(tarea, prompt, carpeta=""):
    """Ruta del archivo nombrado en el prompt que contiene el encargo de la boleta, o "".

    Se compara en los dos sentidos: el archivo trae el encargo y el encargo cubre el archivo. Con un
    solo sentido, cualquier documento largo contiene la mitad de las palabras de un encargo corto."""
    t = palabras_significativas(tarea)
    if len(t) < MIN_PALABRAS:
        return ""
    for ruta in _archivos_nombrados(prompt, carpeta):
        try:
            info = os.stat(ruta)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ARCHIVO_ENCARGO:
                continue
            with open(ruta, encoding="utf-8", errors="ignore") as fh:
                a = palabras_significativas(fh.read(MAX_ARCHIVO_ENCARGO))
        except (OSError, ValueError):
            continue
        comunes = len(t & a)
        if a and comunes / len(t) >= UMBRAL_PARECIDO and comunes / len(a) >= UMBRAL_PARECIDO:
            return ruta
    return ""


def buscar_id(texto):
    m = re.search(r"BOL-[0-9a-f]{10}", str(texto or ""))
    return m.group(0) if m else None


def emitir(tarea, sesion, causa, motivo="", hallazgos="", eval_count=0, peldanos=("nemotron",)):
    """Crea una boleta y devuelve su id (BOL- + 10 hex). `hallazgos` se recibe para el informe
    que imprime quien llama; la boleta no lo guarda."""
    if causa not in CAUSAS:
        raise ValueError(f"causa desconocida: {causa!r}")
    if causa in ("fallo_local", "preparado_local") and int(eval_count or 0) <= 0:
        raise ValueError(f"{causa} exige tokens medidos (eval_count > 0)")
    ahora = time.time()
    with _candado():
        boletas = _purgar(_leer_boletas(), ahora)
        bid = "BOL-" + secrets.token_hex(5)
        while bid in boletas:
            bid = "BOL-" + secrets.token_hex(5)
        boletas[bid] = {"creada": ahora, "tarea": tarea, "sesion": sesion or "", "causa": causa,
                        "motivo": str(motivo or "")[:LARGO_MOTIVO], "peldanos": list(peldanos),
                        "usos": []}
        _escribir(_ruta("boletas.json"), boletas)
    return bid


def creada(bid):
    """Momento de emisión de la boleta, o 0 si no existe."""
    b = _leer_boletas().get(bid)
    return float(b.get("creada", 0)) if isinstance(b, dict) else 0.0


def consumir(bid, prompt, sesion, peldano, simular=False, sin_claude=False, carpeta=""):
    """(ok, motivo). Con simular=True hace las mismas comprobaciones sin anotar el uso.
    `carpeta` es la de la sesión: ahí se buscan los archivos de encargo que el prompt nombre.
    sin_claude=True (Claude sin cupo): a Codex no se le exige un intento de Haiku o Sonnet."""
    ahora = time.time()
    with _candado():
        boletas = _purgar(_leer_boletas(), ahora)
        b = boletas.get(bid)
        if not isinstance(b, dict):
            return False, "boleta inexistente"
        if ahora - float(b.get("creada", 0)) > VIGENCIA_S:
            return False, "boleta vencida (más de 12 h)"
        if b.get("sesion") and sesion and b["sesion"] != sesion:
            return False, "boleta de otra sesión"
        par = parecido(b.get("tarea", ""), prompt)
        if par < UMBRAL_PARECIDO and not encargo_en_archivo(b.get("tarea", ""), prompt, carpeta):
            return False, (f"el prompt no corresponde al encargo de la boleta (coincidencia {par:.0%}) "
                           "y no nombra un archivo .md o .txt que lo contenga")
        usos = b.get("usos") or []
        usados = {u.get("peldano") for u in usos if isinstance(u, dict)}
        if peldano in usados:
            return False, f"esta boleta ya la usó el peldaño {peldano}"
        previo = PREVIO.get(peldano)
        if previo in ("haiku", "sonnet") and sin_claude:
            previo = None
        ya = {"codex-" + p.split("-")[0] if p.split("-")[0] in ("terra", "sol", "astra") else p
              for p in map(str, b.get("peldanos") or [])}
        if previo and previo not in ya | usados:
            return False, f"{peldano} exige un intento previo de {previo} con esta boleta"
        ultimo = max((u.get("momento", 0) for u in usos if isinstance(u, dict)
                      and u.get("peldano") == previo), default=0)
        if previo in ("haiku", "sonnet") and previo not in ya and ahora - ultimo < ESPERA_HAIKU_S:
            return False, f"{previo} acaba de empezar con esta boleta: espera su resultado"
        if not simular:
            usos.append({"peldano": peldano, "momento": ahora, "sesion": sesion or ""})
            b["usos"] = usos
            _escribir(_ruta("boletas.json"), boletas)
    return True, ""


def permiso(sesion, clase, ahora=None):
    """True si permisos.json (de otra herramienta) tiene la clase vigente para la sesión."""
    ahora = ahora or time.time()
    try:
        with open(_ruta("permisos.json"), encoding="utf-8") as fh:
            datos = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(datos, dict):
        return False
    try:
        venc = float((datos.get(sesion) or {}).get(clase) or 0)
    except (TypeError, ValueError, AttributeError):
        return False
    return venc > ahora


def _vigentes():
    ahora = time.time()
    return sum(1 for b in _leer_boletas().values()
               if isinstance(b, dict) and ahora - float(b.get("creada", 0)) <= VIGENCIA_S)


def main(argv=None):
    p = argparse.ArgumentParser(description="Boletas de la escalera de modelos")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("estado", help="modo y boletas vigentes")
    m = sub.add_parser("modo", help="cambia el modo de la escalera")
    m.add_argument("valor", choices=MODOS)
    args = p.parse_args(argv)
    if args.cmd == "estado":
        print(f"modo: {modo()}")
        print(f"boletas vigentes: {_vigentes()}")
        return 0
    poner_modo(args.valor)
    print(f"modo: {args.valor}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
