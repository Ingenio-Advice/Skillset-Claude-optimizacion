"""Relevo de la escalera local a Codex cuando Claude está apagado por cupo. No gasta cupo: usa el
`codex` falso de test_codex_delegar y un CUPOS_DIR temporal. Ejecutar:
  python3 -m unittest discover -s skills/llm-local/tests -v
"""
import json
import os
import unittest
from unittest import mock

import test_codex_delegar as T

S = T.S
ESQUEMA = {"type": "object", "properties": {"total": {"type": "integer"}}, "required": ["total"]}


class Relevo(T.Base):
    """El modelo local siempre falla la verificación; se mira a dónde sube la tarea."""

    def setUp(self):
        super().setUp()
        self.registro = os.path.join(self.tmp, "registro.jsonl")  # no ensucia el de otras pruebas
        self.filas_antes = []
        p = mock.patch.object(S.agentes, "REGISTRO", self.registro)
        p.start()
        self.addCleanup(p.stop)
        self.haiku = []
        self.respuesta_haiku = '{"etiqueta": "horario"}'

        def escalar(tipo, tid, tarea, previa, motivo, validar):
            self.haiku.append(tarea)
            return validar(self.respuesta_haiku)

        def llamar(modelo, mensajes, formato=None, **kw):
            return {"content": "esto no es la respuesta 999999"}

        for nombre, valor in (("intento_haiku", escalar), ("llamar", llamar),
                              ("exigir_ollama", lambda: None),
                              ("recordar", lambda *a: ([None], [[]])),
                              ("memorizar", lambda *a, **k: None)):
            p = mock.patch.object(S, nombre, valor)
            p.start()
            self.addCleanup(p.stop)

        def historial(h, tipo):  # sin el historial real: siempre arranca en Nemotron
            h.tipo, h.filas = tipo, []
        p = mock.patch.object(S.Historial, "__init__", historial)
        p.start()
        self.addCleanup(p.stop)

    def apagar(self, *proveedores):
        for prov in proveedores:
            S.cargar_cupos().forzar(prov, False, "prueba")

    def responde(self, texto):
        os.environ["FAKE_CODEX_RESPUESTA"] = texto  # lo limpia el mock.patch.dict de Base

    def clasificar(self, **kw):
        r = S.h_clasificar({"textos": ["¿a qué hora abren?"], "etiquetas": ["precio", "horario"], **kw})
        return json.loads(r["texto"])["resultados"][0]

    def test_claude_encendido_sigue_en_haiku(self):
        item = self.clasificar()
        self.assertEqual((item["etiqueta"], item["nivel"]), ("horario", "haiku"))
        self.assertEqual((len(self.haiku), self._llamadas()), (1, []))

    def test_claude_apagado_sube_a_codex_solo_lectura(self):
        self.apagar("claude")
        self.responde('{"etiqueta": "horario"}')
        item = self.clasificar()
        self.assertEqual((item["etiqueta"], item["nivel"], item["verificado"]),
                         ("horario", "terra-medium", True))
        self.assertEqual(self.haiku, [])
        (llamada,) = self._llamadas()
        argv = llamada["argv"]
        self.assertIn("read-only", " ".join(argv))
        self.assertNotIn("workspace-write", " ".join(argv))
        self.assertIn("gpt-6.1-terra", " ".join(argv))
        # Sin la configuración personal: con ella, Codex intenta otra vez las herramientas locales.
        self.assertIn("--ignore-user-config", argv)
        self.assertEqual(argv[-1], "-")
        self.assertIn("¿a qué hora abren?", llamada["stdin"])
        self.assertIn("no abras archivos", llamada["stdin"])

    def test_queda_registrado_con_el_nivel_de_codex(self):
        self.apagar("claude")
        self.responde('{"etiqueta": "horario"}')
        self.clasificar()
        filas = [f for f in self._filas()[len(self.filas_antes):]
                 if f.get("tipo") == "clasificar" and f.get("nivel") == "terra-medium"]
        self.assertEqual([f["exito"] for f in filas], [True])

    def test_respuesta_invalida_de_codex_no_pasa(self):
        self.apagar("claude")
        self.responde('{"etiqueta": "otra cosa"}')
        item = self.clasificar()
        self.assertIsNone(item["etiqueta"])
        self.assertFalse(item["verificado"])
        self.assertEqual(len(self._llamadas()), 1)

    def test_los_dos_apagados_se_queda_en_el_mac(self):
        self.apagar("claude", "codex")
        item = self.clasificar()
        self.assertEqual((item["nivel"], item["verificado"]), ("nemotron", False))
        self.assertIn("Claude apagado", item["fallo"])
        self.assertIn("Codex no respondió", item["fallo"])
        self.assertEqual((self.haiku, self._llamadas()), ([], []))

    def test_privado_no_sale_en_ninguna_herramienta(self):
        self.apagar("claude")
        self.responde('{"etiqueta": "horario"}')
        self.assertFalse(self.clasificar(privado=True)["verificado"])
        self.assertTrue(S.h_extraer({"texto": "total 5", "esquema": ESQUEMA, "privado": True})["error"])
        self.assertTrue(S.h_resumir({"texto": "total 5", "privado": True})["error"])
        self.assertEqual((self.haiku, self._llamadas()), ([], []))

    def test_codex_caido_o_sin_modulo_no_rompe(self):
        self.apagar("claude")
        os.environ["FAKE_CODEX_MODO"] = "falla"
        self.assertIn("Codex no respondió", self.clasificar()["fallo"])
        # Sin el módulo tampoco hay interruptor que leer; se fuerza «Claude apagado» para ver la nota.
        with mock.patch.object(S, "cargar_codex", lambda: None), \
                mock.patch.object(S, "claude_disponible", lambda: (False, "sin cupo")):
            self.assertIn("falta herramientas/codex_delegar.py", self.clasificar()["fallo"])

    def test_interruptor_ilegible_no_apaga_a_claude(self):
        def roto():
            raise RuntimeError("cupos roto")
        for falso in (roto, lambda: None):
            with mock.patch.object(S, "cargar_cupos", falso):
                self.assertEqual(S.claude_disponible(), (True, ""))

    def test_extraer_con_codex(self):
        self.apagar("claude")
        self.responde('{"total": 35000}')
        r = S.h_extraer({"texto": "El total es 35.000 pesos", "esquema": ESQUEMA})
        self.assertFalse(r.get("error"), r["texto"])
        self.assertIn("35000", r["texto"])
        self.assertIn("terra-medium", r["texto"])

    def test_extraer_quita_campos_que_nadie_pidio(self):
        """Visto en vivo: Codex agregó un «fallo» suyo al JSON y pasaba como dato."""
        self.apagar("claude")
        self.responde('{"total": 35000, "fallo": "no pude usar la herramienta local"}')
        r = S.h_extraer({"texto": "El total es 35.000 pesos", "esquema": ESQUEMA})
        self.assertFalse(r.get("error"), r["texto"])
        self.assertIn("35000", r["texto"])
        self.assertNotIn("fallo", r["texto"])
        anidado = {"properties": {"items": {"items": {"properties": {"a": {}}}}}}
        self.assertEqual(S.solo_declarado({"items": [{"a": 1, "b": 2}], "c": 3}, anidado),
                         {"items": [{"a": 1}]})

    def test_resumir_archivos_manda_el_texto_no_la_ruta(self):
        ruta = os.path.join(self.repo, "acta.txt")
        with open(ruta, "w") as f:
            f.write("El acta aprueba 48 columnas para el muelle.")
        self.apagar("claude")
        self.responde("Se aprueban 48 columnas.")
        r = S.h_resumir({"rutas": [ruta]})
        self.assertFalse(r.get("error"), r["texto"])
        self.assertIn("48 columnas", r["texto"])
        (llamada,) = self._llamadas()
        self.assertIn("aprueba 48 columnas para el muelle", llamada["stdin"])
        self.assertNotIn("herramienta Read", llamada["stdin"])


if __name__ == "__main__":
    unittest.main()
