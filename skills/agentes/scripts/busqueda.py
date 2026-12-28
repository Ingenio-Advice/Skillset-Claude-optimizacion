"""Búsqueda de texto que no se rinde en la primera frase.

Primero busca el patrón tal cual. Si no aparece, el código prueba con las raíces de las palabras,
con y sin tilde, y sus equivalentes en inglés, y ordena los archivos por cuántas palabras distintas
del encargo traen. Así una función descrita con palabras se encuentra sin gastar pasos del modelo.
"""
import collections
import math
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
CODIGO = ("py", "js", "mjs", "jsx", "ts", "tsx", "sql", "sh", "go", "rs", "java", "css", "html")
MAX_LINEAS, POR_ARCHIVO = 30, 4
DEFINE = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:def|class|function\*?|const)\s+([\w$]+)")
TITULO = re.compile(r"^#{1,4}\s+(.+)")  # solo en Markdown: en Python es un comentario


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


def _grep(expresion, destino, *banderas, tope=50):
    """(código, salida). grep viene en todo Mac; `rg` en las sesiones de Claude es solo una función de shell."""
    orden = ["grep", "-rnI", "-m", str(tope), *banderas] + [f"--exclude-dir={d}" for d in OMITIR]
    r = subprocess.run(orden + ["-e", expresion, "--", destino], capture_output=True, text=True, errors="replace",
                       timeout=60, env={**os.environ, "LC_ALL": "en_US.UTF-8"})
    return r.returncode, r.stdout or r.stderr


def _ordenar(salida, expresiones, por_archivo):
    """(líneas ordenadas, total, archivos). Una palabra rara orienta más que una común, y verla en el
    nombre de una función orienta más que en un comentario."""
    filas = []
    for linea in salida.splitlines():
        partes = linea.split(":", 2)
        if len(partes) == 3:
            m = (TITULO if partes[0].endswith((".md", ".txt")) else DEFINE).match(partes[2])
            nombre = m.group(1) if m else ""
            filas.append((partes[0], linea[:300], {i for i, e in enumerate(expresiones) if e.search(partes[2])},
                          {i for i, e in enumerate(expresiones) if e.search(nombre)}))
    veces = collections.Counter(i for f in filas for i in f[2])
    peso = {i: math.log(1 + len(filas) / n) for i, n in veces.items()}
    del_archivo = collections.defaultdict(set)
    for f in filas:
        del_archivo[f[0]] |= f[2]
    filas.sort(key=lambda f: -(sum(peso[i] for i in f[2]) + 2 * sum(peso[i] for i in f[3])
                               + sum(peso[i] for i in del_archivo[f[0]]) / 2))
    van, mejores = collections.Counter(), []
    for f in filas:
        if van[f[0]] < por_archivo and len(mejores) < MAX_LINEAS:
            van[f[0]] += 1
            mejores.append(f[1])
    return "\n".join(mejores), len(filas), len(del_archivo)


def buscar(patron, destino):
    """Líneas `archivo:número:texto` del patrón o, si no aparece, de sus variantes."""
    patron = str(patron).strip()
    if not patron:
        return "ERROR: patrón vacío"
    un_archivo = os.path.isfile(destino)
    codigo, salida = _grep(patron, destino, "-E")
    if codigo > 1 and not os.path.exists(destino):
        return f"ERROR: no existe la ruta: {destino}"
    if codigo != 0 or not salida.strip():  # expresión inválida o sin resultados: como texto literal
        codigo, salida = _grep(patron, destino, "-F", "-i")
    if codigo == 0 and salida.strip():
        if un_archivo or salida.count("\n") <= 2 * MAX_LINEAS:
            return salida
        try:
            expresion = re.compile(patron, re.I)
        except re.error:
            expresion = re.compile(re.escape(patron), re.I)
        mejores, total, archivos = _ordenar(salida, [expresion], POR_ARCHIVO)
        return (f"({total} líneas en {archivos} archivos; van las definiciones primero y {POR_ARCHIVO} por archivo. "
                f"Para verlas todas, busca dentro de un archivo)\n{mejores}")
    claves = raices(patron)
    if not claves:
        return "(sin coincidencias)"
    codigo, salida = _grep("|".join(_expresion(r) for r in claves), destino, "-E", "-i", tope=1000)
    if codigo != 0 or not salida.strip():
        return f"(sin coincidencias; tampoco con las raíces {', '.join(claves)})"
    mejores = _ordenar(salida, [re.compile(_expresion(r), re.I) for r in claves],
                       MAX_LINEAS if un_archivo else POR_ARCHIVO)[0]
    return (f"(«{patron[:80]}» no aparece tal cual; esto sale con las raíces {', '.join(claves)} y sus "
            f"equivalentes en inglés, lo más parecido primero)\n{mejores}")


def apariciones(nombres, carpeta, preferidos=(), cuantas=2, comun=60):
    """{nombre: [(ruta, línea, texto)]} con una sola pasada por el código. Primero donde se define y los
    archivos `preferidos`. Un nombre que sale más de `comun` veces no ubica nada y se omite."""
    if not nombres:
        return {}
    _, salida = _grep(r"\b(" + "|".join(map(re.escape, nombres)) + r")\b", carpeta, "-E",
                      *(f"--include=*.{x}" for x in CODIGO), tope=1000)
    hallado = {n: [] for n in nombres}
    for linea in salida.splitlines():
        partes = linea.split(":", 2)
        if len(partes) == 3 and partes[1].isdigit():
            for n in nombres:
                if re.search(rf"\b{re.escape(n)}\b", partes[2]):
                    hallado[n].append((partes[0], int(partes[1]), partes[2].strip()))

    def orden(f, n):
        m = DEFINE.match(f[2])
        return (not (m and n == m.group(1)), os.path.realpath(f[0]) not in preferidos,
                bool(re.search(r"(?:^|/)(?:tests?/|test_)", f[0])))
    return {n: sorted(fs, key=lambda f: orden(f, n))[:cuantas] for n, fs in hallado.items() if 0 < len(fs) <= comun}
