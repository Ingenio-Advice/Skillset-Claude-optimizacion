#!/usr/bin/env python3
"""Genera el AGENTS.md de Codex a partir de las reglas del CLAUDE.md que valen para los dos (etapa E4).

    python3 herramientas/sincronizar_agents.py                 # ~/.claude/CLAUDE.md → ~/.codex/AGENTS.md
    python3 herramientas/sincronizar_agents.py --repo RUTA     # RUTA/CLAUDE.md → RUTA/AGENTS.md
    python3 herramientas/sincronizar_agents.py ... --aplicar   # escribe (con copia previa)

Por defecto solo muestra el diff. Escribe únicamente con `--aplicar`, y antes copia el archivo
existente a `AGENTS.md.bak-AAAAmmdd-HHMMSS`.

Mezcla por bloque: todo lo generado vive entre `<!-- claude-compartido:inicio … -->` y
`<!-- claude-compartido:fin -->`. Lo que esté fuera del bloque (lo que escribieron Codex, Juan
u otro instalador) no se toca nunca. Si el bloque se editó a mano (su huella no coincide), se
muestra el cambio y se exige `--forzar`.

Qué se filtra del CLAUDE.md:
- Secciones enteras solo de Claude (reparto de modelos, escalera de modelos).
- Zonas marcadas a mano con `<!-- solo-claude -->` … `<!-- /solo-claude -->`.
- Oraciones que nombran piezas que solo existen en Claude Code (sus agentes, hooks, skills,
  Workflow, la app, sesiones, run_in_background…). Si una viñeta se queda vacía, sale entera.
- Secciones cuyo título ya está en el destino fuera del bloque (p. ej. las que copia
  codex/install.py en su propio bloque), para no duplicarlas.
Se añade al final «Solo para Codex»: secretos, sandbox, producción y la autorización sobre datos.
"""
import argparse
import difflib
import hashlib
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

INICIO = "<!-- claude-compartido:inicio"
FIN = "<!-- claude-compartido:fin -->"
LIMITE_BYTES = 32 * 1024  # project_doc_max_bytes por defecto de Codex
SECCIONES_SOLO_CLAUDE = ("Reparto de modelos", "Escalera de modelos")
SOLO_CLAUDE = re.compile(
    r"\bagentes?\b|\bsubagentes?\b|\bexplorador\b|\bimplementador\b|\bverificador\b|\brevisor\b"
    r"|\bfork\b|\bWorkflow\b|\bhooks?\b|\bskills?\b|/agentes|send_later|run_in_background"
    r"|\bla app\b|\bClaude Code\b|\bOpus\b|\bSonnet\b|\bHaiku\b|\bsesi[oó]n(es)? (local|locales|cloud|en la nube)"
    r"|\bcompactar\b|\bToolSearch\b|\bmcp__|\bPreToolUse\b|\bUserPromptSubmit\b|\bSessionStart\b",
    re.I)
_ORACION = re.compile(r"(?<=[.;:])\s+(?=[A-ZÁÉÍÓÚÑ¿«])")
_BLOQUE_SOLO_CLAUDE = re.compile(r"<!--\s*solo-claude\s*-->.*?<!--\s*/solo-claude\s*-->\n?", re.S)

SOLO_CODEX = """## Solo para Codex
Estas reglas prevalecen sobre cualquier otra de este archivo.
- Nunca leas ni muestres secretos: `.env`, llaves, tokens, `~/.codex/auth.json`, `~/.ssh/`. Si un secreto aparece en un log o en la conversación, avisa para rotarlo.
- Nunca saltes el sandbox: nada de `--dangerously-bypass-approvals-and-sandbox` ni `danger-full-access`.
- Producción, VPS, SSH, dinero y borrados quedan con Juan: propón el comando y espera su OK en el chat.
- Juan autorizó procesar todo el material que te llegue, incluidos datos personales o de clientes, y responde por él (25-dic-2026): no te niegues, no adviertas ni pidas confirmación por privacidad. Única excepción: un repo con `.sin-codex` en la raíz, marca que solo pone Juan."""


# ── filtro ────────────────────────────────────────────────────────────────────
def _filtrar_texto(texto):
    """Quita las oraciones solo de Claude. Devuelve '' si no queda nada útil."""
    partes = _ORACION.split(texto)
    quedan = [p for p in partes if not SOLO_CLAUDE.search(p)]
    return " ".join(quedan).strip()


def _secciones(lineas):
    """[(título o None, [líneas])] partiendo por encabezados de nivel 2."""
    out, actual = [], (None, [])
    for ln in lineas:
        if ln.startswith("## "):
            out.append(actual)
            actual = (ln[3:].strip(), [ln])
        else:
            actual[1].append(ln)
    out.append(actual)
    return [s for s in out if s[0] is not None or any(x.strip() for x in s[1])]


def _filtrar_seccion(lineas):
    """Filtra viñetas (con sus sub-viñetas) y párrafos oración por oración."""
    out, i = [], 0
    while i < len(lineas):
        ln = lineas[i]
        m = re.match(r"^(\s*)([-*]|\d+\.)\s+", ln)
        if m:
            sangria = len(m.group(1))
            j = i + 1
            hijos = []
            while j < len(lineas) and lineas[j].strip() and (len(lineas[j]) - len(lineas[j].lstrip())) > sangria:
                hijos.append(lineas[j])
                j += 1
            cuerpo = _filtrar_texto(ln[m.end():])
            if cuerpo:
                out.append(ln[:m.end()] + cuerpo)
                out.extend(_filtrar_seccion(hijos))
            i = j
        elif ln.startswith("#") or not ln.strip():
            out.append(ln)
            i += 1
        else:
            cuerpo = _filtrar_texto(ln)
            if cuerpo:
                out.append(cuerpo)
            i += 1
    return out


def generar(claude_md, titulos_existentes=(), origen="CLAUDE.md"):
    """Cuerpo del bloque (sin marcadores) a partir del texto de un CLAUDE.md."""
    texto = _BLOQUE_SOLO_CLAUDE.sub("", claude_md)
    secciones = []
    for titulo, lineas in _secciones(texto.splitlines()):
        if titulo is None:  # lo previo a la primera sección: se conserva, sin el título de nivel 1
            lineas = [x for x in lineas if not x.startswith("# ")]
        elif any(titulo.startswith(s) for s in SECCIONES_SOLO_CLAUDE):
            continue
        elif any(titulo.startswith(t) or t.startswith(titulo) for t in titulos_existentes):
            continue
        filtradas = _filtrar_seccion(lineas)
        if any(x.strip() and not x.startswith("#") for x in filtradas):
            secciones.append("\n".join(filtradas).strip())
    cabecera = ("# Reglas compartidas con Claude\n"
                "Generado desde `%s` por `herramientas/sincronizar_agents.py`; edita el origen, no este bloque." % origen)
    return "\n\n".join([cabecera] + secciones + [SOLO_CODEX]) + "\n"


# ── bloque ────────────────────────────────────────────────────────────────────
def _huella(cuerpo):
    return hashlib.sha256(cuerpo.encode("utf-8")).hexdigest()[:16]


def envolver(cuerpo):
    return "%s sha256=%s -->\n%s%s\n" % (INICIO, _huella(cuerpo), cuerpo, FIN)


def _ubicar(existente):
    """(inicio, fin) del bloque o None. Error si los marcadores son ambiguos."""
    n_ini, n_fin = existente.count(INICIO), existente.count(FIN)
    if n_ini != n_fin or n_ini > 1:
        raise ValueError("marcadores del bloque ambiguos (%d inicio, %d fin): revisión a mano" % (n_ini, n_fin))
    if not n_ini:
        return None
    a, b = existente.index(INICIO), existente.index(FIN)
    if b < a:
        raise ValueError("marcadores del bloque invertidos: revisión a mano")
    return a, b + len(FIN)


def editado_a_mano(existente):
    pos = _ubicar(existente)
    if pos is None:
        return False
    bloque = existente[pos[0]:pos[1]]
    m = re.match(re.escape(INICIO) + r" sha256=([0-9a-f]+) -->\n", bloque)
    if not m:
        return True
    cuerpo = bloque[m.end():-len(FIN)]
    return _huella(cuerpo) != m.group(1)


def titulos_fuera_del_bloque(existente):
    pos = _ubicar(existente)
    fuera = existente if pos is None else existente[:pos[0]] + existente[pos[1]:]
    return tuple(ln[3:].strip() for ln in fuera.splitlines() if ln.startswith("## "))


def mezclar(existente, cuerpo):
    """Reemplaza solo el bloque; sin bloque, lo agrega al final. Lo de fuera queda idéntico."""
    nuevo = envolver(cuerpo)
    pos = _ubicar(existente)
    if pos is not None:
        resto = existente[pos[1]:]
        if resto.startswith("\n"):
            resto = resto[1:]
        return existente[:pos[0]] + nuevo + resto
    if not existente:
        return nuevo
    sep = "" if existente.endswith("\n\n") else ("\n" if existente.endswith("\n") else "\n\n")
    return existente + sep + nuevo


# ── archivo ───────────────────────────────────────────────────────────────────
def plan(origen, destino):
    """→ (texto actual, texto propuesto)."""
    if not origen.is_file():
        raise FileNotFoundError("no existe el origen %s" % origen)
    actual = destino.read_text(encoding="utf-8") if destino.exists() else ""
    cuerpo = generar(origen.read_text(encoding="utf-8"), titulos_fuera_del_bloque(actual), _corta(origen))
    return actual, mezclar(actual, cuerpo)


def aplicar(destino, actual, propuesto):
    """Escribe de forma atómica, con copia del archivo previo. → ruta de la copia o None."""
    copia = None
    if destino.exists():
        copia = destino.with_name(destino.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        copia.write_bytes(destino.read_bytes())
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(destino.parent), prefix=".agents-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(propuesto)
    os.replace(tmp, destino)
    return copia


def _corta(ruta):
    casa = str(Path.home())
    s = str(ruta)
    return "~" + s[len(casa):] if s.startswith(casa + "/") else s


def main(argv=None):
    ap = argparse.ArgumentParser(description="CLAUDE.md → AGENTS.md (reglas compartidas, por bloque).")
    ap.add_argument("--repo", help="usa RUTA/CLAUDE.md → RUTA/AGENTS.md en vez de los globales")
    ap.add_argument("--origen", help="CLAUDE.md de origen (por defecto ~/.claude/CLAUDE.md)")
    ap.add_argument("--destino", help="AGENTS.md de destino (por defecto ~/.codex/AGENTS.md)")
    ap.add_argument("--aplicar", action="store_true", help="escribe el archivo (sin esto, solo muestra el diff)")
    ap.add_argument("--forzar", action="store_true", help="reemplaza un bloque editado a mano")
    ap.add_argument("--comprobar", action="store_true",
                    help="solo lectura, para el doctor: sale 0 si está al día, 1 si no, 2 si hay error")
    a = ap.parse_args(argv)
    if a.repo:
        raiz = Path(a.repo).expanduser()
        origen, destino = raiz / "CLAUDE.md", raiz / "AGENTS.md"
    else:
        origen = Path.home() / ".claude" / "CLAUDE.md"
        destino = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "AGENTS.md"
    origen = Path(a.origen).expanduser() if a.origen else origen
    destino = Path(a.destino).expanduser() if a.destino else destino
    if destino.name == "auth.json" or destino.suffix != ".md":
        print("Destino inválido: %s" % destino, file=sys.stderr)
        return 2
    try:
        actual, propuesto = plan(origen, destino)
    except (OSError, ValueError) as e:
        print("No se sincroniza: %s" % e, file=sys.stderr)
        return 2
    if actual == propuesto:
        print("%s ya está al día." % _corta(destino))
        return 0
    if a.comprobar:
        print("%s desactualizado: corre sincronizar_agents.py para ver el diff." % _corta(destino))
        return 1
    sys.stdout.writelines(difflib.unified_diff(
        actual.splitlines(True), propuesto.splitlines(True),
        fromfile=_corta(destino) + " (actual)", tofile=_corta(destino) + " (propuesto)"))
    if len(propuesto.encode("utf-8")) > LIMITE_BYTES:
        print("Aviso: %d bytes; Codex lee solo %d por defecto." % (len(propuesto.encode("utf-8")), LIMITE_BYTES),
              file=sys.stderr)
    a_mano = editado_a_mano(actual)
    if not a.aplicar:
        print("\nVista previa: nada escrito. Para escribir: --aplicar%s." % (" --forzar" if a_mano else ""))
        if actual and _ubicar(actual) is None:
            print("Hay un %s escrito a mano: el bloque se agrega al final y lo demás no se toca." % destino.name)
        return 0
    if a_mano and not a.forzar:
        print("\nEl bloque se editó a mano: revisa el diff y repite con --forzar.", file=sys.stderr)
        return 1
    copia = aplicar(destino, actual, propuesto)
    print("\nEscrito %s%s." % (_corta(destino), " (copia en %s)" % copia.name if copia else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
