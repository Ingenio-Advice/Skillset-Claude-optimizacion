"""Pruebas de herramientas/cupos.py con rollouts y JSON sintéticos: no gastan cupo ni llaman a Codex."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(RAIZ, "herramientas", "cupos.py")
BARRA = os.path.join(RAIZ, "hooks", "barra-cupos.sh")

spec = importlib.util.spec_from_file_location("cupos", SCRIPT)
cupos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cupos)

T0 = 1_800_000_000  # «ahora» de las pruebas
SEMANA = 10080 * 60


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.env_previo = dict(os.environ)
        os.environ.update({
            "CUPOS_DIR": os.path.join(d, "estado"),
            "CUPOS_CODEX_SESSIONS": os.path.join(d, "sessions"),
            "CUPOS_REGISTRO": os.path.join(d, "registro.jsonl"),
            "CUPOS_SIN_AVISOS": "1",
            "CUPOS_SIN_APPSERVER": "1",
            "CUPOS_TOPE_DIA_CODEX": "1000",  # estas pruebas miran el corte del 98 %, no el ritmo
            "CUPOS_TOPE_DIA_CLAUDE": "1000",
        })
        cupos.AVISOS_ENVIADOS.clear()
        self.n = 0

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env_previo)
        self.tmp.cleanup()

    def rollout(self, usado, resets_at, cuando=T0 - 60, crudo=None):
        """Escribe un rollout nuevo con un evento token_count (o una línea cruda)."""
        self.n += 1
        carpeta = os.path.join(os.environ["CUPOS_CODEX_SESSIONS"], "2026", "12", "20")
        os.makedirs(carpeta, exist_ok=True)
        ruta = os.path.join(carpeta, "rollout-2026-12-20T08-00-%02d-x.jsonl" % self.n)
        ev = {"timestamp": _iso(cuando), "type": "event_msg", "payload": {
            "type": "token_count", "info": None, "rate_limits": {
                "limit_id": "codex", "primary": {"used_percent": usado, "window_minutes": 10080, "resets_at": resets_at},
                "secondary": None, "plan_type": "prolite"}}}
        with open(ruta, "w") as fh:
            fh.write(json.dumps({"type": "session_meta", "payload": {}}) + "\n")
            fh.write((crudo if crudo is not None else json.dumps(ev)) + "\n")
        os.utime(ruta, (T0 + self.n, T0 + self.n))  # el más nuevo es el último escrito
        return ruta

    def claude(self, cinco, sem, r5=T0 + 3600, rsem=T0 + 86400, escrito=T0 - 30):
        os.makedirs(os.environ["CUPOS_DIR"], exist_ok=True)
        with open(os.path.join(os.environ["CUPOS_DIR"], "claude.json"), "w") as fh:
            json.dump({"escrito": escrito, "rate_limits": {
                "five_hour": {"used_percentage": cinco, "resets_at": r5},
                "seven_day": {"used_percentage": sem, "resets_at": rsem}}}, fh)

    def interruptor(self):
        with open(os.path.join(os.environ["CUPOS_DIR"], "interruptor.json")) as fh:
            return json.load(fh)["proveedores"]

    def registro(self):
        ruta = os.environ["CUPOS_REGISTRO"]
        if not os.path.exists(ruta):
            return []
        with open(ruta) as fh:
            return [json.loads(x) for x in fh if x.strip()]


class TestLecturas(Base):
    def test_lee_ultimo_token_count_del_rollout_mas_reciente(self):
        self.rollout(10, T0 + 1000)
        self.rollout(40, T0 + 2000)
        lec = cupos.leer_codex()
        self.assertTrue(lec["conocido"])
        self.assertEqual(lec["ventanas"]["sem"], {"usado": 40.0, "resets_at": T0 + 2000, "minutos": 10080})
        self.assertEqual(lec["plan"], "prolite")

    def test_rollout_mas_nuevo_sin_token_count_usa_el_anterior(self):
        self.rollout(15, T0 + 1000)
        self.rollout(0, 0, crudo=json.dumps({"type": "event_msg", "payload": {"type": "user_message"}}))
        self.assertEqual(cupos.leer_codex()["ventanas"]["sem"]["usado"], 15.0)

    def test_sin_rollouts_es_desconocido_no_cero(self):
        lec = cupos.leer_codex()
        self.assertFalse(lec["conocido"])
        self.assertNotIn("ventanas", lec)

    def test_formato_cambiado_es_desconocido(self):
        self.rollout(0, 0, crudo=json.dumps({"timestamp": _iso(T0), "type": "event_msg", "payload": {
            "type": "token_count", "rate_limits": {"primary": {"pct": 5}}}}))
        lec = cupos.leer_codex()
        self.assertFalse(lec["conocido"])
        self.assertIn("formato", lec["motivo"])

    def test_claude_json_roto_es_desconocido(self):
        os.makedirs(os.environ["CUPOS_DIR"])
        with open(os.path.join(os.environ["CUPOS_DIR"], "claude.json"), "w") as fh:
            fh.write("{roto")
        self.assertFalse(cupos.leer_claude()["conocido"])

    def test_ventana_de_claude_vencida_se_da_por_reiniciada(self):
        self.claude(99, 50, r5=T0 - 10)
        self.assertTrue(cupos.disponible("claude", ahora=T0))


class TestDisponible(Base):
    def test_97_mas_costo_2_no_va_a_codex(self):
        self.rollout(97, T0 + SEMANA)
        self.assertTrue(cupos.disponible("codex", 0, ahora=T0))
        self.assertFalse(cupos.disponible("codex", 2, ahora=T0))

    def test_98_no_disponible(self):
        self.rollout(98, T0 + SEMANA)
        self.assertFalse(cupos.disponible("codex", ahora=T0))

    def test_costo_estimado_de_astra(self):
        self.assertEqual(cupos.costo_estimado("gpt-5.5-astra-high"), 1)
        self.assertEqual(cupos.costo_estimado("terra-medium"), 0)
        self.rollout(97, T0 + SEMANA)
        self.assertFalse(cupos.disponible("codex", cupos.costo_estimado("astra"), ahora=T0))

    def test_desconocido_no_apaga(self):
        self.assertTrue(cupos.disponible("codex", ahora=T0))
        self.assertTrue(cupos.disponible("claude", ahora=T0))


class TestVigilante(Base):
    def test_apaga_a_98_y_anota(self):
        self.rollout(98.5, T0 + 1000)
        cupos.vigilar(ahora=T0)
        st = self.interruptor()["codex"]
        self.assertEqual(st["estado"], "apagado")
        self.assertEqual(st["resets_at"], T0 + 1000)
        self.assertTrue(any(r["accion"] == "apagar" and r["proveedor"] == "codex" for r in self.registro()))
        self.assertTrue(any("apagado" in t for t, _ in cupos.AVISOS_ENVIADOS))

    def _apagado_y_reinicio(self, usado_nuevo):
        R = T0 + 1000
        self.rollout(99, R)
        cupos.vigilar(ahora=T0)
        self.assertEqual(self.interruptor()["codex"]["estado"], "apagado")
        despues = R + cupos.MARGEN_REINICIO + 5
        self.rollout(usado_nuevo, R + SEMANA, cuando=despues - 1)
        cupos.vigilar(ahora=despues)
        return R, despues

    def test_tras_reinicio_lectura_0_enciende(self):
        _, despues = self._apagado_y_reinicio(0)
        self.assertEqual(self.interruptor()["codex"]["estado"], "encendido")
        self.assertTrue(cupos.disponible("codex", ahora=despues))
        self.assertTrue(any(r["accion"] == "encender" for r in self.registro()))

    def test_tras_reinicio_lectura_99_sigue_apagado_con_reinicio_nuevo(self):
        R, despues = self._apagado_y_reinicio(99)
        st = self.interruptor()["codex"]
        self.assertEqual(st["estado"], "apagado")
        self.assertEqual(st["resets_at"], R + SEMANA)
        self.assertFalse(cupos.disponible("codex", ahora=despues))

    def test_no_enciende_antes_de_reinicio_mas_2_min(self):
        R = T0 + 1000
        self.rollout(99, R)
        cupos.vigilar(ahora=T0)
        self.rollout(0, R + SEMANA, cuando=R + 30)
        cupos.vigilar(ahora=R + 60)
        self.assertEqual(self.interruptor()["codex"]["estado"], "apagado")

    def test_sin_lectura_fresca_queda_en_prueba(self):
        R = T0 + 1000
        self.rollout(99, R)
        cupos.vigilar(ahora=T0)
        cupos.vigilar(ahora=R + 600)  # el rollout sigue siendo el viejo
        self.assertEqual(self.interruptor()["codex"]["estado"], "prueba")
        self.assertFalse(cupos.disponible("codex", ahora=R + 600))

    def test_archivo_roto_es_desconocido_no_apaga_y_avisa_una_vez(self):
        self.rollout(0, 0, crudo="{esto no es json")
        os.makedirs(os.environ["CUPOS_DIR"], exist_ok=True)
        with open(os.path.join(os.environ["CUPOS_DIR"], "claude.json"), "w") as fh:
            fh.write("roto")
        cupos.vigilar(ahora=T0)
        cupos.vigilar(ahora=T0 + 300)
        inter = self.interruptor()
        self.assertEqual(inter.get("codex", {"estado": "encendido"})["estado"], "encendido")
        self.assertEqual(inter.get("claude", {"estado": "encendido"})["estado"], "encendido")
        self.assertEqual(len([a for a in cupos.AVISOS_ENVIADOS if "sin dato" in a[0]]), 2)  # uno por proveedor
        e = cupos.estado(ahora=T0)
        self.assertFalse(e["proveedores"]["codex"]["lectura"]["conocido"])
        self.assertTrue(e["proveedores"]["codex"]["disponible"])

    def test_interruptor_roto_se_aparta_y_todo_sigue_encendido(self):
        os.makedirs(os.environ["CUPOS_DIR"])
        with open(os.path.join(os.environ["CUPOS_DIR"], "interruptor.json"), "w") as fh:
            fh.write("{")
        self.rollout(10, T0 + 1000)
        self.assertTrue(cupos.disponible("codex", ahora=T0))
        cupos.vigilar(ahora=T0)
        self.assertEqual(self.interruptor(), {})

    def test_aviso_70_solo_si_se_agota_antes_del_reinicio(self):
        # 70 % con 6 de 7 días gastados: alcanza → sin aviso
        self.rollout(70, T0 + 86400)
        self.claude(10, 10)
        cupos.vigilar(ahora=T0)
        self.assertEqual(cupos.AVISOS_ENVIADOS, [])
        # 70 % en el primer día: se agota antes → avisa, y una sola vez
        self.rollout(70, T0 + 6 * 86400)
        cupos.vigilar(ahora=T0)
        cupos.vigilar(ahora=T0 + 300)
        self.assertEqual(len(cupos.AVISOS_ENVIADOS), 1)
        self.assertIn("Codex sem 70%", cupos.AVISOS_ENVIADOS[0][0])

    def test_aviso_85_y_95_siempre(self):
        self.rollout(86, T0 + 1000)
        cupos.vigilar(ahora=T0)
        self.rollout(96, T0 + 1000)
        cupos.vigilar(ahora=T0 + 300)
        niveles = [r["nivel"] for r in self.registro() if r.get("accion") == "aviso"]
        self.assertEqual(niveles, [85, 95])


class TestForzar(Base):
    def correr(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True, timeout=30)

    def test_forzar_queda_en_el_registro(self):
        r = self.correr("forzar", "codex", "off", "pruebas")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.interruptor()["codex"]["estado"], "apagado")
        self.assertFalse(cupos.disponible("codex", ahora=T0))
        r = self.correr("forzar", "codex", "on")
        self.assertEqual(r.returncode, 0, r.stderr)
        reg = [x for x in self.registro() if x.get("accion") == "forzar"]
        self.assertEqual([(x["proveedor"], x["a"]) for x in reg], [("codex", "apagado"), ("codex", "encendido")])
        self.assertEqual(reg[0]["evento"], "cupo")
        self.assertIn("pruebas", reg[0]["motivo"])

    def test_forzado_off_no_se_enciende_solo(self):
        cupos.forzar("codex", False)
        self.rollout(0, T0 + 1000)
        cupos.vigilar(ahora=T0 + 5000)
        self.assertEqual(self.interruptor()["codex"]["estado"], "apagado")

    def test_forzado_on_aguanta_la_ventana_y_luego_vuelven_las_reglas(self):
        R = int(cupos.time.time()) + 1000
        self.rollout(99, R)
        cupos.forzar("codex", True)
        cupos.vigilar(ahora=R - 500)
        self.assertEqual(self.interruptor()["codex"]["estado"], "encendido")
        self.assertTrue(cupos.disponible("codex", ahora=R - 500))
        self.rollout(99, R + SEMANA, cuando=R + 10)
        cupos.vigilar(ahora=R + 200)
        self.assertEqual(self.interruptor()["codex"]["estado"], "apagado")

    def test_estado_por_cli(self):
        self.rollout(12, T0 + SEMANA)
        r = self.correr("estado")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Codex", r.stdout)
        self.assertIn("12%", r.stdout)


class TestBarra(Base):
    def test_guarda_claude_json_y_muestra_semaforo(self):
        self.rollout(1, T0 + 86400)
        entrada = {"rate_limits": {"five_hour": {"used_percentage": 42, "resets_at": 4102444800},
                                   "seven_day": {"used_percentage": 31, "resets_at": 4102444800}}}
        r = subprocess.run([BARRA], input=json.dumps(entrada), capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0)
        limpio = r.stdout.replace("\033[32m", "").replace("\033[0m", "")
        self.assertIn("Claude 5h 42% · sem 31%", limpio)
        self.assertIn("Codex sem", limpio)
        self.assertTrue(cupos.leer_claude()["conocido"])

    def test_nunca_falla(self):
        env = dict(os.environ, CUPOS_DIR="/ruta/que/no/existe/x")
        r = subprocess.run([BARRA], input="no es json", capture_output=True, text=True, timeout=10, env=env)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.strip())


if __name__ == "__main__":
    unittest.main()


class TestRitmo(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("CUPOS_TOPE_DIA_CODEX", None)  # tope real: 20 puntos en 24 h
        os.environ.pop("CUPOS_TOPE_DIA_CLAUDE", None)

    def _historia(self, datos):
        os.makedirs(os.environ["CUPOS_DIR"], exist_ok=True)
        with open(os.path.join(os.environ["CUPOS_DIR"], "historia.json"), "w") as fh:
            json.dump(datos, fh)

    def _permisos(self, datos):
        os.makedirs(os.environ["CUPOS_DIR"], exist_ok=True)
        with open(os.path.join(os.environ["CUPOS_DIR"], "permisos.json"), "w") as fh:
            json.dump(datos, fh)

    def test_ventana_recien_empezada_21_niega(self):
        self.rollout(21, T0 + SEMANA - 3600)  # empezó hace 1 h
        ok, detalle = cupos.ritmo("codex", ahora=T0)
        self.assertFalse(ok)
        self.assertIn("tope", detalle)
        self.assertTrue(cupos.disponible("codex", ahora=T0))  # avisa, no frena

    def test_ventana_recien_empezada_19_pasa(self):
        self.rollout(19, T0 + SEMANA - 3600)
        self.assertTrue(cupos.ritmo("codex", ahora=T0)[0])
        self.assertTrue(cupos.disponible("codex", ahora=T0))

    def test_ventana_que_se_reinicia_no_arrastra_el_gasto_anterior(self):
        R_viejo = T0 - 3600
        self._historia({"codex": [[T0 - 7200, 90, R_viejo]]})
        self.rollout(3, T0 + SEMANA - 3600)  # ventana nueva, empezada hace 1 h
        self.assertTrue(cupos.ritmo("codex", ahora=T0)[0])

    def test_ventana_vieja_resta_el_punto_de_hace_24_h(self):
        R = T0 + 2 * 86400  # la ventana empezó hace 5 días
        self._historia({"codex": [[T0 - 86400 + 100, 10, R], [T0 - 100, 35, R]]})
        self.rollout(29, R)  # gastó 29 - 10 = 19 en 24 h
        self.assertTrue(cupos.ritmo("codex", ahora=T0)[0])

    def test_ventana_vieja_con_21_en_24_h_niega(self):
        R = T0 + 2 * 86400
        self._historia({"codex": [[T0 - 86400 + 100, 10, R], [T0 - 100, 35, R]]})
        self.rollout(31, R)  # gastó 31 - 10 = 21 en 24 h
        self.assertFalse(cupos.ritmo("codex", ahora=T0)[0])

    def test_sin_lectura_es_ok_y_desconocido(self):
        ok, detalle = cupos.ritmo("codex", ahora=T0)
        self.assertTrue(ok)
        self.assertEqual(detalle, "desconocido")

    def test_permiso_vigente_pasa_y_vencido_no(self):
        self.rollout(50, T0 + SEMANA - 3600)
        self.assertFalse(cupos.ritmo("codex", ahora=T0)[0])
        self._permisos({"sesion-x": {"codex": T0 + 3600}})
        self.assertTrue(cupos.ritmo("codex", ahora=T0)[0])
        self._permisos({"sesion-x": {"codex": T0 - 1}})
        self.assertFalse(cupos.ritmo("codex", ahora=T0)[0])

    def test_vigilar_guarda_historia_y_purga_a_los_8_dias(self):
        self._historia({"codex": [[T0 - 9 * 86400, 5, T0 + SEMANA]]})
        self.rollout(5, T0 + SEMANA)
        cupos.vigilar(ahora=T0)
        with open(os.path.join(os.environ["CUPOS_DIR"], "historia.json")) as fh:
            puntos = json.load(fh)["codex"]
        self.assertEqual(puntos, [[T0, 5, T0 + SEMANA]])

    def test_aviso_del_tope_una_sola_vez(self):
        self.rollout(25, T0 + SEMANA - 3600)
        cupos.vigilar(ahora=T0)
        cupos.vigilar(ahora=T0 + 60)
        self.assertEqual(len([t for t, _ in cupos.AVISOS_ENVIADOS if "tope del día" in t]), 1)

    def test_estado_muestra_el_ritmo(self):
        self.rollout(25, T0 + SEMANA - 3600)
        e = cupos.estado(ahora=T0)
        self.assertFalse(e["proveedores"]["codex"]["ritmo_ok"])
        self.assertIn("tope", e["proveedores"]["codex"]["ritmo"])
        self.assertIn("ritmo:", cupos._texto_estado(e, T0))
