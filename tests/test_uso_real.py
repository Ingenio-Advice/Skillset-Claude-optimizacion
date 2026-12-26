"""Pruebas de herramientas/uso_real.py con rollouts, registro y transcripciones sintéticos: no leen
datos reales ni llaman a Codex, Ollama o Claude."""
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("uso_real", os.path.join(RAIZ, "herramientas", "uso_real.py"))
uso = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uso)


def _escribir(ruta, filas):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as fh:
        for f in filas:
            fh.write(json.dumps(f, ensure_ascii=False) + "\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.env_previo = dict(os.environ)
        os.environ.update({
            "CUPOS_CODEX_SESSIONS": os.path.join(d, "sessions"),
            "CUPOS_REGISTRO": os.path.join(d, "registro.jsonl"),
            "CLAUDE_CONFIG_DIR": os.path.join(d, "claude"),
            "CUPOS_DIR": os.path.join(d, "estado"),
        })
        self.ahora = datetime.now().astimezone()
        self.desde = self.ahora - timedelta(hours=10)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env_previo)
        self.tmp.cleanup()

    def rollout(self, nombre, meta, entrada, salida=0, cacheada=0, llamadas=1, modelo="gpt-6.1-terra",
                mtime=None):
        dia = self.ahora
        carpeta = os.path.join(os.environ["CUPOS_CODEX_SESSIONS"], dia.strftime("%Y"), dia.strftime("%m"),
                               dia.strftime("%d"))
        ruta = os.path.join(carpeta, "rollout-%s.jsonl" % nombre)
        filas = [{"type": "session_meta", "payload": meta},
                 {"type": "turn_context", "payload": {"model": modelo}}]
        for _ in range(llamadas):
            filas.append({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": None, "info": {
                "total_token_usage": {"input_tokens": entrada, "cached_input_tokens": cacheada,
                                      "output_tokens": salida},
                "last_token_usage": {"input_tokens": entrada // llamadas}}}})
        _escribir(ruta, filas)
        if mtime is not None:
            os.utime(ruta, (mtime, mtime))
        return ruta

    def registro(self, filas):
        _escribir(os.environ["CUPOS_REGISTRO"], filas)

    def iso(self, minutos=0):
        return (self.ahora - timedelta(minutes=minutos)).isoformat(timespec="seconds")


class Codex(Base):
    def setUp(self):
        super().setUp()
        self.R, self.C1, self.N, self.Z = (str(uuid.uuid4()) for _ in range(4))
        # Raíz con dos hijos; el nieto cuelga del hijo pero lleva el id de la raíz.
        self.rollout("R", {"id": self.R, "session_id": self.R, "source": "exec"}, 1000, 100, 300, llamadas=2)
        self.rollout("C1", {"id": self.C1, "session_id": self.R, "parent_thread_id": self.R, "source": "subagent"},
                     200, 10, modelo="gpt-6.1-terra")
        self.rollout("N", {"id": self.N, "session_id": self.R, "parent_thread_id": self.C1, "source": "subagent"},
                     50, 5, modelo="gpt-6.2-sol")
        # Sesión de otro día, no tocada en el periodo: no debe contar.
        self.rollout("Z", {"id": self.Z, "session_id": self.Z}, 9999, mtime=time.time() - 2 * 86400)

    def test_arbol_con_nietos(self):
        a = uso.arbol_codex(self.R, desde=self.desde)
        self.assertTrue(a["encontrado"])
        self.assertEqual(a["propio"]["entrada"], 1000)
        self.assertEqual(a["hijos"]["entrada"], 250)
        self.assertEqual(a["n_hijos"], 2)
        self.assertIsNone(a["propio"]["llamadas"])  # la lectura rápida no cuenta llamadas

    def test_arbol_completo_cuenta_llamadas_y_contexto(self):
        a = uso.arbol_codex(self.R, desde=self.desde, completo=True)
        self.assertEqual(a["propio"]["llamadas"], 2)
        self.assertEqual(a["hijos"]["llamadas"], 2)
        self.assertEqual(a["propio"]["contexto_max"], 500)

    def test_sesion_sin_rollout_no_encontrada(self):
        a = uso.arbol_codex(str(uuid.uuid4()), desde=self.desde)
        self.assertFalse(a["encontrado"])
        self.assertEqual(a["n_hijos"], 0)

    def test_informe_suma_sesion_con_hijos_y_nietos(self):
        r = uso.informe(self.desde, self.ahora)["codex"]
        self.assertEqual(r["sesiones"], 1)
        self.assertEqual(r["n_hijos"], 2)
        self.assertEqual(r["directas"]["entrada"], 1000)
        self.assertEqual(r["hijos"]["entrada"], 250)
        self.assertEqual(r["total"]["entrada"], 1250)
        self.assertEqual(r["modelos"]["gpt-6.1-terra"]["entrada"], 1200)
        self.assertEqual(r["modelos"]["gpt-6.2-sol"]["entrada"], 50)

    def test_informe_filtra_por_sesion(self):
        self.assertEqual(uso.informe(self.desde, self.ahora, sesion=self.R)["codex"]["sesiones"], 1)
        self.assertEqual(uso.informe(self.desde, self.ahora, sesion=str(uuid.uuid4()))["codex"]["sesiones"], 0)


class Locales(Base):
    def test_gpt_oss_cuenta_como_local_y_gpt6_no(self):
        self.registro([
            {"fecha": self.iso(5), "modelo": "gpt-oss-20b", "prompt_eval_count": 100, "eval_count": 50},
            {"fecha": self.iso(6), "modelo": "claude-sonnet-5-5", "prompt_eval_count": 9, "eval_count": 10},
            {"fecha": self.iso(7), "tipo": "codex_delegar", "proveedor": "codex", "modelo": "gpt-6.1-terra",
             "resultado": "ok", "prompt_eval_count": 1000, "eval_count": 300},
            {"fecha": self.iso(60 * 20), "modelo": "gpt-oss-20b", "prompt_eval_count": 1, "eval_count": 999},
        ])
        loc = uso.informe(self.desde, self.ahora)["locales"]
        self.assertEqual(list(loc["modelos"]), ["gpt-oss-20b"])
        self.assertEqual(loc["llamadas"], 1)
        self.assertEqual(loc["eval"], 50)

    def test_registro_boletas_negados_y_habria_negado(self):
        self.registro([
            {"fecha": self.iso(1), "tipo": "codex_delegar", "resultado": "ok"},
            {"fecha": self.iso(2), "tipo": "codex_delegar", "resultado": "negado", "motivo": "ritmo"},
            {"fecha": self.iso(3), "evento": "guardia", "accion": "habria_negado"},
            {"fecha": self.iso(4), "evento": "guardia", "accion": "permiso"},
        ])
        r = uso.informe(self.desde, self.ahora)["registro"]
        self.assertEqual(r, {"boletas": 2, "admitidos": 1, "negados": 1, "habria_negado": 1})

    def test_texto_alerta_sin_inferencias_locales(self):
        self.registro([])
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            uso.main(["--horas", "10"])
        self.assertTrue(salida.getvalue().splitlines()[0].startswith("ALERTA: cero inferencias locales"))

    def test_texto_sin_alerta_con_local(self):
        self.registro([{"fecha": self.iso(5), "modelo": "gpt-oss-20b", "prompt_eval_count": 1, "eval_count": 2}])
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            uso.main(["--horas", "10"])
        self.assertNotIn("ALERTA", salida.getvalue())


class Claude(Base):
    def setUp(self):
        super().setUp()
        casa = os.environ["CLAUDE_CONFIG_DIR"]
        t = self.iso(10)
        fila = {"type": "assistant", "timestamp": t, "sessionId": "S1",
                "message": {"id": "m1", "model": "claude-sonnet-5-5",
                            "usage": {"input_tokens": 10, "cache_creation_input_tokens": 5,
                                      "cache_read_input_tokens": 100, "output_tokens": 20}}}
        _escribir(os.path.join(casa, "projects", "p1", "S1.jsonl"), [fila, {"type": "user", "timestamp": t}])
        # Subagente con un message.id ya contado (m1) y uno nuevo (m2).
        sub = dict(fila, message={"id": "m1", "model": "claude-sonnet-5-5",
                                  "usage": fila["message"]["usage"]})
        nuevo = dict(fila, message={"id": "m2", "model": "claude-haiku-5-5",
                                    "usage": {"input_tokens": 7, "output_tokens": 3}})
        _escribir(os.path.join(casa, "projects", "p1", "S1", "subagents", "agent-a.jsonl"), [sub, nuevo])

    def test_message_id_repetido_cuenta_una_vez(self):
        cl = uso.informe(self.desde, self.ahora)["claude"]
        total = sum(b["entrada"] for bloque in cl.values() for b in bloque.values())
        self.assertEqual(total, 115 + 7)  # m1 (115) una sola vez, m2 (7)
        self.assertIn("claude-haiku-5-5", cl["subagentes"])
        self.assertEqual(cl["principal"].get("claude-sonnet-5-5", {}).get("mensajes", 0)
                         + cl["subagentes"].get("claude-sonnet-5-5", {}).get("mensajes", 0), 1)

    def test_filtra_por_sesion(self):
        cl = uso.informe(self.desde, self.ahora, sesion="otra")["claude"]
        self.assertEqual(cl, {"principal": {}, "subagentes": {}})


class Integracion(Base):
    def test_informe_de_los_tres_proveedores(self):
        r = uso.informe(self.desde, self.ahora)
        self.assertEqual(set(r), {"desde", "hasta", "codex", "locales", "claude", "registro"})
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            uso.main(["--horas", "10", "--json"])
        self.assertIn('"codex"', salida.getvalue())


if __name__ == "__main__":
    unittest.main()
