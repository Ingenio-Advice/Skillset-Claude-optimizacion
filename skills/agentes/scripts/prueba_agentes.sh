#!/usr/bin/env bash
# Prueba de humo del orquestador. Usa solo Nemotron (--hasta nemotron): no gasta Claude.
set -euo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTES="$AQUI/agentes.py"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/prueba_agentes.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

echo "== 1. estado"
python3 "$AGENTES" estado

echo "== 2. tarea: resumen de .md en carpeta temporal"
mkdir -p "$TMP/docs"
cat > "$TMP/docs/uno.md" <<'EOF'
# Cronograma
El proyecto de cimentación inicia el 3 de marzo y termina el 20 de abril.
Hay tres hitos: excavación, vaciado de placa y entrega de planos.
EOF
cat > "$TMP/docs/dos.md" <<'EOF'
# Presupuesto
El presupuesto total estimado es de 45 millones de pesos, con 10 % de imprevistos.
El rubro más costoso es el concreto estructural.
EOF
echo "texto plano sin extensión md" > "$TMP/docs/nota.txt"
python3 "$AGENTES" --dir "$TMP/docs" --hasta nemotron tarea \
  "Lista los archivos .md de la carpeta actual y resume en dos frases el contenido de cada uno."

echo "== 3. lote: clasificación de 3 ítems"
cat > "$TMP/items.jsonl" <<'EOF'
{"id": 1, "texto": "El servicio fue excelente y llegó antes de lo previsto."}
{"id": 2, "texto": "La factura llegó con un cobro duplicado y nadie responde."}
{"id": 3, "texto": "El paquete llegó hoy en la mañana."}
EOF
python3 "$AGENTES" --hasta nemotron lote "$TMP/items.jsonl" \
  --instruccion "Clasifica el texto como POSITIVO, NEGATIVO o NEUTRO. Responde solo con esa palabra." \
  --salida "$TMP/salida.jsonl"
echo "resultados:"
cat "$TMP/salida.jsonl"

echo "== 4. ahorro"
python3 "$AGENTES" ahorro --dias 7

echo "== prueba terminada sin errores"
