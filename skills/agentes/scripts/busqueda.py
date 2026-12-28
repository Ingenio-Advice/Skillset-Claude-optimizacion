"""Búsqueda de texto que no se rinde en la primera frase.

Primero busca el patrón tal cual. Si no aparece, el código prueba con las raíces de las palabras,
con y sin tilde, y sus equivalentes en inglés, y ordena los archivos por cuántas palabras distintas
del encargo traen. Así una función descrita con palabras se encuentra sin gastar pasos del modelo.
"""
import collections
import os
import re
import subprocess
import unicodedata

OMITIR = (".git", ".venv", "venv", "node_modules", "__pycache__", ".next", "dist", "build", ".mypy_cache",
          ".ruff_cache", ".pytest_cache", "worktrees")
VACIAS = set("para como donde cual cuando sobre desde hasta entre este esta estos estas todo toda todos todas "
             "cada otro otra pero porque tiene hace hacer funcion funciones archivo archivos codigo clase metodo "
             "que los las del una uno unos unas con sin por son ser the and for with from that this".split())
INGLES = {"valid": "valid|check", "revis": "review|check", "borr": "delete|remove", "elimin": "delete|remove",
          "guard": "save|store|write", "escrib": "write", "leer": "read|load", "carg": "load", "busc": "search|find",
          "encontr": "find", "calcul": "calc|compute", "sum": "sum|total", "envi": "send", "crea": "create|new",
          "actualiz": "update", "fech": "date", "usuari": "user", "clave": "key|password", "error": "error|fail",
          "limit": "limit|max", "tope": "limit|max|cap", "cupo": "quota|limit", "precio": "price|cost",
          "cost": "cost|price", "arbol": "tree", "lista": "list", "orden": "order|sort", "permis": "permission|allow"}
FINAL = re.compile(r"(?:[ai]ciones|[ai]cion|siones|sion|mientos?|[ae]dor(?:es|as?)?|[ai]d[oa]s?|ando|iendo|[ai]bles?"
                   r"|[aei]r|[ae]n|[oae]s?)$")
VOCALES = {"a": "(a|á)", "e": "(e|é)", "i": "(i|í)", "o": "(o|ó)", "u": "(u|ú|ü)", "n": "(n|ñ)"}  # sin [aá]: falla si falta el idioma
MAX_LINEAS = 30


def _sin_tildes(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def raices(patron):
    """Raíces distintas de las palabras del patrón, en orden: «validación» y «validar» dan «valid»."""
    vistas = []
    for p in re.findall(r"[a-zñ]{3,}", _sin_tildes(re.sub(r"([a-z])([A-Z])", r"\1 \2", patron))):
        if p in VACIAS:
            continue
        r = FINAL.sub("", p)
        r = r if len(r) >= 4 else re.sub(r"[aeo]s?$", "", p)
        r = r if len(r) >= 4 else p
        if not any(r.startswith(v) or v.startswith(r) for v in vistas):
            vistas.append(r)
    return vistas[:8]


def _expresion(raiz):
    es = "".join(VOCALES.get(c, c) for c in raiz)
    en = next((v for k, v in INGLES.items() if raiz.startswith(k) or k.startswith(raiz)), "")
    return f"({es}|{en})" if en else f"({es})"


def _grep(expresion, destino, *banderas):
    """(código, salida). grep viene en todo Mac; `rg` en las sesiones de Claude es solo una función de shell."""
    orden = ["grep", "-rnI", "-m", "50", *banderas] + [f"--exclude-dir={d}" for d in OMITIR]
    r = subprocess.run(orden + ["-e", expresion, "--", destino], capture_output=True, text=True, errors="replace",
                       timeout=60, env={**os.environ, "LC_ALL": "en_US.UTF-8"})
    return r.returncode, r.stdout or r.stderr


def buscar(patron, destino):
    """Líneas `archivo:número:texto` del patrón o, si no aparece, de sus variantes."""
    patron = str(patron).strip()
    if not patron:
        return "ERROR: patrón vacío"
    codigo, salida = _grep(patron, destino, "-E")
    if codigo > 1 and not os.path.exists(destino):
        return f"ERROR: no existe la ruta: {destino}"
    if codigo != 0 or not salida.strip():  # expresión inválida o sin resultados: como texto literal
        codigo, salida = _grep(patron, destino, "-F", "-i")
    if codigo == 0 and salida.strip():
        return salida
    claves = raices(patron)
    if not claves:
        return "(sin coincidencias)"
    expresiones = [re.compile(_expresion(r), re.I) for r in claves]
    codigo, salida = _grep("|".join(_expresion(r) for r in claves), destino, "-E", "-i")
    if codigo != 0 or not salida.strip():
        return f"(sin coincidencias; tampoco con las raíces {', '.join(claves)})"
    archivos, lineas = collections.defaultdict(set), []
    for linea in salida.splitlines():
        partes = linea.split(":", 2)
        if len(partes) < 3:
            continue
        trae = {i for i, e in enumerate(expresiones) if e.search(partes[2])}
        archivos[partes[0]] |= trae
        define = bool(re.search(r"\b(def|class|function|const|export)\b|^\s*#{1,4} ", partes[2]))
        lineas.append((len(trae) + define, define, partes[0], linea[:300]))
    lineas.sort(key=lambda x: (-x[0], -x[1], -len(archivos[x[2]])))
    mejores = "\n".join(x[3] for x in lineas[:MAX_LINEAS])
    return (f"(«{patron[:80]}» no aparece tal cual; esto sale con las raíces {', '.join(claves)} y sus "
            f"equivalentes en inglés, lo más parecido primero)\n{mejores}")
