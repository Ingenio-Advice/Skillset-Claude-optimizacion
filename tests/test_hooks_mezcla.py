"""Pruebas de los hooks de la mezcla de modelos: se les pasa JSON de ejemplo por stdin.
Uso: python3 -m unittest discover -s tests -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(RAIZ, "hooks")


def correr(hook, entrada, config):
    env = dict(os.environ, CLAUDE_CONFIG_DIR=config)
    env.pop("KIT_BASH_UMBRAL", None)
    r = subprocess.run([sys.executable, os.path.join(HOOKS, hook)], input=json.dumps(entrada) if not isinstance(entrada, str) else entrada,
                       capture_output=True, text=True, env=env, timeout=20)
    return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None)


class Base(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.cfg = self._t.name

    def tearDown(self):
        self._t.cleanup()


class BloquearFable(Base):
    def agente(self, **ti):
        return {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"prompt": "x", **ti}}

    def test_niega_alias_y_ids(self):
        for modelo in ("fable", "Fable", "claude-fable-5-2", "claude-fable-5-1", "fable[1m]"):
            rc, out = correr("bloquear-fable.py", self.agente(model=modelo), self.cfg)
            self.assertEqual(rc, 0)
            h = out["hookSpecificOutput"]
            self.assertEqual(h["permissionDecision"], "deny", modelo)
            self.assertIn("Fable", h["permissionDecisionReason"])

    def test_deja_pasar_otros(self):
        for ti in ({}, {"model": "haiku"}, {"model": "sonnet"}, {"model": "claude-opus-5-5"}, {"model": "inherit"}):
            self.assertEqual(correr("bloquear-fable.py", self.agente(**ti), self.cfg), (0, None), ti)

    def test_archivo_permitir_fable(self):
        open(os.path.join(self.cfg, "permitir-fable"), "w").close()
        self.assertEqual(correr("bloquear-fable.py", self.agente(model="fable"), self.cfg), (0, None))

    def test_interruptor_apagado(self):
        os.makedirs(os.path.join(self.cfg, "apagar-hooks"))
        open(os.path.join(self.cfg, "apagar-hooks", "bloquear-fable"), "w").close()
        self.assertEqual(correr("bloquear-fable.py", self.agente(model="fable"), self.cfg), (0, None))

    def test_agente_cuya_definicion_declara_fable(self):
        os.makedirs(os.path.join(self.cfg, "agents"))
        with open(os.path.join(self.cfg, "agents", "lujoso.md"), "w") as fh:
            fh.write("---\nname: lujoso\nmodel: claude-fable-5-2\n---\ncuerpo\n")
        with open(os.path.join(self.cfg, "agents", "barato.md"), "w") as fh:
            fh.write("---\nname: barato\nmodel: claude-haiku-5-5\n---\ncuerpo\n")
        _, out = correr("bloquear-fable.py", self.agente(subagent_type="lujoso"), self.cfg)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(correr("bloquear-fable.py", self.agente(subagent_type="barato"), self.cfg), (0, None))
        self.assertEqual(correr("bloquear-fable.py", self.agente(subagent_type="../../etc/passwd"), self.cfg), (0, None))

    def test_otra_herramienta_y_entrada_rota(self):
        self.assertEqual(correr("bloquear-fable.py", {"tool_name": "Bash", "tool_input": {"model": "fable"}}, self.cfg), (0, None))
        self.assertEqual(correr("bloquear-fable.py", "esto no es json", self.cfg), (0, None))
        self.assertEqual(correr("bloquear-fable.py", "", self.cfg), (0, None))


class BloquearEsperas(Base):
    def bash(self, cmd, **ti):
        return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd, **ti}}

    def niega(self, cmd, **ti):
        rc, out = correr("bloquear-esperas.py", self.bash(cmd, **ti), self.cfg)
        self.assertEqual(rc, 0)
        return out is not None and out["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_niega_sondeos(self):
        for cmd in ("sleep 6", "sleep 30 && echo listo", "sleep 2m", "sleep 5.5", "sleep infinity",
                    "until curl -s localhost:3000; do sleep 2; done",
                    "while true; do sleep 1; done", "while ! test -f x; do sleep 3; done",
                    "for i in 1 2 3; do ls; sleep 1; done", "watch -n 5 ls", "cd repo && watch ls",
                    "bash -c 'until test -f x; do sleep 1; done'", "timeout 60 sleep 30",
                    "FOO=1 sleep 10", "git status\nsleep 20"):
            self.assertTrue(self.niega(cmd), cmd)

    def test_motivo_en_espanol(self):
        _, out = correr("bloquear-esperas.py", self.bash("sleep 60"), self.cfg)
        self.assertIn("run_in_background y espera el aviso", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_deja_pasar(self):
        for cmd in ("sleep 1", "sleep 5", "sleep 0.5; echo hola", "git commit -m 'no hacer sleep 30'",
                    'echo "until x; do sleep 9; done"', "npm run watch", "ls -la", "while read l; do echo $l; done < f",
                    "cat <<'EOF'\nsleep 100\nEOF", "python3 -c 'import time; time.sleep(60)'", "sleep $DEMORA", ""):
            self.assertFalse(self.niega(cmd), cmd)

    def test_en_segundo_plano_pasa(self):
        self.assertFalse(self.niega("sleep 600 && say listo", run_in_background=True))

    def test_otra_herramienta_interruptor_y_entrada_rota(self):
        self.assertEqual(correr("bloquear-esperas.py", {"tool_name": "Read", "tool_input": {"command": "sleep 99"}}, self.cfg), (0, None))
        os.makedirs(os.path.join(self.cfg, "apagar-hooks"))
        open(os.path.join(self.cfg, "apagar-hooks", "bloquear-esperas"), "w").close()
        self.assertFalse(self.niega("sleep 99"))
        self.assertEqual(correr("bloquear-esperas.py", "{{", self.cfg), (0, None))


class ContarBash(Base):
    def ev(self, herramienta, sid="s1", falla=False, **extra):
        return {"session_id": sid, "tool_name": herramienta, "tool_input": {},
                "hook_event_name": "PostToolUseFailure" if falla else "PostToolUse", **extra}

    def test_avisa_al_sexto_bash_y_reinicia(self):
        for i in range(1, 6):
            self.assertEqual(correr("contar-bash.py", self.ev("Bash"), self.cfg), (0, None), i)
        rc, out = correr("contar-bash.py", self.ev("Bash"), self.cfg)
        self.assertEqual(rc, 0)
        h = out["hookSpecificOutput"]
        self.assertEqual(h["hookEventName"], "PostToolUse")
        self.assertIn("6 llamadas Bash seguidas", h["additionalContext"])
        self.assertIn("agente", h["additionalContext"])
        self.assertEqual(correr("contar-bash.py", self.ev("Bash"), self.cfg), (0, None))   # 7: no repite
        correr("contar-bash.py", self.ev("Read"), self.cfg)                                  # otra herramienta: a cero
        for i in range(5):
            self.assertEqual(correr("contar-bash.py", self.ev("Bash"), self.cfg), (0, None))
        self.assertIsNotNone(correr("contar-bash.py", self.ev("Bash"), self.cfg)[1])

    def test_los_fallos_tambien_cuentan(self):
        for i in range(5):
            correr("contar-bash.py", self.ev("Bash", falla=(i % 2 == 0)), self.cfg)
        _, out = correr("contar-bash.py", self.ev("Bash", falla=True), self.cfg)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUseFailure")

    def test_sesiones_independientes(self):
        for i in range(5):
            correr("contar-bash.py", self.ev("Bash", sid="A"), self.cfg)
        self.assertEqual(correr("contar-bash.py", self.ev("Bash", sid="B"), self.cfg), (0, None))
        self.assertIsNotNone(correr("contar-bash.py", self.ev("Bash", sid="A"), self.cfg)[1])

    def test_subagentes_no_cuentan_ni_reinician(self):
        for i in range(5):
            correr("contar-bash.py", self.ev("Bash"), self.cfg)
        for i in range(10):   # un subagente que lee y corre Bash en paralelo no debe ni sumar ni reiniciar
            self.assertEqual(correr("contar-bash.py", self.ev("Bash", agent_id="ag1", agent_type="explorador"), self.cfg), (0, None))
            correr("contar-bash.py", self.ev("Read", agent_id="ag1"), self.cfg)
        self.assertIsNotNone(correr("contar-bash.py", self.ev("Bash"), self.cfg)[1])

    def test_estado_en_archivo_por_sesion(self):
        correr("contar-bash.py", self.ev("Bash", sid="abc/../x"), self.cfg)
        carpeta = os.path.join(self.cfg, "state", "bash-seguidos")
        self.assertEqual(len(os.listdir(carpeta)), 1)
        with open(os.path.join(carpeta, os.listdir(carpeta)[0])) as fh:
            self.assertEqual(json.load(fh)["bash_seguidos"], 1)

    def test_interruptor_y_entrada_rota(self):
        self.assertEqual(correr("contar-bash.py", "no json", self.cfg), (0, None))
        self.assertEqual(correr("contar-bash.py", {"tool_name": "Bash"}, self.cfg), (0, None))   # sin session_id
        os.makedirs(os.path.join(self.cfg, "apagar-hooks"))
        open(os.path.join(self.cfg, "apagar-hooks", "contar-bash"), "w").close()
        for i in range(8):
            self.assertEqual(correr("contar-bash.py", self.ev("Bash"), self.cfg), (0, None))


if __name__ == "__main__":
    unittest.main()
