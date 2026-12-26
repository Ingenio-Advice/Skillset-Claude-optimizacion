#!/usr/bin/env python3
"""Registra los hooks del relevo en settings.json del perfil seleccionado."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import uuid


def _paths():
    kit = Path(os.environ.get('KIT_DIR') or Path(__file__).resolve().parent.parent).expanduser().resolve()
    profile_raw = Path(os.environ.get('CLAUDE_CONFIG_DIR') or '~/.claude').expanduser()
    state_raw = Path(os.environ.get('CUPOS_DIR') or '~/.local/state/cupos').expanduser()
    if profile_raw.is_symlink() or state_raw.is_symlink():
        raise ValueError('ruta simbólica rechazada')
    profile = profile_raw.resolve()
    state = state_raw.resolve()
    return kit, profile / 'settings.json', state / 'relevo-hooks.json'


def _respaldos(kit):
    return Path(os.environ.get('KIT_RESPALDOS') or f'{kit}.respaldos').expanduser().resolve()


def _kit_vigente(kit):
    """Si `kit` es una copia guardada por `kit.py actualizar`, devuelve el kit que la reemplazó."""
    carpeta = kit.parent
    if carpeta.name.endswith('.respaldos'):
        return carpeta.with_name(carpeta.name[:-len('.respaldos')])
    propia = os.environ.get('KIT_RESPALDOS')
    if propia and carpeta == Path(propia).expanduser().resolve():
        return Path('~/.local/share/kit-cupos').expanduser()
    return None


def _safe(path):
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError('ruta simbólica rechazada')


def _read_json(path, default):
    _safe(path)
    if not path.exists():
        return default
    with path.open(encoding='utf-8') as fh:
        return json.load(fh)


def _atomic(path, data):
    _safe(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _safe(path)
    fd, name = tempfile.mkstemp(prefix='.relevo-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write('\n')
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _backup(path):
    if path.exists():
        target = path.with_name(path.name + '.relevo-' + uuid.uuid4().hex + '.bak')
        _safe(target)
        with path.open('rb') as src, target.open('xb') as dst:
            os.chmod(target, 0o600)
            shutil.copyfileobj(src, dst)


# El turno espera la respuesta de Codex (hasta ~9 min) antes de devolverla a Claude.
ESPERA_TURNO = 600
# Claude compara el matcher de StopFailure con el tipo de error, texto contra texto.
# Hasta el 23-dic-2026 se instalaba como expresión regular y podía no coincidir.
MATCHER_LIMITE = 'rate_limit'
MATCHER_LIMITE_VIEJO = '^rate_limit$'
NOMBRES_HOOKS = ('cupos-turno.py', 'cupos-agente.py', 'escalera-guardia.py')


def _spec(kit):
    python = str(Path(shutil.which('python3') or sys.executable).absolute())
    def command(name):
        return shlex.join([python, str(kit / 'hooks' / name)])
    return [
        ('UserPromptSubmit', None, command('cupos-turno.py'), ESPERA_TURNO),
        ('PreToolUse', 'Agent|Task', command('cupos-agente.py'), 5),
        ('PreToolUse', None, command('cupos-turno.py'), ESPERA_TURNO),
        # Escalera obligatoria: Workflow también abre agentes; el guardia cierra los atajos.
        ('PreToolUse', 'Workflow|mcp__local__codex_delegar', command('cupos-agente.py'), 5),
        ('PreToolUse', 'Bash|Monitor|Write|Edit|mcp__terminal__run_in_terminal', command('escalera-guardia.py'), 5),
        ('UserPromptSubmit', None, command('escalera-guardia.py'), 5),
        ('StopFailure', MATCHER_LIMITE, command('cupos-turno.py'), ESPERA_TURNO),
    ]


def _valid(settings):
    if not isinstance(settings, dict):
        raise ValueError('settings.json debe ser un objeto')
    hooks = settings.setdefault('hooks', {})
    if not isinstance(hooks, dict):
        raise ValueError('hooks debe ser un objeto')
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            raise ValueError('grupo de hooks inválido')
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get('hooks'), list):
                raise ValueError('grupo de hooks inválido')
            if 'matcher' in group and not isinstance(group['matcher'], str):
                raise ValueError('matcher inválido')
            if any(not isinstance(h, dict) for h in group['hooks']):
                raise ValueError('hook inválido')
    return hooks


def _script(hook):
    """Archivo de Python que ejecuta un hook, o None si no es un comando reconocible."""
    # Acepta el comando histórico y rutas estables de Python 3 en cualquier evento.
    try:
        args = shlex.split(hook.get('command', ''))
    except (ValueError, TypeError, AttributeError):
        return None
    # El instalador histórico del Mac verifica que el archivo exista antes de
    # ejecutar Python. Reconoce solo esa guarda completa, sin evaluar el shell.
    if (args and args[0].startswith('f=') and args[0].endswith(';') and
            args[1:] == ['[', '-f', '$f', ']', '||', 'exit', '0;', 'exec', 'python3', '$f']):
        args = ['python3', args[0][2:-1]]
    if len(args) != 2 or not (Path(args[0]).name == 'python3' or
                                  Path(args[0]).name.startswith('python3.')):
        return None
    ruta = args[1].replace('${HOME}', str(Path.home())).replace('$HOME', str(Path.home()))
    return Path(ruta).expanduser().resolve()


def _matches(event, group, hook, spec, kit):
    wanted_event, matcher, command, _ = spec
    if event != wanted_event or group.get('matcher') != matcher or hook.get('type') != 'command':
        return False
    if hook.get('command') == command:
        return True
    return _script(hook) == (kit / 'hooks' / Path(shlex.split(command)[1]).name).resolve()


def _present(hooks, spec, kit):
    event = spec[0]
    return any(_matches(event, group, hook, spec, kit)
               for group in hooks.get(event, []) for hook in group['hooks'])


def _owned_key(event, matcher, command):
    return {'event': event, 'matcher': matcher, 'command': command}


def _de_copia_vieja(hook, kit):
    """True si el hook ejecuta el relevo desde un respaldo del kit, no desde el kit."""
    script = _script(hook)
    return (script is not None and script.name in NOMBRES_HOOKS and
            script.parent.name == 'hooks' and script.parent.parent.parent == _respaldos(kit))


def _contar_copias(hooks, kit):
    return sum(_de_copia_vieja(hook, kit) for groups in hooks.values()
               for group in groups for hook in group['hooks'])


def _quitar_copias(hooks, marker, kit):
    """Retira los hooks del relevo que apuntan a un respaldo del kit; los demás no se tocan."""
    quitados = 0
    for event, groups in list(hooks.items()):
        kept = []
        for group in groups:
            quedan = [h for h in group['hooks'] if not _de_copia_vieja(h, kit)]
            if len(quedan) == len(group['hooks']):
                kept.append(group)
                continue
            quitados += len(group['hooks']) - len(quedan)
            if quedan:
                kept.append({**group, 'hooks': quedan})
        if kept:
            hooks[event] = kept
        elif groups:
            del hooks[event]
    if quitados:
        def vieja(key):
            return isinstance(key, dict) and _de_copia_vieja(key, kit)
        marker['owned'] = [k for k in marker['owned'] if not vieja(k)]
        marker['tiempos_previos'] = [p for p in marker.get('tiempos_previos', [])
                                     if not (isinstance(p, dict) and vieja(p.get('hook')))]
    return quitados


def _migrar_limite(hooks, marker, specs, kit):
    """Pasa el StopFailure del kit al matcher vigente, sin tocar hooks ajenos."""
    spec = next(s for s in specs if s[0] == 'StopFailure')
    viejo = (spec[0], MATCHER_LIMITE_VIEJO, spec[2], spec[3])
    migrados, grupos = 0, []
    for group in hooks.get('StopFailure', []):
        propios = [h for h in group['hooks'] if _matches('StopFailure', group, h, viejo, kit)]
        if not propios:
            grupos.append(group)
            continue
        ajenos = [h for h in group['hooks'] if h not in propios]
        if ajenos:
            grupos.append({**group, 'hooks': ajenos})
        grupos.append({**group, 'matcher': MATCHER_LIMITE, 'hooks': propios})
        migrados += len(propios)
        for hook in propios:
            antes = _owned_key('StopFailure', MATCHER_LIMITE_VIEJO, hook.get('command'))
            ahora = _owned_key('StopFailure', MATCHER_LIMITE, hook.get('command'))
            marker['owned'] = [ahora if k == antes else k for k in marker['owned']]
            for previo in marker.get('tiempos_previos', []):
                if isinstance(previo, dict) and previo.get('hook') == antes:
                    previo['hook'] = ahora
    if migrados:
        hooks['StopFailure'] = grupos
    return migrados


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--aplicar', action='store_true')
    modes.add_argument('--comprobar', action='store_true')
    modes.add_argument('--quitar', action='store_true')
    args = parser.parse_args(argv)
    try:
        kit, settings_path, marker_path = _paths()
        # `kit.py actualizar` mueve el kit viejo a .respaldos; una terminal que estaba
        # parada en él sigue allí, y desde allí registraría los hooks por segunda vez.
        vigente = _kit_vigente(kit)
        if vigente and not args.quitar:
            print(f'esta es una copia guardada del kit ({kit}); no cambié nada.\n'
                  f'usa la vigente: {shlex.join(["python3", str(vigente / "herramientas" / "instalar_relevo.py")])}'
                  f' --aplicar', file=sys.stderr)
            return 2
        settings = _read_json(settings_path, {})
        hooks = _valid(settings)
        marker = _read_json(marker_path, {'owned': []})
        if not isinstance(marker, dict) or not isinstance(marker.get('owned'), list):
            raise ValueError('marcador inválido')
        specs = _spec(kit)
        if args.aplicar and not all((kit / 'hooks' / name).is_file()
                                    for name in NOMBRES_HOOKS):
            raise ValueError('faltan hooks del kit')
        copias = _quitar_copias(hooks, marker, kit) if args.aplicar else _contar_copias(hooks, kit)
        migrados = _migrar_limite(hooks, marker, specs, kit) if args.aplicar else 0
        missing = [spec for spec in specs if not _present(hooks, spec, kit)]
        if args.comprobar:
            activo = not missing and not copias and marker.get('activo', True)
            print('relevo completo' if activo else 'relevo incompleto')
            return 0 if activo else 1
        if args.quitar:
            owned = marker['owned']
            changed = False
            previos = [p for p in marker.get('tiempos_previos', [])
                       if isinstance(p, dict) and isinstance(p.get('hook'), dict)]
            for event, groups in hooks.items():
                for group in groups:
                    for hook in group['hooks']:
                        key = _owned_key(event, group.get('matcher'), hook.get('command'))
                        for p in previos:
                            if p['hook'] == key and key not in owned:
                                if p.get('timeout') is None:
                                    hook.pop('timeout', None)
                                else:
                                    hook['timeout'] = p['timeout']
                                changed = True
            for event, groups in list(hooks.items()):
                kept = []
                for group in groups:
                    remaining = []
                    for hook in group['hooks']:
                        key = _owned_key(event, group.get('matcher'), hook.get('command'))
                        if key in owned and hook.get('type') == 'command':
                            changed = True
                        else:
                            remaining.append(hook)
                    if remaining or not group['hooks'] or len(remaining) == len(group['hooks']):
                        if len(remaining) != len(group['hooks']):
                            group = {**group, 'hooks': remaining}
                        kept.append(group)
                if kept != groups:
                    if kept:
                        hooks[event] = kept
                    else:
                        del hooks[event]
            if changed:
                _backup(settings_path)
                _atomic(settings_path, settings)
            # Si UserPromptSubmit ya existía en E6, se conserva pero sin lanzar Codex.
            _atomic(marker_path, {'owned': [], 'activo': False})
            print('hooks propios retirados' if changed else 'sin hooks propios')
            return 0
        if not args.aplicar:
            print(f'vista previa: {len(missing)} hooks por añadir')
            if copias:
                print(f'{copias} hooks de copias viejas del kit por retirar')
            return 0
        # Sube el tiempo de espera de todo hook del kit, propio o heredado de E6
        # (la guarda histórica del Mac): con 10 s Claude cortaría a Codex.
        retocados = 0
        previos = marker.setdefault('tiempos_previos', [])
        for event, groups in hooks.items():
            for group in groups:
                for hook in group['hooks']:
                    for spec in specs:
                        if _matches(event, group, hook, spec, kit):
                            if hook.get('timeout') != spec[3]:
                                key = _owned_key(event, group.get('matcher'), hook.get('command'))
                                if key not in marker['owned'] and not any(
                                        p['hook'] == key for p in previos):
                                    # Hook heredado: se anota su tiempo para devolverlo al quitar.
                                    previos.append({'hook': key, 'timeout': hook.get('timeout')})
                                hook['timeout'] = spec[3]
                                retocados += 1
                            break
        if copias:
            print(f'{copias} hooks de copias viejas del kit retirados')
        if (retocados or migrados or copias) and not missing:
            _backup(settings_path)
            _atomic(settings_path, settings)
            _atomic(marker_path, {**marker, 'activo': True})
            if migrados:
                print('hook de cupo agotado corregido')
            if retocados:
                print(f'{retocados} hooks con tiempo de espera actualizado')
            return 0
        if not missing:
            if not marker.get('activo', True):
                _atomic(marker_path, {**marker, 'activo': True})
            print('relevo ya instalado')
            return 0
        for event, matcher, command, timeout in missing:
            group = {'hooks': [{'type': 'command', 'command': command, 'timeout': timeout}]}
            if matcher is not None:
                group['matcher'] = matcher
            hooks.setdefault(event, []).append(group)
            key = _owned_key(event, matcher, command)
            if key not in marker['owned']:
                marker['owned'].append(key)
        _backup(settings_path)
        _atomic(settings_path, settings)
        _atomic(marker_path, {**marker, 'activo': True})
        print(f'{len(missing)} hooks añadidos')
        return 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(f'error de configuración: {type(exc).__name__}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
