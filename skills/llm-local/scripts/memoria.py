"""Memoria de ejemplos (Etapa 3, nivel 2): pocos ejemplos por parecido para los modelos locales.

Guarda solo resultados que pasaron la verificación determinista del servidor MCP (de Nemotron,
Qwen3 o Haiku) y, ante una tarea nueva, devuelve los k ejemplos más parecidos del mismo tipo y la
misma «clave» (p. ej. el mismo juego de etiquetas o el mismo esquema). El parecido es el coseno
entre embeddings de Ollama (/api/embed), calculado en Python puro.

Reglas:
- Los datos viven en SQLite fuera de git (~/.claude/memoria-local/ejemplos.sqlite por defecto).
- Un ejemplo `privado` solo se usa en tareas privadas (que nunca salen del Mac). Una tarea no
  privada puede escalar a la API, así que su prompt local solo lleva ejemplos no privados.
- Nunca se devuelve como ejemplo la misma entrada que se está resolviendo (sin fuga).
- Si falta el modelo de embeddings o Ollama está apagado: sin ejemplos, igual que antes.

Solo biblioteca estándar.
"""
import array
import contextlib
import hashlib
import math
import os
import sqlite3
import sys
import time

MODELO_EMBED = os.environ.get("LOCAL_MODELO_EMBED", "qwen3-embedding:0.6b")
K = int(os.environ.get("LOCAL_MEMORIA_K", "3"))
MIN_PARECIDO = float(os.environ.get("LOCAL_MEMORIA_MIN", "0.5"))
MAX_POR_CLAVE = 5000          # ejemplos que se conservan por (tipo, clave); se borran los viejos
MAX_CHARS_EMBED = 4000        # caracteres de la entrada que se mandan al modelo de embeddings

# LOCAL_MEMORIA: "on" (lee y guarda), "guardar" (solo guarda), "off" (ni lee ni guarda).
_modo = os.environ.get("LOCAL_MEMORIA", "on").strip().lower()
LEER = _modo == "on"
GUARDAR = _modo in ("on", "guardar")
# Tipos de tarea sin memoria (ni leen ni guardan). Por defecto, clasificar: su verificación solo
# revisa que la etiqueta esté en la lista, así que guarda también etiquetas equivocadas y la
# medición del 19-dic-2026 bajó de 88,3 % a 85,0 % con memoria. "" la prende en todos.
SIN_MEMORIA = {t.strip() for t in os.environ.get("LOCAL_MEMORIA_SIN", "clasificar").split(",")
               if t.strip()}


def activa(tipo):
    """¿Este tipo de tarea usa la memoria de ejemplos?"""
    return (LEER or GUARDAR) and tipo not in SIN_MEMORIA


def ruta_db():
    if os.environ.get("LOCAL_MEMORIA_DB"):
        return os.environ["LOCAL_MEMORIA_DB"]
    if os.environ.get("LOCAL_MCP_CACHE"):  # pruebas: aislado del registro real
        return os.path.join(os.environ["LOCAL_MCP_CACHE"], "ejemplos.sqlite")
    return os.path.expanduser("~/.claude/memoria-local/ejemplos.sqlite")


_ESQUEMA = """
CREATE TABLE IF NOT EXISTS ejemplos (
  id INTEGER PRIMARY KEY,
  tipo TEXT NOT NULL,
  clave TEXT NOT NULL,
  huella TEXT NOT NULL UNIQUE,
  entrada TEXT NOT NULL,
  salida TEXT NOT NULL,
  privado INTEGER NOT NULL,
  nivel TEXT NOT NULL,
  modelo_embed TEXT NOT NULL,
  vector BLOB NOT NULL,
  fecha REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ej_tipo ON ejemplos(tipo, clave, modelo_embed);
"""


@contextlib.contextmanager
def _conexion():
    ruta = ruta_db()
    os.makedirs(os.path.dirname(ruta), mode=0o700, exist_ok=True)
    nueva = not os.path.exists(ruta)
    con = sqlite3.connect(ruta, timeout=30)
    if nueva:  # puede guardar datos privados: solo el usuario lo lee
        with contextlib.suppress(OSError):
            os.chmod(ruta, 0o600)
    try:
        con.executescript(_ESQUEMA)
        yield con
        con.commit()
    finally:
        con.close()


def huella(tipo, clave, entrada):
    return hashlib.sha256(f"{tipo}\x00{clave}\x00{entrada}".encode("utf-8")).hexdigest()


def clave_de(*partes):
    """Clave corta y estable a partir de lo que define la tarea (etiquetas, esquema, ...)."""
    return hashlib.sha256("\x00".join(str(p) for p in partes).encode("utf-8")).hexdigest()[:16]


def normalizar(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _a_blob(v):
    return array.array("f", v).tobytes()


def _de_blob(b):
    a = array.array("f")
    a.frombytes(b)
    return a


def guardar(tipo, clave, entrada, salida, vector, privado, nivel, modelo_embed=None):
    """Guarda (o reemplaza) un ejemplo verificado. Sin vector no se guarda. Devuelve True si guardó."""
    if not GUARDAR or tipo in SIN_MEMORIA or not vector or not entrada or not salida:
        return False
    modelo_embed = modelo_embed or MODELO_EMBED
    try:
        with _conexion() as con:
            con.execute(
                "INSERT INTO ejemplos(tipo, clave, huella, entrada, salida, privado, nivel, "
                "modelo_embed, vector, fecha) VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(huella) DO UPDATE SET salida=excluded.salida, "
                "privado=MAX(privado, excluded.privado), nivel=excluded.nivel, "
                "modelo_embed=excluded.modelo_embed, vector=excluded.vector, fecha=excluded.fecha",
                (tipo, clave, huella(tipo, clave, entrada), entrada, salida, int(bool(privado)),
                 nivel, modelo_embed, _a_blob(normalizar(vector)), time.time()))
            n = con.execute("SELECT COUNT(*) FROM ejemplos WHERE tipo=? AND clave=?",
                            (tipo, clave)).fetchone()[0]
            if n > MAX_POR_CLAVE:
                con.execute("DELETE FROM ejemplos WHERE id IN (SELECT id FROM ejemplos WHERE "
                            "tipo=? AND clave=? ORDER BY fecha LIMIT ?)",
                            (tipo, clave, n - MAX_POR_CLAVE))
        return True
    except sqlite3.Error as e:
        print(f"[memoria] no se pudo guardar: {e}", file=sys.stderr)
        return False


def buscar(tipo, clave, entrada, vector, permitir_privados, k=None, minimo=None,
           modelo_embed=None):
    """Los k ejemplos más parecidos: [{"entrada", "salida", "parecido", "privado", "nivel"}].

    Excluye la misma entrada (huella igual) y, si `permitir_privados` es falso, los privados."""
    if not LEER or tipo in SIN_MEMORIA or not vector:
        return []
    k = K if k is None else k
    minimo = MIN_PARECIDO if minimo is None else minimo
    modelo_embed = modelo_embed or MODELO_EMBED
    q = normalizar(vector)
    propia = huella(tipo, clave, entrada)
    sql = ("SELECT entrada, salida, privado, nivel, vector, huella FROM ejemplos "
           "WHERE tipo=? AND clave=? AND modelo_embed=?" + ("" if permitir_privados else " AND privado=0"))
    try:
        with _conexion() as con:
            filas = con.execute(sql, (tipo, clave, modelo_embed)).fetchall()
    except sqlite3.Error as e:
        print(f"[memoria] no se pudo leer: {e}", file=sys.stderr)
        return []
    puntuados = []
    for entrada_e, salida_e, priv, nivel, blob, h in filas:
        if h == propia:
            continue
        v = _de_blob(blob)
        if len(v) != len(q):
            continue
        sim = sum(a * b for a, b in zip(q, v))
        if sim >= minimo:
            puntuados.append((sim, entrada_e, salida_e, priv, nivel))
    puntuados.sort(key=lambda x: -x[0])
    return [{"entrada": e, "salida": s, "parecido": round(sim, 4), "privado": bool(p), "nivel": n}
            for sim, e, s, p, n in puntuados[:k]]


def contar():
    """{(tipo, privado): n} para el estado de la memoria."""
    try:
        with _conexion() as con:
            return {(t, bool(p)): n for t, p, n in con.execute(
                "SELECT tipo, privado, COUNT(*) FROM ejemplos GROUP BY tipo, privado")}
    except sqlite3.Error:
        return {}


if __name__ == "__main__":
    print(f"Memoria de ejemplos: {ruta_db()}")
    print(f"Modelo de embeddings: {MODELO_EMBED} · modo: {_modo} · k={K} · parecido mínimo={MIN_PARECIDO}")
    cuentas = contar()
    if not cuentas:
        print("Sin ejemplos guardados.")
    for (tipo, privado), n in sorted(cuentas.items()):
        print(f"  {tipo:<12} {'privados' if privado else 'normales':<9} {n}")
