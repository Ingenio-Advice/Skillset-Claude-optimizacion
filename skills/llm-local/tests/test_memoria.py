"""Pruebas de la memoria de ejemplos (Etapa 3), sin Ollama. Ejecutar:
  python3 -m unittest discover -s skills/llm-local/tests -v
"""
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("LOCAL_MCP_CACHE", tempfile.mkdtemp(prefix="local_mcp_test_"))
sys.path.insert(0, os.path.join(AQUI, "..", "scripts"))
import memoria as M  # noqa: E402
import servidor_mcp as S  # noqa: E402


def vec(texto, dim=32):
    """Embedding de juguete: bolsa de palabras con hash. Textos con palabras comunes se parecen."""
    v = [0.0] * dim
    for p in texto.lower().split():
        v[int(hashlib.md5(p.encode()).hexdigest(), 16) % dim] += 1.0
    return v


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="memoria_test_")
        self._env = os.environ.get("LOCAL_MEMORIA_DB")
        os.environ["LOCAL_MEMORIA_DB"] = os.path.join(self.dir, "ejemplos.sqlite")
        self._modo = (M.LEER, M.GUARDAR, M.SIN_MEMORIA)
        M.LEER, M.GUARDAR, M.SIN_MEMORIA = True, True, set()  # el mecanismo se prueba en todos

    def tearDown(self):
        M.LEER, M.GUARDAR, M.SIN_MEMORIA = self._modo
        if self._env is None:
            os.environ.pop("LOCAL_MEMORIA_DB", None)
        else:
            os.environ["LOCAL_MEMORIA_DB"] = self._env

    def g(self, entrada, salida="s", privado=False, clave="c", tipo="clasificar", nivel="nemotron"):
        return M.guardar(tipo, clave, entrada, salida, vec(entrada), privado, nivel)

    def b(self, entrada, privados=False, clave="c", tipo="clasificar", **kw):
        return M.buscar(tipo, clave, entrada, vec(entrada), privados, **kw)


class Almacen(Base):
    def test_guarda_y_devuelve_el_mas_parecido(self):
        self.g("pago rechazado con tarjeta débito", "pago")
        self.g("hola buenos días", "saludo")
        self.g("la nevera está dañada", "daño")
        r = self.b("me rechazaron el pago con tarjeta")
        self.assertTrue(r)
        self.assertEqual(r[0]["salida"], "pago")
        self.assertGreaterEqual(r[0]["parecido"], M.MIN_PARECIDO)

    def test_k_y_minimo(self):
        for i in range(6):
            self.g(f"pedido número {i} de arroz", f"s{i}")
        self.assertEqual(len(self.b("pedido de arroz", k=3, minimo=0.0)), 3)
        self.assertEqual(self.b("zzz qqq www", minimo=0.99), [])

    def test_misma_entrada_nunca_es_ejemplo_de_si_misma(self):
        self.g("texto idéntico de prueba", "x")
        self.assertEqual(self.b("texto idéntico de prueba"), [])

    def test_privado_solo_en_tareas_privadas(self):
        self.g("nómina de juan pérez cédula", "privado", privado=True)
        self.assertEqual(self.b("nómina de pedro cédula", privados=False), [])
        r = self.b("nómina de pedro cédula", privados=True)
        self.assertEqual([e["salida"] for e in r], ["privado"])
        self.assertTrue(r[0]["privado"])

    def test_privado_no_se_pierde_al_repetir(self):
        self.g("dato repetido aquí", "a", privado=True)
        self.g("dato repetido aquí", "b", privado=False)
        self.assertEqual(M.contar(), {("clasificar", True): 1})

    def test_clave_y_tipo_separan(self):
        self.g("factura de luz enero", "x", clave="etiquetas-A")
        self.assertEqual(self.b("factura de luz febrero", clave="etiquetas-B"), [])
        self.assertEqual(self.b("factura de luz febrero", clave="etiquetas-A", tipo="extraer"), [])
        self.assertEqual(len(self.b("factura de luz febrero", clave="etiquetas-A")), 1)

    def test_otro_modelo_o_dimension_no_se_mezcla(self):
        M.guardar("clasificar", "c", "uno dos tres", "x", [1.0, 0.0, 0.0], False, "nemotron")
        self.assertEqual(M.buscar("clasificar", "c", "uno dos", [1.0, 0.0], False), [])
        self.assertEqual(M.buscar("clasificar", "c", "uno dos", [1.0, 0.0, 0.0], False,
                                  modelo_embed="otro-modelo"), [])

    def test_modo_apagado(self):
        M.GUARDAR = False
        self.assertFalse(self.g("no se guarda nada"))
        M.GUARDAR, M.LEER = True, False
        self.g("sí se guarda esto")
        self.assertEqual(self.b("sí se guarda"), [])

    def test_sin_vector_no_hace_nada(self):
        self.assertFalse(M.guardar("clasificar", "c", "a", "b", None, False, "nemotron"))
        self.assertEqual(M.buscar("clasificar", "c", "a", None, True), [])

    def test_archivo_solo_lo_lee_el_usuario(self):
        self.g("algo")
        modo = stat.S_IMODE(os.stat(os.environ["LOCAL_MEMORIA_DB"]).st_mode)
        self.assertEqual(modo, 0o600)


class Servidor(Base):
    """Las herramientas con embeber y llamar simulados."""

    def setUp(self):
        super().setUp()
        self.orig = (S.embeber, S.llamar, S.exigir_ollama, S.intento_haiku, S.agentes.REGISTRO,
                     S.claude_disponible)
        S.agentes.REGISTRO = os.path.join(self.dir, "registro.jsonl")  # historial limpio
        S.embeber = lambda textos, tipo="": [vec(t) for t in textos]
        S.exigir_ollama = lambda: None
        self.mensajes = []
        self.respuestas = []

        def llamar(modelo, mensajes, **kw):
            self.mensajes.append(mensajes)
            return {"content": self.respuestas.pop(0)}
        S.llamar = llamar

        def haiku(*a, **kw):
            raise AssertionError("no debía escalar a Haiku")
        S.intento_haiku = haiku
        S.claude_disponible = lambda: (True, "")  # no leer el cupo real del Mac

    def tearDown(self):
        (S.embeber, S.llamar, S.exigir_ollama, S.intento_haiku, S.agentes.REGISTRO,
         S.claude_disponible) = self.orig
        super().tearDown()

    def clasificar(self, textos, privado):
        return S.h_clasificar({"textos": textos, "etiquetas": ["pago", "saludo"], "privado": privado})

    def test_clasificar_guarda_y_luego_usa_el_ejemplo(self):
        self.respuestas = ['{"etiqueta": "pago"}']
        self.clasificar(["me rechazaron el pago con tarjeta"], privado=True)
        self.assertEqual(len(self.mensajes[0]), 2)  # sistema + texto: memoria vacía
        self.respuestas = ['{"etiqueta": "pago"}']
        cuerpo = json.loads(self.clasificar(["rechazaron el pago con la tarjeta débito"], True)["texto"])
        enviados = self.mensajes[1]
        self.assertEqual([m["role"] for m in enviados], ["system", "user", "assistant", "user"])
        self.assertIn("me rechazaron el pago", enviados[1]["content"])
        self.assertEqual(json.loads(enviados[2]["content"]), {"etiqueta": "pago"})
        self.assertEqual(cuerpo["con_ejemplos_de_memoria"], 1)

    def test_clasificar_sin_memoria_por_defecto(self):
        self.assertIn("clasificar", self._modo[2])  # valor por defecto del módulo
        M.SIN_MEMORIA = {"clasificar"}
        S.embeber = lambda *a, **kw: self.fail("no debía cargar el modelo de embeddings")
        for _ in range(2):
            self.respuestas = ['{"etiqueta": "pago"}']
            self.clasificar(["me rechazaron el pago con tarjeta"], privado=True)
        self.assertEqual(len(self.mensajes[1]), 2)  # sin ejemplos
        self.assertEqual(M.contar(), {})  # y nada guardado
        self.assertFalse(self.g("otro texto de pago"))
        self.assertTrue(self.g("otro texto de pago", tipo="extraer"))

    def test_tarea_no_privada_no_recibe_ejemplos_privados(self):
        self.respuestas = ['{"etiqueta": "pago"}']
        self.clasificar(["nómina de juan pérez pago quincena"], privado=True)
        self.respuestas = ['{"etiqueta": "pago"}']
        self.clasificar(["nómina de juan pago quincena"], privado=False)
        self.assertEqual(len(self.mensajes[1]), 2)
        self.assertNotIn("pérez", json.dumps(self.mensajes[1], ensure_ascii=False))

    def test_lo_que_falla_la_verificacion_no_se_guarda(self):
        self.respuestas = ['{"etiqueta": "otra"}']  # fuera de la lista: falla
        self.clasificar(["texto que falla"], privado=True)
        self.assertEqual(M.contar(), {})

    def test_extraer_guarda_solo_lo_verificado(self):
        esquema = {"total": "number"}
        self.respuestas = ['{"total": 999}']  # 999 no aparece en el texto: no se verifica
        r = S.h_extraer({"texto": "Factura por 1.500 pesos", "esquema": esquema, "privado": True})
        self.assertTrue(r.get("error"))
        self.assertEqual(M.contar(), {})
        self.respuestas = ['{"total": 1500}']
        S.h_extraer({"texto": "Factura por 1.500 pesos", "esquema": esquema, "privado": True})
        self.assertEqual(M.contar(), {("extraer", True): 1})
        self.respuestas = ['{"total": 2300}']
        r = S.h_extraer({"texto": "Factura por 2.300 pesos", "esquema": esquema, "privado": True})
        self.assertEqual(len(self.mensajes[-1]), 4)  # sistema + ejemplo (2) + texto
        self.assertIn("1 ejemplo de memoria", r["texto"])

    def test_sin_modelo_de_embeddings_funciona_igual(self):
        S.embeber = lambda textos, tipo="": None
        self.respuestas = ['{"etiqueta": "saludo"}']
        cuerpo = json.loads(self.clasificar(["hola"], privado=True)["texto"])
        self.assertEqual(cuerpo["resultados"][0]["etiqueta"], "saludo")
        self.assertEqual(M.contar(), {})

    def test_cuentas_guarda_la_cola_con_la_respuesta(self):
        largo = "paso intermedio\n" * 200 + "RESPUESTA: 1500"
        self.respuestas = [largo]
        S.h_cuentas({"enunciado": "Suma 1000 y 500 pesos", "privado": True})
        self.respuestas = ["RESPUESTA: 2500"]
        S.h_cuentas({"enunciado": "Suma 2000 y 500 pesos", "privado": True})
        ejemplo = self.mensajes[-1][2]["content"]
        self.assertLessEqual(len(ejemplo), 1501)
        self.assertTrue(ejemplo.endswith("RESPUESTA: 1500"))


class Embeber(unittest.TestCase):
    def setUp(self):
        self.orig = S._http
        S._embed_visto.update(t=0.0, ok=False)

    def tearDown(self):
        S._http = self.orig
        S._embed_visto.update(t=0.0, ok=False)

    def test_sin_modelo_devuelve_none(self):
        S._http = lambda ruta, cuerpo=None, timeout=0: {"models": [{"name": "nemotron-3.5-bolt:e4b"}]}
        self.assertIsNone(S.embeber(["hola"]))

    def test_ollama_apagado_devuelve_none(self):
        def caido(*a, **kw):
            raise S.OllamaApagado("apagado")
        S._http = caido
        self.assertIsNone(S.embeber(["hola"]))


if __name__ == "__main__":
    unittest.main()
