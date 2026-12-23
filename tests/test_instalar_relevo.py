"""Registro reversible de hooks de relevo en perfiles temporales."""
import json
import os
from pathlib import Path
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
        for name in ('cupos-turno.py', 'cupos-agente.py'):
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
        self.assertEqual(len(installed['hooks']['PreToolUse']), 3)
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
        self.assertEqual(len(self.read()['hooks']['UserPromptSubmit']), 1)
        self.run_script('--quitar')
        self.assertEqual(self.read(), original)
        marca = self.state / 'relevo-hooks.json'
        self.assertFalse(json.loads(marca.read_text())['activo'])
        self.run_script('--aplicar')
        self.assertTrue(json.loads(marca.read_text())['activo'])

    def test_guarda_historica_del_mac_solo_agrega_los_dos_eventos_nuevos(self):
        self.env['HOME'] = str(self.kit.parent)
        def grupo(nombre):
            cmd = ('f="$HOME/kit/hooks/cupos-' + nombre + '.py"; '
                   '[ -f "$f" ] || exit 0; exec python3 "$f"')
            return {'hooks': [{'type': 'command', 'command': cmd}]}
        original = {'hooks': {
            'UserPromptSubmit': [grupo('turno')],
            'PreToolUse': [{'matcher': 'Agent|Task', **grupo('agente')}]}}
        self.settings.write_text(json.dumps(original))
        self.assertIn('2 hooks', self.run_script().stdout)
        self.run_script('--aplicar')
        self.run_script('--aplicar')
        self.run_script('--comprobar')
        self.assertEqual(len(self.read()['hooks']['UserPromptSubmit']), 1)
        self.assertEqual(len(self.read()['hooks']['PreToolUse']), 2)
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


if __name__ == '__main__':
    unittest.main()
