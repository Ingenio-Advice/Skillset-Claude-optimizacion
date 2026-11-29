#!/bin/bash
# preparar_llm.sh [modelo]
# Requisito: Ollama ya instalado en gpu-ingenio (el instalador lo corre Juan, ver SKILL.md).
# Configura Ollama, comprueba que USA LA TARJETA (si cae a procesador, lo apaga y falla),
# descarga el modelo, lo deja cargado y mide la velocidad.
set -euo pipefail
MODELO="${1:-nemotron-3.5-bolt:e4b-q8_0}"
ssh -o BatchMode=yes gpu-ingenio "MODELO='$MODELO' bash -s" <<'REMOTO'
set -euo pipefail
command -v ollama >/dev/null || { echo "Ollama no está instalado: falta el paso del instalador."; exit 3; }
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/override.conf >/dev/null <<'CONF'
[Service]
Environment=OLLAMA_KEEP_ALIVE=-1
Environment=OLLAMA_CONTEXT_LENGTH=32768
Environment=OLLAMA_NUM_PARALLEL=4
Environment=OLLAMA_FLASH_ATTENTION=1
Environment=OLLAMA_KV_CACHE_TYPE=q8_0
Nice=-10
CPUWeight=1000
CONF
sudo systemctl daemon-reload
sudo systemctl enable ollama >/dev/null 2>&1
DESDE=$(date '+%Y-%m-%d %H:%M:%S')
sudo systemctl restart ollama
# La detección de la tarjeta tarda hasta ~60 s; se espera su línea en el registro
for i in $(seq 1 18); do
  L=$(sudo journalctl -u ollama --no-pager --since "$DESDE" | grep 'msg="inference compute"' | tail -1 || true)
  [ -n "$L" ] && break; sleep 5
done
echo "$L" | grep -oE 'library=[a-z0-9_]+ .*name=[^ ]+' || true
if [ -z "$L" ] || echo "$L" | grep -q 'library=cpu'; then
  sudo systemctl disable --now ollama >/dev/null 2>&1
  echo "FALLA: Ollama no detectó la tarjeta (cayó a procesador). Lo dejé APAGADO."
  echo "Causa vista el 29-nov-2026: la detección se cuelga si la máquina ya está cargada"
  echo "de otros trabajos. Prepare el LLM con la máquina vacía, antes de lanzar barridos."
  exit 2
fi
ollama pull "$MODELO" 2>&1 | tail -1
curl -s -m 300 http://127.0.0.1:11434/api/generate -d "{\"model\":\"$MODELO\",\"keep_alive\":-1}" >/dev/null
ollama ps | tail -1
curl -s http://127.0.0.1:11434/api/generate -d "{\"model\":\"$MODELO\",\"prompt\":\"Escribe un parrafo de 120 palabras sobre logistica urbana.\",\"stream\":false,\"think\":false}" \
  | python3 -c 'import json,sys; r=json.load(sys.stdin); print("velocidad:", round(r["eval_count"]/(r["eval_duration"]/1e9),1), "tokens/s")'
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader | sed 's/^/VRAM (puede marcar 0 si otro proceso usa otro namespace): /'
REMOTO
