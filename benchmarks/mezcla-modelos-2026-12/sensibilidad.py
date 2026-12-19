import re,sys,io,contextlib
for h,k in [(0.75,0.6),(0.55,1.0),(0.45,1.0)]:
    s=open('simular.py').read().replace('HIGIENE = 0.55',f'HIGIENE = {h}')
    s=re.sub(r"\((0\.\d+), (0\.\d+|1\.00), ", lambda m: f"({m.group(1)}, {float(m.group(2))*k:.2f}, ", s)
    buf=io.StringIO()
    with contextlib.redirect_stdout(buf): exec(s,{})
    print(f"higiene {h}, delegable x{k}:", buf.getvalue().splitlines()[-2])
