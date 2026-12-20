# Traspaso — Etapa 5, clasificador de intenciones (20-dic-2026)

## Estado
Cerrada. Banco, corridas, informe y README completos; PR abierto contra `main` desde
`claude/mezcla-etapa5-5f118b` (sin fusionar).

## Resultado
- Base (Nemotron, prompt original): 90,2 % [87,9–92,6] en test (645), fda 74,6 %.
- Mejor sistema: LoRA (lr 5e-5, semilla 0 escogida en dev) + caché KV + Haiku por umbral 0,951 →
  **96,0 % [94,4–97,5]**, fda 95,2 %, 0,34 s/mensaje, 5,7 % a Haiku. McNemar p < 0,001.
- LoRA solo con caché: 94,7 % [93,0–96,4] a 0,08 s. Media de 3 semillas: 95,4 %.
- Metas: ≥95 % ✔ puntual (✘ límite inferior del IC); fda ≥90 % ✔; ≤1 s ✔; ninguna etiqueta peor ✘
  (1–2 casos de ~30 por etiqueta, no significativo).
- Producción hoy (Ollama, sin LoRA): mejor prompt + `LOCAL_CLASIFICAR_UMBRAL=0.96` → 94,1 %, 5,6 % a Haiku.

## Pendiente (en orden)
1. Exportar el adaptador LoRA a Ollama (fusionar en el modelo base, convertir a GGUF, `Modelfile`) y
   repetir `evaluar.py --motor ollama` en test para confirmar que se sostiene el 94,7 %.
2. Decidir si se activa `LOCAL_CLASIFICAR_UMBRAL=0.96` en el MCP con el prompt contrastivo + kNN.
3. Medir con mensajes reales de clientes de NATIVO (anonimizados) antes de publicar cifras.
4. Destilar el LoRA en el clasificador TF-IDF de Nati (repo `nativo-minimarket`): propuesto como
   sesión aparte.

## Dónde está todo
- Adaptadores: `adaptadores/lr5e-5_s{0,1,2}/mejor` (fuera de git por .gitignore; ≈ 78 MB cada uno).
- Modelos MLX: `~/.local/share/modelos-mlx/` (no borrar).
- Presupuesto Haiku usado: 1.108 de 2.000 llamadas.
