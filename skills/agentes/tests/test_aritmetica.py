"""La revisión exacta de cuentas (sin modelo). Los casos malos incluyen el error real del
26-dic-2026: Qwen planteó bien un presupuesto, falló la última multiplicación y el verificador la aprobó."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scripts"))
import aritmetica  # noqa: E402

BUENAS = [
    r"$48.489 \text{ m}^3 \times 612,500 \text{ pesos}/\text{m}^3 = 29,699,512.5 \text{ pesos}$",
    "14 × 0,40 × 0,40 × 3,20 = 7,168 m³", "1.200.000 + 350.000 = 1.550.000", "- 5 x 4 = 20",
    "19% × 1.000.000 = 190.000", "100 / 3 = 33,33", "33,33 × 3 = 100", "2,5 × 3 ≈ 7,5",
    "3 columnas de 2 x 5 m = 10 m2", "Total = 7.168 + 16.632 + 22.38 = 46.18",
]
MALAS = [
    (r"$48.489 \text{ m}^3 \times 612,500 \text{ pesos}/\text{m}^3 = 29,655,625 \text{ pesos}$", "29699512.5"),
    ("5 x 4 = 21", "20"), ("1.200.000 + 350.000 = 1.560.000", "1550000"),
    ("19% × 1.000.000 = 195.000", "190000"), ("(2 + 3) * 4 = 25", "20"),
    ("1.225.000 − 25.000 = 1.100.000", "1200000"),
]


class Aritmetica(unittest.TestCase):
    def test_buenas(self):
        for t in BUENAS:
            self.assertEqual(aritmetica.revisar(t), ([], 1), t)

    def test_malas_traen_el_resultado_correcto(self):
        for t, correcto in MALAS:
            errores, bien = aritmetica.revisar(t)
            self.assertEqual((len(errores), bien), (1, 0), t)
            self.assertIn(f"= {correcto}, no", errores[0])

    def test_lo_que_no_se_puede_juzgar_se_deja(self):
        for t in ("250 cm × 2 = 5 m", "a = 5", "1000 × 3 = 3 mil", "", "sin cuentas", "((2 + = 3"):
            self.assertEqual(aritmetica.revisar(t), ([], 0), t)

    def test_el_valor_final_debe_ser_el_de_la_calculadora(self):
        ev = "[calcular {}]\n" + aritmetica.calcular("46.18*1.05") + "\n\n" + aritmetica.calcular("48.489*612500 = total")
        v = aritmetica.ultimo_calculado(ev)
        self.assertEqual(float(v), 29699512.5)
        for si in ("$29.699.513", "29,699,512.50 pesos", "29699512,5"):
            self.assertTrue(aritmetica.aparece(v, si), si)
        for no in ("48.489 × 612.500 = 29.699.512.500", "29.655.625", ""):  # el primero salió de verdad
            self.assertFalse(aritmetica.aparece(v, no), no)
        self.assertIsNone(aritmetica.ultimo_calculado("48 * 2 = 96"))

    def test_cifras_colombianas(self):
        for a, b in (("a 1.850 pesos", "a 1850 pesos"), ("1.234.567,50.", "1234567.50."), ("0,40 x 3,20 m", "0.40 x 3.20 m"),
                     ("contrato de 286.400.000, anticipo", "contrato de 286400000, anticipo"), ("48,489 m³", "48.489 m³"),
                     ("actas de 64.200.000, 71.850.000 y 5", "actas de 64200000, 71850000 y 5"), ("0.40 y 12", "0.40 y 12")):
            self.assertEqual(aritmetica.sin_miles(a), b)

    def test_llamadas_escritas_como_texto(self):  # las tres formas salieron de Nemotron el 26-dic-2026
        for t, e in (('calcular{expresion:<|"|>7*98500<|"|>}<tool_call|>', ["7*98500"]),
                     ('calcular("342.8 - 27.35")', ["(342.8 - 27.35 )"]), ("calcular: 0.075 * 91300000", ["0.075 * 91300000"]),
                     ('calcular("(1+2)*3")\ncalcular("4*5")', ["((1+2)*3 )", "(4*5 )"]), ("hay que calcular 3 cosas", [])):
            self.assertEqual(aritmetica.llamadas_en_texto(t), e, t)

    def test_calculadora(self):
        self.assertIn("= 29699512.5 ", aritmetica.calcular("48.489*612500"))
        self.assertIn("= 10 ", aritmetica.calcular("5% × 200"))
        for mala in ("612,500*2", "1.200.000+1", "2**9", "__import__('os')", "1/0", "9" * 2000):
            self.assertTrue(aritmetica.calcular(mala).startswith("ERROR"), mala[:20])


if __name__ == "__main__":
    unittest.main()
