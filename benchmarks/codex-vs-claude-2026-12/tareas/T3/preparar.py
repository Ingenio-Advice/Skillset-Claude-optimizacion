import sys, pathlib
r = pathlib.Path(sys.argv[1])
c = r/"src/dominio/canon.ts"; t = c.read_text()
t = t.replace("  // EL MAYOR ENTRE los dos. Nunca la suma.\n", "")
t = t.replace("canonCop: gana ? porcentajeCop : p.canonMinimoCop,", "canonCop: gana ? porcentajeCop + p.canonMinimoCop : p.canonMinimoCop,")
c.write_text(t)
d = r/"src/dominio/dinero.ts"; t = d.read_text()
assert "/^[\\d.,]*\\d[.,]\\d{1,2}$/" in t
t = t.replace("/^[\\d.,]*\\d[.,]\\d{1,2}$/", "/^[\\d.,]*\\d[.,]\\d{1}$/")
d.write_text(t)
