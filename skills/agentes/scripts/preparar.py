"""Parte un encargo de programar: el modelo local ubica y resume, y Claude programa.

Entre el 26 y el 28-dic-2026 fallaron en local 27 de 28 encargos, casi todos «escribe esta pieza».
Aquí el código saca los archivos nombrados, sus tramos con líneas y dónde aparece cada nombre;
Nemotron solo escoge qué tramos importan y por qué. Las rutas y las líneas nunca salen del modelo.
"""
import ast
import json
import os
import re

import busqueda

VERBOS = re.compile(
    r"\b(escrib(?:e|a|ir)|implement(?:a|e|ar)|program(?:ar|e)|corregir|corrige|corrija|modific(?:a|ar)|modifique"
    r"|refactori[cz]\w*|agreg(?:a|ar|ue)|añad(?:e|a|ir)|cre(?:e|ar)|cambi(?:ar|e)|reemplaz(?:a|ar)|constru(?:ye|ya|ir)"
    r"|arregl(?:a|ar|e)|ejecut(?:a|ar|e) el encargo)\b", re.I)
DE_CODIGO = re.compile(
    r"\.(?:py|js|mjs|ts|tsx|jsx|css|html|sql|sh|go|rs|java)\b|\b(m[óo]dulos?|funci[óo]n(?:es)?|c[óo]digo|script|hook"
    r"|motor|pruebas?|tests?|endpoint|componentes?|especificaci[óo]n|encargo|juegos)\b", re.I)
ARCHIVO_CODIGO = re.compile(r"\w\.(?:py|mjs|jsx?|tsx?|css|html|sql|sh|go|rs|java)\b")
SOLO_LEER = re.compile(r"\bsolo lectura\b|\bno (?:escribas|modifiques|edites|cambies)\b(?! m[áa]s| otr)", re.I)
RUTA = re.compile(r"(?<![\w/])(?:~?/|\.{1,2}/)?[\w.\-]+(?:/[\w.\-]+)*\.(?:py|mjs|jsx?|tsx?|json|md|txt|html|css|sql|sh|toml|ya?ml|csv)\b")
NOMBRE = re.compile(r"`([A-Za-z_]\w{3,})(?:\(\))?`|\b([a-z]+(?:_[a-z0-9]+)+)\b|\b([A-Z][a-z]+(?:[A-Z][a-z0-9]*)+)\b|\b([A-Za-z_]\w{3,})\(")
SECRETO = re.compile(r"\.env|secret|credential|password|\.pem|\.key|auth\.json|/\.ssh/", re.I)
JS = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let)\s+([\w$]+)")
MAX_ARCHIVOS, MAX_NOMBRES, MAX_PAQUETE = 8, 8, 7000
MAX_BYTES = 1_000_000
CONTEXTO = "\n\n(Contexto, tarea general:"  # lo que `tarea` le añade a cada subtarea


def _leer(ruta):
    try:
        if os.path.getsize(ruta) > MAX_BYTES:
            return ""
        with open(ruta, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _arbol(carpeta):
    """Rutas de los archivos de la carpeta de trabajo, sin dependencias ni cachés (tope 50.000)."""
    todas = []
    for base, dirs, nombres_ in os.walk(carpeta):
        dirs[:] = [d for d in dirs if d not in busqueda.OMITIR]
        todas += [os.path.join(base, n) for n in nombres_]
        if len(todas) > 50_000:
            break
    return todas


def archivos(texto, carpeta):
    """(existen, faltan): rutas nombradas en el texto y en los .md o .txt que él nombra. Una ruta corta
    («instalaciones_casa/gas.py») se busca también dentro del árbol («src/paquete/instalaciones_casa/gas.py»)."""
    existen, faltan, arbol = [], [], []

    def por_final(dicho):
        if not arbol:
            arbol.extend(_arbol(os.path.realpath(carpeta)) or [""])
        final = "/" + re.sub(r"^(?:\.{1,2}/)+", "", dicho)
        hallados = [a for a in arbol if a.endswith(final)]
        return hallados if len(hallados) <= 3 else []  # «__init__.py» a secas no dice cuál

    def mirar(t, seguir):
        for m in RUTA.finditer(t):
            dicho = m.group(0)
            r = os.path.expanduser(dicho)
            r = os.path.realpath(r if os.path.isabs(r) else os.path.join(carpeta, r))
            if SECRETO.search(r) or r in existen:
                continue
            if os.path.isfile(r):
                existen.append(r)
                if seguir and r.endswith((".md", ".txt")):
                    mirar(_leer(r)[:20000], False)
                continue
            cerca = [] if os.path.isabs(os.path.expanduser(dicho)) else por_final(dicho)
            existen.extend(c for c in cerca if c not in existen and not SECRETO.search(c))
            if not cerca and "/" in dicho and dicho not in faltan:
                faltan.append(dicho)
    mirar(texto, True)
    # Primero la especificación, luego el código y al final las pruebas: solo se describen los primeros.
    existen.sort(key=lambda r: 3 if re.search(r"(?:^|/)(?:tests?/|test_)", r) else 2 if r.endswith((".json", ".csv")) else 0 if r.endswith((".md", ".txt")) else 1)
    return existen, faltan


def es_programar(tarea, carpeta="."):
    """True si el encargo pide cambiar código. Leer, buscar, resumir o revisar sigue siendo del local."""
    tarea = tarea.split(CONTEXTO)[0]
    if SOLO_LEER.search(tarea):
        return False
    if not VERBOS.search(tarea[:600]):
        return False
    # «Corrige la cota según spec.md»: el código lo nombra la especificación, no el encargo.
    return bool(DE_CODIGO.search(tarea) or any(
        ARCHIVO_CODIGO.search(_leer(r)[:20000]) for r in archivos(tarea, carpeta)[0] if r.endswith((".md", ".txt"))))


def es_pequena(tarea, carpeta):
    """Un cambio que Nemotron sí puede hacer: encargo corto sobre un solo archivo corto que ya existe."""
    existen, faltan = archivos(tarea, carpeta)
    return len(tarea) <= 600 and not faltan and len(existen) == 1 and _leer(existen[0]).count("\n") <= 200


def esquema(ruta):
    """[(desde, hasta, nombre)] de las piezas de un archivo: funciones, clases o títulos."""
    texto = _leer(ruta)
    total = texto.count("\n") + 1
    if ruta.endswith(".py"):
        try:
            arbol = ast.parse(texto)
        except (SyntaxError, ValueError):
            return []
        piezas = []
        for n in arbol.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                piezas.append((n.lineno, n.end_lineno, ("class " if isinstance(n, ast.ClassDef) else "def ") + n.name))
                if isinstance(n, ast.ClassDef):
                    piezas += [(s.lineno, s.end_lineno, f"{n.name}.{s.name}") for s in n.body
                               if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
        return piezas
    marca = (re.compile(r"^(#{1,4}\s+.+)") if ruta.endswith((".md", ".txt"))
             else JS if re.search(r"\.(?:mjs|jsx?|tsx?)$", ruta) else None)
    if marca is None:
        return []
    inicios = [(i, m.group(1).strip()[:100]) for i, l in enumerate(texto.split("\n"), 1) if (m := marca.match(l))]
    return [(i, (inicios[k + 1][0] - 1 if k + 1 < len(inicios) else total), n) for k, (i, n) in enumerate(inicios)]


def nombres(texto):
    """Identificadores de código que menciona el encargo, sin los nombres de archivo."""
    limpio, vistos = RUTA.sub(" ", texto), []
    for grupos in NOMBRE.findall(limpio):
        n = next(g for g in grupos if g)
        if n not in vistos:
            vistos.append(n)
    return vistos


def _numeros(t):
    return set(re.findall(r"\d+", t))


def _preguntar(tarea, dicho, texto, piezas, preguntar):
    """(resumen, [(pieza, por qué)]). Lo que el modelo diga que no se pueda comprobar se descarta."""
    if piezas:
        material = "PIEZAS:\n" + "\n".join(f"{i}. {n}" for i, (_, _, n) in enumerate(piezas, 1))[:6000]
        material += "\n\nCOMIENZO DEL ARCHIVO:\n" + texto[:2000]
    else:
        material = "CONTENIDO:\n" + texto[:6000]
    datos = preguntar([
        {"role": "system", "content": (
            "Preparas la lectura de un programador. NO programes ni propongas código. Te dan un ENCARGO y un archivo. "
            "Di en una frase para qué sirve el archivo en ese encargo y escoge por número las piezas que el "
            "programador debe leer (máximo 6). Responde solo JSON: "
            "{\"resumen\": \"...\", \"piezas\": [{\"n\": 1, \"por_que\": \"...\"}]}")},
        {"role": "user", "content": f"ENCARGO:\n{tarea[:3000]}\n\nARCHIVO: {dicho}\n{material}"}])
    if not isinstance(datos, dict):
        return "", []
    resumen = " ".join(str(datos.get("resumen") or "").split())[:300]
    if not _numeros(resumen) <= _numeros(material + tarea + dicho):
        resumen = ""  # trae una cifra que no está en lo que leyó
    escogidas = []
    for p in datos.get("piezas") or []:
        n = p.get("n") if isinstance(p, dict) else None
        if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(piezas) and len(escogidas) < 6:
            if piezas[n - 1] not in [e for e, _ in escogidas]:
                escogidas.append((piezas[n - 1], " ".join(str(p.get("por_que") or "").split())[:140]))
    return resumen, sorted(escogidas)


def _que_usan(texto, piezas, citados):
    """[(pieza, "usa X")] de las piezas que traen un nombre del encargo: lo decide el código, no el modelo.
    Si una clase y su método lo traen, queda el método."""
    renglones, usan = texto.split("\n"), []
    for a, b, n in piezas:
        cuerpo = "\n".join(renglones[a - 1:b])
        traen = [c for c in citados if re.search(rf"\b{re.escape(c)}\b", cuerpo)]
        if traen:
            usan.append(((a, b, n), "usa " + ", ".join(traen[:3])))
    return [(p, q) for p, q in usan
            if not any(o != p and p[0] <= o[0] and o[1] <= p[1] for o, _ in usan)][:MAX_NOMBRES]


def paquete(tarea, carpeta, preguntar):
    """(texto, error). `preguntar(mensajes)` devuelve un dict o None. Si el modelo se cae a mitad, queda lo que sacó el código y se devuelve el error. ("", None) si el
    encargo no nombra nada que exista."""
    tarea = tarea.split(CONTEXTO)[0]
    existen, faltan = archivos(tarea, carpeta)
    base, error, partes = os.path.realpath(carpeta), None, []
    especificacion = "\n".join(_leer(r)[:20000] for r in existen if r.endswith((".md", ".txt")))
    de_rutas = {t for r in existen for t in re.split(r"[/.]", r)}  # carpetas y módulos ya listados
    citados = [n for n in nombres(tarea + "\n" + especificacion) if n not in de_rutas][:MAX_NOMBRES]
    for r in existen[:MAX_ARCHIVOS]:
        dicho = os.path.relpath(r, base) if r.startswith(base + os.sep) else r
        texto, piezas, resumen, escogidas = _leer(r), esquema(r), "", []
        if error is None and texto:
            try:
                resumen, escogidas = _preguntar(tarea, dicho, texto, piezas, preguntar)
            except OSError as e:
                error = e
        usan = {} if r.endswith((".md", ".txt")) else dict(_que_usan(texto, piezas, citados))
        if escogidas:
            ya = {p for p, _ in escogidas}
            escogidas = sorted(escogidas + [(p, q) for p, q in usan.items() if p not in ya])
        lineas = [f"- {dicho} ({texto.count(chr(10)) + 1} líneas)" + (f": {resumen}" if resumen else "")]
        lineas += [f"    {a}-{b} {n}" + (f" — {q}" if q else "") for (a, b, n), q in escogidas]
        if piezas and not escogidas:
            van = [p for i, p in enumerate(piezas) if i < 15 or p in usan]
            lineas += [f"    {p[0]}-{p[1]} {p[2]}" + (f" — {usan[p]}" if p in usan else "") for p in van]
            if len(piezas) > len(van):
                lineas.append(f"    … y {len(piezas) - len(van)} piezas más")
        partes.append("\n".join(lineas))
    apariciones = []
    for n, lugares in busqueda.apariciones(citados, carpeta, set(existen)).items():
        for ruta, num, cuerpo in lugares:
            ruta = os.path.realpath(ruta)
            ruta = os.path.relpath(ruta, base) if ruta.startswith(base + os.sep) else ruta
            apariciones.append(f"- {n}: {ruta}:{num} {cuerpo[:110]}")
    if not partes and not apariciones:
        return "", None
    texto = "PAQUETE LOCAL (rutas y líneas sacadas por código; las frases son de Nemotron)\n"
    if partes:
        texto += "Archivos del encargo y tramos que importan:\n" + "\n".join(partes) + "\n"
    if len(existen) > MAX_ARCHIVOS:
        texto += f"… y {len(existen) - MAX_ARCHIVOS} archivos más que nombra el encargo.\n"
    if apariciones:
        texto += "Dónde aparecen los nombres del encargo:\n" + "\n".join(apariciones) + "\n"
    if faltan:
        texto += "Nombrados que no aparecen en la carpeta de trabajo: " + ", ".join(faltan[:12]) + "\n"
    texto = texto[:MAX_PAQUETE] + "Lee esos tramos, no los archivos enteros, y programa."
    return texto, error


if __name__ == "__main__":  # vista previa sin modelo: python3 preparar.py "<encargo>" <carpeta>
    import sys
    print(json.dumps({"programar": es_programar(sys.argv[1], sys.argv[2])}))
    print(paquete(sys.argv[1], sys.argv[2], lambda m: None)[0])
