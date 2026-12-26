# Codex y Ollama en el Mac · 20 de diciembre de 2026

En `codex/llm-local-mcp`, el instalador global registra el servidor `local` desde el clon. Solo `local_clasificar` usa `nemotron-intenciones:int8`. La guía y el bloque de instrucciones global cubren las cinco herramientas, el modo privado y el consumo de cupo de Claude.

El kit ya se instaló en el Mac. Se comprobó el respaldo, se conservaron los servidores existentes y la segunda ejecución no cambió archivos. Pasaron las 12 pruebas de `python3 -m unittest tests.test_instalador`. Al reiniciar la instancia de prueba de Codex App Server con el perfil real se encontraron las cinco herramientas. Tres textos inventados en modo privado dieron `urgente`, `normal` y `puede_esperar` en 4,3 s en total. El registro confirmó el modelo int8 en los tres casos.

Juan decide la fusión. Mantener `LOCAL_CLASIFICAR_UMBRAL` apagado hasta medir mensajes reales. El escalado a Haiku sigue intacto. La alternativa con Qwen está propuesta en el PR y requiere aprobación.
