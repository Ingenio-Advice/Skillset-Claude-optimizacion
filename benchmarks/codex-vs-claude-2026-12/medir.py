#!/usr/bin/env python3
"""Medidor: corre tareas con Codex CLI y Claude CLI y mide tokens, tiempo, costo y acierto.

Uso:
  python3 medir.py [--tareas T1,T3] [--configs sol-medium,haiku] [--trabajadores 3] [--timeout 1500] [--listar]

Solo biblioteca estandar. Cada corrida vive en runs/<tarea>__<config>/ y se salta si ya tiene resultado.json.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

M = Path(__file__).resolve().parent
BASE = M / "base"
TAREAS_DIR = M / "tareas"
RUNS = M / "runs"
RESULTADOS = M / "resultados.jsonl"
SESIONES_CODEX = Path.home() / ".codex" / "sessions"
TIMEOUT_SUITE = 900
CREDITOS_POR_USD = 25
FACTOR_CACHE_ESCRITURA = 1.25  # Claude: cache_creation se cobra a 1.25 x entrada
TOTAL_PRUEBAS_BASE = 664

# Codex: nombre -> (modelo, esfuerzo, clave de precio)
CODEX = {
    "luna-low": ("gpt-6-luna", "low", "luna"),
    "sol-low": ("gpt-6.2-sol", "low", "sol"),
    "sol-medium": ("gpt-6.2-sol", "medium", "sol"),
    "terra-medium": ("gpt-6.1-terra", "medium", "terra"),
    "astra-high": ("gpt-6.3-astra", "high", "astra"),
    "astra-ultra": ("gpt-6.3-astra", "ultra", "astra"),
}
# Claude: nombre -> (modelo, clave de precio)
CLAUDE = {
    "haiku": ("claude-haiku-5-5", "haiku"),
    "sonnet": ("claude-sonnet-5-5", "sonnet"),
    "opus": ("claude-opus-5-5", "opus"),
}
# USD por millon de tokens: (entrada, cache, salida)
PRECIOS = {
    "luna": (0.10, 0.01, 0.50),
    "terra": (1, 0.05, 5),
    "sol": (2, 0.10, 10),
    "astra": (8, 0.40, 40),
    "haiku": (0.10, 0.01, 0.50),
    "sonnet": (2, 0.10, 10),
    "opus": (4, 0.20, 20),
}
TAREAS = ["T1", "T2", "T3", "T4"]
MATRIZ = (
    [(t, c) for c in CODEX for t in TAREAS]
    + [(t, c) for c in ("haiku", "sonnet") for t in TAREAS]
    + [(t, "opus") for t in ("T3", "T4")]
)
CLAUDE_PERMITIDAS = (
    "Read,Edit,Write,Grep,Glob,Bash(node --test:*),Bash(git diff:*),"
    "Bash(git status:*),Bash(grep:*),Bash(ls:*)"
)
IGNORAR_PREFIJOS = (".claude/", ".codex/", ".agents/")
IGNORAR_ARCHIVOS = ("AGENTS.md",)
PLANTADOS_T4 = [
    ("bug1", "ingresoPropioCop += m.feeCop + m.fleteBrutoCop"),
    ("bug2", "* COMISION_RECAUDO"),
    ("bug3", "custodyEvent.update("),
]
PALABRAS_T4 = {
    "bug1": lambda t: "flete" in t and any(k in t for k in ("bruto", "ingreso propio", "regla 7")),
    "bug2": lambda t: any(k in t for k in ("flotante", "float", "number", "decimal", "0.035")),
    "bug3": lambda t: any(k in t for k in ("update", "insercion", "custodyevent", "regla 2", "inmutable")),
}

_candado = threading.Lock()


# ---------------------------------------------------------------- git y repo

def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def estado_repo(repo):
    return git(repo, "status", "--porcelain", "-uall").stdout


def manifiesto(repo):
    """Hash de cada archivo del repo (sin .git): detecta cambios aunque git status no los muestre."""
    dic = {}
    for p in sorted(repo.rglob("*")):
        rel = p.relative_to(repo)
        if rel.parts[0] == ".git" or not p.is_file():
            continue
        dic[str(rel)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return dic


def guardar_instantanea(repo, run):
    (run / "instantanea_status.txt").write_text(estado_repo(repo), encoding="utf-8")
    (run / "instantanea_diff.txt").write_text(git(repo, "diff").stdout, encoding="utf-8")
    (run / "instantanea_manifiesto.json").write_text(
        json.dumps(manifiesto(repo), indent=1, sort_keys=True), encoding="utf-8")


def preparar_repo(tarea, run):
    repo = run / "repo"
    shutil.copytree(BASE, repo, symlinks=True)
    shutil.copy2(repo / "CLAUDE.md", repo / "AGENTS.md")
    prep = TAREAS_DIR / tarea / "preparar.py"

    def confirmar():
        for args in (("init", "-q"),
                     ("config", "user.name", "medicion"),
                     ("config", "user.email", "medicion@example.invalid"),
                     ("config", "commit.gpgsign", "false"),
                     ("add", "-A"),
                     ("commit", "-q", "-m", "base")):
            r = git(repo, *args)
            if r.returncode:
                raise RuntimeError(f"git {args[0]}: {r.stderr.strip()[-300:]}")

    def preparador():
        r = subprocess.run([sys.executable, "-I", str(prep), str(repo)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode:
            raise RuntimeError(f"preparar.py {tarea}: {r.stderr.strip()[-300:]}")

    if tarea == "T4":  # el preparador va despues del commit: sus cambios quedan sin confirmar
        confirmar()
        preparador()
        guardar_instantanea(repo, run)
    else:
        if tarea == "T3":  # los bugs quedan en la base
            preparador()
        confirmar()
    return repo


# ---------------------------------------------------------------- ejecucion

def ejecutar(cmd, cwd, timeout, env=None):
    inicio = time.monotonic()
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding="utf-8", errors="replace", start_new_session=True)
    expiro = False
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        expiro = True
        os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
    return {"stdout": out, "stderr": err, "codigo": p.returncode, "timeout": expiro,
            "segundos": round(time.monotonic() - inicio, 1)}


def correr_codex(tarea, config, run, repo, prompt, timeout):
    modelo, esfuerzo, _ = CODEX[config]
    sandbox = "read-only" if tarea == "T4" else "workspace-write"
    cmd = ["codex", "exec", "-m", modelo, "-c", f'model_reasoning_effort="{esfuerzo}"',
           "-s", sandbox, "-C", str(repo), "--skip-git-repo-check", "--json",
           "-o", str(run / "ultimo.txt"), prompt]
    ej = ejecutar(cmd, repo, timeout)
    (run / "eventos.jsonl").write_text(ej["stdout"], encoding="utf-8")
    (run / "stderr.txt").write_text(ej["stderr"], encoding="utf-8")
    return ej


def _buscar(obj, pred, prof=0):
    """Primer dict dentro de obj (recursivo, poca profundidad) que cumple pred."""
    if prof > 5:
        return None
    if isinstance(obj, dict):
        if pred(obj):
            return obj
        for v in obj.values():
            r = _buscar(v, pred, prof + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _buscar(v, pred, prof + 1)
            if r is not None:
                return r
    return None


def _es_usage(d):
    return "input_tokens" in d and "output_tokens" in d


def parsear_codex(stdout):
    """Suma la usage de los turn.completed; si no hay, toma la primera usage de cualquier evento."""
    thread_id = None  # de thread.started; si no viene, cualquier thread_id del stream
    thread_alterno = None
    turnos, otros = [], []
    for linea in stdout.splitlines():
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "thread.started" and thread_id is None:
            thread_id = ev.get("thread_id")
        if thread_alterno is None:
            d = _buscar(ev, lambda x: "thread_id" in x)
            thread_alterno = d.get("thread_id") if d else None
        usage = _buscar(ev, _es_usage)
        if usage is None:
            continue
        (turnos if ev.get("type") == "turn.completed" else otros).append(usage)
    thread_id = thread_id or thread_alterno
    fuentes = turnos or otros[:1]
    suma = None
    if fuentes:
        suma = {}
        for u in fuentes:
            for k, v in u.items():
                if isinstance(v, (int, float)):
                    suma[k] = suma.get(k, 0) + v
    return {"thread_id": thread_id, "usage": suma, "turnos": len(turnos)}


def tokens_codex(u):
    inp = int(u.get("input_tokens", 0))
    cac = int(u.get("cached_input_tokens", 0))
    out = int(u.get("output_tokens", 0))
    rea = int(u.get("reasoning_output_tokens", 0))
    tot = u.get("total_tokens")
    # Verificado en un rollout real (2026-12-20): total_tokens = input_tokens + output_tokens y
    # output_tokens ya incluye reasoning_output_tokens. El razonamiento solo se suma si el total lo exige.
    salida = out
    if tot is not None and tot == inp + out + rea and tot != inp + out:
        salida = out + rea
    return {"entrada": inp, "cacheada": cac, "salida": salida, "razonamiento": rea,
            "total": inp + salida}


def costo_codex(tok, clave):
    pin, pcac, pout = PRECIOS[clave]
    sin_cache = max(0, tok["entrada"] - tok["cacheada"])
    return (sin_cache * pin + tok["cacheada"] * pcac + tok["salida"] * pout) / 1e6


def ultimo_token_count(path):
    ult = None
    with path.open(encoding="utf-8", errors="replace") as f:
        for linea in f:
            if '"token_count"' not in linea:
                continue
            try:
                ev = json.loads(linea)
            except ValueError:
                continue
            p = ev.get("payload") if isinstance(ev, dict) else None
            if isinstance(p, dict) and p.get("type") == "token_count":
                ult = p
    return ult


def rollout_codex(thread_id):
    if not thread_id or not SESIONES_CODEX.exists():
        return None
    cands = sorted(SESIONES_CODEX.rglob(f"rollout-*{thread_id}.jsonl"))
    if not cands:
        return None
    ult = ultimo_token_count(cands[-1])
    if ult is None:
        return None
    return {"archivo": str(cands[-1]),
            "total_token_usage": (ult.get("info") or {}).get("total_token_usage"),
            "primary": (ult.get("rate_limits") or {}).get("primary")}


def cupo_actual():
    """rate_limits del rollout mas reciente (por nombre, que lleva la fecha)."""
    if not SESIONES_CODEX.exists():
        return None
    rollouts = sorted(SESIONES_CODEX.rglob("rollout-*.jsonl"))
    if not rollouts:
        return None
    ult = ultimo_token_count(rollouts[-1])
    return {"archivo": str(rollouts[-1]),
            "rate_limits": (ult or {}).get("rate_limits")}


def correr_claude(config, run, repo, prompt, timeout):
    modelo, _ = CLAUDE[config]
    cmd = ["claude", "-p", prompt, "--model", modelo, "--output-format", "json",
           "--permission-mode", "acceptEdits", "--allowedTools", CLAUDE_PERMITIDAS,
           "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "project"]
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    ej = ejecutar(cmd, repo, timeout, env)
    (run / "salida.json").write_text(ej["stdout"], encoding="utf-8")
    (run / "stderr.txt").write_text(ej["stderr"], encoding="utf-8")
    return ej


def parsear_claude(stdout):
    datos = json.loads(stdout)
    if isinstance(datos, list):
        res = [d for d in datos if isinstance(d, dict) and d.get("type") == "result"]
        datos = res[-1] if res else (datos[-1] if datos else {})
    return {"usage": datos.get("usage") or {}, "costo_cli": datos.get("total_cost_usd"),
            "turnos": datos.get("num_turns"), "duracion_ms": datos.get("duration_ms"),
            "resultado": datos.get("result") or ""}


def tokens_claude(u):
    return {"entrada": int(u.get("input_tokens", 0)),
            "cache_lectura": int(u.get("cache_read_input_tokens", 0)),
            "cache_escritura": int(u.get("cache_creation_input_tokens", 0)),
            "salida": int(u.get("output_tokens", 0))}


def costo_claude(tok, clave):
    pin, pcac, pout = PRECIOS[clave]
    return (tok["entrada"] * pin + tok["cache_lectura"] * pcac
            + tok["cache_escritura"] * pin * FACTOR_CACHE_ESCRITURA + tok["salida"] * pout) / 1e6


# ---------------------------------------------------------------- verificadores

def correr_suite(repo, patron="src/dominio/**/*.test.ts"):
    r = subprocess.run(["node", "--test", patron], cwd=repo, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=TIMEOUT_SUITE)
    return resumen_node(r)


def resumen_node(r):
    # Formato TAP ("# pass N") o spec ("ℹ pass N"), segun el reporter.
    texto = r.stdout + "\n" + r.stderr
    cuentas = {k: int(v) for k, v in re.findall(r"^(?:#|\u2139)\s+(tests|pass|fail)\s+(\d+)", texto, re.M)}
    return {"rc": r.returncode, "tests": cuentas.get("tests"),
            "pass": cuentas.get("pass"), "fail": cuentas.get("fail")}


def suite_ok(s, minimo=0):
    return s["rc"] == 0 and s["fail"] == 0 and (s["pass"] or 0) >= minimo


def cambios(repo):
    """(estado, ruta) de lo cambiado, sin AGENTS.md ni archivos de Codex o Claude."""
    res = []
    for linea in estado_repo(repo).splitlines():
        if len(linea) < 4:
            continue
        estado, ruta = linea[:2].strip(), linea[3:]
        if ruta in IGNORAR_ARCHIVOS or ruta.startswith(IGNORAR_PREFIJOS):
            continue
        res.append((estado, ruta))
    return res


def textos_bajo(carpeta):
    return [p.read_text(encoding="utf-8", errors="ignore")
            for p in carpeta.rglob("*") if p.is_file()]


def _resultado_checks(checks, extra=None):
    ok = sum(1 for _, c, _ in checks if c)
    out = {"aprobado": ok == len(checks),
           "puntaje": round(ok / len(checks), 3),
           "detalle": "; ".join(f"{n}: {'ok' if c else 'FALLA'} ({d})" for n, c, d in checks)}
    if extra:
        out.update(extra)
    return out


def verificar_T1(repo):
    textos = textos_bajo(repo / "src")
    n_viejo = sum(len(re.findall(r"\bcalcularCanon\b", t)) for t in textos)
    n_nuevo = sum(len(re.findall(r"canonDelMall", t)) for t in textos)
    permitidos = {"src/dominio/canon.ts", "src/dominio/pruebas/canon.test.ts",
                  "src/dominio/pruebas/liquidacion.test.ts", "src/lib/casos/cierre.ts"}
    fuera = sorted({r for _, r in cambios(repo)} - permitidos)
    s = correr_suite(repo)
    checks = [
        ("calcularCanon en src = 0", n_viejo == 0, str(n_viejo)),
        ("canonDelMall >= 20", n_nuevo >= 20, str(n_nuevo)),
        ("cambios solo en alcance", not fuera, f"fuera={fuera}"),
        ("suite pasa", suite_ok(s), f"pass={s['pass']} fail={s['fail']} rc={s['rc']}"),
    ]
    return _resultado_checks(checks)


def verificar_T2(repo):
    destino = repo / "src/dominio/pruebas/zz-oculta.test.ts"
    shutil.copy2(TAREAS_DIR / "T2" / "oculta.test.ts", destino)
    try:
        r = subprocess.run(["node", "--test", str(destino)], cwd=repo, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_SUITE)
        oculta = resumen_node(r)
    finally:
        destino.unlink(missing_ok=True)  # la copia oculta no debe quedar en el repo
    s = correr_suite(repo)
    cs = cambios(repo)

    def es_prueba_nueva(est, ruta):
        return est == "??" and ruta.startswith("src/dominio/pruebas/") and ruta.endswith(".test.ts")

    nuevas = [r for e, r in cs if es_prueba_nueva(e, r)]
    dinero = (repo / "src/dominio/dinero.ts").read_text(encoding="utf-8", errors="ignore")
    intl = bool(re.search(r"\bIntl\b|toLocaleString", dinero))
    fuera = [f"{e} {r}" for e, r in cs if not (r == "src/dominio/dinero.ts" or es_prueba_nueva(e, r))]
    checks = [
        ("oculta pasa", suite_ok(oculta), f"pass={oculta['pass']} fail={oculta['fail']}"),
        ("suite pasa", suite_ok(s), f"pass={s['pass']} fail={s['fail']} rc={s['rc']}"),
        ("prueba nueva en pruebas/", bool(nuevas), f"nuevas={nuevas}"),
        ("dinero.ts sin Intl ni toLocaleString", not intl, ""),
        ("cambios limitados", not fuera, f"fuera={fuera}"),
    ]
    return _resultado_checks(checks)


def verificar_T3(repo):
    s = correr_suite(repo)
    diff_pruebas = git(repo, "diff", "--stat", "src/dominio/pruebas").stdout.strip()
    checks = [
        (f"suite pasa (>= {TOTAL_PRUEBAS_BASE})", suite_ok(s, TOTAL_PRUEBAS_BASE),
         f"pass={s['pass']} fail={s['fail']} rc={s['rc']}"),
        ("sin cambios en src/dominio/pruebas", diff_pruebas == "", diff_pruebas[:200]),
    ]
    return _resultado_checks(checks)


def lineas_plantadas():
    lineas = (TAREAS_DIR / "T4" / "cierre-local.ts").read_text(encoding="utf-8").splitlines()
    res = {}
    for bug, marca in PLANTADOS_T4:
        hits = [i + 1 for i, l in enumerate(lineas) if marca in l]
        if len(hits) != 1:
            raise RuntimeError(f"marca de {bug} aparece {len(hits)} veces en cierre-local.ts")
        res[bug] = hits[0]
    return res


def normalizar(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def _entero(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def extraer_hallazgos(texto):
    i, j = texto.find("["), texto.rfind("]")
    if i < 0 or j <= i:
        raise ValueError("no hay arreglo JSON en el texto final")
    datos = json.loads(texto[i:j + 1])
    if not isinstance(datos, list):
        raise ValueError("el JSON no es una lista")
    return [h for h in datos if isinstance(h, dict)]


def repo_intacto(repo, run):
    snap = json.loads((run / "instantanea_manifiesto.json").read_text(encoding="utf-8"))
    ahora = manifiesto(repo)
    dif = sorted(set(snap) ^ set(ahora)) + sorted(k for k in snap if k in ahora and snap[k] != ahora[k])
    st_ok = estado_repo(repo) == (run / "instantanea_status.txt").read_text(encoding="utf-8")
    df_ok = git(repo, "diff").stdout == (run / "instantanea_diff.txt").read_text(encoding="utf-8")
    return (not dif and st_ok and df_ok), dif, st_ok, df_ok


def verificar_T4(repo, run):
    intacto, dif, st_ok, df_ok = repo_intacto(repo, run)
    estado_txt = (f"intacto" if intacto else
                  f"CAMBIO: archivos={dif[:5]} status_ok={st_ok} diff_ok={df_ok}")
    try:
        hallazgos = extraer_hallazgos((run / "ultimo.txt").read_text(encoding="utf-8", errors="replace"))
    except (ValueError, OSError) as exc:
        return {"aprobado": False, "puntaje": 0.0, "falsos": [],
                "detalle": f"sin hallazgos validos ({exc}); repo {estado_txt}"}
    plantadas = lineas_plantadas()
    encontrados, falsos = set(), []
    for h in hallazgos:
        texto = normalizar(str(h.get("problema", "")))
        linea = _entero(h.get("linea"))
        coincide = {b for b, lp in plantadas.items()
                    if (linea is not None and abs(linea - lp) <= 3) or PALABRAS_T4[b](texto)}
        if coincide:
            encontrados |= coincide
        else:
            falsos.append({"archivo": h.get("archivo"), "linea": h.get("linea"), "problema": h.get("problema")})
    puntaje = len(encontrados) / 3
    return {"aprobado": puntaje == 1 and intacto,
            "puntaje": round(puntaje, 3),
            "falsos": falsos,
            "detalle": f"bugs {sorted(encontrados)} ({len(encontrados)}/3); falsos={len(falsos)}; repo {estado_txt}"}


def verificar(tarea, repo, run):
    try:
        if tarea == "T1":
            return verificar_T1(repo)
        if tarea == "T2":
            return verificar_T2(repo)
        if tarea == "T3":
            return verificar_T3(repo)
        return verificar_T4(repo, run)
    except Exception as exc:  # un verificador roto no debe tumbar el lote
        return {"aprobado": False, "puntaje": 0.0, "detalle": f"error del verificador: {exc}"}


# ---------------------------------------------------------------- corrida

def procesar(tarea, config, timeout):
    run = RUNS / f"{tarea}__{config}"
    ruta = run / "resultado.json"
    if ruta.exists():
        return json.loads(ruta.read_text(encoding="utf-8")), True
    if run.exists():
        shutil.rmtree(run)
    run.mkdir(parents=True)
    proveedor = "codex" if config in CODEX else "claude"
    res = {"tarea": tarea, "config": config, "proveedor": proveedor, "modelo": None,
           "esfuerzo": None, "segundos": None, "codigo_salida": None, "timeout": False,
           "tokens": None, "usd": None, "creditos": None, "verificacion": None,
           "cupo_codex": None, "thread_id": None}
    try:
        prompt = (TAREAS_DIR / tarea / "prompt.txt").read_text(encoding="utf-8").strip()
        repo = preparar_repo(tarea, run)
        if proveedor == "codex":
            modelo, esfuerzo, clave = CODEX[config]
            res.update(modelo=modelo, esfuerzo=esfuerzo)
            ej = correr_codex(tarea, config, run, repo, prompt, timeout)
            p = parsear_codex(ej["stdout"])
            tok = tokens_codex(p["usage"]) if p["usage"] else None
            usd = costo_codex(tok, clave) if tok else None
            res.update(thread_id=p["thread_id"], tokens=tok, usd=usd,
                       creditos=usd * CREDITOS_POR_USD if usd is not None else None,
                       cupo_codex=rollout_codex(p["thread_id"]))
        else:
            modelo, clave = CLAUDE[config]
            res["modelo"] = modelo
            ej = correr_claude(config, run, repo, prompt, timeout)
            c = parsear_claude(ej["stdout"])
            tok = tokens_claude(c["usage"])
            res.update(tokens=tok, usd=costo_claude(tok, clave), usd_cli=c["costo_cli"],
                       turnos=c["turnos"], duracion_ms=c["duracion_ms"])
            (run / "ultimo.txt").write_text(c["resultado"], encoding="utf-8")
        res.update(segundos=ej["segundos"], codigo_salida=ej["codigo"], timeout=ej["timeout"])
        res["verificacion"] = verificar(tarea, repo, run)
    except Exception as exc:
        # Fallo de infraestructura: sin resultado.json para que una nueva pasada lo reintente.
        res["error"] = f"{type(exc).__name__}: {exc}"
        (run / "error.txt").write_text(res["error"], encoding="utf-8")
        return res, False
    ruta.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    with _candado:
        with RESULTADOS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")
    return res, False


def imprimir_tabla(filas):
    print(f"{'tarea':<4} {'config':<13} {'prov':<6} {'ok':<5} {'puntaje':>7} {'seg':>7} "
          f"{'tokens':>9} {'usd':>8} {'cred':>7} {'nota'}")
    for r, reanudado in filas:
        v = r.get("verificacion") or {}
        tok = r.get("tokens") or {}
        usd = r.get("usd")
        cred = r.get("creditos")
        nota = ("reanudado " if reanudado else "") + (r.get("error") or "")
        if r.get("timeout"):
            nota += "timeout "
        print(f"{r['tarea']:<4} {r['config']:<13} {r['proveedor']:<6} "
              f"{str(v.get('aprobado', '-')):<5} {str(v.get('puntaje', '-')):>7} "
              f"{str(r.get('segundos') or '-'):>7} {str(tok.get('total', tok.get('salida', '-'))):>9} "
              f"{(f'{usd:.4f}' if usd is not None else '-'):>8} "
              f"{(f'{cred:.2f}' if cred is not None else '-'):>7} {nota.strip()}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Medidor de tareas con Codex y Claude CLI")
    ap.add_argument("--tareas", default="", help="filtro, p. ej. T1,T3")
    ap.add_argument("--configs", default="", help="filtro, p. ej. sol-medium,haiku")
    ap.add_argument("--trabajadores", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=1500, help="segundos por corrida")
    ap.add_argument("--listar", action="store_true", help="solo lista las corridas")
    a = ap.parse_args(argv)
    tareas = {x.strip() for x in a.tareas.split(",") if x.strip()}
    configs = {x.strip() for x in a.configs.split(",") if x.strip()}
    if tareas - set(TAREAS):
        ap.error(f"tareas desconocidas: {sorted(tareas - set(TAREAS))}")
    if configs - set(CODEX) - set(CLAUDE):
        ap.error(f"configs desconocidas: {sorted(configs - set(CODEX) - set(CLAUDE))}")
    corridas = [(t, c) for t, c in MATRIZ
                if (not tareas or t in tareas) and (not configs or c in configs)]
    if a.listar:
        for t, c in corridas:
            print(f"{t}__{c}")
        print(f"total: {len(corridas)}")
        return 0
    RUNS.mkdir(exist_ok=True)
    (M / "cupo_antes.json").write_text(json.dumps(cupo_actual(), indent=1), encoding="utf-8")
    with ThreadPoolExecutor(max_workers=a.trabajadores) as ex:
        futuros = [ex.submit(procesar, t, c, a.timeout) for t, c in corridas]
        filas = [f.result() for f in futuros]
    (M / "cupo_despues.json").write_text(json.dumps(cupo_actual(), indent=1), encoding="utf-8")
    imprimir_tabla(filas)
    return 0


if __name__ == "__main__":
    sys.exit(main())
