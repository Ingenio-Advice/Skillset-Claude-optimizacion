#!/usr/bin/env bash
# Instala la barra de cupos (statusLine de Claude Code) y el vigilante (LaunchAgent cada 300 s).
# Por defecto NO cambia nada: muestra lo que haría. Con --aplicar lo hace (solo tras el OK de Juan).
#   herramientas/instalar-cupos.sh            # vista previa
#   herramientas/instalar-cupos.sh --aplicar  # escribe settings.json (con respaldo) y carga launchd
#   herramientas/instalar-cupos.sh --quitar   # descarga el vigilante y quita la statusLine
# Además registra E2–E4 con herramientas/kit.py (lo que falte en la copia sale «pendiente»):
#   --codex          permite tocar ~/.codex (sincronizar AGENTS.md, E4); sin ella no se toca
#   --reiniciar-mcp  detiene el servidor MCP local viejo tras cambiar su ruta
# Variables: KIT_DIR (ruta del kit; por defecto la de este repo), CLAUDE_CONFIG_DIR,
# KIT_LAUNCHAGENTS_DIR, KIT_SIN_LAUNCHCTL=1 (no llama a launchctl).
set -euo pipefail

MODO="ver"
EXTRA=()
for a in "$@"; do
  case "$a" in
    --aplicar) MODO="aplicar" ;;
    --quitar) MODO="quitar" ;;
    --codex|--reiniciar-mcp) EXTRA+=("$a") ;;
    -h|--help) sed -n 2,11p "$0"; exit 0 ;;
    *) echo "opción desconocida: $a" >&2; exit 2 ;;
  esac
done

KIT="${KIT_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
case "$KIT" in
  */.claude/worktrees/*) echo "Aviso: $KIT es un worktree; instala desde el checkout principal (o fija KIT_DIR)." >&2 ;;
  *.respaldos/*)
    # `kit.py actualizar` movió aquí el kit viejo: instalar desde él dejaría todo apuntando al respaldo.
    if [ "$MODO" != "quitar" ]; then
      echo "Esta es una copia guardada del kit ($KIT); no cambié nada." >&2
      echo "Usa la vigente: ${KIT%.respaldos/*}/herramientas/instalar-cupos.sh" >&2
      exit 2
    fi ;;
esac
S="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json"
LA_DIR="${KIT_LAUNCHAGENTS_DIR:-$HOME/Library/LaunchAgents}"
ETQ="co.ingenio.vigilante-cupos"
LA="$LA_DIR/$ETQ.plist"
PY="$(command -v python3)"
BARRA="$KIT/hooks/barra-cupos.sh"

# Componentes E2–E4 (MCP local con codex_delegar, enrutador, AGENTS.md): los registra kit.py
# según el manifiesto. $1: ver|aplicar|quitar
componentes() {
  local kp="$KIT/herramientas/kit.py"
  echo "→ Componentes E2–E4 (kit.py)"
  if [ ! -f "$kp" ]; then
    echo "   pendiente: esta copia no tiene kit.py (llega con kit.py actualizar)"
    return 0
  fi
  KIT_DIR="$KIT" python3 "$kp" instalar "$1" ${EXTRA[@]+"${EXTRA[@]}"} | sed 's/^/  /' \
    || { echo "   ⚠ algún componente no quedó; ver arriba"; [ "$1" != aplicar ]; }
}

plist() { sed -e "s#__PYTHON__#$PY#g" -e "s#__KIT__#$KIT#g" "$KIT/launchd/$ETQ.plist" | grep -v '^<!-- Plantilla'; }

# Edita settings.json con python (sin dependencias). $1: ver|aplicar|quitar
settings() {
  python3 - "$S" "$BARRA" "$1" <<'PY'
import json, os, shutil, sys, time
ruta, barra, modo = sys.argv[1:4]
datos = {}
if os.path.exists(ruta):
    with open(ruta) as fh:
        datos = json.load(fh)
nuevo = {"type": "command", "command": barra, "padding": 0}
actual = datos.get("statusLine")
if modo == "quitar":
    if actual and actual.get("command") == barra:
        datos.pop("statusLine")
    else:
        print("   statusLine: no es la de cupos; no la toco"); sys.exit(0)
elif actual == nuevo:
    print("   statusLine: ya instalada"); sys.exit(0)
elif actual and modo == "aplicar":
    print("   statusLine: ya hay otra (%s); no la reemplazo. Quítala a mano si quieres la de cupos." % actual.get("command")); sys.exit(1)
if modo == "ver":
    print("   statusLine actual: %s" % (json.dumps(actual, ensure_ascii=False) if actual else "(ninguna)"))
    print("   statusLine nueva:  %s" % json.dumps(nuevo, ensure_ascii=False))
    sys.exit(0)
if modo == "aplicar":
    datos["statusLine"] = nuevo
if os.path.exists(ruta):
    shutil.copy2(ruta, ruta + ".bak-cupos-" + time.strftime("%Y%m%d-%H%M%S"))
tmp = ruta + ".tmp-cupos"
with open(tmp, "w") as fh:
    json.dump(datos, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
os.replace(tmp, ruta)
print("   statusLine: %s en %s (respaldo .bak-cupos-*)" % ("instalada" if modo == "aplicar" else "quitada", ruta))
PY
}

case "$MODO" in
  ver)
    echo "Vista previa (no cambia nada; aplica con --aplicar)"
    echo "→ 1. ~/.claude/settings.json: agrega la clave statusLine"
    settings ver
    echo "→ 2. LaunchAgent $LA (cada 300 s: cupos.py vigilar; avisa a 70/85/95 %, al apagar y al encender):"
    plist | sed 's/^/     /'
    echo "   y luego: launchctl bootstrap gui/$(id -u) $LA"
    componentes ver
    echo "→ Estado de hoy:"
    python3 "$KIT/herramientas/cupos.py" estado | sed 's/^/   /'
    ;;
  aplicar)
    echo "→ Barra de estado"
    settings aplicar
    echo "→ Vigilante"
    mkdir -p "$LA_DIR"
    plist > "$LA"
    if [ "${KIT_SIN_LAUNCHCTL:-0}" = 1 ]; then
      echo "   $LA (sin cargar: KIT_SIN_LAUNCHCTL=1)"
    else
      launchctl bootout "gui/$(id -u)/$ETQ" >/dev/null 2>&1 || true
      launchctl bootstrap "gui/$(id -u)" "$LA" && echo "   cargado: $ETQ (registro en /tmp/vigilante-cupos.launchd.log)"
    fi
    componentes aplicar
    ;;
  quitar)
    componentes quitar
    if [ "${KIT_SIN_LAUNCHCTL:-0}" != 1 ]; then
      launchctl bootout "gui/$(id -u)/$ETQ" >/dev/null 2>&1 || true
    fi
    rm -f "$LA"
    echo "→ Vigilante quitado"
    settings quitar
    ;;
esac
