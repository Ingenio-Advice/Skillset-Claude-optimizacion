"""Partir encargos, buscar con variantes y respetar la tarjeta. Sin modelos: todo es simulado."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
from test_enrutador import agentes  # noqa: E402

busqueda, preparar, recursos = agentes.busqueda, agentes.preparar, agentes.recursos


class ConCarpeta(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = os.path.realpath(t.name)
        self.archivo("motor/cupos.py", "import os\n\n\ndef disponible(proveedor):\n    return True\n\n\n"
                                       "class Validador:\n    def revisar_limite(self):\n        return 1\n")
        self.archivo("spec.md", "# Pieza A\nCambia motor/cupos.py.\n\n## Pruebas\ntexto\n")

    def archivo(self, nombre, texto):
        r = os.path.join(self.d, nombre)
        os.makedirs(os.path.dirname(r), exist_ok=True)
        with open(r, "w", encoding="utf-8") as fh:
            fh.write(texto)
        return r


class Clasificar(ConCarpeta):
    def test_programar(self):
        for t in ("Pieza P1 desde cero: escribir src/diseno/geometria.py y tests/test_geometria.py",
                  "Ejecuta el encargo escrito en _encargo/aca8.md punto por punto",
                  "Implementar la especificación de agua caliente", "Corrige la cota de la losa según spec.md"):
            self.assertTrue(preparar.es_programar(t, self.d), t)

    def test_leer_o_revisar_sigue_en_local(self):
        for t in ("Revisión del código cambiado del motor en la revisión 12",
                  "Explorar en el motor qué es dato y qué está fijo en el código",
                  "Solo lectura: no escribas ni corras el motor. Mira qué módulos hay que corregir",
                  "Resume spec.md", "Escribe un resumen de las ventas de octubre",
                  "Busca la clave repetida\n\n(Contexto, tarea general: corrige el módulo motor/cupos.py)"):
            self.assertFalse(preparar.es_programar(t, self.d), t)

    def test_pequena(self):
        self.assertTrue(preparar.es_pequena("Agrega un comentario a motor/cupos.py", self.d))
        self.assertFalse(preparar.es_pequena("Cambia motor/cupos.py y crea motor/nuevo.py", self.d))


class Paquete(ConCarpeta):
    TAREA = "Implementa spec.md: cambia `revisar_limite` y crea motor/nuevo.py"

    def armar(self, preguntar, tarea=None):
        return preparar.paquete(tarea or self.TAREA, self.d, preguntar)

    def test_lineas_del_codigo_y_lo_inventado_se_descarta(self):
        def modelo(m):
            if "ARCHIVO: motor/cupos.py" in m[1]["content"]:
                return {"resumen": "Tiene 999 reglas", "piezas": [{"n": 3, "por_que": "es el límite"}, {"n": 77}, {"n": "x"}]}
            return {"resumen": "La especificación", "piezas": "nada"}
        texto, error = self.armar(modelo)
        self.assertIsNone(error)
        self.assertIn("9-10 Validador.revisar_limite — es el límite", texto)
        self.assertNotIn("999", texto)  # cifra que no está en el archivo
        self.assertIn("spec.md (6 líneas): La especificación", texto)
        self.assertIn("revisar_limite: motor/cupos.py:9", texto)
        self.assertIn("no aparecen en la carpeta de trabajo: motor/nuevo.py", texto)

    def test_si_el_modelo_se_cae_queda_lo_del_codigo(self):
        def cae(m):
            raise urllib.error.URLError("sin Ollama")
        texto, error = self.armar(cae)
        self.assertIsInstance(error, OSError)
        self.assertIn("4-5 def disponible", texto)

    def test_ruta_corta_se_encuentra_dentro_del_arbol(self):
        """spec_agua.md nombraba instalaciones_casa/hidrosanitario.py; estaba bajo src/ y salía como inexistente."""
        r = self.archivo("src/paquete/casa/agua.py", "def red():\n    pass\n")
        self.archivo("node_modules/casa/agua.py", "x\n")
        for dicho in ("casa/agua.py", "agua.py", "./casa/agua.py"):
            self.assertEqual(preparar.archivos(f"corrige {dicho}", self.d), ([r], []), dicho)
        for i in range(4):
            self.archivo(f"m{i}/comun.py", "")
        self.assertEqual(preparar.archivos("corrige comun.py", self.d), ([], []))  # cuatro: no dice cuál

    def test_sin_nada_que_ubicar_y_sin_secretos(self):
        self.assertEqual(self.armar(lambda m: {}, "Implementa el módulo de saludos"), ("", None))
        self.archivo("credentials.json", '{"a": 1}')
        self.assertEqual(preparar.archivos("cambia credentials.json", self.d), ([], []))


    def test_la_pieza_que_usa_un_nombre_del_encargo_entra_aunque_el_modelo_no_la_escoja(self):
        self.archivo("motor/losa.py", "def otra():\n    pass\n\n\nclass Losa:\n    x = 1\n\n"
                                      "    def cota(self, op):\n        return op['tope_placa_m']\n")
        t = self.armar(lambda m: {"resumen": "", "piezas": [{"n": 1, "por_que": "x"}]},
                       "Corrige `tope_placa_m` en motor/losa.py")[0]
        self.assertIn("8-9 Losa.cota — usa tope_placa_m", t)
        self.assertIn("1-2 def otra", t)
        self.assertNotIn("class Losa", t)


class Tramo(ConCarpeta):
    """Si lee lejos de lo que encontró, se le dice en qué línea está."""

    def setUp(self):
        super().setUp()
        self.archivo("largo.py", "# nada\n" * 290 + "def _punzonamiento():\n    pass\n")
        p = mock.patch.dict(agentes.CFG, {"dir": self.d})
        p.start()
        self.addCleanup(p.stop)

    def test_aviso(self):
        salida, h = agentes.t_buscar_texto("punzonamiento"), {}
        self.assertTrue(salida.startswith("largo.py:291:"), salida)  # ruta corta
        agentes.anotar_hallazgos(salida, h)
        self.assertIn("desde=286", agentes.aviso_de_tramo({"ruta": "largo.py", "desde": 1, "lineas": 100}, h))
        for args in ({"ruta": "largo.py", "desde": 286}, {"ruta": "spec.md"}, {"ruta": "largo.py", "desde": "x"}):
            self.assertEqual(agentes.aviso_de_tramo(args, h), "", args)


class LlamadaEnTexto(unittest.TestCase):
    F = {"buscar_texto": 1, "leer_archivo": 1, "ejecutar": 1}

    def ver(self, t):
        return [c["function"] for c in agentes.llamada_en_texto(t, self.F)]

    def test_se_vuelve_llamada(self):
        self.assertEqual(self.ver('buscar_texto{patron:<|"|>a: b<|"|>,ruta:<|"|>src<|"|>}'),
                         [{"name": "buscar_texto", "arguments": {"patron": "a: b", "ruta": "src"}}])
        self.assertEqual(self.ver('leer_archivo{"ruta": "a.py", "desde": 20}'),
                         [{"name": "leer_archivo", "arguments": {"ruta": "a.py", "desde": 20}}])

    def test_lo_demas_no(self):
        for t in ("", None, "La función es f{x:1}", 'ejecutar{comando:<|"|>ls<|"|>}', 'otra{x:"1"}', "buscar_texto{}"):
            self.assertEqual(self.ver(t), [], t)


class Buscar(ConCarpeta):
    def test_literal_y_alternativas(self):
        self.assertIn("cupos.py:4:", busqueda.buscar("disponible", self.d))
        self.assertEqual(len(busqueda.buscar("disponible|revisar_limite", self.d).splitlines()), 2)
        self.assertIn("cupos.py:4:", busqueda.buscar("disponible(", self.d))  # expresión inválida: literal

    def test_descrita_con_palabras(self):
        self.archivo("motor/otro.py", "def check_quota(user):\n    pass\n")
        self.archivo("notas.md", "límites del día\n")
        s = busqueda.buscar("función que valida el cupo del usuario", self.d)
        self.assertIn("no aparece tal cual", s)
        self.assertIn("otro.py:1:", s.splitlines()[1])
        self.assertIn("notas.md:1:", busqueda.buscar("limitación diaria", self.d))

    def test_la_definicion_va_antes_que_los_comentarios(self):
        self.archivo("a/uno.py", "# revisar zapata del punzonamiento\n" + "# zapata\n" * 60 + "def _punzonamiento(b):\n    pass\n")
        self.archivo("a/dos.py", "# revisar la zapata\n" * 30)
        filas = busqueda.buscar("función que revisa el punzonamiento de zapatas", self.d).splitlines()[1:]
        self.assertIn("def _punzonamiento", filas[0])
        self.assertLessEqual(sum("dos.py" in f for f in filas), busqueda.POR_ARCHIVO)

    def test_muchos_resultados_exactos(self):
        self.archivo("a/uso.py", "# tope\n" * 45)
        self.archivo("a/uso2.py", "# tope\n" * 45)
        self.archivo("z/fin.py", "# nada\ndef calcula_tope():\n    pass\n")
        filas = busqueda.buscar("tope", self.d).splitlines()
        self.assertIn("91 líneas en 3 archivos", filas[0])
        self.assertIn("def calcula_tope", filas[1])
        self.assertEqual(len(busqueda.buscar("tope", os.path.join(self.d, "a/uso.py")).splitlines()), 45)

    def test_apariciones(self):
        self.archivo("a.py", "x = medir_cosa(1)\n" + "comun_total = 1\n" * 80)
        self.archivo("b.py", "\n\ndef medir_cosa(n):\n    return n\n")
        r = busqueda.apariciones(["medir_cosa", "comun_total", "no_esta"], self.d)
        self.assertEqual([(os.path.basename(f), n) for f, n, _ in r.pop("medir_cosa")], [("b.py", 3), ("a.py", 1)])
        self.assertEqual(r, {})

    def test_no_recorre_dependencias(self):
        self.archivo(".venv/lib/x.py", "disponible\n")
        self.archivo("node_modules/x.js", "disponible\n")
        self.assertEqual(len(busqueda.buscar("disponible", self.d).splitlines()), 1)
        self.assertIn("sin coincidencias", busqueda.buscar("zzzqqq", self.d))
        self.assertIn("ERROR", busqueda.buscar("a", os.path.join(self.d, "no-esta")))


@mock.patch.object(recursos.sys, "platform", "darwin")
class Tarjeta(unittest.TestCase):
    def ver(self, modelo="gpt-oss:20b", procesos=(), uso=0, libre=20, cargados=()):
        pesos = {"gpt-oss:20b": 13.8e9, "nemotron-3.5-bolt:e4b": 7.2e9}

        def ollama(url, ruta):
            return [{"name": n, "size": p} for n, p in pesos.items() if ruta == "/api/tags" or n in cargados]
        with mock.patch.multiple(recursos, _ollama=ollama, procesos=lambda: list(procesos),
                                 uso_tarjeta=lambda: uso, memoria_libre_gb=lambda: libre):
            return recursos.ocupada(modelo)

    BLENDER = "/Applications/Blender.app/Contents/MacOS/Blender"

    def test_grande(self):
        self.assertIsNone(self.ver())
        self.assertIn("render", self.ver(procesos=[self.BLENDER + " -b esc.blend"]))
        self.assertIsNone(self.ver(procesos=[self.BLENDER], uso=5))  # abierto y quieto
        self.assertIn("85 %", self.ver(procesos=[self.BLENDER], uso=85))
        self.assertIn("90 %", self.ver(uso=90))
        self.assertIsNone(self.ver(uso=90, cargados=["nemotron-3.5-bolt:e4b"]))  # la usa Nemotron
        self.assertIn("memoria", self.ver(libre=3))

    def test_un_pico_no_cuenta_como_ocupada(self):
        with mock.patch.object(recursos.time, "sleep"):
            for lecturas, esperado in (([94, 5, 0, 4, 5], 5), ([94, 92, 5, 95, 90], 92)):
                with mock.patch.object(recursos, "uso_tarjeta", side_effect=lecturas):
                    self.assertEqual(recursos.uso_sostenido(70), esperado)
            with mock.patch.object(recursos, "uso_tarjeta", side_effect=[8]):  # baja: una sola lectura
                self.assertEqual(recursos.uso_sostenido(70), 8)

    def test_nemotron_y_lo_ya_cargado_pasan(self):
        self.assertIsNone(self.ver("nemotron-3.5-bolt:e4b", [self.BLENDER + " -b x"], 95, 1))
        self.assertIsNone(self.ver(procesos=[self.BLENDER + " -b x"], cargados=["gpt-oss:20b"]))

    def test_un_error_no_frena(self):
        with mock.patch.object(recursos, "_ollama", side_effect=OSError):
            self.assertIsNone(recursos.ocupada("gpt-oss:20b"))


class Comando(ConCarpeta):
    """`boleta` de punta a punta con el modelo simulado."""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"CUPOS_DIR": os.path.join(self.d, "estado"), "CLAUDE_CODE_SESSION_ID": "s"})
        p.start()
        self.addCleanup(p.stop)
        previo = dict(agentes.CFG)
        self.addCleanup(lambda: (agentes.CFG.clear(), agentes.CFG.update(previo)))
        self.cuerpos, self.respuestas, self.ocupada = [], [], None
        for k, v in {"CACHE": os.path.join(self.d, "cache"), "REGISTRO": os.path.join(self.d, "cache", "r.jsonl"),
                     "_post_json": self.post}.items():
            m = mock.patch.object(agentes, k, v)
            m.start()
            self.addCleanup(m.stop)
        m = mock.patch.object(recursos, "ocupada", lambda *a: self.ocupada)
        m.start()
        self.addCleanup(m.stop)

    def post(self, url, cuerpo, timeout):
        self.cuerpos.append(cuerpo)
        r = self.respuestas.pop(0) if self.respuestas else {"ok": False, "motivo": "no"}
        if isinstance(r, Exception):
            raise r
        if isinstance(r, tuple):
            return {"message": {"content": "", "tool_calls": [{"function": {"name": r[0], "arguments": r[1]}}]}, "eval_count": 2}
        return {"message": {"content": r if isinstance(r, str) else json.dumps(r)}, "eval_count": 3}

    def boleta(self, tarea, *extra):
        s = io.StringIO()
        with contextlib.redirect_stdout(s), contextlib.redirect_stderr(io.StringIO()):
            codigo = agentes.main(["boleta", tarea, "--dir", self.d, *extra])
        ruta = os.path.join(self.d, "estado", "boletas.json")
        with open(ruta) if os.path.exists(ruta) else io.StringIO("{}") as fh:
            return codigo, s.getvalue(), list(json.load(fh).values())

    PROGRAMA = "Implementa la especificación de spec.md en motor/cupos.py cambiando el límite del proveedor"

    def test_programar_sale_preparado_y_sin_modelo_grande(self):
        self.respuestas = [{"resumen": "spec", "piezas": []}, {"resumen": "motor", "piezas": [{"n": 1}]}]
        codigo, salida, (b,) = self.boleta(self.PROGRAMA)
        self.assertEqual((codigo, b["causa"], b["peldanos"]), (10, "preparado_local", ["nemotron"]))
        self.assertIn("PAQUETE LOCAL", salida)
        self.assertIn("4-5 def disponible", salida)
        self.assertEqual({c["model"] for c in self.cuerpos}, {agentes.MODELO})
        self.assertFalse(any("tools" in c for c in self.cuerpos))  # no intentó programar

    def test_ollama_caido_entrega_lo_que_saco_el_codigo(self):
        self.respuestas = [urllib.error.URLError(ConnectionRefusedError())]
        codigo, salida, (b,) = self.boleta(self.PROGRAMA)
        self.assertEqual((codigo, b["causa"]), (10, "local_caido"))
        self.assertIn("4-5 def disponible", salida)

    def test_cambio_pequeno_con_escribir_lo_intenta_nemotron(self):
        self.respuestas = ["Listo: agregué el comentario", {"ok": True}]
        codigo, _, boletas = self.boleta("Agrega un comentario corto explicando la función disponible en motor/cupos.py",
                                         "--escribir")
        self.assertEqual((codigo, boletas), (0, []))
        self.assertIn("tools", self.cuerpos[0])

    BUSCA = "Buscar dónde está la función encargada del saludo inicial del programa"

    def test_se_le_pide_insistir_una_sola_vez(self):
        self.respuestas = [("buscar_texto", {"patron": "saludo inicial"}), "NO_TERMINÓ no aparece",
                           ("buscar_texto", {"patron": "greet"}), "NO_TERMINÓ no aparece", {"ok": False}]
        self.ocupada = "hay un render de Blender en curso"
        codigo, salida, (b,) = self.boleta(self.BUSCA)
        self.assertEqual((codigo, b["causa"]), (10, "fallo_local"))
        avisos = [m for m in self.cuerpos[-1]["messages"] if "Solo buscaste: saludo inicial" in str(m.get("content"))]
        self.assertEqual(len(avisos), 1)
        self.assertIn("no pudo correr: hay un render de Blender en curso", salida)
        self.assertEqual({c["model"] for c in self.cuerpos}, {agentes.MODELO})


if __name__ == "__main__":
    unittest.main()
