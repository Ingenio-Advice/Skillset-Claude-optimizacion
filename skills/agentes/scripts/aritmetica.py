"""Aritmética exacta, sin modelo: una calculadora para los agentes locales y la revisión de las
operaciones que escriben («a × b = c»). Ningún modelo decide si una cuenta da."""
import ast
import itertools
import re
from fractions import Fraction

NUM = r"\d+(?:[.,]\d+)*"
FICHA = re.compile(rf"{NUM}|[-+*/()=~%\n|;:]")
OPERADORES = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
              ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b}
# Con estas unidades un 1000 o un 60 de diferencia puede ser conversión y no error.
CONVIERTE = re.compile(r"\b(mm|cm|km|kg|g|gr|l|lt|ton|t|min|minutos|horas?|h|s|seg)\b", re.I)
FACTORES = {Fraction(b) ** s for b in (10, 100, 1000, 10**4, 10**6, 60, 3600) for s in (1, -1)}


def _evaluar(expr, valores=None):
    def ir(n):
        if isinstance(n, ast.Expression):
            return ir(n.body)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            return Fraction(ast.get_source_segment(expr, n).replace("_", ""))
        if isinstance(n, ast.Name) and valores and n.id in valores:
            return valores[n.id]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return -ir(n.operand) if isinstance(n.op, ast.USub) else ir(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in OPERADORES:
            return OPERADORES[type(n.op)](ir(n.left), ir(n.right))
        raise ValueError("solo números, + - * / y paréntesis")
    return ir(ast.parse(expr, mode="eval"))


def _decimal(f):
    if f.denominator == 1:
        return str(f.numerator)
    return f"{float(f):.6f}".rstrip("0").rstrip(".")


def calcular(expresion):
    """Resultado exacto de una expresión con + - * / y paréntesis; punto decimal, sin miles."""
    e = re.sub(r"[×·]", "*", str(expresion)).replace("÷", "/").replace("−", "-").strip()
    e = re.sub(r"\s*=\s*[A-Za-z_]*\s*$", "", e)  # «a*b = total»: el nombre sobra
    if "," in e or re.search(r"\d\.\d+\.\d", e):
        return "ERROR: escribe los números sin separador de miles y con punto decimal (612500, 0.40)"
    e = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", e)
    if len(e) > 1000:
        return "ERROR: expresión demasiado larga; pártela"
    try:
        return f"{e} = {_decimal(_evaluar(e))} {MARCA}"
    except ZeroDivisionError:
        return "ERROR: división por cero"
    except (SyntaxError, ValueError, RecursionError) as x:
        return f"ERROR: expresión inválida: {x}"


MARCA = "(el punto se leyó como decimal)"


def sin_miles(texto):
    """Números en formato colombiano → de calculadora: «1.850» es 1850 y «0,40» es 0.40."""
    t = re.sub(r"(?<![\d.,])[1-9]\d{0,2}(?:\.\d{3})+(?![\d.]\d|\d)", lambda m: m.group().replace(".", ""), texto)
    return re.sub(r"(?<![\d,])(\d+),(\d+)(?![\d,]\d|\d)", r"\1.\2", t)


def llamadas_en_texto(texto):
    """Expresiones de `calcular` que el modelo escribió como texto en vez de llamar la herramienta."""
    t = re.sub(r"<[^<>\n]{0,14}>|[\"'`«»]", " ", texto or "")
    sal = []
    for m in re.finditer(r"\bcalcular\b([\s({:]*)(?:expresi[oó]n)?[\s:=]*([\d(][\d+\-*/×().%\s]*)", t):
        # Se conservan los paréntesis de apertura: que envuelvan toda la expresión no la cambia.
        e = "(" * m.group(1).count("(") + " ".join(m.group(2).split())
        while e.endswith(")") and e.count(")") > e.count("("):
            e = e[:-1].strip()
        e += ")" * (e.count("(") - e.count(")"))
        if re.search(r"\d\s*%?\s*\)*\s*[-+*/×]", e):
            sal.append(e)
    return sal


def ultimo_calculado(evidencia):
    """El último resultado que dio `calcular` en la evidencia del agente; None si no la usó."""
    r = re.findall(r"= (-?\d+(?:\.\d+)?) " + re.escape(MARCA), evidencia or "")
    return Fraction(r[-1]) if r else None


def aparece(valor, texto):
    """¿Está ese valor en el texto, con cualquier separador y redondeado al peso o al centésimo?"""
    tol = Fraction(1) if abs(valor) >= 1000 else Fraction(1, 100)
    return any(abs(abs(valor) - v) <= tol for f in re.findall(NUM, texto or "") for v, _ in lecturas(f))


def lecturas(ficha):
    """[(valor, decimales)] posibles: «612,500» puede ser 612.500 o 612,5."""
    seps = re.findall(r"[.,]", ficha)
    if not seps:
        return [(Fraction(ficha), 0)]
    miles = re.fullmatch(r"[1-9]\d{0,2}(?:([.,])\d{3})(?:\1\d{3})*", ficha)
    sal = []
    if miles:
        sal.append((Fraction(re.sub(r"[.,]", "", ficha)), 0))
    entero, dec = re.split(r"[.,](?=\d+$)", ficha)
    if len(seps) == 1 or (seps[-1] not in seps[:-1] and len(set(seps[:-1])) == 1):
        entero = re.sub(r"[.,]", "", entero)
        sal.append((Fraction(f"{entero}.{dec}"), len(dec)))
    return sal


def _limpiar(texto):
    t = re.sub(r"\\(?:text|mathrm|mathbf|textbf)\s*\{([^{}]*)\}", r" \1 ", texto)
    t = re.sub(r"\\(?:times|cdot)", "×", t).replace("\\approx", "≈").replace("\\%", "%").replace("\\div", "/")
    t = re.sub(r"\^\s*\{?\s*[23]\s*\}?|[²³]|(?<=[a-zA-Z])[23]\b", " ", t)
    t = re.sub(r"\\[a-zA-Z]+|\\.", " ", t).replace("**", " ").replace("$", " ")
    t = re.sub(r"/\s*(?=[A-Za-z])", " ", t)  # «pesos/m³» es unidad, no división
    t = re.sub(r"(?<=[\d\s)])[xX×·*](?=[\s\d(])", " * ", t)
    return t.replace("÷", "/").replace("−", "-").replace("–", "-").replace("≈", " ~ ")


def _expresion(fichas):
    """La expresión bien formada más larga que termina en el «=»; None si no opera nada."""
    i, hondo, espera = len(fichas), 0, True  # espera: hacia atrás falta un número o «)»
    while i > 0:
        f = fichas[i - 1]
        if f == "%" and espera and i > 1 and fichas[i - 2][0].isdigit():
            i -= 1
            continue
        if f[0].isdigit() or f == ")":
            if not espera:
                break
            hondo += f == ")"
            espera = f == ")"
        elif f in "+-*/":
            if espera:
                break
            espera = True
        elif f == "(":
            if espera or not hondo:
                break
            hondo -= 1
        else:
            break
        i -= 1
    e = fichas[i:]
    while e and e[0] in "+-*/":
        e = e[1:]
    return e if any(x in "+-*/" for x in e) else None


def _cuadra(expr, final, aproximado):
    """(cuadra, correcto): basta una lectura de los números que haga cierta la igualdad."""
    nums = [f for f in expr if f[0].isdigit()]
    if len(nums) > 40:
        return None, None
    it = iter(range(len(nums)))
    fuente = re.sub(r"(v\d+)\s*%", r"(\1/100)", " ".join(f"v{next(it)}" if f[0].isdigit() else f for f in expr))
    correcto = None
    for combo in itertools.islice(itertools.product(*map(lecturas, nums), lecturas(final)), 4096):
        *ops, (fin, dfin) = combo
        base = {f"v{i}": v for i, (v, _) in enumerate(ops)}
        try:
            val = _evaluar(fuente, base)
            # Si el resultado exacto cabe en los decimales escritos, no hay redondeo que perdonar.
            tol = Fraction(1, 10**dfin) if (val * 10**dfin).denominator != 1 else Fraction(0)
            for i, (v, d) in enumerate(ops):  # un operando ya redondeado arrastra su redondeo
                if d and len(nums[i].strip("0.,").replace(".", "").replace(",", "")) >= 3:
                    tol += abs(_evaluar(fuente, {**base, f"v{i}": v + Fraction(1, 2 * 10**d)}) - val)
        except (ZeroDivisionError, SyntaxError, ValueError):
            return None, None
        if aproximado:
            tol = max(tol, abs(val) / 200)
        if abs(val - fin) <= tol:
            return True, val
        if correcto is None or abs(val - fin) < abs(correcto[0] - correcto[1]):
            correcto = (val, fin)
    return (False, correcto) if correcto else (None, None)


def revisar(texto):
    """(errores, comprobadas). errores: frases con la operación y su resultado correcto."""
    errores, bien = [], 0
    for linea in _limpiar(texto or "").split("\n"):
        partes = list(FICHA.finditer(linea))
        fichas = [m.group() for m in partes]
        for k, f in enumerate(fichas[:-1]):
            if f not in "=~" or not fichas[k + 1][0].isdigit():
                continue
            if k + 2 < len(fichas) and fichas[k + 2] in "+*/%-" and "=" in fichas[k + 2:]:
                continue  # el lado derecho también es una operación: se revisa en su propio «=»
            cola = linea[partes[k + 1].end():]
            if re.match(r"\s*(mil\b|mill|M\b|MM\b|k\b|%)", cola):
                continue
            expr = _expresion([x for x in fichas[:k]])
            if not expr:
                continue
            si, dato = _cuadra(expr, fichas[k + 1], f == "~")
            if si:
                bien += 1
            elif si is False:
                val, fin = dato
                if fin and val / fin in FACTORES and CONVIERTE.search(linea):
                    continue
                errores.append(f"{' '.join(expr)} = {_decimal(val)}, no {fichas[k + 1]}")
    return list(dict.fromkeys(errores)), bien
