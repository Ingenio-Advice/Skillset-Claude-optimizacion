#!/bin/bash
# apagar_llm.sh
# Deja el LLM quieto: apaga Ollama en la GPU (el modelo queda en disco) y el túnel del VPS.
# No toca los trabajos de otros ni borra la instancia (borrarla es decisión de Juan, en el panel).
set -uo pipefail
ssh -o BatchMode=yes -o ConnectTimeout=15 gpu-ingenio 'sudo systemctl disable --now ollama >/dev/null 2>&1; echo "ollama: $(systemctl is-active ollama)"' \
  || echo "gpu-ingenio no responde (¿instancia borrada?)"
ssh -o BatchMode=yes eya-vps 'systemctl disable --now tunel-ollama-gpu.service >/dev/null 2>&1; echo "túnel VPS: $(systemctl is-active tunel-ollama-gpu.service)"'
