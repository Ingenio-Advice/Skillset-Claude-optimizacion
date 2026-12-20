"""Instalación del control local en perfiles sintéticos."""
import importlib.util
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


INSTALLER = Path(__file__).resolve().parents[1] / "codex" / "install.py"
spec = importlib.util.spec_from_file_location("instalador_local_primero", INSTALLER)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class LocalPrimeroInstaller(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "perfil con espacios"
        self.codex = self.home / ".codex"
        self.codex.mkdir(parents=True)
        self.source = self.root / "paquete"
        self.source.mkdir()
        (self.source / "local_primero.py").write_text("# control sintético\n")
        self.package = patch.object(installer, "PACKAGE", self.source)
        self.package.start()
        self.addCleanup(self.package.stop)

    def hooks(self):
        return json.loads((self.codex / "hooks.json").read_text())["hooks"]

    def install(self, partial=True, dry=False):
        installer.install(self.home, False, dry, self.codex, self.home / ".agents", partial)

    def test_partial_preserves_other_configuration_and_mixed_group(self):
        other = {"type": "command", "command": "/bin/true", "timeout": 99}
        path = self.codex / "hooks.json"
        initial = {"other": {"keep": True}, "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [other]}],
            "Stop": [{"matcher": "custom", "hooks": [other]}]}}
        path.write_text(json.dumps(initial))
        (self.codex / "config.toml").write_text("invalid = [")
        (self.codex / "AGENTS.md").write_text("personal")
        self.install()
        hooks = self.hooks()
        self.assertEqual(json.loads(path.read_text())["other"], initial["other"])
        self.assertEqual(hooks["PreToolUse"][0], initial["hooks"]["PreToolUse"][0])
        self.assertEqual(hooks["Stop"][0], initial["hooks"]["Stop"][0])
        self.assertEqual((self.codex / "AGENTS.md").read_text(), "personal")
        self.assertEqual((self.codex / "config.toml").read_text(), "invalid = [")
        script = self.codex / "local-primero" / "control.py"
        self.assertEqual(script.read_text(), "# control sintético\n")
        self.assertEqual(script.parent.stat().st_mode & 0o777, 0o700)
        for event in installer.LOCAL_EVENTS:
            command = hooks[event][-1]["hooks"][0]
            self.assertEqual(command["type"], "command")
            self.assertEqual(shlex.split(command["command"]), [sys.executable, "-I", str(script)])
            self.assertEqual(command["timeout"], 5)
        self.assertEqual(hooks["PostToolUse"][-1]["matcher"], installer.LOCAL_EVENTS["PostToolUse"])
        self.assertEqual(hooks["PreToolUse"][-1]["matcher"], installer.LOCAL_EVENTS["PreToolUse"])

    def test_partial_idempotence_backup_and_mixed_entry(self):
        self.install()
        script = self.codex / "local-primero" / "control.py"
        script.write_text("old")
        hooks = self.hooks()
        hooks["Stop"][-1]["hooks"].append({"type": "command", "command": "/usr/bin/true"})
        (self.codex / "hooks.json").write_text(json.dumps({"hooks": hooks}))
        self.install()
        self.assertEqual(self.hooks()["Stop"][-2]["hooks"], [{"type": "command", "command": "/usr/bin/true"}])
        self.assertEqual(script.read_text(), "# control sintético\n")
        backups = list((self.codex / "backups" / "eficiencia-codex").glob("*/codex/local-primero/control.py"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "old")
        before = (self.codex / "hooks.json").read_bytes()
        count = len(list((self.codex / "backups" / "eficiencia-codex").iterdir()))
        self.install()
        self.assertEqual((self.codex / "hooks.json").read_bytes(), before)
        self.assertEqual(len(list((self.codex / "backups" / "eficiencia-codex").iterdir())), count)

    def test_missing_script_or_bad_json_prevents_partial_writes(self):
        (self.source / "local_primero.py").unlink()
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse((self.codex / "hooks.json").exists())
        (self.source / "local_primero.py").write_text("mock")
        (self.codex / "hooks.json").write_text("{")
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse((self.codex / "local-primero").exists())

    def test_unrelated_commands_and_symlinks_are_preserved_or_rejected(self):
        script = self.codex / "local-primero" / "control.py"
        hooks_path = self.codex / "hooks.json"
        unrelated = [{"type": "command", "command": f"echo {shlex.quote(str(script))}"},
                     {"type": "command", "command": f"{sys.executable} -I {shlex.quote(str(script))}.extra"}]
        hooks_path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": unrelated}]}}))
        self.install()
        self.assertEqual(self.hooks()["Stop"][0]["hooks"], unrelated)
        outside = self.root / "outside"
        outside.write_text("original")
        script.unlink()
        script.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(outside.read_text(), "original")

    def test_python_version_change_and_hooks_symlink(self):
        self.install()
        script = self.codex / "local-primero" / "control.py"
        hooks = self.hooks()
        hooks["Stop"][-1]["hooks"][0]["command"] = shlex.join(("/opt/bin/python3.12", "-I", str(script)))
        (self.codex / "hooks.json").write_text(json.dumps({"hooks": hooks}))
        self.install()
        self.assertEqual(len(self.hooks()["Stop"]), 1)
        external = self.root / "external-hooks.json"
        external.write_text("{}")
        (self.codex / "hooks.json").unlink()
        (self.codex / "hooks.json").symlink_to(external)
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(external.read_text(), "{}")

    def test_dry_run_and_project_cli(self):
        self.install(dry=True)
        self.assertFalse((self.codex / "local-primero").exists())
        result = subprocess.run([sys.executable, str(INSTALLER), "--project", str(self.root),
                                 "--solo-local-primero"], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("excluyentes", result.stderr)

    def test_global_plan_and_alternating_merges(self):
        # El paquete real aporta los otros archivos para el plan global.
        with patch.object(installer, "PACKAGE", INSTALLER.parent):
            if not (INSTALLER.parent / "local_primero.py").exists():
                self.skipTest("script en desarrollo por otro agente")
            first = installer.plan_files(self.home, False, self.codex, self.home / ".agents")
            self.assertIn(self.codex / "local-primero" / "control.py", first)
            self.assertIn(self.codex / "hooks.json", first)
            merged = first[self.codex / "hooks.json"].decode()
            partial = installer.merge_local_hooks(merged, self.codex)
            self.assertEqual(json.loads(merged), json.loads(partial))
            installer.install(self.home, False, False, self.codex, self.home / ".agents")
            self.assertFalse((self.codex / "hooks.json.bak").exists())
            self.assertEqual((self.codex / "local-primero" / "control.py").read_bytes(),
                             (INSTALLER.parent / "local_primero.py").read_bytes())
            before = (self.codex / "hooks.json").read_bytes()
            installer.install(self.home, False, False, self.codex, self.home / ".agents", True)
            self.assertEqual((self.codex / "hooks.json").read_bytes(), before)
            # Una actualización global sí conserva copia privada de hooks.json.
            with patch.object(installer, "PACKAGE", INSTALLER.parent):
                (self.codex / "hooks.json").write_text('{"hooks": {}, "personal": true}')
                installer.install(self.home, False, False, self.codex, self.home / ".agents")
            bak = self.codex / "hooks.json.bak"
            self.assertEqual(json.loads(bak.read_text())["personal"], True)
            self.assertEqual(bak.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
