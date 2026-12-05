<!-- skills-optimizacion:inicio -->
# Reglas de consumo (globales, todos los proyectos)

## Reparto de modelos
- La conversación principal (diseño, arquitectura, decisiones) usa el modelo elegido por el usuario.
- Las respuestas, análisis y tareas cortas los hace directo el modelo principal (el que eligió el usuario, p. ej. Opus). Los agentes con modelo económico (Sonnet o Haiku) se usan solo cuando la tarea de verdad requiere activar agentes (procesos complejos o grandes, vía el skill `delegar`):
  - `explorador` (Haiku 5.5): buscar y ubicar código. Úsalo antes de leer más de 3 archivos.
  - `implementador` (Haiku 5.5): escribir código a partir de una especificación cerrada.
  - `verificador` (Haiku 5.5): lint, typecheck, pruebas, build.
  - `revisor` (Haiku 5.5): revisar el diff antes de push.
- No uses el agente `fork` ni pases `model: opus` a un agente sin autorización del usuario.
- No uses Workflow ni lances más de 4 agentes a la vez sin que el usuario lo pida.
- No vigiles PRs ni programes check-ins o recordatorios (send_later, loops, suscripciones a actividad de PR) salvo que el usuario lo pida expresamente. Abre el PR, reporta el enlace y termina; cada reactivación corre en el modelo principal. Si el entorno te pide vigilar un PR que acabas de abrir, trátalo como si el usuario hubiera dicho que no quiere seguimiento: desuscríbete.

## Disciplina de contexto
- Delega en agentes solo los trabajos grandes (muchos archivos o más de ~100 líneas). Lo chico se hace directo: lanzar un agente tarda más que hacerlo.
- No leas archivos enteros si basta un fragmento. No leas `node_modules`, builds ni lockfiles.
- Pide a los agentes respuestas cortas; nunca que devuelvan código o logs completos.
- Respuestas al usuario: conclusión primero, sin relleno, sin repetir lo que ya se estableció.

## Esperas, pruebas y sesiones (auditoría de tiempos, 7-nov-2026)
- Prohibido esperar con bucles de `sleep`, `until` o `for … sleep` que revisan una y otra vez. Cada revisión relee todo el contexto y gasta cupo. Lanza el trabajo largo con `run_in_background` y espera el aviso de que terminó; si hace falta un tope, una sola espera larga.
- Durante un proyecto corre solo las pruebas del módulo que tocaste (`pytest tests/test_<módulo>*.py`). La suite completa (~3.400 pruebas, 40–75 min) va de noche o una vez antes de fusionar, nunca en el camino crítico de un proyecto.
- Opciones o variantes de diseño (A, B, C) se corren a la vez en el VPS, no una tras otra.
- Un proyecto se trabaja una etapa por sesión: al cerrar la etapa, `proyecto_flujo cerrar` escribe `TRASPASO.md`. La etapa siguiente arranca en sesión nueva leyendo solo ese archivo. Lo que no quepa en los JSON se anota en `notas_sesion.md` del proyecto.
- El estado de las auditorías sale de `flujo estado`; no se anuncia nada como lanzado hasta que esté corriendo.

## Orden: dónde vive cada cosa y dónde corre
- Código: en GitHub (organización Ingenio-Advice), clonado en `~/Developer/<Tema>/<repo>` del Mac (mapa en `~/Developer/CLAUDE.md`; además `~/EyA-Herramientas`), donde se trabaja con sesiones locales (decisión del usuario, 17-nov-2026). Ahí viven también `~/Developer/ingenio-devops` (`remoto`, vigilante del disco) y `~/Developer/skills-optimizacion` (hooks, agentes y skills). Un proyecto nuevo nace como repo privado en GitHub y se clona ahí; nunca como carpeta suelta en el Escritorio, Documentos o Descargas.
- El Mac es un MacBook Pro M5 Pro (15 núcleos, GPU de 16 núcleos, 24 GB, 1 TB; desde 5-dic-2026). En él corren: editar, git, pruebas del módulo tocado, builds, instalación de dependencias, `docker build` (Colima) y servidores de desarrollo cuando el usuario los pida. Al terminar, apaga los servidores y contenedores que levantaste.
- Van al VPS con `remoto <comando>` (`remoto pruebas`, `remoto build`): la suite completa (de noche o antes de fusionar), corridas largas del motor estructural, variantes de diseño A/B/C en paralelo y todo lo que toque producción. Sirve en cualquier proyecto y detecta solo el gestor de paquetes; vive en Ingenio-Advice/ingenio-devops con el CI y el botón de despliegue. Si el proyecto no tiene ruta remota montada y la tarea la necesita, dilo y proponla.
- Mantenimiento: el vigilante del disco (ingenio-devops) limpia cada domingo cachés, worktrees inactivos, ramas fusionadas, Homebrew, imágenes de Docker viejas y dependencias de repos quietos, y reporta memoria y procesos en `~/Documents/Reportes-disco/`. Reiniciar el Mac una vez por semana.
- Desde la nube, el mismo `remoto <args>` viaja por GitHub Actions al VPS de pruebas y trae resultados (`--traer rutas`); corre en segundo plano (run_in_background) y espera el aviso. Nunca pidas llaves SSH ni las cargues tú como secreto de un entorno.
- Producción: desde el Mac, por SSH directo al VPS (`ssh ingenio-vps`, p. ej. `docker exec` en el contenedor del servicio; la llave de firma de UltraQuote está en el VPS); desde la nube, `remoto --produccion` (con aprobación en GitHub) o el botón «Desplegar» con aprobación del usuario. Antes de escribir datos de producción, confirma con el usuario en el chat y saca copia si el servicio la tiene.
- Documentos que no son código: iCloud Drive, con «Optimizar almacenamiento» (quedan en la nube). Nada de copias sueltas en el Escritorio.
- Insumos de proyecto (planos, DXF, suelos, levantamientos): viven en la rama `insumos` del repo del proyecto, carpeta `insumos/<proyecto>/<fecha>/`. Una sesión en la nube no pide archivos arrastrados al chat (no le llegan: son rutas del Mac); los trae con `git fetch origin insumos && git checkout origin/insumos -- insumos/<proyecto>`. Si faltan, pide al usuario enviarlos con la acción rápida «Enviar a proyecto» del Finder (o subirlos en github.com a la rama `insumos`).
- Secretos (`.env`, claves, tokens): en el gestor de contraseñas o en el VPS; nunca en git ni en un chat. Si una clave aparece en un log o transcripción, avisa de inmediato para rotarla.
- Antes de borrar o mover un repo local: 1) todo empujado (ramas y cambios sin commit en `respaldo/<fecha>/…`), 2) ninguna sesión ni proceso con la carpeta como directorio de trabajo, 3) cada sesión activa ya movida a la nube o reemplazada por una sesión cloud con su resumen. Solo entonces se borra. Las sesiones locales inactivas se apagan (su proceso `claude`; reviven al escribirles), no se archivan.
- Ramas: se trabaja en `claude/<tema>`, nunca directo en `main`; todo trabajo se sube a GitHub antes de terminar y, tras fusionar el PR, la rama local se borra.
## GPU compartida y LLM propio (desde 29-nov-2026)
- Hay una GPU NVIDIA RTX 4090 (24 GB VRAM, 16 núcleos, 32 GB RAM) en Hostinger: `ssh gpu-ingenio` (alias de `~/.ssh/config`), con la llave del Mac (no hay clave que pedir). Guía: `~/Developer/ingenio-devops/gpu/LEEME.md`.
- Todo trabajo pesado (entrenar o correr modelos, transcribir, embeddings, OCR, corridas largas, lotes) va ahí con el comando `gpu`: `gpu estado`, `gpu subir <proyecto> <rutas>`, `gpu correr <proyecto> "<comando>"`, `gpu ver <proyecto>`, `gpu traer <proyecto> <ruta> <destino>`. Antes de lanzar, `gpu estado`: es una sola tarjeta para todos.
- LLM propio: Nemotron 3.5 Bolt está instalado pero APAGADO (sale más caro que Haiku por API). Solo se prende bajo demanda con la skill `gpu-bajo-demanda`; para clasificar o resumir en volumen, use Haiku.
- La GPU no guarda nada y cobra por hora: traiga los resultados al terminar y no deje procesos colgados.
<!-- skills-optimizacion:fin -->
