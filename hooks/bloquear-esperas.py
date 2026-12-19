#!/usr/bin/env python3
"""PreToolUse (Bash): niega esperas por sondeo.

Política de mezcla de modelos (19-dic-2026): cada revisión de un bucle de espera relee todo el
contexto y gasta cupo. Se niega, en el hilo principal y en subagentes:
  - `sleep` de más de 5 s (un `sleep` corto y aislado, hasta 5 s, pasa);
  - bucles `until` / `while` / `for` que contengan `sleep`;
  - `watch`.
No se juzga lo que va entre comillas ni en heredocs (un mensaje de commit que diga "sleep 30" pasa),
salvo `bash|sh|zsh -c '...'`, que se analiza por dentro. Un comando con `run_in_background: true`
pasa: ahí la espera no cuesta contexto.

Apagar el hook: ver docs/HOOKS-MEZCLA.md (archivo ~/.claude/apagar-hooks/bloquear-esperas).
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _comun as c

MOTIVO = ("Espera por sondeo bloqueada ({por}): cada revisión relee todo el contexto y gasta cupo. "
          "Usa run_in_background y espera el aviso de que terminó; si necesitas un tope, "
          "una sola espera larga con timeout, no un bucle.")

LIMITE_SLEEP = 5.0
PREFIJOS = {"time", "nohup", "exec", "command", "builtin", "sudo", "env", "!", "{", "}", "do", "then",
            "else", "if", "elif", "while", "until", "stdbuf", "nice"}
BUCLES = {"while", "until", "for"}
SHELLS = {"bash", "sh", "zsh", "dash"}


def sin_heredocs(cmd):
    salida, fin = [], None
    for linea in cmd.split("\n"):
        if fin is not None:
            if linea.strip() == fin:
                fin = None
            continue
        salida.append(linea)
        m = re.search(r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|\\?(\w+))", linea)
        if m:
            fin = m.group(1) or m.group(2) or m.group(3)
    return "\n".join(salida)


def segmentos(cmd):
    """Divide en segmentos de comando; cada uno es una lista de (palabra, entrecomillada)."""
    segs, seg, pal, entre, hay = [], [], [], False, False

    def cerrar_palabra():
        nonlocal pal, entre, hay
        if hay:
            seg.append(("".join(pal), entre))
        pal, entre, hay = [], False, False

    def cerrar_segmento():
        nonlocal seg
        cerrar_palabra()
        if seg:
            segs.append(seg)
        seg = []

    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if ch == "\\" and i + 1 < n:
            pal.append(cmd[i + 1]); hay = True; i += 2; continue
        if ch in "'\"":
            fin = cmd.find(ch, i + 1)
            while ch == '"' and fin > 0 and cmd[fin - 1] == "\\":
                fin = cmd.find(ch, fin + 1)
            if fin < 0:
                fin = n
            pal.append(cmd[i + 1:fin]); entre = True; hay = True
            i = fin + 1
            continue
        if ch == "#" and not hay:
            fin = cmd.find("\n", i)
            i = n if fin < 0 else fin
            continue
        if ch in ";&|\n()":
            cerrar_segmento(); i += 1; continue
        if ch in " \t":
            cerrar_palabra(); i += 1; continue
        pal.append(ch); hay = True; i += 1
    cerrar_segmento()
    return segs


def segundos(args):
    """Suma de las duraciones de `sleep` (None si ninguna se puede leer)."""
    total, leido = 0.0, False
    for a in args:
        if a.lower() in ("infinity", "inf"):
            return float("inf")
        m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", a)
        if m:
            leido = True
            total += float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    return total if leido else None


def analizar(cmd, profundidad=0):
    """Devuelve el motivo corto del bloqueo o None."""
    hay_bucle, hay_sleep = False, False
    for seg in segmentos(sin_heredocs(cmd)):
        palabras = [w for w, _ in seg]
        k = 0
        while k < len(palabras):
            w = palabras[k]
            if w in BUCLES:
                hay_bucle = True
            if w in PREFIJOS or re.fullmatch(r"[A-Za-z_]\w*=.*", w):
                k += 1
                continue
            if w == "timeout":
                k += 2 if k + 1 < len(palabras) else 1
                continue
            break
        if k >= len(palabras):
            continue
        orden, args = os.path.basename(palabras[k]), palabras[k + 1:]
        if orden == "sleep":
            hay_sleep = True
            t = segundos([a for a in args if not a.startswith("-")])
            if t is not None and t > LIMITE_SLEEP:
                return "sleep de más de 5 s"
        elif orden == "watch":
            return "watch"
        elif orden in BUCLES:
            hay_bucle = True
        elif orden in SHELLS and profundidad < 2 and "-c" in args:
            j = args.index("-c")
            if j + 1 < len(args):
                r = analizar(args[j + 1], profundidad + 1)
                if r:
                    return r
    if hay_bucle and hay_sleep:
        return "bucle until/while/for con sleep"
    return None


def main():
    d = c.leer_entrada()
    if d.get("tool_name") != "Bash" or c.apagado("bloquear-esperas"):
        return
    ti = d.get("tool_input") or {}
    if ti.get("run_in_background"):
        return
    por = analizar(str(ti.get("command") or ""))
    if por:
        c.negar("PreToolUse", MOTIVO.format(por=por))


try:
    main()
except Exception:
    pass
sys.exit(0)
