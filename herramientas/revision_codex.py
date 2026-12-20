#!/usr/bin/env python3
"""Revisión barata del diff de la rama con Codex, antes del push (etapa E4 del enrutador de cupos).

Complementa al agente `revisor` (Haiku); no lo reemplaza. Corre `codex exec review` en modo
solo lectura contra la rama base y devuelve solo los hallazgos, en pocas líneas.

    python3 herramientas/revision_codex.py [--repo .] [--base main] [--nivel terra-medium]

Reglas:
- Repo con `.sin-codex` en la raíz → no se manda nada a Codex (datos privados o confidenciales).
- Diff que toca archivos de secretos (.env, llaves, credenciales) → tampoco.
- Interruptor de Codex apagado o cupo casi lleno (`cupos.disponible`) → se sigue sin Codex.
- Nunca usa modos de escritura ni `--dangerously-bypass-approvals-and-sandbox`.
- Cada revisión queda en el registro (`~/Library/Caches/agentes/registro.jsonl`) con tokens y cupo.

Lo omitido sale con código 0 y una línea: nunca bloquea el push. Error de Codex: código 1.
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

AQUI = Path(__file__).resolve().parent

# Pasos medidos en benchmarks/codex-vs-claude-2026-12/medir.py (los mismos que E2 en codex_delegar).
NIVELES = {
    "terra-medium": ("gpt-6.1-terra", "medium"),
    "sol-medium": ("gpt-6.2-sol", "medium"),
    "astra-high": ("gpt-6.3-astra", "high"),
}
NIVEL_POR_DEFECTO = "terra-medium"
PRECIOS = {  # USD por millón de tokens: (entrada, entrada en caché, salida)
    "gpt-6.1-terra": (1.0, 0.05, 5.0),
    "gpt-6.2-sol": (2.0, 0.10, 10.0),
    "gpt-6.3-astra": (8.0, 0.40, 40.0),
}
CREDITOS_POR_USD = 25
TIMEOUT = 600
MAX_LINEAS = 15
MARCA_PRIVADO = ".sin-codex"
# Banderas que este script nunca debe pasar a Codex.
PROHIBIDAS = ("--dangerously-bypass-approvals-and-sandbox", "--dangerously-bypass-hook-trust",
              "danger-full-access", "workspace-write", "--full-auto", "--yolo")
_SECRETO = re.compile(
    r"(^|/)(\.env(\.[^/]*)?|[^/]*\.(pem|key|p12|pfx|keystore|jks)|id_(rsa|ed25519|ecdsa|dsa)(\.pub)?"
    r"|credentials?(\.json)?|\.?secrets?(\.(json|ya?ml|toml|env|txt))?|auth\.json|\.netrc|\.npmrc|\.pypirc)$", re.I)
_EJEMPLO = re.compile(r"\.(example|sample|template|dist)$", re.I)


# ── piezas comunes (por unificar con codex_delegar de E2) ─────────────────────
def cargar_cupos():
    ruta = Path(os.environ.get("CUPOS_PY") or AQUI / "cupos.py")
    if not ruta.is_file():
        return None
    spec = importlib.util.spec_from_file_location("cupos", ruta)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def binario_codex():
    for var in ("REVISION_CODEX_BIN", "CUPOS_CODEX_BIN", "LOCAL_CODEX_BIN"):
        if os.environ.get(var):
            return os.environ[var]
    return shutil.which("codex") or ("/opt/homebrew/bin/codex" if os.path.exists("/opt/homebrew/bin/codex") else None)


def cupo_codex(cupos):
    """Porcentaje usado de la ventana más gastada, o None si no se conoce."""
    if cupos is None:
        return None
    try:
        lec = cupos.leer("codex")
    except Exception:
        return None
    if not lec.get("conocido"):
        return None
    usados = [v.get("usado") for v in lec.get("ventanas", {}).values() if v.get("usado") is not None]
    return max(usados) if usados else None


def usage_codex(stdout):
    """Suma el `usage` de los eventos turn.completed del JSONL de `codex exec --json`."""
    tok = {"entrada": 0, "cache": 0, "salida": 0, "razonamiento": 0}
    for linea in stdout.splitlines():
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "turn.completed":
            continue
        u = ev.get("usage") or {}
        tok["entrada"] += int(u.get("input_tokens") or 0)
        tok["cache"] += int(u.get("cached_input_tokens") or 0)
        tok["salida"] += int(u.get("output_tokens") or 0)
        tok["razonamiento"] += int(u.get("reasoning_output_tokens") or 0)
    return tok


def _sesiones_codex():
    return Path(os.environ.get("CUPOS_CODEX_SESSIONS") or Path.home() / ".codex" / "sessions")


def usage_rollout_review(raiz, desde):
    """`codex exec review` revisa en un subhilo (`source: {subagent: review}`) cuyo uso no sale en el
    `--json` del hilo padre. Lo busca en los rollouts escritos desde `desde` con el mismo cwd."""
    tok = {"entrada": 0, "cache": 0, "salida": 0, "razonamiento": 0}
    try:
        candidatos = [f for f in _sesiones_codex().glob("*/*/*/rollout-*.jsonl") if f.stat().st_mtime >= desde - 1]
    except OSError:
        return tok
    for f in candidatos:
        meta, total = None, None
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for linea in fh:
                    try:
                        ev = json.loads(linea)
                    except ValueError:
                        continue
                    p = ev.get("payload") or {}
                    if ev.get("type") == "session_meta" and meta is None:
                        meta = p
                    elif p.get("type") == "token_count":
                        total = ((p.get("info") or {}).get("total_token_usage")) or total
        except OSError:
            continue
        fuente = (meta or {}).get("source")
        if not (isinstance(fuente, dict) and fuente.get("subagent") == "review"):
            continue
        if (meta or {}).get("cwd") != str(raiz) or not total:
            continue
        tok["entrada"] += int(total.get("input_tokens") or 0)
        tok["cache"] += int(total.get("cached_input_tokens") or 0)
        tok["salida"] += int(total.get("output_tokens") or 0)
        tok["razonamiento"] += int(total.get("reasoning_output_tokens") or 0)
    return tok


def costo_codex(tok, modelo):
    pin, pcache, pout = PRECIOS[modelo]
    sin_cache = max(tok["entrada"] - tok["cache"], 0)
    usd = (sin_cache * pin + tok["cache"] * pcache + tok["salida"] * pout) / 1e6
    return round(usd, 6), round(usd * CREDITOS_POR_USD, 3)


def registrar(fila, cupos=None):
    ruta = None
    if cupos is not None and hasattr(cupos, "_registro"):
        ruta = cupos._registro()
    ruta = Path(ruta or os.environ.get("CUPOS_REGISTRO")
                or Path.home() / "Library" / "Caches" / "agentes" / "registro.jsonl")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fila = {"fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"), **fila}
    with open(ruta, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(fila, ensure_ascii=False) + "\n")


def correr(cmd, cwd, timeout):
    """Corre sin stdin, mata el grupo de procesos si se pasa del tiempo. → (código, stdout, stderr)."""
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        out, err = proc.communicate()
        return None, out or "", err or ""


# ── git ───────────────────────────────────────────────────────────────────────
def _git(raiz, *args):
    r = subprocess.run(["git", "-C", str(raiz), *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def raiz_repo(repo):
    salida = _git(repo, "rev-parse", "--show-toplevel")
    return Path(salida) if salida else None


def resolver_base(raiz, base):
    for cand in (base, "origin/" + base):
        if _git(raiz, "rev-parse", "--verify", "--quiet", cand + "^{commit}"):
            return cand
    return None


def archivos_cambiados(raiz, base):
    nombres = set()
    # --no-renames: un renombrado lista el nombre viejo y el nuevo, para revisar los dos.
    for args in (("diff", "--name-only", "--no-renames", base + "...HEAD"),) + _SIN_COMMIT:
        nombres.update(x for x in (_git(raiz, *args) or "").splitlines() if x)
    return sorted(nombres)


_SIN_COMMIT = (("diff", "--name-only", "--no-renames", "HEAD"), ("ls-files", "--others", "--exclude-standard"))


def sin_commit(raiz):
    """Archivos con cambios sin commit: se revisan por secretos, pero `--base` no los manda a Codex."""
    nombres = set()
    for args in _SIN_COMMIT:
        nombres.update(x for x in (_git(raiz, *args) or "").splitlines() if x)
    return sorted(nombres)


def secretos(archivos):
    return [a for a in archivos if _SECRETO.search(a) and not _EJEMPLO.search(a)]


# ── hallazgos ─────────────────────────────────────────────────────────────────
def _buscar_findings(obj):
    if isinstance(obj, dict):
        if isinstance(obj.get("findings"), list):
            return obj["findings"]
        for v in obj.values():
            hallado = _buscar_findings(v)
            if hallado is not None:
                return hallado
    elif isinstance(obj, list):
        for v in obj:
            hallado = _buscar_findings(v)
            if hallado is not None:
                return hallado
    return None


def _linea_finding(f, raiz):
    prioridad = f.get("priority")
    etiqueta = "[P%s] " % prioridad if prioridad is not None else ""
    loc = f.get("code_location") or {}
    ruta = loc.get("absolute_file_path") or loc.get("path") or ""
    if ruta and raiz and ruta.startswith(str(raiz) + "/"):
        ruta = ruta[len(str(raiz)) + 1:]
    rango = loc.get("line_range") or {}
    donde = "%s:%s" % (ruta, rango.get("start")) if ruta and rango.get("start") else ruta
    titulo = re.sub(r"^\[P\d\]\s*", "", (f.get("title") or "").strip())
    return ("%s%s%s" % (etiqueta, titulo, " — " + donde if donde else "")).strip()


def hallazgos(stdout, ultimo_mensaje, raiz=None, max_lineas=MAX_LINEAS):
    """→ (n_hallazgos o None si no se sabe, líneas cortas para mostrar)."""
    for linea in stdout.splitlines():
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        lista = _buscar_findings(ev)
        if lista is not None:
            lineas = [_linea_finding(f, raiz) for f in lista if isinstance(f, dict)]
            return len(lineas), [x[:200] for x in lineas[:max_lineas]]
    texto = [x.rstrip() for x in (ultimo_mensaje or "").splitlines() if x.strip()]
    marcados = [x for x in texto if re.match(r"^\s*(?:[-*]\s*)?\[P[0-3]\]", x)]
    n = len(marcados) if marcados else None
    elegidas = marcados or texto
    if raiz:
        elegidas = [x.replace(str(raiz) + "/", "") for x in elegidas]
    lineas = [x.strip()[:200] for x in elegidas[:max_lineas]]
    if len(elegidas) > max_lineas:
        lineas.append("… (%d líneas más)" % (len(elegidas) - max_lineas))
    return n, lineas


# ── principal ─────────────────────────────────────────────────────────────────
def comando(binario, raiz, modelo, esfuerzo, base, salida):
    cmd = [binario, "exec", "-s", "read-only", "-C", str(raiz), "review",
           "-m", modelo, "-c", 'model_reasoning_effort="%s"' % esfuerzo,
           "--base", base, "--json", "-o", salida]
    malas = [x for x in cmd if any(p in x for p in PROHIBIDAS)]
    if malas:
        raise RuntimeError("bandera prohibida en el comando de Codex: %s" % malas)
    return cmd


def revisar(repo=".", base="main", nivel=NIVEL_POR_DEFECTO, timeout=TIMEOUT, salida=print):
    """Devuelve (código, fila_registrada_o_None). Imprime solo líneas cortas."""
    if nivel not in NIVELES:
        salida("Nivel desconocido: %s (usa %s)." % (nivel, ", ".join(NIVELES)))
        return 2, None
    modelo, esfuerzo = NIVELES[nivel]
    cupos = cargar_cupos()
    base_fila = {"modelo": modelo, "nivel": nivel, "evento": "revision", "tipo": "codex_review",
                 "proveedor": "codex", "tarea_id": "revision-codex"}

    raiz = raiz_repo(repo)
    if raiz is None:
        salida("Revisión de Codex omitida: %s no es un repo git." % repo)
        return 0, None
    base_fila["repo"] = raiz.name
    if (raiz / MARCA_PRIVADO).exists():
        salida("Revisión de Codex omitida: repo privado (%s); los datos privados no van a Codex." % MARCA_PRIVADO)
        fila = {**base_fila, "resultado": "privado", "exito": False}
        registrar(fila, cupos)
        return 0, fila
    base_real = resolver_base(raiz, base)
    if base_real is None:
        salida("Revisión de Codex omitida: no hallo la rama base %s." % base)
        return 0, None
    archivos = archivos_cambiados(raiz, base_real)
    if not archivos:
        salida("Revisión de Codex omitida: sin cambios contra %s." % base_real)
        return 0, None
    sensibles = secretos(archivos)
    if sensibles:
        salida("Revisión de Codex omitida: el diff toca archivos de secretos (%s)." % ", ".join(sensibles[:3]))
        fila = {**base_fila, "resultado": "secretos", "exito": False}
        registrar(fila, cupos)
        return 0, fila
    if cupos is not None and not cupos.disponible("codex", cupos.costo_estimado(modelo)):
        salida("Revisión de Codex omitida: Codex no está disponible (interruptor apagado o cupo casi lleno).")
        fila = {**base_fila, "resultado": "sin_cupo", "exito": False}
        registrar(fila, cupos)
        return 0, fila
    binario = binario_codex()
    if not binario:
        salida("Revisión de Codex omitida: no encuentro el binario `codex`.")
        return 0, None

    cupo_antes = cupo_codex(cupos)
    with tempfile.TemporaryDirectory(prefix="revision-codex-") as tmp:
        ultimo = os.path.join(tmp, "ultimo.md")
        cmd = comando(binario, raiz, modelo, esfuerzo, base_real, ultimo)
        t0, inicio = time.monotonic(), time.time()
        codigo, out, err = correr(cmd, str(raiz), timeout)
        segundos = round(time.monotonic() - t0, 1)
        texto = Path(ultimo).read_text(encoding="utf-8", errors="replace") if os.path.exists(ultimo) else ""
    cupo_despues = cupo_codex(cupos)
    tok = usage_codex(out)
    if not any(tok.values()):
        tok = usage_rollout_review(raiz, inicio)
    usd, creditos = costo_codex(tok, modelo)
    exito = codigo == 0
    resultado = "ok" if exito else ("timeout" if codigo is None else "error")
    n, lineas = hallazgos(out, texto, raiz) if exito else (None, [])
    fila = {**base_fila, "prompt_eval_count": tok["entrada"], "eval_count": tok["salida"],
            "segundos": segundos, "costo_usd": usd, "creditos": creditos, "tokens": tok,
            "resultado": resultado, "exito": exito, "hallazgos": n, "base": base_real,
            "cupo_antes": cupo_antes, "cupo_despues": cupo_despues}
    registrar(fila, cupos)

    cupo = ""
    if cupo_antes is not None or cupo_despues is not None:
        cupo = " · cupo %s→%s %%" % (_pct(cupo_antes), _pct(cupo_despues))
    total = tok["entrada"] + tok["salida"]
    if not exito:
        motivo = "se pasó de %d s" % timeout if codigo is None else "salió con %s" % codigo
        detalle = (err.strip().splitlines() or [""])[-1][:160]
        salida("Revisión de Codex fallida (%s): %s%s" % (nivel, motivo, " — " + detalle if detalle else ""))
        return 1, fila
    cuantos = "%d hallazgos" % n if n is not None else "revisión"
    salida("Codex %s revisó %s...HEAD: %s · %s tok · %.2f créditos%s" % (
        nivel, base_real, cuantos, _miles(total), creditos, cupo))
    if n == 0 and not lineas:
        salida("  Sin hallazgos.")
    for x in lineas:
        salida("  " + x)
    pendientes = sin_commit(raiz)
    if pendientes:
        salida("  Ojo: %d archivo(s) sin commit no entraron en la revisión (solo %s...HEAD)." % (len(pendientes), base_real))
    return 0, fila


def _pct(v):
    return "?" if v is None else ("%g" % round(v, 1))


def _miles(n):
    return "%.1fk" % (n / 1000) if n >= 1000 else str(n)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Revisión barata del diff con Codex (solo lectura).")
    ap.add_argument("--repo", default=".", help="repo a revisar (por defecto, el actual)")
    ap.add_argument("--base", default="main", help="rama base del diff (por defecto main)")
    ap.add_argument("--nivel", default=NIVEL_POR_DEFECTO, choices=sorted(NIVELES),
                    help="paso medido de Codex; astra-high solo si se pide")
    ap.add_argument("--timeout", type=int, default=TIMEOUT, help="segundos máximos (por defecto 600)")
    a = ap.parse_args(argv)
    codigo, _ = revisar(a.repo, a.base, a.nivel, a.timeout)
    return codigo


if __name__ == "__main__":
    sys.exit(main())
