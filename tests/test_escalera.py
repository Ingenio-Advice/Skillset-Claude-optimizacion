"""Pruebas de herramientas/escalera.py: boletas de la escalera (modo, emisión, consumo, permisos)."""
import contextlib
import importlib.util
import io
import json
import os
import stat
import tempfile
import time
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ESCALERA = os.path.join(RAIZ, "herramientas", "escalera.py")
ENCARGO = "revisar los archivos de configuración del proyecto para encontrar claves duplicadas"
PROMPT = "Hay que revisar los archivos de configuración del proyecto para encontrar claves duplicadas."


def _cargar():
    spec = importlib.util.spec_from_file_location("escalera_pruebas", ESCALERA)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.estado = os.path.join(self.tmp.name, "estado")
        self.previo = os.environ.get("CUPOS_DIR")
        os.environ["CUPOS_DIR"] = self.estado
        self.E = _cargar()

    def tearDown(self):
        if self.previo is None:
            os.environ.pop("CUPOS_DIR", None)
        else:
            os.environ["CUPOS_DIR"] = self.previo
        self.tmp.cleanup()

    def boletas(self):
        with open(os.path.join(self.estado, "boletas.json")) as fh:
            return json.load(fh)

    def escribir_boletas(self, datos):
        os.makedirs(self.estado, exist_ok=True)
        with open(os.path.join(self.estado, "boletas.json"), "w") as fh:
            json.dump(datos, fh)


class Modo(Base):
    def test_sin_archivo_es_observar(self):
        self.assertEqual(self.E.modo(), "observar")

    def test_exigir_solo_si_el_archivo_lo_dice(self):
        self.E.poner_modo("exigir")
        self.assertEqual(self.E.modo(), "exigir")
        self.E.poner_modo("observar")
        self.assertEqual(self.E.modo(), "observar")

    def test_ilegible_es_observar(self):
        os.makedirs(self.estado)
        with open(os.path.join(self.estado, "escalera.json"), "w") as fh:
            fh.write("{roto")
        self.assertEqual(self.E.modo(), "observar")

    def test_modo_desconocido_falla(self):
        with self.assertRaises(ValueError):
            self.E.poner_modo("siempre")

    def test_archivo_escrito_con_permiso_600(self):
        self.E.poner_modo("exigir")
        ruta = os.path.join(self.estado, "escalera.json")
        self.assertEqual(stat.S_IMODE(os.stat(ruta).st_mode), 0o600)


class Emitir(Base):
    def test_id_con_formato_y_datos_guardados(self):
        bid = self.E.emitir(ENCARGO, "s1", "fallo_local", motivo="x" * 400, eval_count=7,
                            peldanos=("nemotron",))
        self.assertRegex(bid, r"^BOL-[0-9a-f]{10}$")
        b = self.boletas()[bid]
        self.assertEqual((b["tarea"], b["sesion"], b["causa"], b["peldanos"], b["usos"]),
                         (ENCARGO, "s1", "fallo_local", ["nemotron"], []))
        self.assertEqual(len(b["motivo"]), 300)
        self.assertIsInstance(b["creada"], float)

    def test_fallo_local_sin_tokens_falla(self):
        with self.assertRaises(ValueError):
            self.E.emitir(ENCARGO, "s1", "fallo_local", eval_count=0)

    def test_local_caido_no_exige_tokens(self):
        bid = self.E.emitir(ENCARGO, "s1", "local_caido")
        self.assertEqual(self.boletas()[bid]["causa"], "local_caido")

    def test_causa_desconocida_falla(self):
        with self.assertRaises(ValueError):
            self.E.emitir(ENCARGO, "s1", "otra", eval_count=3)

    def test_purga_las_de_mas_de_48_horas(self):
        viejo = time.time() - 49 * 3600
        self.escribir_boletas({"BOL-0000000001": {"creada": viejo, "tarea": "x", "sesion": "", "causa": "local_caido",
                                                 "motivo": "", "peldanos": ["nemotron"], "usos": []}})
        bid = self.E.emitir(ENCARGO, "s1", "local_caido")
        self.assertNotIn("BOL-0000000001", self.boletas())
        self.assertIn(bid, self.boletas())

    def test_buscar_id(self):
        self.assertEqual(self.E.buscar_id("hola BOL-0123abcdef fin"), "BOL-0123abcdef")
        self.assertIsNone(self.E.buscar_id("BOL-XYZ"))
        self.assertIsNone(self.E.buscar_id(None))


class Parecido(Base):
    def test_encargo_corto_da_cero(self):
        self.assertEqual(self.E.parecido("buscar archivos rotos", "buscar archivos rotos en todo el proyecto"), 0)

    def test_fraccion_de_palabras_del_encargo(self):
        self.assertEqual(self.E.parecido(ENCARGO, PROMPT), 1.0)
        mitad = "revisar archivos configuración proyecto"
        self.assertGreaterEqual(self.E.parecido(ENCARGO, mitad), 0.5)
        self.assertLess(self.E.parecido(ENCARGO, "escribir una migración de bases de datos"), 0.5)

    def test_ignora_tildes_y_mayusculas(self):
        tarea = "Revisar CONFIGURACIÓN de los archivos del proyecto, palabras clave"
        prompt = "revisar configuracion archivos proyecto palabras"
        self.assertAlmostEqual(self.E.parecido(tarea, prompt), 5 / 6)


class Consumir(Base):
    def setUp(self):
        super().setUp()
        self.bid = self.E.emitir(ENCARGO, "s1", "fallo_local", eval_count=5, peldanos=("nemotron",))

    def test_pasa_una_vez_por_peldano(self):
        self.assertEqual(self.E.consumir(self.bid, PROMPT, "s1", "haiku"), (True, ""))
        ok, motivo = self.E.consumir(self.bid, PROMPT, "s1", "haiku")
        self.assertFalse(ok)
        self.assertIn("ya la usó", motivo)

    def test_simular_no_anota_el_uso(self):
        self.assertEqual(self.E.consumir(self.bid, PROMPT, "s1", "haiku", simular=True), (True, ""))
        self.assertEqual(self.boletas()[self.bid]["usos"], [])

    def test_inexistente_vencida_y_otra_sesion(self):
        self.assertEqual(self.E.consumir("BOL-0000000000", PROMPT, "s1", "haiku")[1], "boleta inexistente")
        self.escribir_boletas({self.bid: dict(self.boletas()[self.bid], creada=time.time() - 13 * 3600)})
        self.assertIn("vencida", self.E.consumir(self.bid, PROMPT, "s1", "haiku")[1])
        self.escribir_boletas({self.bid: dict(self.boletas()[self.bid], creada=time.time(), sesion="s2")})
        self.assertIn("otra sesión", self.E.consumir(self.bid, PROMPT, "s1", "haiku")[1])

    def test_sesion_vacia_en_la_boleta_no_restringe(self):
        bid = self.E.emitir(ENCARGO, "", "local_caido")
        self.assertTrue(self.E.consumir(bid, PROMPT, "cualquiera", "haiku")[0])

    def test_sonnet_necesita_haiku_previo_o_en_peldanos(self):
        self.assertIn("sonnet exige", self.E.consumir(self.bid, PROMPT, "s1", "sonnet")[1])
        otra = self.E.emitir(ENCARGO, "s1", "fallo_local", eval_count=5, peldanos=("nemotron", "haiku"))
        self.assertEqual(self.E.consumir(otra, PROMPT, "s1", "sonnet"), (True, ""))

    def test_prompt_sin_el_encargo_no_pasa(self):
        ok, motivo = self.E.consumir(self.bid, "otra cosa sin relación alguna con el asunto", "s1", "haiku")
        self.assertFalse(ok)
        self.assertIn("no corresponde", motivo)

    def archivo(self, texto, nombre="encargo.md"):
        ruta = os.path.join(self.tmp.name, nombre)
        with open(ruta, "w") as fh:
            fh.write(texto)
        return ruta

    def test_encargo_en_el_archivo_que_nombra_el_prompt(self):
        ruta = self.archivo(f"# Encargo\n{ENCARGO}\n")
        for p in (f"Lee y ejecuta completo {ruta}.", f"Ejecuta `{ruta}` (sin commit)", f"Corre `cat {ruta}`"):
            self.assertEqual(self.E.consumir(self.bid, p, "s1", "haiku", simular=True), (True, ""), p)
        con_espacios = self.archivo(ENCARGO, "mi encargo.md")
        self.assertTrue(self.E.consumir(self.bid, f"Lee `{con_espacios}`", "s1", "haiku", simular=True)[0])

    def test_archivo_relativo_a_la_sesion_o_a_la_carpeta_del_prompt(self):
        self.archivo(ENCARGO)
        p = "Lee encargo.md y ejecútalo."
        self.assertFalse(self.E.consumir(self.bid, p, "s1", "haiku", simular=True)[0])
        self.assertTrue(self.E.consumir(self.bid, p, "s1", "haiku", simular=True, carpeta=self.tmp.name)[0])
        self.assertTrue(self.E.consumir(self.bid, f"{p} Carpeta: {self.tmp.name}", "s1", "haiku", simular=True)[0])

    def test_archivo_que_no_es_el_encargo_no_pasa(self):
        relleno = " ".join("palabra" + chr(97 + i) + chr(97 + j) for i in range(20) for j in range(20))
        casos = [self.archivo("Migrar tablas relacionales hacia otro servidor distinto mañana", "otro.md"),
                 self.archivo(f"{ENCARGO} {relleno}", "documento_largo.md"),
                 self.archivo(ENCARGO, "encargo.env"),
                 self.archivo(ENCARGO + " " * self.E.MAX_ARCHIVO_ENCARGO, "enorme.md"),
                 os.path.join(self.tmp.name, "no_existe.md")]
        tubo = os.path.join(self.tmp.name, "tubo.md")
        os.mkfifo(tubo)
        for ruta in casos + [tubo]:
            ok, motivo = self.E.consumir(self.bid, f"Lee {ruta}", "s1", "haiku")
            self.assertFalse(ok, ruta)
            self.assertIn("no corresponde", motivo)

    def test_el_archivo_no_salta_peldanos_ni_repite(self):
        p = f"Lee {self.archivo(ENCARGO)}"
        self.assertIn("sonnet exige", self.E.consumir(self.bid, p, "s1", "sonnet")[1])
        self.assertTrue(self.E.consumir(self.bid, p, "s1", "haiku")[0])
        self.assertIn("ya la usó", self.E.consumir(self.bid, p, "s1", "haiku")[1])


class Permisos(Base):
    def escribir(self, datos):
        os.makedirs(self.estado, exist_ok=True)
        with open(os.path.join(self.estado, "permisos.json"), "w") as fh:
            json.dump(datos, fh)

    def test_vigente_y_vencido(self):
        ahora = time.time()
        self.escribir({"s1": {"escalera": ahora + 60}, "s2": {"escalera": ahora - 60}})
        self.assertTrue(self.E.permiso("s1", "escalera", ahora))
        self.assertFalse(self.E.permiso("s2", "escalera", ahora))
        self.assertFalse(self.E.permiso("s1", "otra", ahora))

    def test_sin_archivo_o_ilegible_no_hay_permiso(self):
        self.assertFalse(self.E.permiso("s1", "escalera"))
        os.makedirs(self.estado)
        with open(os.path.join(self.estado, "permisos.json"), "w") as fh:
            fh.write("[no es un dict")
        self.assertFalse(self.E.permiso("s1", "escalera"))


class Cli(Base):
    def correr(self, *args):
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            codigo = self.E.main(list(args))
        return codigo, salida.getvalue()

    def test_estado_y_modo(self):
        self.assertEqual(self.correr("estado"), (0, "modo: observar\nboletas vigentes: 0\n"))
        self.assertEqual(self.correr("modo", "exigir"), (0, "modo: exigir\n"))
        self.E.emitir(ENCARGO, "s1", "local_caido")
        self.assertIn("modo: exigir", self.correr("estado")[1])
        self.assertIn("boletas vigentes: 1", self.correr("estado")[1])


if __name__ == "__main__":
    unittest.main()
