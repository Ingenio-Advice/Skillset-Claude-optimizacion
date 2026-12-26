"""Registro reversible de hooks de relevo en perfiles temporales."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'herramientas' / 'instalar_relevo.py'


class InstalarRelevoTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.kit = root / 'kit'
        (self.kit / 'hooks').mkdir(parents=True)
        for name in ('cupos-turno.py', 'cupos-agente.py', 'escalera-guardia.py'):
            (self.kit / 'hooks' / name).write_text('#!/usr/bin/env python3\n')
        self.profile = root / 'claude'
        self.profile.mkdir()
        self.state = root / 'state'
        self.settings = self.profile / 'settings.json'
        self.env = dict(os.environ, KIT_DIR=str(self.kit), CLAUDE_CONFIG_DIR=str(self.profile), CUPOS_DIR=str(self.state))

    def run_script(self, *args, status=0):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def read(self):
        return json.loads(self.settings.read_text())

    def test_alta_reinstalar_comprobar_y_quitar(self):
        original = {'model': 'opus', 'hooks': {'PreToolUse': [
            {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'echo ajeno'}]}
        ]}, 'otro': {'x': 1}}
        self.settings.write_text(json.dumps(original))
        self.run_script()
        self.assertEqual(self.read(), original)
        self.run_script('--comprobar', status=1)
        self.run_script('--aplicar')
        self.run_script('--comprobar')
        installed = self.read()
        copias = list(self.profile.glob('settings.json.relevo-*.bak'))
        self.assertEqual(len(copias), 1)
        self.assertEqual(json.loads(copias[0].read_text()), original)
        self.assertEqual(copias[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(installed['hooks']['PreToolUse']), 5)
        self.run_script('--aplicar')
        self.assertEqual(self.read(), installed)
        self.assertEqual(list(self.profile.glob('settings.json.relevo-*.bak')), copias)
        self.run_script('--quitar')
        self.assertEqual(self.read(), original)
        self.run_script('--quitar')

    def test_actualiza_tiempo_de_espera_de_hooks_propios(self):
        self.settings.write_text('{}')
        self.run_script('--aplicar')
        datos = self.read()
        for grupos in datos['hooks'].values():
            for g in grupos:
                for h in g['hooks']:
                    if 'cupos-turno' in h['command']:
                        h['timeout'] = 10
        self.settings.write_text(json.dumps(datos))
        self.run_script('--aplicar')
        tiempos = [h['timeout'] for grupos in self.read()['hooks'].values() for g in grupos
                   for h in g['hooks'] if 'cupos-turno' in h['command']]
        self.assertEqual(tiempos, [600, 600, 600])

    def _volver_al_matcher_viejo(self, ajeno=None):
        """Deja la instalación como la hacía la versión que usaba '^rate_limit$'."""
        datos = self.read()
        grupo = datos['hooks']['StopFailure'][0]
        self.assertEqual(grupo['matcher'], 'rate_limit')
        grupo['matcher'] = '^rate_limit$'
        if ajeno:
            grupo['hooks'].insert(0, ajeno)
        self.settings.write_text(json.dumps(datos))
        marca = self.state / 'relevo-hooks.json'
        estado = json.loads(marca.read_text())
        texto = json.dumps(estado['owned'])
        self.assertIn('rate_limit', texto)
        estado['owned'] = json.loads(texto.replace('rate_limit', '^rate_limit$'))
        marca.write_text(json.dumps(estado))

    def test_corrige_el_matcher_viejo_de_cupo_agotado(self):
        self.settings.write_text('{}')
        self.run_script('--aplicar')
        esperado = self.read()
        self._volver_al_matcher_viejo()
        self.run_script('--comprobar', status=1)
        r = self.run_script('--aplicar')
        self.assertIn('hook de cupo agotado corregido', r.stdout)
        self.assertEqual(self.read(), esperado)
        self.run_script('--comprobar')
        self.assertNotIn('corregido', self.run_script('--aplicar').stdout)
        self.run_script('--quitar')
        self.assertFalse(self.read().get('hooks'))

    def test_corregir_matcher_no_toca_hooks_ajenos(self):
        ajeno = {'type': 'command', 'command': 'echo ajeno'}
        self.settings.write_text('{}')
        self.run_script('--aplicar')
        self._volver_al_matcher_viejo(ajeno)
        self.run_script('--aplicar')
        self.run_script('--comprobar')
        grupos = self.read()['hooks']['StopFailure']
        self.assertEqual(grupos[0], {'matcher': '^rate_limit$', 'hooks': [ajeno]})
        self.assertEqual([g['matcher'] for g in grupos], ['^rate_limit$', 'rate_limit'])
        self.run_script('--quitar')
        self.assertEqual(self.read()['hooks'], {'StopFailure': [grupos[0]]})

    def test_preserva_hooks_anteriores_y_grupo_mixto(self):
        old_turn = f'python3.15 "{self.kit}/hooks/cupos-turno.py"'
        old_agent = f'python3 "{self.kit}/hooks/cupos-agente.py"'
        self.env['KIT_DIR'] = str(self.kit)
        original = {'hooks': {
            'UserPromptSubmit': [{'hooks': [{'type': 'command', 'command': old_turn, 'timeout': 10},
                                            {'type': 'command', 'command': 'echo ajeno'}]}],
            'PreToolUse': [{'matcher': 'Agent|Task', 'hooks': [
                {'type': 'command', 'command': old_agent, 'timeout': 5}]}]}}
        # Ruta absoluta histórica del agente en el kit configurado.
        original['hooks']['PreToolUse'][0]['hooks'][0]['command'] = (
            f'python3 "{self.env["KIT_DIR"]}/hooks/cupos-agente.py"')
        self.settings.write_text(json.dumps(original))
        self.run_script('--aplicar')
        self.assertEqual(len(self.read()['hooks']['UserPromptSubmit']), 2)
        self.run_script('--quitar')
        self.assertEqual(self.read(), original)
        marca = self.state / 'relevo-hooks.json'
        self.assertFalse(json.loads(marca.read_text())['activo'])
        self.run_script('--aplicar')
        self.assertTrue(json.loads(marca.read_text())['activo'])

    def test_guarda_historica_del_mac_solo_agrega_los_eventos_nuevos(self):
        self.env['HOME'] = str(self.kit.parent)
        def grupo(nombre):
            cmd = ('f="$HOME/kit/hooks/cupos-' + nombre + '.py"; '
                   '[ -f "$f" ] || exit 0; exec python3 "$f"')
            return {'hooks': [{'type': 'command', 'command': cmd}]}
        original = {'hooks': {
            'UserPromptSubmit': [grupo('turno')],
            'PreToolUse': [{'matcher': 'Agent|Task', **grupo('agente')}]}}
        self.settings.write_text(json.dumps(original))
        self.assertIn('5 hooks', self.run_script().stdout)
        self.run_script('--aplicar')
        self.run_script('--aplicar')
        self.run_script('--comprobar')
        self.assertEqual(len(self.read()['hooks']['UserPromptSubmit']), 2)
        self.assertEqual(len(self.read()['hooks']['PreToolUse']), 4)
        self.assertEqual(len(self.read()['hooks']['StopFailure']), 1)
        self.run_script('--quitar')
        self.assertEqual(self.read(), original)

    def test_sube_tiempo_del_hook_heredado_de_e6_y_lo_devuelve_al_quitar(self):
        self.env['HOME'] = str(self.kit.parent)
        cmd = ('f="$HOME/kit/hooks/cupos-turno.py"; '
               '[ -f "$f" ] || exit 0; exec python3 "$f"')
        original = {'hooks': {'UserPromptSubmit': [
            {'hooks': [{'type': 'command', 'command': cmd, 'timeout': 10}]}]}}
        self.settings.write_text(json.dumps(original))
        self.run_script('--aplicar')
        self.run_script('--aplicar')
        turno = self.read()['hooks']['UserPromptSubmit'][0]['hooks'][0]
        self.assertEqual(turno['timeout'], 600)
        self.run_script('--quitar')
        self.assertEqual(self.read(), original)

    def test_faltan_scripts_y_preserva_grupo_vacio(self):
        original = {'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': []}]}}
        self.settings.write_text(json.dumps(original))
        (self.kit / 'hooks' / 'cupos-agente.py').unlink()
        self.run_script('--aplicar', status=2)
        self.assertEqual(self.read(), original)
        (self.kit / 'hooks' / 'cupos-agente.py').write_text('#!/usr/bin/env python3\n')
        self.run_script('--aplicar')
        self.run_script('--aplicar')
        self.run_script('--quitar')
        self.assertEqual(self.read(), original)

    def test_formato_invalido_y_symlink(self):
        self.settings.write_text('{"hooks": {"PreToolUse": {}}}')
        self.run_script('--aplicar', status=2)
        self.assertEqual(self.settings.read_text(), '{"hooks": {"PreToolUse": {}}}')
        self.settings.unlink()
        target = Path(self.temp.name) / 'outside.json'
        target.write_text('{}')
        self.settings.symlink_to(target)
        self.run_script('--aplicar', status=2)
        self.assertEqual(target.read_text(), '{}')

    def _respaldar_kit(self):
        """Lo que hace `kit.py actualizar`: mueve el kit viejo a .respaldos y pone otro en su sitio."""
        viejo = self.kit.with_name('kit.respaldos') / '20261223-100000-abc1234'
        viejo.parent.mkdir()
        self.kit.rename(viejo)
        shutil.copytree(viejo, self.kit)
        return viejo

    def _comandos(self):
        return [h['command'] for grupos in self.read()['hooks'].values() for g in grupos for h in g['hooks']]

    def test_desde_un_respaldo_no_registra_nada(self):
        # El fallo real: la terminal quedó parada en el kit que `actualizar` movió a .respaldos.
        herramientas = self.kit / 'herramientas'
        herramientas.mkdir()
        shutil.copy(SCRIPT, herramientas)
        self.settings.write_text('{}')
        self.run_script('--aplicar')
        antes = self.settings.read_bytes()
        viejo = self._respaldar_kit()
        env = {k: v for k, v in self.env.items() if k != 'KIT_DIR'}
        for modo in ([], ['--aplicar'], ['--comprobar']):
            r = subprocess.run([sys.executable, 'herramientas/instalar_relevo.py', *modo],
                               cwd=viejo, env=env, text=True, capture_output=True)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn(str(self.kit.resolve() / 'herramientas' / 'instalar_relevo.py'), r.stderr)
            self.assertEqual(self.settings.read_bytes(), antes)
        self.run_script('--comprobar')
        # Quitar sigue permitido: no puede duplicar nada.
        self.env['KIT_DIR'] = str(viejo)
        self.run_script('--quitar')

    def test_aplicar_retira_los_duplicados_de_un_respaldo(self):
        self.settings.write_text(json.dumps({'hooks': {'PreToolUse': [
            {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'echo ajeno'}]}]}}))
        self.run_script('--aplicar')
        limpio = self.read()
        marca = self.state / 'relevo-hooks.json'
        marca_limpia = json.loads(marca.read_text())
        viejo = self._respaldar_kit()
        kit = str(self.kit.resolve())

        def a_viejo(dato):
            return json.loads(json.dumps(dato).replace(kit + '/hooks', str(viejo.resolve()) + '/hooks'))

        sucio, copia = self.read(), a_viejo(limpio)
        for evento, grupos in copia['hooks'].items():
            sucio['hooks'][evento] += [g for g in grupos if 'ajeno' not in json.dumps(g)]
        # Un hook ajeno que vive en el respaldo no es del relevo: se queda.
        otro = {'hooks': [{'type': 'command', 'command': f'python3 {viejo}/hooks/otro.py'}]}
        sucio['hooks']['Stop'] = [otro]
        self.settings.write_text(json.dumps(sucio))
        marca.write_text(json.dumps({**marca_limpia, 'owned': marca_limpia['owned'] + a_viejo(marca_limpia['owned'])}))
        n = sum('.respaldos' in c for c in self._comandos()) - 1
        self.assertGreater(n, 0)

        self.run_script('--comprobar', status=1)
        self.assertIn(f'{n} hooks de copias viejas del kit por retirar', self.run_script().stdout)
        self.assertEqual(self.read(), sucio)
        self.assertIn(f'{n} hooks de copias viejas del kit retirados', self.run_script('--aplicar').stdout)
        self.assertEqual(self.read(), {**limpio, 'hooks': {**limpio['hooks'], 'Stop': [otro]}})
        self.assertNotIn('.respaldos', marca.read_text())
        self.run_script('--comprobar')
        self.assertNotIn('copias viejas', self.run_script('--aplicar').stdout)


if __name__ == '__main__':
    unittest.main()
