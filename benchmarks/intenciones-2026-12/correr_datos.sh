#!/bin/bash
# Cadena completa de datos: generar prueba (gpt-oss) → juzgar → generar entrenamiento (qwen3) → juzgar → preparar.
# Uso: caffeinate -i ./correr_datos.sh   (reanudable: cada paso retoma donde quedó)
set -e
cd "$(dirname "$0")"
PY=~/.local/share/venvs/lora-mlx/bin/python
desc() { curl -s http://127.0.0.1:11434/api/generate -d "{\"model\":\"$1\",\"keep_alive\":0}" >/dev/null; }
$PY generar.py --rol prueba --n 8
$PY adjudicar.py --rol prueba --modelo gpt-oss:20b
desc gpt-oss:20b
$PY generar.py --rol entrenamiento --n 12
$PY adjudicar.py --rol prueba --modelo qwen3:14b
$PY adjudicar.py --rol entrenamiento --modelo qwen3:14b
desc qwen3:14b
$PY preparar.py
desc qwen3-embedding:0.6b
echo LISTO
