#!/usr/bin/env python3
"""UserPromptSubmit: semáforo de cupo para el modelo principal y relevo a Codex (etapa E6).

- Caso normal (Claude encendido y por debajo del 90 %, o cupo desconocido): no imprime nada,
  para no gastar contexto.
- Claude apagado o ≥ 90 %: inyecta un `additionalContext` corto con las reglas para seguir
  (agentes → `codex_delegar`, lo privado → modelos locales o falla, cuánto queda y cuándo vuelve).
- Relevo: la primera vez que la ventana más gastada de Claude llega al 98 %, escribe un bloque
  de traspaso en TRASPASO.md de la raíz del repo de trabajo (qué se hacía, rama, archivos y
  siguiente paso) para seguir desde la app de Codex, y avisa con la notificación del vigilante.
  Una marca en <CUPOS_DIR>/relevo.json por (ventana, resets_at, repo) evita repetirlo en cada turno.
  Si TRASPASO.md ya existe, el bloque va arriba entre marcadores y el resto se conserva.

Por qué este hook y no PreToolUse: corre en la máquina antes de llamar al modelo, así que funciona
aunque Claude ya no pueda responder; corre una vez por turno, trae `transcript_path` y `cwd`, y
no carga el presupuesto de 100 ms del PreToolUse.

Fail-open: ante cualquier error sale con código 0 sin imprimir nada.
Apagar el hook: archivo ~/.claude/apagar-hooks/cupos-turno.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

UMBRAL_RELEVO = 98
INICIO = "<!-- relevo-cupos:inicio -->"
FIN = "<!-- relevo-cupos:fin -->"
COLA_TRANSCRIPT = 1024 * 1024
MAX_ARCHIVOS = 40


# ── contexto para el modelo ──────────────────────────────────────────────────
def contexto(cupos, h, s, codex_ok, traspaso):
    if s["disponible"]:
        cab = "[Cupos] Claude %s. Queda poco: ahorra cupo." % h.resumen(cupos, s)
    else:
        cab = "[Cupos] Claude sin cupo: %s. Los subagentes de Claude están bloqueados." % h.resumen(cupos, s)
    if codex_ok:
        agentes = ("- Las tareas de agentes van a Codex con `%s` del MCP `local` (%s), no a subagentes "
                   "de Claude." % (h.HERRAMIENTA_CODEX, h.NOMBRE_COMPLETO))
    else:
        agentes = ("- Codex también está sin cupo: solo quedan los modelos locales (`local_*`). Lo que no "
                   "alcancen queda pendiente hasta el reinicio; dilo.")
    lineas = [cab, agentes,
              "- Lo privado (`privado: true`) se queda en los modelos locales o falla; nunca va a Codex.",
              "- Respuestas cortas; no releas archivos largos."]
    if traspaso:
        lineas.append("- Relevo: dejé el traspaso en %s para seguir en la app de Codex. Si todavía puedes "
                      "responder, complétalo antes de terminar este turno con el siguiente paso real." % traspaso)
    return "\n".join(lineas)


# ── relevo ───────────────────────────────────────────────────────────────────
def _git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def _textos(contenido):
    if isinstance(contenido, str):
        return [contenido]
    if isinstance(contenido, list):
        return [b.get("text", "") for b in contenido if isinstance(b, dict) and b.get("type") == "text"]
    return []


def leer_transcript(ruta):
    """(pedidos del usuario, última respuesta de Claude, último plan) desde el final del transcript."""
    pedidos, respuesta, plan = [], None, None
    if not ruta or not os.path.isfile(ruta):
        return pedidos, respuesta, plan
    with open(ruta, "rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - COLA_TRANSCRIPT))
        lineas = fh.read().decode("utf-8", "replace").splitlines()
    for linea in lineas:
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("isSidechain"):
            continue
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        if ev.get("type") == "user" and not ev.get("isMeta"):
            for t in _textos(msg.get("content")):
                t = t.strip()
                if t and not t.startswith("<"):
                    pedidos.append(t)
        elif ev.get("type") == "assistant":
            contenido = msg.get("content")
            texto = "\n".join(t for t in _textos(contenido) if t.strip())
            if texto.strip():
                respuesta = texto.strip()
            for b in contenido if isinstance(contenido, list) else []:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                entrada = b.get("input") if isinstance(b.get("input"), dict) else {}
                pasos = entrada.get("todos") if b.get("name") == "TodoWrite" else (
                    entrada.get("items") if str(b.get("name", "")).endswith("update_plan") else None)
                if isinstance(pasos, list) and pasos:
                    plan = [(str(p.get("content", "")), p.get("status")) for p in pasos if isinstance(p, dict)]
    return pedidos, respuesta, plan


def _corto(texto, n):
    texto = " ".join(str(texto).split())
    return texto if len(texto) <= n else texto[: n - 1] + "…"


def _cita(texto, n=600):
    return "> " + _corto(texto, n)


def bloque(cupos, h, s, entrada, raiz, ahora):
    cwd = entrada.get("cwd") or os.getcwd()
    pedidos, respuesta, plan = leer_transcript(entrada.get("transcript_path"))
    actual = (entrada.get("prompt") or "").strip()
    if actual and (not pedidos or pedidos[-1] != actual):
        pedidos.append(actual)
    l = [INICIO,
         "# Relevo a Codex: Claude sin cupo (%s)" % cupos.fecha_corta(ahora, True), "",
         "Claude llegó a %s. Lo escribió el hook de cupos para seguir desde la app de Codex." % h.resumen(cupos, s),
         "Si el trabajo toca datos privados, no lo sigas en Codex: espera el reinicio o usa los modelos locales.", ""]
    if raiz:
        rama = _git(raiz, "branch", "--show-current") or "(HEAD suelto)"
        commit = _git(raiz, "log", "-1", "--format=%h %s") or "(sin commits)"
        l.append("- Carpeta: `%s`" % raiz)
        sin_subir = _git(raiz, "rev-list", "--count", "@{upstream}..HEAD")
        l.append("- Rama: `%s` · último commit: `%s`%s" % (
            rama, _corto(commit, 90),
            " · %s commits sin subir" % sin_subir if sin_subir not in (None, "0") else
            ("" if sin_subir == "0" else " · sin rama remota")))
    else:
        l.append("- Carpeta: `%s` (no es un repo de git)" % cwd)
    if entrada.get("session_id"):
        l.append("- Sesión de Claude: `%s`" % entrada["session_id"])
    l += ["", "## Qué se estaba haciendo"]
    if pedidos:
        l += ["Último pedido:", _cita(pedidos[-1])]
        previos = pedidos[-4:-1]
        if previos:
            l += ["", "Pedidos anteriores:"] + ["- " + _corto(p, 200) for p in previos]
    else:
        l.append("(No pude leer el transcript.)")
    if respuesta:
        l += ["", "Última respuesta de Claude (extracto):", _cita(respuesta, 800)]
    if plan:
        l += ["", "## Plan"]
        l += ["- [%s] %s" % ("x" if st == "completed" else ("~" if st == "in_progress" else " "), _corto(t, 160))
              for t, st in plan]
    if raiz:
        estado = _git(raiz, "status", "--porcelain") or ""
        archivos = [x for x in estado.splitlines() if x.strip() and not x[3:].strip().endswith("TRASPASO.md")]
        l += ["", "## Archivos con cambios sin commit"]
        l += ["- `%s`" % x for x in archivos[:MAX_ARCHIVOS]] or ["(ninguno)"]
        if len(archivos) > MAX_ARCHIVOS:
            l.append("- … y %d más" % (len(archivos) - MAX_ARCHIVOS))
    pendiente = next((t for t, st in plan or [] if st != "completed"), None)
    l += ["", "## Siguiente paso",
          ("Seguir con: %s." % _corto(pendiente, 200)) if pendiente else "Retomar el último pedido (arriba).",
          "Antes de seguir, revisa `git status` y `git diff`. Borra este bloque cuando lo retomes.", FIN]
    return "\n".join(l) + "\n"


def escribir_traspaso(ruta, texto):
    """Pone el bloque arriba (o reemplaza el anterior) y conserva el resto del archivo."""
    previo = ""
    try:
        with open(ruta, encoding="utf-8") as fh:
            previo = fh.read()
    except FileNotFoundError:
        pass
    if INICIO in previo and FIN in previo:
        a, b = previo.index(INICIO), previo.index(FIN) + len(FIN)
        nuevo = previo[:a] + texto.rstrip("\n") + previo[b:]
    else:
        nuevo = texto + ("\n" + previo if previo else "")
    carpeta = os.path.dirname(ruta)
    fd, tmp = tempfile.mkstemp(dir=carpeta, prefix=".TRASPASO.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(nuevo)
        os.replace(tmp, ruta)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def relevo(cupos, h, s, entrada, ahora):
    """Escribe el traspaso y avisa una sola vez por (ventana, resets_at, repo). Devuelve la ruta o None."""
    cwd = entrada.get("cwd") or os.getcwd()
    raiz = _git(cwd, "rev-parse", "--show-toplevel")
    if raiz:
        ruta = os.path.join(raiz, "TRASPASO.md")
    else:
        sesion = (entrada.get("session_id") or "sin-sesion")[:8]
        ruta = os.path.join(cupos._dir_estado(), "traspasos", "TRASPASO-%s.md" % sesion)
    clave = "%s:%d:%s" % (s["ventana"], s["resets_at"], raiz or ruta)
    marcas_ruta = cupos._ruta("relevo.json")
    with cupos._Candado():
        marcas, _ = cupos._leer_json(marcas_ruta)
        hechos = marcas.get("hechos") if isinstance(marcas, dict) and isinstance(marcas.get("hechos"), dict) else {}
        if clave in hechos:
            return hechos[clave].get("ruta") if isinstance(hechos[clave], dict) else ruta
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        escribir_traspaso(ruta, bloque(cupos, h, s, entrada, raiz, ahora))
        hechos = {k: v for k, v in hechos.items()
                  if isinstance(v, dict) and v.get("resets_at", 0) > ahora - 86400}
        hechos[clave] = {"ruta": ruta, "escrito": int(ahora), "resets_at": s["resets_at"]}
        cupos._escribir_json(marcas_ruta, {"hechos": hechos})
    cupos._anotar(accion="relevo", proveedor="claude", ventana=s["ventana"], usado=s["usado"],
                  resets_at=s["resets_at"], traspaso=ruta)
    cupos.avisar("Cupos: relevo a Codex",
                 "Claude %s %s. Dejé el traspaso en %s; sigue en la app de Codex."
                 % (s["ventana"], cupos._pct(s["usado"]), ruta))
    return ruta


def main():
    import _comun as c
    if c.apagado("cupos-turno"):
        return
    entrada = c.leer_entrada()
    import _cupos as h
    cupos = h.cargar()
    ahora = time.time()
    s = h.situacion(cupos, ahora)
    alto = s.get("usado") is not None and s["usado"] >= h.UMBRAL_AVISO
    if s["disponible"] and not alto:
        return
    traspaso = None
    # Relevo solo por lectura real ≥ 98 %: ni con «forzar on» (disponible) ni con un apagado
    # manual sin lectura.
    if not s["disponible"] and s.get("usado") is not None and s["usado"] >= UMBRAL_RELEVO:
        try:
            traspaso = relevo(cupos, h, s, entrada, ahora)
        except Exception:
            traspaso = None
    try:
        codex_ok = cupos.disponible("codex", ahora=ahora)
    except Exception:
        codex_ok = True
    c.contexto("UserPromptSubmit", contexto(cupos, h, s, codex_ok, traspaso))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
