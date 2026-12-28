"""Lecturas largas por Bash: cuánto texto traería una orden y si conviene resumirlo en local.

Medido del 27 al 28-dic-2026: 381 salidas de más de 8.000 caracteres fueron el 47 % de lo que la
conversación principal leyó por Bash. Solo se miran las lecturas que se pueden medir antes de correr
(cat, sed -n, head y tail sin tubería ni redirección). «# exacto» en la orden dice que hace falta el
texto tal cual: para editar o citar, un resumen no sirve.
"""
import importlib.util
import json
import os
import re
import shlex
import time

LARGA = 8000          # caracteres
CADA = 5              # en «observar» se avisa en la primera lectura larga y luego cada 5
MAX_BYTES = 5_000_000
EXACTO = re.compile(r"#\s*exacto\b", re.I)
RANGO = re.compile(r"^\s*(\d+)(?:,(\d+|\$))?p\s*$")
AVISO = ("Lectura larga (~{n} caracteres: {archivos}). Si no necesitas el texto exacto, usa `local_resumir` con "
         "`rutas` y `pregunta`, o `… | agentes.py leer - --pregunta \"…\"` para la salida de un comando. "
         "Si vas a editar o citar, agrega «# exacto» a la orden.")


def _lineas(ruta):
    if not os.path.isfile(ruta) or os.path.getsize(ruta) > MAX_BYTES:
        return None
    with open(ruta, encoding="utf-8", errors="replace") as fh:
        return fh.readlines()


def _largo(p, cwd):
    """(caracteres, archivos) que imprimiría un comando simple de lectura."""
    nombre, args = os.path.basename(p[0]), p[1:]
    if nombre not in ("cat", "sed", "head", "tail"):
        return 0, []
    tramos, cantidad, archivos, i = None, 10, [], 0
    if nombre == "sed":
        if "-n" not in args:
            return 0, []
        args = [a for a in args if a not in ("-n", "-e")]
        tramos = [RANGO.match(t) for t in re.split(r"[;\n]", args[0])] if args else []
        if not tramos or not all(tramos):
            return 0, []
        args = args[1:]
    while i < len(args):
        a = args[i]
        if nombre in ("head", "tail") and re.fullmatch(r"-n?\d+", a):
            cantidad = int(a.lstrip("-n"))
        elif nombre in ("head", "tail") and a == "-n" and i + 1 < len(args) and args[i + 1].isdigit():
            cantidad, i = int(args[i + 1]), i + 1
        elif nombre in ("head", "tail") and a.startswith("-"):
            return 0, []  # por bytes o en seguimiento: no se mide
        elif not a.startswith("-"):
            archivos.append(a)
        i += 1
    total = 0
    for a in archivos:
        lineas = _lineas(os.path.join(cwd, os.path.expanduser(a)))
        if lineas is None:
            continue
        if tramos:
            for m in tramos:
                hasta = len(lineas) if m.group(2) == "$" else int(m.group(2) or m.group(1))
                total += sum(map(len, lineas[int(m.group(1)) - 1:hasta]))
        elif nombre == "head":
            total += sum(map(len, lineas[:cantidad]))
        elif nombre == "tail":
            total += sum(map(len, lineas[-cantidad:] if cantidad else []))
        else:
            total += sum(map(len, lineas))
    return total, archivos


def medir(orden, cwd):
    """(caracteres, archivos) de las lecturas directas de la orden; (0, []) si no se puede medir."""
    if EXACTO.search(orden) or "<<" in orden:
        return 0, []
    orden = re.sub(r"2>\s*(?:/dev/null|&1)", " ", orden)  # los errores no cuentan como redirección
    lex = shlex.shlex(orden.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split, lex.commenters = True, ""
    total, archivos, actual, tubo = 0, [], [], False
    for t in [*lex, ";"]:
        if not set(t) <= set(";&|()<>"):
            actual.append(t)
            continue
        if set(t) & set("<>"):  # la salida va a un archivo (o la entrada viene de él): no llega al contexto
            tubo = tubo or ">" in t
            continue
        corre, actual = actual, []
        entubado, tubo = tubo or t in ("|", "|&"), t in ("|", "|&")
        while corre and re.match(r"^\w+=", corre[0]):
            corre = corre[1:]
        if not corre:
            continue
        if corre[0] == "cd" and len(corre) > 1:
            cwd = os.path.join(cwd, os.path.expanduser(corre[1]))
        elif not entubado:
            n, a = _largo(corre, cwd)
            total, archivos = total + n, archivos + a
    return total, archivos


def hay_render():
    """El modelo local compite con un render por la tarjeta: con uno en curso no se le manda trabajo."""
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "agentes", "scripts", "recursos.py")
    try:
        spec = importlib.util.spec_from_file_location("recursos_hook", os.path.realpath(ruta))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return bool(mod.render())
    except Exception:
        return False


def toca_avisar(sesion, config):
    """Cuenta las lecturas largas de la sesión: True en la primera y luego cada CADA."""
    carpeta = os.path.join(config, "state", "lecturas-largas")
    ruta = os.path.join(carpeta, re.sub(r"[^\w.\-]", "_", sesion)[:100] + ".json")
    try:
        with open(ruta) as fh:
            n = int(json.load(fh)["n"])
    except (OSError, ValueError, KeyError, TypeError):
        n = 0
    os.makedirs(carpeta, exist_ok=True)
    with open(ruta, "w") as fh:
        json.dump({"n": n + 1, "actualizado": int(time.time())}, fh)
    return n % CADA == 0
