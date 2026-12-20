"""Repos desechables para probar el aislamiento del trabajo de Claude."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from herramientas.carpeta_relevo import preparar


class CarpetaRelevo(unittest.TestCase):
    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", "-C", str(cwd or self.origen),
                                        "-c", "user.name=Prueba", "-c", "user.email=prueba@example.invalid",
                                        "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                                        *args], text=True).strip()

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.origen = Path(temporal.name).resolve() / "repo con espacios"
        self.origen.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.origen / "regla.txt").write_text("inicial")
        self.git("add", "regla.txt")
        self.git("commit", "-qm", "base")
        self.clave = "ab" * 32

    def test_desde_claude_conserva_avance_y_no_cambia_original(self):
        self.git("switch", "-qc", "claude/tarea")
        (self.origen / "regla.txt").write_text("avance")
        self.git("commit", "-qam", "avance")
        copia = Path(preparar(self.origen, self.clave))
        self.assertEqual(self.git("branch", "--show-current", cwd=copia),
                         "codex/relevo-" + self.clave[:16])
        self.assertEqual((copia / "regla.txt").read_text(), "avance")
        (copia / "regla.txt").write_text("siguiente")
        self.assertEqual(self.git("branch", "--show-current"), "claude/tarea")
        self.assertEqual((self.origen / "regla.txt").read_text(), "avance")
        self.assertIsNone(preparar(self.origen, self.clave))

    def test_main_intacta(self):
        self.assertTrue(preparar(self.origen, self.clave))
        self.assertEqual(self.git("branch", "--show-current"), "main")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_cambios_pendientes_o_privado_no_se_copian(self):
        (self.origen / "regla.txt").write_text("avance")
        self.assertIsNone(preparar(self.origen, self.clave))
        (self.origen / "regla.txt").write_text("inicial")
        (self.origen.parent / ".sin-codex").touch()
        self.assertIsNone(preparar(self.origen, self.clave))

    def test_copia_avance_de_codigo_sin_tocar_indice_ni_original(self):
        self.git("switch", "-qc", "claude/codigo")
        archivo = self.origen / "calculo.py"
        archivo.write_text("base = 1\n")
        self.git("add", "calculo.py")
        self.git("commit", "-qm", "base del cálculo")
        archivo.write_text("base = 2\n")
        self.git("add", "calculo.py")
        archivo.write_text("base = 3\n")
        copia = Path(preparar(self.origen, self.clave))
        self.assertEqual((copia / "calculo.py").read_text(), "base = 3\n")
        self.assertEqual(self.git("show", ":calculo.py"), "base = 2")
        self.assertEqual(archivo.read_text(), "base = 3\n")

    def test_archivo_sin_versionar_no_se_traslada(self):
        (self.origen / "nuevo.py").write_text("ejemplo")
        self.assertIsNone(preparar(self.origen, self.clave))

    def test_no_usa_base_atrasada(self):
        self.git("branch", "claude/otra")
        self.git("commit", "--allow-empty", "-qm", "nuevo main")
        self.git("switch", "-q", "claude/otra")
        self.assertIsNone(preparar(self.origen, self.clave))
