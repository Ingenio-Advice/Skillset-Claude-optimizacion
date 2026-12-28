"""Pruebas unitarias del servidor MCP local (sin Ollama). Ejecutar:
  python3 -m unittest discover -s skills/llm-local/tests -v
"""
import importlib.util
import io
import json
import math
import os
import sys
import contextlib
import tempfile
import unittest
from unittest import mock

AQUI = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="local_mcp_test_")
os.environ["LOCAL_MCP_CACHE"] = TMP
sys.path.insert(0, os.path.join(AQUI, "..", "scripts"))
import servidor_mcp as S  # noqa: E402

TORNEO = "/Users/jj/Developer/skills-optimizacion/benchmarks/torneo-modelos-2026-12/torneo.py"


def fila(tipo, nivel, exito, tid):
    return {"evento": "intento", "tipo": tipo, "nivel": nivel, "exito": exito, "tarea_id": tid}


class LectorNumeros(unittest.TestCase):
    def test_casos_colombianos(self):
        casos = {"172923": 172923.0, "1.234.567": 1234567.0, "1.234,5": 1234.5, "1,234.5": 1234.5,
                 "7642.5": 7642.5, "0,025": 0.025, "-3,5": -3.5, "1,234,567": 1234567.0,
                 "12.": 12.0, " 978213346 ": 978213346.0}
        for texto, esperado in casos.items():
            self.assertEqual(S.a_numero(texto), esperado, texto)

    def test_extraer_respuesta(self):
        self.assertEqual(S.extraer_respuesta("calculo...\nRESPUESTA: 172923"), 172923)
        self.assertEqual(S.extraer_respuesta("RESPUESTA: **$1.234.567**"), 1234567)
        self.assertEqual(S.extraer_respuesta("RESPUESTA: 5\nRESPUESTA: 7,5"), 7.5)  # la última
        self.assertEqual(S.extraer_respuesta("<think>RESPUESTA: 1</think>RESPUESTA: 2"), 2)
        self.assertIsNone(S.extraer_respuesta("no hay línea final"))
        self.assertIsNone(S.extraer_respuesta(None))

    @unittest.skipUnless(os.path.exists(TORNEO), "torneo.py no está en esta máquina")
    def test_igual_al_del_torneo(self):
        spec = importlib.util.spec_from_file_location("torneo", TORNEO)
        t = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(t)
        for s in ["172923", "1.234,5", "1,234.5", "7642.5", "-3,5", "1,234,567", "12."]:  # («0,025» difiere a propósito)
            self.assertEqual(S.a_numero(s), t.a_numero(s), s)


class Repartidor(unittest.TestCase):
    def historial(self, resultados, tipo="extraer"):
        return [fila(tipo, "nemotron", ok, f"t{i}") for i, ok in enumerate(resultados)]

    def test_sin_historial_empieza_en_nemotron(self):
        self.assertEqual(S.decidir_nivel([])[0], "nemotron")
        self.assertEqual(S.decidir_nivel(self.historial([False] * 19))[0], "nemotron")

    def test_buena_tasa_sigue_en_nemotron(self):
        self.assertEqual(S.decidir_nivel(self.historial([True] * 10 + [False] * 10))[0], "nemotron")

    def test_menos_de_50_pasa_a_haiku(self):
        h = self.historial([True] * 9 + [False] * 11)
        self.assertEqual(S.decidir_nivel(h)[0], "haiku")

    def test_solo_cuenta_las_ultimas_20(self):
        h = self.historial([False] * 30 + [True] * 12 + [False] * 8)  # últimas 20: 12 bien
        self.assertEqual(S.decidir_nivel(h)[0], "nemotron")

    def test_sondeo_cada_10_tareas(self):
        h = self.historial([False] * 20)
        for i in range(9):  # 9 tareas que empezaron en Haiku
            h.append(fila("extraer", "haiku", True, f"h{i}"))
        self.assertEqual(S.decidir_nivel(h)[0], "haiku")
        h.append(fila("extraer", "haiku", True, "h9"))  # la décima: toca sondear
        self.assertEqual(S.decidir_nivel(h)[0], "nemotron")

    def test_escalada_de_la_misma_tarea_no_cuenta_dos_veces(self):
        h = self.historial([False] * 20)
        for i in range(9):  # 9 tareas, cada una con intento Haiku
            h.append(fila("extraer", "haiku", True, f"h{i}"))
        h.append(fila("extraer", "haiku", True, "h8"))  # segundo intento de la tarea h8
        self.assertEqual(S.decidir_nivel(h)[0], "haiku")

    def test_sondeo_fallido_reinicia_la_cuenta(self):
        h = self.historial([False] * 20)
        h += [fila("extraer", "haiku", True, f"h{i}") for i in range(10)]
        h.append(fila("extraer", "nemotron", False, "s1"))  # el sondeo falló
        h.append(fila("extraer", "haiku", True, "s1"))      # y esa misma tarea subió a Haiku
        self.assertEqual(S.decidir_nivel(h)[0], "haiku")

    def test_recuperacion_con_tres_sondeos_buenos(self):
        h = self.historial([False] * 17 + [True] * 3)
        self.assertEqual(S.decidir_nivel(h)[0], "nemotron")

    def test_resolver_privado_no_escala(self):
        llamadas = []
        hist = S.Historial.__new__(S.Historial)
        hist.tipo, hist.filas = "extraer", self.historial([False] * 20)
        r = S.resolver_tarea("extraer", hist, True,
                             lambda tid: (False, "borrador", "no pasó"),
                             lambda *a: llamadas.append(a) or (True, "x", ""))
        self.assertFalse(r["ok"])
        self.assertEqual(llamadas, [])  # nunca llamó a la nube pese a tasa baja
        self.assertEqual(r["nivel"], "nemotron")

    def test_resolver_escala_y_anota(self):
        hist = S.Historial.__new__(S.Historial)
        hist.tipo, hist.filas = "extraer", []
        r = S.resolver_tarea("extraer", hist, False,
                             lambda tid: (False, "mal", "rechazado"),
                             lambda tid, previa, motivo: (True, "bien", ""))
        self.assertTrue(r["ok"])
        self.assertEqual((r["nivel"], r["valor"]), ("haiku", "bien"))
        self.assertEqual([(f["nivel"], f["exito"]) for f in hist.filas],
                         [("nemotron", False), ("haiku", True)])

    def test_resolver_empieza_en_haiku_si_la_tasa_es_baja(self):
        hist = S.Historial.__new__(S.Historial)
        hist.tipo, hist.filas = "extraer", self.historial([False] * 20)
        vistos = []
        r = S.resolver_tarea("extraer", hist, False,
                             lambda tid: vistos.append("local") or (True, "n", ""),
                             lambda tid, p, m: vistos.append("nube") or (True, "h", ""))
        self.assertEqual(vistos, ["nube"])
        self.assertEqual(r["nivel"], "haiku")


class UmbralClasificar(unittest.TestCase):
    """LOCAL_CLASIFICAR_UMBRAL: escalar a Haiku cuando Nemotron duda (Etapa 5 del banco de intenciones)."""

    def lp(self, partes):
        return [{"token": t, "logprob": l} for t, l in partes]

    def test_confianza_suma_solo_los_tokens_de_la_etiqueta(self):
        contenido = '{"etiqueta": "precio"}'
        lps = self.lp([('{"', 0.0), ('et', 0.0), ('iqueta', 0.0), ('": "', 0.0),
                       ('pre', -0.1), ('cio', -0.2), ('"}', -5.0)])
        self.assertAlmostEqual(S.confianza_etiqueta(contenido, "precio", lps), math.exp(-0.3))
        self.assertIsNone(S.confianza_etiqueta(contenido, "precio", []))
        self.assertIsNone(S.confianza_etiqueta(contenido, "horario", lps))

    def test_variable_de_entorno(self):
        for valor, esperado in (("", None), ("0.6", 0.6), ("abc", None), ("1.5", None), ("0", None)):
            with mock.patch.dict(os.environ, {"LOCAL_CLASIFICAR_UMBRAL": valor}):
                self.assertEqual(S.umbral_clasificar(), esperado, valor)

    def correr(self, umbral, logprob, privado=False):
        pedidos, nube = [], []

        def llamar(modelo, mensajes, formato=None, logprobs=0, **kw):
            pedidos.append(logprobs)
            msg = {"content": '{"etiqueta": "precio"}'}
            if logprobs:
                msg["_logprobs"] = self.lp([('{"etiqueta": "', 0.0), ('precio', logprob), ('"}', 0.0)])
            return msg

        def haiku(tipo, tid, tarea, contexto, motivo, verificar):
            nube.append(motivo)
            return True, {"etiqueta": "horario"}, ""

        entorno = {"LOCAL_CLASIFICAR_UMBRAL": umbral} if umbral else {}
        with mock.patch.dict(os.environ, entorno, clear=False), \
                mock.patch.object(S, "llamar", llamar), \
                mock.patch.object(S, "intento_haiku", haiku), \
                mock.patch.object(S, "claude_disponible", lambda: (True, "")), \
                mock.patch.object(S, "exigir_ollama", lambda: None), \
                mock.patch.object(S, "recordar", lambda *a: ([None], [[]])), \
                mock.patch.object(S, "memorizar", lambda *a, **k: None), \
                mock.patch.object(S.Historial, "__init__", lambda self, tipo: setattr(self, "filas", []) or setattr(self, "tipo", tipo)):
            if not umbral:
                os.environ.pop("LOCAL_CLASIFICAR_UMBRAL", None)
            r = S.h_clasificar({"textos": ["¿cuánto vale?"], "etiquetas": ["precio", "horario"],
                                "privado": privado})
        return json.loads(r["texto"])["resultados"][0], pedidos, nube

    def test_sin_umbral_no_pide_logprobs_ni_escala(self):
        item, pedidos, nube = self.correr(None, math.log(0.1))
        self.assertEqual((item["etiqueta"], item["nivel"]), ("precio", "nemotron"))
        self.assertEqual((pedidos, nube), ([0], []))

    def test_confianza_alta_se_queda_en_nemotron(self):
        item, pedidos, nube = self.correr("0.6", math.log(0.9))
        self.assertEqual((item["etiqueta"], item["nivel"]), ("precio", "nemotron"))
        self.assertEqual((pedidos, nube), ([5], []))

    def test_confianza_baja_escala_a_haiku(self):
        item, _, nube = self.correr("0.6", math.log(0.3))
        self.assertEqual((item["etiqueta"], item["nivel"]), ("horario", "haiku"))
        self.assertTrue(nube and "confianza baja" in nube[0])

    def test_confianza_baja_en_privado_no_sale_del_mac(self):
        item, _, nube = self.correr("0.6", math.log(0.3), privado=True)
        self.assertEqual(nube, [])
        self.assertFalse(item["verificado"])
        self.assertIn("confianza baja", item["fallo"])


class ModeloClasificar(unittest.TestCase):
    """LOCAL_CLASIFICAR_MODELO: el LoRA de intenciones fusionado en Ollama, apagado por defecto."""

    def correr(self, entorno):
        modelos = []

        def llamar(modelo, mensajes, formato=None, logprobs=0, **kw):
            modelos.append(modelo)
            return {"content": '{"etiqueta": "precio"}'}

        @contextlib.contextmanager
        def intento(tipo, nivel, modelo, tid, privado=False):
            modelos.append(f"registro:{modelo}")  # sin escribir en el registro compartido
            yield {}

        with mock.patch.dict(os.environ, entorno, clear=False), \
                mock.patch.object(S, "llamar", llamar), \
                mock.patch.object(S, "intento", intento), \
                mock.patch.object(S, "exigir_ollama", lambda: None), \
                mock.patch.object(S, "recordar", lambda *a: ([None], [[]])), \
                mock.patch.object(S, "memorizar", lambda *a, **k: None), \
                mock.patch.object(S.Historial, "__init__", lambda self, tipo: setattr(self, "filas", []) or setattr(self, "tipo", tipo)):
            if "LOCAL_CLASIFICAR_MODELO" not in entorno:
                os.environ.pop("LOCAL_CLASIFICAR_MODELO", None)
            r = S.h_clasificar({"textos": ["¿cuánto vale?"], "etiquetas": ["precio", "horario"]})
        return json.loads(r["texto"])["resultados"][0], modelos

    def test_sin_variable_usa_el_nemotron_base(self):
        item, modelos = self.correr({})
        m = S.MODELOS["nemotron"]
        self.assertEqual(modelos, [f"registro:{m}", m])
        self.assertEqual((item["etiqueta"], item["nivel"]), ("precio", "nemotron"))

    def test_vacia_cuenta_como_apagada(self):
        _, modelos = self.correr({"LOCAL_CLASIFICAR_MODELO": "  "})
        m = S.MODELOS["nemotron"]
        self.assertEqual(modelos, [f"registro:{m}", m])

    def test_con_variable_usa_el_modelo_indicado(self):
        item, modelos = self.correr({"LOCAL_CLASIFICAR_MODELO": "nemotron-intenciones"})
        self.assertEqual(modelos, ["registro:nemotron-intenciones", "nemotron-intenciones"])
        self.assertEqual(item["etiqueta"], "precio")


class Tarjeta(unittest.TestCase):
    def test_con_la_tarjeta_ocupada_no_carga_nada(self):
        with mock.patch.object(S.agentes.recursos, "ocupada", return_value="hay un render de Blender en curso"), \
                mock.patch.object(S, "_http") as http, self.assertRaisesRegex(S.ErrorLocal, "render"):
            with S.uso_modelo("gpt-oss:20b"):
                self.fail("no debía cargar")
        http.assert_not_called()


class Registro(unittest.TestCase):
    def test_intento_escribe_fila_completa(self):
        antes = len(S.leer_intentos("clasificar"))
        with S.intento("clasificar", "nemotron", "nemotron-x", "clasificar-abc", True) as res:
            S._acumular("nemotron-x", {"prompt_eval_count": 40, "eval_count": 7})
            S._acumular("otro", {"prompt_eval_count": 5, "eval_count": 1})
            res["exito"] = True
        with open(S.agentes.REGISTRO) as f:
            filas = [json.loads(l) for l in f]
        f = [x for x in filas if x.get("tarea_id") == "clasificar-abc" and x.get("evento") == "intento"][0]
        self.assertEqual((f["prompt_eval_count"], f["eval_count"], f["nivel"], f["exito"], f["tipo"]),
                         (40, 7, "nemotron", True, "clasificar"))
        self.assertTrue(f["privado"] and "segundos" in f)
        self.assertEqual(len(S.leer_intentos("clasificar")), antes + 1)
        self.assertTrue(any(x.get("evento") == "apoyo" for x in filas))

    def test_ollama_apagado_no_cuenta_como_fallo_del_modelo(self):
        antes = len(S.leer_intentos("resumir"))
        with self.assertRaises(S.OllamaApagado):
            with S.intento("resumir", "nemotron", "nemotron-x", "resumir-1"):
                raise S.OllamaApagado("apagado")
        self.assertEqual(len(S.leer_intentos("resumir")), antes)


class Esquemas(unittest.TestCase):
    esq = {"type": "object", "required": ["a", "b"], "properties": {
        "a": {"type": "number"}, "b": {"type": "string", "enum": ["x", "y"]},
        "c": {"type": "array", "items": {"type": "integer"}}}}

    def test_valido_e_invalido(self):
        self.assertEqual(S.validar_esquema({"a": 1.5, "b": "x", "c": [1, 2]}, self.esq), [])
        self.assertTrue(S.validar_esquema({"a": "1", "b": "x"}, self.esq))
        self.assertTrue(S.validar_esquema({"a": 1}, self.esq))
        self.assertTrue(S.validar_esquema({"a": 1, "b": "z"}, self.esq))
        self.assertTrue(S.validar_esquema({"a": True, "b": "x"}, self.esq))
        self.assertTrue(S.validar_esquema({"a": 1, "b": "x", "c": [1.5]}, self.esq))

    def test_mapa_simple(self):
        e = S.normalizar_esquema({"nombre": "string", "valor": "number"})
        self.assertEqual(e["required"], ["nombre", "valor"])
        with self.assertRaises(S.ErrorLocal):
            S.normalizar_esquema("nada")

    def test_json_de_texto(self):
        self.assertEqual(S.json_de_texto('Aquí: {"a": 1} listo'), {"a": 1})
        self.assertIsNone(S.json_de_texto("sin json"))


class Resumen(unittest.TestCase):
    def test_cifras_verificadas(self):
        fuente = "Total 1.234.567 pesos en /Users/jj/x/a.txt, 45 obras y 2026."
        self.assertTrue(S.verificar_cifras("Son 1.234.567 pesos (/Users/jj/x/a.txt).", fuente)[0])
        self.assertTrue(S.verificar_cifras("Son 1234567 pesos.", fuente)[0])
        self.assertFalse(S.verificar_cifras("Son 1.234.568 pesos.", fuente)[0])
        self.assertFalse(S.verificar_cifras("Ver /Users/jj/otro/b.txt", fuente)[0])
        self.assertTrue(S.verificar_cifras("Hay 45 obras", fuente)[0])  # cifras cortas pasan

    def test_trocear_respeta_limite(self):
        texto = "\n".join(f"linea {i} " + "x" * 50 for i in range(500))
        trozos = S.trocear([("f", texto)], maximo=2000)
        self.assertTrue(all(len(t) <= 2000 for _, t in trozos))
        self.assertEqual("".join(t for _, t in trozos), texto)  # sin pérdidas

    def test_rutas_sensibles_rechazadas(self):
        for r in ["~/.ssh/id_rsa", "/tmp/.env", "/tmp/clave.pem", os.path.expanduser("~/.aws/credentials")]:
            with self.assertRaises(S.ErrorLocal):
                S.leer_fuentes([r], None)
        with self.assertRaises(S.ErrorLocal):
            S.leer_fuentes(["/no/existe.txt"], None)
        with self.assertRaises(S.ErrorLocal):
            S.leer_fuentes(None, None)


class Protocolo(unittest.TestCase):
    def conversar(self, mensajes):
        entrada = io.StringIO("\n".join(json.dumps(m) for m in mensajes) + "\n")
        salida = io.StringIO()
        S.servir(entrada, salida)
        import time
        time.sleep(0.3)  # las llamadas a herramientas corren en hilos
        return [json.loads(l) for l in salida.getvalue().splitlines()]

    def test_initialize_y_lista(self):
        r = self.conversar([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "ping"},
            {"jsonrpc": "2.0", "id": 4, "method": "nada/raro"}])
        self.assertEqual(r[0]["result"]["serverInfo"]["name"], "local")
        nombres = {t["name"] for t in r[1]["result"]["tools"]}
        self.assertEqual(nombres, {"local_resumir", "local_clasificar", "local_extraer",
                                   "local_cuentas", "local_segunda_opinion", "codex_delegar"})
        for t in r[1]["result"]["tools"]:
            self.assertIn("privado", t["inputSchema"]["properties"] if t["name"] not in
                          ("local_segunda_opinion", "local_cuentas") else {"privado": 1})
        self.assertEqual(r[2]["result"], {})
        self.assertEqual(r[3]["error"]["code"], -32601)

    def test_error_claro_con_ollama_apagado(self):
        original = S.OLLAMA
        S.OLLAMA = "http://127.0.0.1:9"  # puerto sin servicio
        try:
            r = self.conversar([{"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
                "name": "local_cuentas", "arguments": {"enunciado": "2+2"}}}])
        finally:
            S.OLLAMA = original
        res = r[0]["result"]
        self.assertTrue(res["isError"])
        self.assertIn("Ollama no responde", res["content"][0]["text"])

    def test_argumentos_invalidos(self):
        r = self.conversar([{"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {
            "name": "local_clasificar", "arguments": {"textos": ["a"], "etiquetas": ["solo"]}}}])
        self.assertTrue(r[0]["result"]["isError"])
        self.assertIn("etiquetas", r[0]["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
