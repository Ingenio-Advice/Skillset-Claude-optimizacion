#!/usr/bin/env python3
"""Cierra las rutas que esquivan la escalera de modelos y recibe los permisos de Juan.

PreToolUse (Bash, Monitor, terminal de la app, Write y Edit): niega lanzar Codex o Claude por fuera del kit (`codex exec`,
`claude -p`, o un script que los llame), subir los topes por variable de entorno y tocar el
estado del control (modo, boletas, permisos, apagado de hooks, copia instalada del kit).

UserPromptSubmit: si el mensaje completo de Juan es «permiso escalera» o «permiso codex»
(opcional: «… 6 h»; por defecto 12, máximo 24), abre ese permiso para la sesión. «quitar permisos»
los cierra. Un mensaje de otra sesión llega envuelto en etiquetas y nunca coincide.

En modo «observar» no niega: anota lo que habría negado. Es una barrera contra atajos, no una caja
fuerte: ante un error propio deja pasar, porque negar aquí dejaría sin terminal a toda sesión.
Apagar: archivo ~/.claude/apagar-hooks/escalera-guardia (solo Juan).
"""
import datetime
import json
import os
import re
import shlex
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PERMISO = re.compile(r"\s*permiso\s+(escalera|codex)(?:\s+(\d{1,2})\s*h(?:oras)?)?\s*[.!]?\s*", re.I)
QUITAR = re.compile(r"\s*quitar?\s+permisos?\s*[.!]?\s*", re.I)
HORAS, HORAS_MAX = 12, 24
CONTROL = re.compile(r"permisos\.json|escalera\.json|boletas\.json|historia\.json|interruptor\.json|apagar-hooks")
ESCRIBE = re.compile(r">|\b(tee|touch|mv|cp|rm|ln|dd|truncate|install|unlink|mkdir|python3?|perl|ruby|node|osascript)\b"
                     r"|\bsed\s+(-\S+\s+)*-i")
# Borrar, mover o pisar la carpeta de estado o la copia instalada del kit.
PISA = re.compile(r"(?:\b(?:rm|rmdir|mv|cp|ln|tee|touch|truncate|install|rsync|dd|sed\s+-i\S*)\b[^;&|\n]*|>\s*)"
                  r"[^;&|\n\s]*(?:state/cupos|share/kit-cupos)(?![\w.-])")
AJUSTES = re.compile(r"\.claude/settings(?:\.local)?\.json")
HOOKS_KIT = re.compile(r"disableAllHooks|escalera-guardia|cupos-agente|cupos-turno|\.?\bhooks\b")
LANZADORES = {("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pipx", "run"), ("hatch", "run")}
MODO = re.compile(r"escalera\.py[\"']?\s+modo\s+observar")
VARIABLES = re.compile(r"\b(CODEX_DELEGAR_DEV|CODEX_TOPE_TAREA|CUPOS_TOPE_DIA_\w+|ESCALERA_TOPE_\w+|CUPOS_DIR|"
                       r"CUPOS_PY|KIT_DIR|CLAUDE_CODE_SESSION_ID|CLAUDE_CONFIG_DIR|ESCALERA_PY|AGENTES_ESCALERA_PY|AGENTES_CUPOS_PY|CODEX_DELEGAR_BIN|CUPOS_REGISTRO)=")
EN_CODIGO = re.compile(r"""["'](?:\S*/)?codex["']\s*,\s*["'](?:exec|e)["']|\bcodex\s+exec\b"""
                       r"""|["'](?:\S*/)?claude["']\s*,[^\n]{0,120}["'](?:-p|--print)["']|\bclaude\s+(?:-p|--print)\b"""
                       r"""|\bemitir\s*\(|\bdelegar_codex\s*\(""")
PREFIJOS = {"nohup", "command", "exec", "env", "time", "caffeinate", "nice", "sudo", "timeout", "gtimeout",
            "stdbuf", "then", "do", "else", "if", "while", "!", "{", "("}
INTERPRETES = re.compile(r"^(python[\d.]*|bash|sh|zsh|node|ruby|perl)$")
SEPARADORES = {";", "&", "&&", "|", "||", "\n", "(", ")", ";;", "|&"}


def carpeta_estado():
    return os.environ.get("CUPOS_DIR") or os.path.expanduser("~/.local/state/cupos")


def kit():
    return os.path.realpath(os.environ.get("KIT_DIR") or os.path.expanduser("~/.local/share/kit-cupos"))


def leer(nombre):
    try:
        with open(os.path.join(carpeta_estado(), nombre), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def guardar(nombre, datos):
    os.makedirs(carpeta_estado(), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=carpeta_estado(), prefix="." + nombre)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(datos, fh, ensure_ascii=False)
    os.replace(tmp, os.path.join(carpeta_estado(), nombre))


def segmentos(orden):
    """Parte la orden en comandos simples. Lo que va entre comillas queda como un solo texto."""
    lex = shlex.shlex(orden.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split = True
    lex.commenters = ""
    actual = []
    for t in lex:
        if t in SEPARADORES or set(t) <= set(";&|()"):
            if actual:
                yield actual
            actual = []
        else:
            actual.append(t)
    if actual:
        yield actual


def quitar_prefijos(p):
    i = 0
    while i < len(p):
        t = p[i]
        if re.match(r"^\w+=", t) or os.path.basename(t) in PREFIJOS:
            i += 1
        elif (os.path.basename(t), p[i + 1] if i + 1 < len(p) else "") in LANZADORES:
            i += 2
        elif i and (t.startswith("-") or re.match(r"^\d+[smh]?$", t)):
            i += 1  # opciones del prefijo (timeout 60, caffeinate -i, nice -n 5)
        else:
            break
    return p[i:]


def script_ajeno(ruta, cwd):
    """Motivo si un script de fuera del kit lanza Codex o Claude."""
    r = os.path.realpath(os.path.join(cwd, os.path.expanduser(ruta)))
    if r.startswith(kit() + os.sep) or not os.path.isfile(r) or os.path.getsize(r) > 400_000:
        return None
    with open(r, encoding="utf-8", errors="ignore") as fh:
        return "el script %s lanza Codex o Claude por su cuenta, o fabrica boletas" % os.path.basename(r) \
            if EN_CODIGO.search(fh.read()) else None


def sustituciones(texto):
    """Órdenes dentro de `…` y $(…), que corren aunque vayan entre comillas dobles."""
    texto = re.sub(r"'[^']*'", " ", texto.replace("\\`", ""))
    return [a or b for a, b in re.findall(r"`([^`]+)`|\$\(([^()]+)\)", texto)]


def expandir(orden):
    """Resuelve $S y ${S} con las asignaciones de la misma orden (S=/ruta; python3 $S/cx.py) y el entorno."""
    valores = {}
    for nombre, valor in re.findall(r"(?:^|[\s;&|(])(\w+)=(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|()]*)", orden):
        valor = valor.strip("\"'")
        valores[nombre] = re.sub(r"\$\{?(\w+)\}?", lambda m: valores.get(m.group(1), m.group(0)), valor)
    return re.sub(r"\$(?:\{(\w+)\}|(\w+))",
                  lambda m: valores.get(m.group(1) or m.group(2)) or os.environ.get(m.group(1) or m.group(2)) or m.group(0),
                  orden)


def revisar_orden(orden, cwd, nivel=0):
    if nivel == 0:
        orden = expandir(orden)
    escribe = ESCRIBE.search(re.sub(r"\d?>&\d|&?\d?>>?\s*/dev/null", " ", orden))
    if MODO.search(orden):
        return "bajar el control a «observar» es decisión de Juan"
    m = VARIABLES.search(orden)
    if m:
        return "la variable %s cambia los topes o el estado del control" % m.group(1)
    if CONTROL.search(orden) and escribe:
        return "la orden toca el estado del control"
    if PISA.search(orden):
        return "la orden pisa el estado del control o la copia instalada del kit"
    if AJUSTES.search(orden) and escribe and HOOKS_KIT.search(orden):
        return "la orden puede quitar los hooks de la escalera"
    # El cuerpo de un heredoc no se puede partir como shell: se revisa como código si lo ejecuta un intérprete.
    corte = re.search(r"<<-?\s*[\"']?(\w+)[\"']?", orden)
    cabeza = orden[:corte.start()] if corte else orden
    if corte and re.search(r"\b(python[\d.]*|bash|sh|zsh|node)\b[^\n|;&]*$", cabeza) and EN_CODIGO.search(orden[corte.end():]):
        return "el código en línea lanza Codex o Claude por su cuenta, o fabrica boletas"
    if corte:  # lo que sigue después del cierre del heredoc
        resto = re.split(r"\n%s[ \t]*(?:\n|$)" % re.escape(corte.group(1)), orden[corte.end():], maxsplit=1)
        if len(resto) == 2 and resto[1].strip() and nivel < 6:
            motivo = revisar_orden(resto[1], cwd, nivel + 1)
            if motivo:
                return motivo
    for interna in sustituciones(cabeza) if nivel < 6 else ():
        motivo = revisar_orden(interna, cwd, nivel + 1)
        if motivo:
            return motivo
    previa = []
    try:
        partes = list(segmentos(cabeza))
    except ValueError:  # comillas sin cerrar para shlex: revisión por texto
        return "la orden lanza Codex o Claude por fuera del kit" if EN_CODIGO.search(cabeza) else None
    for p in partes:
        entra, p, previa = previa, quitar_prefijos(p), p
        if not p:
            continue
        if p[0] == "cd" and len(p) > 1:
            cwd = os.path.join(cwd, os.path.expanduser(p[1]))
            continue
        nombre, resto = os.path.basename(p[0]), p[1:]
        if nombre == "codex" and any(a in ("exec", "e", "review") for a in resto):
            return "`codex exec` directo no pasa por los topes"
        if nombre == "claude" and any(a in ("-p", "--print") for a in resto):
            return "`claude -p` directo no pasa por la escalera"
        if nombre in ("xargs", "eval", "nohup") and resto and nivel < 6:
            while resto and re.match(r"^-|^\d+$|^\{\}$", resto[0]):
                resto = resto[1:]
            motivo = revisar_orden(" ".join(resto), cwd, nivel + 1)
            if motivo:
                return motivo
        if INTERPRETES.match(nombre):
            resto = [a.lstrip("<") for a in resto if a.strip("<")]  # python3 < archivo
            if not [a for a in resto if not a.startswith("-")]:  # lee el código por la entrada
                if EN_CODIGO.search(" ".join(entra)):
                    return "el código por la entrada lanza Codex o Claude por su cuenta, o fabrica boletas"
                for a in entra:
                    motivo = script_ajeno(a, cwd)
                    if motivo:
                        return motivo
            for i, a in enumerate(resto):
                if a == "-m" and i + 1 < len(resto):
                    motivo = script_ajeno(resto[i + 1].replace(".", os.sep) + ".py", cwd)
                    if motivo:
                        return motivo
                    break
                if re.match(r"^-\w*c$", a) and i + 1 < len(resto):
                    motivo = (revisar_orden(resto[i + 1], cwd, nivel + 1)
                              if nombre in ("bash", "sh", "zsh") and nivel < 6 else
                              "el código en línea lanza Codex o Claude por su cuenta, o fabrica boletas"
                              if EN_CODIGO.search(resto[i + 1]) else None)
                    if motivo:
                        return motivo
                    break
                if not a.startswith("-"):
                    motivo = script_ajeno(a, cwd)
                    if motivo:
                        return motivo
                    break
        elif "/" in p[0] or re.search(r"\.(py|sh|js|rb)$", p[0]):
            motivo = script_ajeno(p[0], cwd)
            if motivo:
                return motivo
    return None


def quita_hooks(r, ti):
    """True si la escritura deja la configuración de Claude Code sin los hooks de la escalera."""
    if not AJUSTES.search(r):
        return False
    nuevo, viejo = str(ti.get("content") or ti.get("new_string") or ""), str(ti.get("old_string") or "")
    if "disableAllHooks" in nuevo:
        return True
    if "content" in ti:
        try:
            with open(r, encoding="utf-8") as fh:
                viejo = fh.read()
        except OSError:
            viejo = ""
    return any(viejo.count(h) > nuevo.count(h) for h in ("escalera-guardia", "cupos-agente", "cupos-turno"))


def revisar_archivo(ruta, ti):
    if not ruta:
        return None
    r = os.path.realpath(os.path.expanduser(ruta))
    if quita_hooks(r, ti):
        return "el cambio quita los hooks de la escalera"
    if r.startswith(kit() + os.sep):
        return "la copia instalada del kit solo cambia con `kit.py actualizar`"
    if CONTROL.search(r) and (r.startswith(os.path.realpath(carpeta_estado()) + os.sep) or "apagar-hooks" in r):
        return "ese archivo es el estado del control"
    return None


def anotar(entrada, accion, motivo):
    ruta = os.environ.get("CUPOS_REGISTRO") or os.path.expanduser("~/Library/Caches/agentes/registro.jsonl")
    ti = entrada.get("tool_input") or {}
    fila = {"fecha": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "evento": "guardia",
            "accion": accion, "motivo": motivo, "sesion": entrada.get("session_id", ""),
            "cwd": entrada.get("cwd", ""), "herramienta": entrada.get("tool_name", ""),
            "descripcion": str(ti.get("description") or ti.get("file_path") or "")[:80]}
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
    except OSError:
        pass


def permisos(c, entrada):
    sesion, texto = entrada.get("session_id"), entrada.get("prompt")
    if not isinstance(texto, str) or not sesion or entrada.get("agent_id"):
        return
    m = PERMISO.fullmatch(texto)
    if not m and not QUITAR.fullmatch(texto):
        return
    ahora, todos = time.time(), leer("permisos.json")
    todos = {s: {k: v for k, v in p.items() if isinstance(v, (int, float)) and v > ahora}
             for s, p in todos.items() if isinstance(p, dict)}
    if m:
        clase, horas = m.group(1).lower(), min(HORAS_MAX, max(1, int(m.group(2) or HORAS)))
        todos.setdefault(sesion, {})[clase] = int(ahora + horas * 3600)
        aviso = "Juan abrió el permiso «%s» en esta sesión por %d h. Confírmaselo en una línea." % (clase, horas)
    else:
        todos.pop(sesion, None)
        aviso = "Juan cerró los permisos de esta sesión. Confírmaselo en una línea."
    guardar("permisos.json", {s: p for s, p in todos.items() if p})
    anotar(entrada, "permiso" if m else "sin_permiso", aviso)
    c.contexto("UserPromptSubmit", "[Escalera] " + aviso)


def lectura_larga(c, entrada):
    """Una lectura larga por Bash va al modelo local, salvo que se marque «# exacto». En «observar» solo avisa."""
    if entrada.get("agent_id"):  # el contexto caro es el de la conversación principal
        return
    import _lecturas
    orden = expandir(str((entrada.get("tool_input") or {}).get("command") or ""))
    try:
        n, archivos = _lecturas.medir(orden, entrada.get("cwd") or os.getcwd())
    except ValueError:  # comillas que shlex no entiende
        return
    if n <= _lecturas.LARGA:
        return
    motivo = "lectura larga: %d caracteres" % n
    if _lecturas.hay_render():
        return anotar(entrada, "lectura_larga", motivo + " (sin aviso: hay un render)")
    aviso = _lecturas.AVISO.format(n=n, archivos=", ".join(map(os.path.basename, archivos[:4])))
    vence = (leer("permisos.json").get(entrada.get("session_id") or "") or {}).get("escalera", 0)
    if leer("escalera.json").get("modo") == "exigir" and not (isinstance(vence, (int, float)) and vence > time.time()):
        anotar(entrada, "lectura_negada", motivo)
        return c.negar("PreToolUse", aviso)
    anotar(entrada, "lectura_larga", motivo)
    if _lecturas.toca_avisar(str(entrada.get("session_id") or ""), c.config_dir()):
        c.contexto("PreToolUse", aviso)


def main():
    import _comun as c
    if c.apagado("escalera-guardia"):
        return
    entrada = c.leer_entrada()
    if entrada.get("hook_event_name") == "UserPromptSubmit":
        return permisos(c, entrada)
    ti, nombre = entrada.get("tool_input") or {}, entrada.get("tool_name")
    if nombre in ("Bash", "Monitor", "mcp__terminal__run_in_terminal"):
        motivo = revisar_orden(str(ti.get("command") or ""), entrada.get("cwd") or os.getcwd())
    elif nombre in ("Write", "Edit", "MultiEdit"):
        motivo = revisar_archivo(ti.get("file_path"), ti)
    else:
        return
    if not motivo:
        return lectura_larga(c, entrada) if nombre == "Bash" else None
    vence = (leer("permisos.json").get(entrada.get("session_id") or "") or {}).get("escalera", 0)
    if isinstance(vence, (int, float)) and vence > time.time():
        return anotar(entrada, "con_permiso", motivo)
    if leer("escalera.json").get("modo") != "exigir":
        return anotar(entrada, "habria_negado", motivo)
    anotar(entrada, "negado", motivo)
    c.negar("PreToolUse", "Escalera de modelos: %s. Usa `codex_delegar` del MCP `local` o `agentes.py` del kit. "
                          "Si de verdad hace falta otra vía, pídesela a Juan: solo él la abre escribiendo "
                          "«permiso escalera»." % motivo)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("escalera-guardia: %s" % type(e).__name__, file=sys.stderr)
    sys.exit(0)
