#!/usr/bin/env python3
"""Hooks de cupos: UserPromptSubmit, PreToolUse y StopFailure.

- Caso normal (Claude encendido y por debajo del 90 %, o cupo desconocido): no imprime nada,
  para no gastar contexto.
- Claude apagado o ≥ 90 %: inyecta un `additionalContext` corto con las reglas para seguir
  (agentes → `codex_delegar`, lo privado → modelos locales o falla, cuánto queda y cuándo vuelve).
- Al 98 %, un pedido apto pasa a una sesión persistente de Codex. El control del
  turno o de la herramienta impide que ambos lo ejecuten. Si no hay relevo, el
  aviso y TRASPASO.md de E6 siguen disponibles para pedidos no sensibles.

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
KIT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HERRAMIENTAS = os.path.join(KIT, "herramientas")
sys.path.insert(0, HERRAMIENTAS)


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


def pedidos_de_sesion(ruta, sesion):
    """Últimos pedidos reales; None conserva un pedido con adjuntos/no apto como barrera."""
    if not isinstance(ruta, str) or not isinstance(sesion, str) or not sesion:
        return []
    if (os.path.basename(ruta) != sesion + ".jsonl" or not os.path.isfile(ruta)
            or os.path.islink(ruta)):
        return []
    with open(ruta, "rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - COLA_TRANSCRIPT))
        lineas = fh.read().decode("utf-8", "replace").splitlines()
    salida = []
    for linea in lineas:
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "user" or ev.get("isMeta") or ev.get("isSidechain"):
            continue
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        contenido = msg.get("content")
        # Claude guarda las respuestas de herramientas como mensajes de tipo
        # user. Nunca son un pedido ni deben enviarse a otro proveedor.
        if (isinstance(contenido, list) and contenido and all(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in contenido)):
            continue
        if (ev.get("attachments") or msg.get("attachments") or
                ev.get("sessionId", sesion) != sesion):
            texto = None
        elif isinstance(contenido, str):
            texto = contenido
        elif isinstance(contenido, list) and contenido and all(
                isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
                for b in contenido):
            texto = "\n".join(b["text"] for b in contenido)
        else:
            texto = None
        salida.append(texto.strip() if texto and texto.strip() else None)
    return salida


def _corto(texto, n):
    texto = " ".join(str(texto).split())
    return texto if len(texto) <= n else texto[: n - 1] + "…"


def _cita(texto, n=600):
    return "> " + _corto(texto, n)


def bloque(cupos, h, s, entrada, raiz, ahora):
    cwd = entrada.get("cwd") or os.getcwd()
    actual = (entrada.get("prompt") or "").strip()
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
    l += ["", "## Qué se estaba haciendo", "Último pedido:", _cita(actual)]
    if raiz:
        estado = _git(raiz, "status", "--porcelain") or ""
        archivos = [x for x in estado.splitlines() if x.strip() and not x[3:].strip().endswith("TRASPASO.md")]
        l += ["", "## Archivos con cambios sin commit"]
        l += ["- `%s`" % x for x in archivos[:MAX_ARCHIVOS]] or ["(ninguno)"]
        if len(archivos) > MAX_ARCHIVOS:
            l.append("- … y %d más" % (len(archivos) - MAX_ARCHIVOS))
    l += ["", "## Siguiente paso", "Retomar el último pedido (arriba).",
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


def _texto_relevo(r):
    """Resultado de Codex en palabras simples, para mostrarlo dentro de Claude."""
    if r.get("estado") == "completado" and r.get("respuesta"):
        texto = r["respuesta"].strip()
        if r.get("escribio") or r.get("archivos"):
            lugar = r.get("checkout")
            texto += "\n\n(Codex dejó los cambios sin subir%s.)" % (
                " en la copia aparte " + lugar if lugar else " en esta carpeta")
        return texto
    if r.get("estado") in ("completado", "error"):
        return "Codex no pudo terminar este pedido (%s)." % (r.get("error") or r.get("motivo") or "sin detalle")
    return ""


def ultimo_limite(ruta, sesion):
    """Último rechazo por cupo de la transcripción, si Claude no ha vuelto a responder después."""
    if not isinstance(ruta, str) or not isinstance(sesion, str) or os.path.basename(ruta) != sesion + ".jsonl":
        return None
    if not os.path.isfile(ruta) or os.path.islink(ruta):
        return None
    with open(ruta, "rb") as f:
        f.seek(max(0, os.path.getsize(ruta) - COLA_TRANSCRIPT))
        lineas = f.read().decode("utf-8", "replace").splitlines()
    for linea in reversed(lineas):
        if '"assistant"' not in linea:
            continue
        try:
            d = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("type") != "assistant" or d.get("isSidechain"):
            continue
        if not d.get("isApiErrorMessage"):
            return None  # Claude respondió: el rechazo anterior ya no aplica
        if d.get("error") != "rate_limit":
            continue
        contenido = (d.get("message") or {}).get("content")
        if isinstance(contenido, list):
            contenido = " ".join(b["text"] for b in contenido
                                 if isinstance(b, dict) and isinstance(b.get("text"), str))
        params = d.get("apiErrorParams")
        return {"texto": contenido, "info": params.get("rate_limit_info") if isinstance(params, dict) else None,
                "api_error": d.get("apiError"), "marca": d.get("timestamp")}
    return None


def registrar_limite(cupos, entrada, ahora):
    """Anota que Claude se quedó sin cupo. La app de escritorio no refresca la barra: este es su aviso."""
    evento = entrada.get("hook_event_name", "UserPromptSubmit")
    if evento == "StopFailure":
        if entrada.get("error") != "rate_limit":
            return
        for clave in ("last_assistant_message", "error_details"):
            if cupos.registrar_agotado(entrada.get(clave), visto=ahora, ahora=ahora, origen="StopFailure"):
                return
    elif evento != "UserPromptSubmit":
        return
    d = ultimo_limite(entrada.get("transcript_path"), entrada.get("session_id"))
    if d:
        visto = cupos._epoch(d["marca"])
        if visto:
            cupos.registrar_agotado(d["texto"], d["info"], d["api_error"], visto=visto, ahora=ahora,
                                    origen="transcripción")


def main():
    import _comun as c
    import _relevo as guardas
    if c.apagado("cupos-turno"):
        return
    entrada = c.leer_entrada()
    evento = entrada.get("hook_event_name", "UserPromptSubmit")
    if evento not in ("UserPromptSubmit", "PreToolUse", "StopFailure"):
        return
    if os.environ.get("CUPOS_RELEVO_ACTIVO") == "1":
        return
    agente = entrada.get("agent_id") or entrada.get("agent_type")
    if agente and entrada.get("hook_event_name") != "StopFailure":
        return
    import _cupos as h
    cupos = h.cargar()
    ahora = time.time()
    try:
        registrar_limite(cupos, entrada, ahora)
    except Exception as e:  # sin registro se sigue con la última lectura, como antes
        print("cupos-turno: no pude registrar el límite (%s)" % type(e).__name__, file=sys.stderr)
    if agente:
        return  # el límite que tocó un subagente vale para toda la cuenta, pero el relevo es del turno principal
    s = h.situacion(cupos, ahora)
    alto = s.get("usado") is not None and s["usado"] >= h.UMBRAL_AVISO
    sesion = entrada.get("session_id") if isinstance(entrada.get("session_id"), str) else None
    previo = ""
    if evento == "UserPromptSubmit" and sesion:
        # Lo que Codex terminó después de que Claude dejó de esperar se entrega en el turno siguiente.
        try:
            import relevo_codex
            listos = [t for t in (_texto_relevo(r) for r in relevo_codex.pendientes(sesion)) if t]
        except Exception:
            listos = []
        if listos:
            previo = "Resultado de Codex de tu pedido anterior:\n\n" + "\n\n---\n\n".join(listos) + "\n\n"
    if s["disponible"] and not alto:
        if previo:
            c.contexto(evento, "[Codex] " + previo + "Muéstrale este resultado al usuario y continúa desde ahí.")
        return
    umbral = not s["disponible"] and s.get("usado") is not None and s["usado"] >= UMBRAL_RELEVO
    cwd = entrada.get("cwd") or os.getcwd()
    if umbral and not guardas.carpeta_segura(cwd):
        if evento == "UserPromptSubmit":
            c.contexto(evento, "[Cupos] Claude sin cupo. Relevo automático omitido: carpeta no apta para Codex.")
        return
    if evento == "StopFailure" and entrada.get("error") != "rate_limit":
        return
    if evento in ("PreToolUse", "StopFailure") and not umbral:
        return
    traspaso = None
    try:
        codex_ok = cupos.disponible("codex", ahora=ahora)
    except Exception:
        codex_ok = False
    resultado = None
    automatico = os.environ.get("CUPOS_SIN_RELEVO_CODEX") != "1"
    if umbral and automatico:
        marca, error = cupos._leer_json(cupos._ruta("relevo-hooks.json"))
        automatico = error == "ausente" or (isinstance(marca, dict) and marca.get("activo", True))
    if umbral and codex_ok and automatico and entrada.get("session_id"):
        pedido = entrada.get("prompt") if evento == "UserPromptSubmit" else None
        if any(entrada.get(k) for k in ("attachments", "files", "images")):
            pedido = None
        elif evento != "UserPromptSubmit":
            pedidos = pedidos_de_sesion(entrada.get("transcript_path"), entrada.get("session_id"))
            pedido = pedidos[-1] if pedidos else None
        if isinstance(pedido, str) and pedido.strip().lower() in ("sigue", "continúa", "continua", "continue"):
            pedidos = pedidos_de_sesion(entrada.get("transcript_path"), entrada.get("session_id"))
            previos = pedidos[:-1] if pedidos and pedidos[-1] == pedido.strip() else pedidos
            pedido = previos[-1] if previos and guardas.texto_seguro(previos[-1]) else None
        if guardas.texto_seguro(pedido) and isinstance(entrada.get("session_id"), str):
            tarea = pedido.strip() + "\n\nRetoma este pedido verificando primero los cambios pendientes relacionados."
            clave = guardas.clave(entrada["session_id"], s["ventana"], s["resets_at"], pedido.strip())
            try:
                import relevo_codex
                resultado = relevo_codex.lanzar(cwd, tarea, clave, sesion=sesion,
                                                escribir=guardas.escritura_solicitada(pedido))
            except Exception:
                resultado = {"estado": "error", "motivo": "No se pudo iniciar Codex"}
            if (evento != "StopFailure" and isinstance(resultado, dict) and resultado.get("ruta")
                    and resultado.get("estado") in ("lanzado", "en_curso")):
                # Claude espera aquí, dormido, hasta que Codex responda (máximo ~9 minutos).
                try:
                    hecho = relevo_codex.esperar(resultado["ruta"],
                                                 float(os.environ.get("CUPOS_RELEVO_ESPERA", "540")))
                    if isinstance(hecho, dict) and hecho.get("estado") in ("completado", "error"):
                        resultado = {"ruta": resultado["ruta"], **hecho}
                except Exception:
                    pass
    estado = resultado.get("estado") if isinstance(resultado, dict) else None
    final = estado in ("completado", "error") and isinstance(resultado, dict) and (
        resultado.get("respuesta") or resultado.get("thread_id") or resultado.get("motivo") in (
            "finalizado", "fallo_codex", "sin_sesion"))
    if estado in ("lanzado", "en_curso") or final or (isinstance(resultado, dict) and resultado.get("thread_id")):
        if final:
            motivo = "Claude llegó al tope de su cupo; Codex atendió tu pedido.\n\n" + _texto_relevo(resultado)
            clave_r = os.path.basename(resultado.get("ruta") or "")[:-5]
            if sesion and clave_r:
                try:
                    import relevo_codex
                    relevo_codex.entregado(sesion, clave_r)
                except Exception:
                    pass
        else:
            motivo = ("Claude llegó al tope de su cupo y Codex sigue trabajando en tu pedido. "
                      "Escribe cualquier cosa en un rato para ver el resultado aquí.")
        motivo = previo + motivo
        if evento == "UserPromptSubmit":
            print(json.dumps({"decision": "block", "reason": motivo,
                              "hookSpecificOutput": {"hookEventName": evento,
                                                     "suppressOriginalPrompt": True}}, ensure_ascii=False))
        elif evento == "PreToolUse":
            print(json.dumps({"continue": False, "stopReason": motivo,
                              "hookSpecificOutput": {"hookEventName": evento,
                                                     "permissionDecision": "deny",
                                                     "permissionDecisionReason": motivo}}, ensure_ascii=False))
        return
    if evento == "UserPromptSubmit":
        if (umbral and guardas.texto_seguro(entrada.get("prompt"))
                and (resultado or {}).get("motivo") not in ("contenido_o_carpeta_vedada", "enlace_simbolico")
                and not any(entrada.get(k) for k in ("attachments", "files", "images"))):
            try:
                traspaso = relevo(cupos, h, s, entrada, ahora)
            except Exception:
                traspaso = None
        aviso = contexto(cupos, h, s, codex_ok, traspaso)
        if previo:
            aviso = "[Codex] " + previo + aviso
        if umbral and automatico:
            aviso += "\n- Relevo automático no iniciado; continúa con el traspaso cuando sea posible."
        c.contexto(evento, aviso)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
