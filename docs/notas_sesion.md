# Relevo de Claude a Codex · 20 de diciembre de 2026

Rama `codex/relevo-automatico`. La [guía de E7](ENRUTADOR-CUPOS.md#relevo-automático-de-claude-a-codex-e7)
describe cuándo el control crea un hilo persistente, qué conserva y cómo se desactiva.

Se probó el paso del 97 % al 98 % entre dos lecturas de Claude Code. Solo se simuló
la lectura de cupo en una carpeta temporal. Codex abrió un hilo y corrigió el límite
inferior en una copia aislada. El archivo de Claude conservó su versión anterior.
No se necesita cambiar el porcentaje real para reproducir la prueba.

Para revisar los cambios antes de fusionar, mantener la copia instalada del kit en la
versión de la rama. Una actualización desde `origin/main` antes de la fusión puede
sustituirla por E6. Tras la fusión se puede actualizar el kit desde la rama principal.
