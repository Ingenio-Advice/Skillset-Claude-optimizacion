#!/bin/bash
# llm.sh — consulta el LLM propio del Mac (Ollama en 127.0.0.1:11434). No gasta tokens de API
# y el texto no sale de la máquina. Sirve igual desde Claude Code, Codex o la Terminal.
#
# Uso:  llm.sh [-s "instrucción de sistema"] [-j] [-c contexto] [-m modelo] "pregunta"
#       cat documento.txt | llm.sh -s "Resume en 3 viñetas"
#   -s  instrucción de sistema (rol, formato, reglas)
#   -j  obliga a responder en JSON válido
#   -c  contexto en tokens (por defecto 4096; más contexto = más memoria, tope sensato 32768)
#   -m  modelo (por defecto nemotron-3.5-bolt:e4b, o $LLM_LOCAL_MODELO)
# Variables: LLM_LOCAL_URL (por defecto http://127.0.0.1:11434), LLM_LOCAL_MODELO.
set -euo pipefail
URL="${LLM_LOCAL_URL:-http://127.0.0.1:11434}"
MODELO="${LLM_LOCAL_MODELO:-nemotron-3.5-bolt:e4b}"
SISTEMA=""; JSON=0; CTX=""
while getopts "s:jc:m:h" o; do
  case $o in
    s) SISTEMA=$OPTARG ;; j) JSON=1 ;; c) CTX=$OPTARG ;; m) MODELO=$OPTARG ;;
    *) sed -n '2,12p' "$0"; exit 0 ;;
  esac
done
shift $((OPTIND - 1))
if [ $# -gt 0 ]; then PREGUNTA="$*"; elif [ ! -t 0 ]; then PREGUNTA=$(cat); else PREGUNTA=""; fi
if [ -z "$PREGUNTA" ]; then echo "Falta la pregunta (argumento o entrada estándar). Ayuda: llm.sh -h" >&2; exit 2; fi

# El texto va por variable de entorno: nada de comillas que escapar ni datos en la línea de comandos.
LLM_PREGUNTA="$PREGUNTA" exec python3 -I - "$URL" "$MODELO" "$SISTEMA" "$JSON" "$CTX" <<'PY'
import json, os, sys, urllib.error, urllib.request
url, modelo, sistema, en_json, ctx = sys.argv[1:6]
mensajes = ([{"role": "system", "content": sistema}] if sistema else []) + \
           [{"role": "user", "content": os.environ["LLM_PREGUNTA"]}]
cuerpo = {"model": modelo, "messages": mensajes, "stream": False, "think": False}
if en_json == "1":
    cuerpo["format"] = "json"
if ctx:
    cuerpo["options"] = {"num_ctx": int(ctx)}
pedido = urllib.request.Request(url + "/api/chat", data=json.dumps(cuerpo).encode(),
                                headers={"Content-Type": "application/json"})
try:
    r = json.load(urllib.request.urlopen(pedido, timeout=900))
except urllib.error.HTTPError as e:
    detalle = e.read().decode(errors="replace")[:300]
    pista = f"\nFalta el modelo: ollama pull {modelo}" if "not found" in detalle else ""
    sys.exit(f"Error del LLM local ({e.code}): {detalle}{pista}")
except urllib.error.URLError:
    sys.exit(f"El LLM local no responde en {url}. Arránquelo con: brew services start ollama")
print(r["message"]["content"].strip())
PY
