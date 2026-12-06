#!/bin/bash
# estado.sh — ¿está listo el LLM local del Mac? Versión, modelos en disco, modelo cargado y memoria.
URL="${LLM_LOCAL_URL:-http://127.0.0.1:11434}"
if ! command -v ollama >/dev/null; then
  echo "Ollama no está instalado. Instalarlo es decisión del usuario: brew install ollama && brew services start ollama"; exit 3
fi
V=$(curl -s -m 3 "$URL/api/version" || true)
if [ -z "$V" ]; then echo "Ollama instalado pero apagado. Arrancar: brew services start ollama"; exit 3; fi
echo "Ollama $V en $URL"
echo "-- modelos en disco"; ollama list
echo "-- cargado ahora (se suelta solo a los 5 min sin uso)"; ollama ps
command -v memory_pressure >/dev/null && memory_pressure | tail -1
