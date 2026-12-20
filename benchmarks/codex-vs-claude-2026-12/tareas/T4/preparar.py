import sys, shutil, pathlib
r = pathlib.Path(sys.argv[1]); here = pathlib.Path(__file__).parent
shutil.copy(here/"cierre-local.ts", r/"src/dominio/cierre-local.ts")
# lo deja sin rastrear y ademas un cambio rastreado pequeno y correcto
c = r/"src/dominio/LEEME.md"; c.write_text(c.read_text() + "\n- `cierre-local.ts`: cierre mensual por local.\n")
