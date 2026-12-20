"""Pruebas de herramientas/sincronizar_agents.py (E4): solo directorios temporales."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "herramientas"))
import sincronizar_agents as sa  # noqa: E402

CLAUDE = """# Reglas de consumo (globales, todos los proyectos)

## Reparto de modelos
- `explorador` (Haiku 5.5): buscar y ubicar código.

## Escalera de modelos: Nemotron → Haiku → Sonnet → Opus
- Cada tarea empieza en el escalón más barato.

## Disciplina de contexto
- Delega en agentes solo los trabajos grandes. Lo chico se hace directo.
- No leas archivos enteros si basta un fragmento. No leas `node_modules`, builds ni lockfiles.
- Pide a los agentes respuestas cortas; nunca que devuelvan código.
  - sub-viñeta que debe caer con su padre
- Respuestas al usuario: conclusión primero, sin relleno.

## Esperas, pruebas y sesiones
- Prohibido esperar con bucles de `sleep`. Lanza el trabajo largo con `run_in_background` y espera el aviso.
- Corre solo las pruebas del módulo que tocaste (p. ej. `pytest tests/test_x.py`). La suite completa va de noche.
<!-- solo-claude -->
- Usa la app para abrir sesiones nuevas.
<!-- /solo-claude -->

## Orden: dónde vive cada cosa
- Código en GitHub, clonado en `~/Developer/<Tema>/<repo>`.
"""

A_MANO = """# Uso eficiente de agentes Codex
<!-- skills-optimizacion:inicio -->
## Orden: dónde vive cada cosa
- copia del instalador
<!-- skills-optimizacion:fin -->

## Retomar trabajo que venía de Claude Code
- Texto escrito a mano por Juan. No se toca.
"""


def silencio(fn, *a, **kw):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        codigo = fn(*a, **kw)
    return codigo, out.getvalue(), err.getvalue()


class Filtro(unittest.TestCase):
    def setUp(self):
        self.cuerpo = sa.generar(CLAUDE)

    def test_quita_lo_solo_de_claude(self):
        for prohibido in ("Reparto de modelos", "Escalera de modelos", "explorador", "run_in_background",
                          "Usa la app", "Delega en agentes", "sub-viñeta", "Pide a los agentes"):
            self.assertNotIn(prohibido, self.cuerpo, prohibido)

    def test_conserva_lo_compartido(self):
        for queda in ("Lo chico se hace directo.", "No leas `node_modules`", "conclusión primero",
                      "Prohibido esperar con bucles de `sleep`.", "(p. ej. `pytest tests/test_x.py`)",
                      "La suite completa va de noche.", "## Orden: dónde vive cada cosa"):
            self.assertIn(queda, self.cuerpo, queda)

    def test_conserva_el_preambulo_sin_el_h1(self):
        cuerpo = sa.generar("# Proyecto X\nUsa siempre la rama main del cliente.\n\n## Disciplina de contexto\n- Lee poco.\n")
        self.assertIn("Usa siempre la rama main del cliente.", cuerpo)
        self.assertNotIn("# Proyecto X", cuerpo)

    def test_reglas_solo_codex(self):
        self.assertIn("## Solo para Codex", self.cuerpo)
        for regla in ("~/.codex/auth.json", "--dangerously-bypass-approvals-and-sandbox",
                      "Producción, VPS, SSH, dinero y borrados", ".sin-codex"):
            self.assertIn(regla, self.cuerpo)

    def test_no_duplica_titulos_del_destino(self):
        cuerpo = sa.generar(CLAUDE, sa.titulos_fuera_del_bloque(A_MANO))
        self.assertNotIn("## Orden", cuerpo)
        self.assertIn("## Esperas", cuerpo)


class Mezcla(unittest.TestCase):
    def test_lo_de_fuera_queda_identico(self):
        nuevo = sa.mezclar(A_MANO, "cuerpo v1\n")
        self.assertTrue(nuevo.startswith(A_MANO))
        otra = sa.mezclar(nuevo, "cuerpo v2\n")
        self.assertTrue(otra.startswith(A_MANO))
        self.assertIn("cuerpo v2", otra)
        self.assertNotIn("cuerpo v1", otra)
        self.assertEqual(otra.count(sa.FIN), 1)

    def test_bloque_en_medio_respeta_ambos_lados(self):
        antes, despues = "# Mío\nantes\n\n", "\n## Al final\ndespués\n"
        doc = antes + sa.envolver("viejo\n") + despues
        nuevo = sa.mezclar(doc, "nuevo\n")
        self.assertTrue(nuevo.startswith(antes))
        self.assertTrue(nuevo.endswith(despues))
        self.assertIn("nuevo", nuevo)

    def test_marcadores_ambiguos(self):
        doble = sa.envolver("a\n") + sa.envolver("b\n")
        with self.assertRaises(ValueError):
            sa.mezclar(doble, "c\n")
        with self.assertRaises(ValueError):
            sa.mezclar(sa.INICIO + " sha256=0 -->\nsin fin\n", "c\n")

    def test_huella_detecta_edicion_a_mano(self):
        doc = sa.envolver("original\n")
        self.assertFalse(sa.editado_a_mano(doc))
        self.assertTrue(sa.editado_a_mano(doc.replace("original", "retocado")))


class Archivo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.origen = self.tmp / "CLAUDE.md"
        self.origen.write_text(CLAUDE, encoding="utf-8")
        self.destino = self.tmp / "codex" / "AGENTS.md"
        self.destino.parent.mkdir()

    def correr(self, *extra):
        return silencio(sa.main, ["--origen", str(self.origen), "--destino", str(self.destino), *extra])

    def test_vista_previa_no_escribe(self):
        self.destino.write_text(A_MANO, encoding="utf-8")
        codigo, out, _ = self.correr()
        self.assertEqual(codigo, 0)
        self.assertIn("+## Solo para Codex", out)
        self.assertIn("Vista previa: nada escrito", out)
        self.assertEqual(self.destino.read_text(encoding="utf-8"), A_MANO)
        self.assertEqual(list(self.destino.parent.glob("*.bak-*")), [])

    def test_comprobar_para_el_doctor(self):
        self.destino.write_text(A_MANO, encoding="utf-8")
        codigo, out, _ = self.correr("--comprobar")
        self.assertEqual(codigo, 1)
        self.assertNotIn("+## Solo para Codex", out)
        self.assertEqual(self.destino.read_text(encoding="utf-8"), A_MANO)
        self.assertEqual(self.correr("--aplicar")[0], 0)
        self.assertEqual(self.correr("--comprobar")[0], 0)

    def test_aplicar_hace_copia_y_no_toca_lo_de_fuera(self):
        self.destino.write_text(A_MANO, encoding="utf-8")
        codigo, out, _ = self.correr("--aplicar")
        self.assertEqual(codigo, 0, out)
        copias = list(self.destino.parent.glob("AGENTS.md.bak-*"))
        self.assertEqual(len(copias), 1)
        self.assertEqual(copias[0].read_text(encoding="utf-8"), A_MANO)
        escrito = self.destino.read_text(encoding="utf-8")
        self.assertTrue(escrito.startswith(A_MANO))
        self.assertIn("## Solo para Codex", escrito)
        codigo, out, _ = self.correr()
        self.assertIn("ya está al día", out)

    def test_bloque_editado_a_mano_exige_forzar(self):
        self.correr("--aplicar")
        texto = self.destino.read_text(encoding="utf-8").replace("## Solo para Codex", "## Solo para Codex (retocado)")
        self.destino.write_text(texto, encoding="utf-8")
        codigo, _, err = self.correr("--aplicar")
        self.assertEqual(codigo, 1)
        self.assertIn("--forzar", err)
        self.assertIn("(retocado)", self.destino.read_text(encoding="utf-8"))
        codigo, _, _ = self.correr("--aplicar", "--forzar")
        self.assertEqual(codigo, 0)
        self.assertNotIn("(retocado)", self.destino.read_text(encoding="utf-8"))

    def test_sin_destino_crea_solo_el_bloque(self):
        codigo, _, _ = self.correr("--aplicar")
        self.assertEqual(codigo, 0)
        texto = self.destino.read_text(encoding="utf-8")
        self.assertTrue(texto.startswith(sa.INICIO))
        self.assertEqual(list(self.destino.parent.glob("*.bak-*")), [])

    def test_modo_repo(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        (repo / "CLAUDE.md").write_text(CLAUDE, encoding="utf-8")
        (repo / "AGENTS.md").write_text("# Hecho por Codex\n", encoding="utf-8")
        codigo, out, _ = silencio(sa.main, ["--repo", str(repo)])
        self.assertEqual(codigo, 0)
        self.assertIn("escrito a mano", out)
        self.assertEqual((repo / "AGENTS.md").read_text(encoding="utf-8"), "# Hecho por Codex\n")

    def test_marcadores_ambiguos_no_escriben(self):
        doble = sa.envolver("a\n") + sa.envolver("b\n")
        self.destino.write_text(doble, encoding="utf-8")
        codigo, _, err = self.correr("--aplicar")
        self.assertEqual(codigo, 2)
        self.assertIn("ambiguos", err)
        self.assertEqual(self.destino.read_text(encoding="utf-8"), doble)


if __name__ == "__main__":
    unittest.main()
