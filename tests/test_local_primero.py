"""Pruebas del control local sin tocar el perfil real."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'codex' / 'local_primero.py'
spec = importlib.util.spec_from_file_location('local_primero', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LocalPrimeroTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'CODEX_HOME': self.tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.db = module.db_open()
        self.addCleanup(self.db.close)

    def event(self, name, **fields):
        event = dict(hook_event_name=name, session_id='session', turn_id='turn', cwd=self.tmp.name)
        event.update(fields)
        return event

    def call(self, name, **fields):
        with self.db:
            return module.handle(self.event(name, **fields), self.db)

    def test_classification_conservative(self):
        cases = {
            'Por favor resume el archivo adjunto': 'local_resumir',
            'Clasifica estos textos en etiquetas A y B': 'local_clasificar',
            'Extrae los campos nombre y fecha de este texto': 'local_extraer',
            'Calcula el 15 por ciento de 200': 'local_cuentas',
            'Compara dos respuestas y elige': 'local_segunda_opinion',
            '¿Cuánto es el 8 % de 3600000?': 'local_cuentas',
            '¿Puedes resumir este texto: uno dos tres cuatro?': 'local_resumir',
            'Resume /tmp/prueba.txt': 'local_resumir',
            'Clasifica en urgente o normal: aviso uno; aviso dos': 'local_clasificar',
            'Compara estas dos propuestas de arquitectura': None,
            '¿Cómo se programa local_resumir?': None,
            'Implementa un hook que detecte nóminas': None,
            'Resume esto': None,
            'Por favor, clasifica en urgente o normal: ¿puedes venir ahora?': 'local_clasificar',
            '¿Podrías extraer el precio de esta factura: 20 pesos?': 'local_extraer',
            'Cambia el botón que calcula el 3 % en la web': None,
        }
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(module.classify(prompt), expected)

    def test_required_tool_denial_attempt_and_stop(self):
        response = self.call('UserPromptSubmit', prompt='Calcula el 15 por ciento de 200')
        self.assertIn('local_cuentas', response['hookSpecificOutput']['additionalContext'])
        wrong = self.call('PreToolUse', tool_name='Bash', tool_input={'command': 'echo hi'})
        self.assertEqual(wrong['hookSpecificOutput']['permissionDecision'], 'deny')
        wrong = self.call('PreToolUse', tool_name='mcp__local__local_cuentas', tool_input={'privado': False})
        self.assertEqual(wrong['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.call('PreToolUse', tool_name='mcp__local__local_cuentas', tool_input={'privado': True}, tool_use_id='call'), {})
        first = self.call('Stop', stop_hook_active=False)
        self.assertEqual(first['decision'], 'block')
        second = self.call('Stop', stop_hook_active=True)
        self.assertEqual(second, {})
        self.call('PostToolUse', tool_name='mcp__local__local_cuentas', tool_input={'privado': True}, tool_use_id='call', tool_response={'content': [{'type': 'text', 'text': '30'}]})
        self.assertEqual(self.db.execute('SELECT status FROM turns').fetchone()[0], 'incumplido')
        self.assertEqual(self.db.execute('SELECT success,required FROM attempts').fetchone(), (1, 1))

    def test_failure_allows_continuation_and_isolation(self):
        self.call('UserPromptSubmit', prompt='Resume el archivo adjunto')
        self.call('PreToolUse', tool_name='mcp__local__local_resumir', tool_input={'privado': True}, tool_use_id='x')
        result = self.call('PostToolUse', tool_name='mcp__local__local_resumir', tool_input={'privado': True}, tool_use_id='x', tool_response={'isError': True, 'content': []})
        self.assertIn('falló', result['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.call('Stop', stop_hook_active=False), {})
        with self.db:
            other = module.handle(self.event('PreToolUse', turn_id='other', tool_name='Bash', tool_input={}), self.db)
        self.assertEqual(other, {})

    def test_stop_continuation_new_turn_is_same_obligation(self):
        self.call('UserPromptSubmit', prompt='Calcula el 15 por ciento de 200')
        reason = self.call('Stop', stop_hook_active=False)['reason']
        with self.db:
            resumed = module.handle(self.event('UserPromptSubmit', turn_id='continuation', prompt=reason), self.db)
            denied = module.handle(self.event('PreToolUse', turn_id='continuation', tool_name='Bash', tool_input={}), self.db)
            next_user = module.handle(self.event('UserPromptSubmit', turn_id='new-user-turn', prompt='Resume el archivo adjunto'), self.db)
        self.assertEqual(resumed, {})
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn('local_resumir', next_user['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM turns WHERE tool IS NOT NULL').fetchone()[0], 2)

    def test_confidential_and_marker_no_storage(self):
        result = self.call('UserPromptSubmit', prompt='Resume este expediente clínico')
        self.assertEqual(result['decision'], 'block')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM turns').fetchone()[0], 0)
        (Path(self.tmp.name) / '.sin-codex').touch()
        result = self.call('UserPromptSubmit', prompt='Calcula el 15 por ciento de 200')
        self.assertEqual(result['decision'], 'block')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM turns').fetchone()[0], 0)

    def test_report_window_and_private_permissions(self):
        self.call('UserPromptSubmit', prompt='Calcula el 15 por ciento de 200')
        self.assertIn('Turnos elegibles: 1', module.report(self.db))
        self.assertEqual((Path(self.tmp.name) / 'local-primero').stat().st_mode & 0o777, 0o700)
        self.assertEqual((Path(self.tmp.name) / 'local-primero' / 'estado.sqlite3').stat().st_mode & 0o777, 0o600)

    def test_policy_persists_after_report_window(self):
        with self.db:
            self.db.execute("UPDATE meta SET value=? WHERE key='start'", (int(module.time.time()) - 8 * module.DAY,))
        result = self.call('UserPromptSubmit', prompt='Calcula el 15 por ciento de 200')
        self.assertIn('local_cuentas', result['hookSpecificOutput']['additionalContext'])
        denied = self.call('PreToolUse', tool_name='Bash', tool_input={})
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.call('Stop', stop_hook_active=False)['decision'], 'block')
        self.assertEqual(self.call('Stop', stop_hook_active=True), {})
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM turns').fetchone()[0], 0)

    def test_model_allowlist_and_confidentiality(self):
        response = {'content': [{'text': '{"modelo":"gpt-oss:20b"}\nNota final'}]}
        event = self.event('PostToolUse', tool_name='mcp__local__local_segunda_opinion')
        self.assertEqual(module.model_info(response, event), ('gpt-oss:20b', 'reportado'))
        event['tool_name'] = 'mcp__local__local_extraer'
        self.assertEqual(module.model_info(response, event)[1], 'previsto')
        self.assertEqual(module.classify('Resume este expediente clínico y crea un script'), 'confidencial')


if __name__ == '__main__':
    unittest.main()
