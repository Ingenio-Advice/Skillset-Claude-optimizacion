# Controles locales de Codex · 20 de diciembre de 2026

Rama `codex/local-primero`, desde `main`. El servidor MCP del PR #44 ya estaba registrado en el Mac. Esta etapa añade controles en el perfil de Codex. Para actualizar esa parte sin cambiar el servidor ni las reglas de otros agentes, usar `python3 codex/install.py --solo-local-primero`.

La activación depende de la aprobación de los cuatro controles en Codex. El informe de siete días se consulta con `python3 -I ~/.codex/local-primero/control.py --informe`. Antes de cambiar las reglas, revisar las omisiones, intentos fallidos y tiempos junto con una muestra no confidencial. Las decisiones de fusión y de cambios del escalado quedan con Juan.
