import csv,collections,statistics as st
rows=list(csv.DictReader(open('tiempos.csv')))
fam=lambda m: (m.split('-')+['?','?'])[1] if m.startswith('claude') else m
# --- latencia por llamada según contexto y salida (mínimos cuadrados por modelo y rol)
import itertools
def ols(X,y):
    # X: lista de [1,ctx,out]; resuelve normal equations 3x3
    n=len(X[0]); A=[[sum(x[i]*x[j] for x in X) for j in range(n)] for i in range(n)]; b=[sum(x[i]*yy for x,yy in zip(X,y)) for i in range(n)]
    for i in range(n):
        p=A[i][i]
        for j in range(i+1,n):
            f=A[j][i]/p
            for k in range(i,n): A[j][k]-=f*A[i][k]
            b[j]-=f*b[i]
    s=[0]*n
    for i in reversed(range(n)): s[i]=(b[i]-sum(A[i][k]*s[k] for k in range(i+1,n)))/A[i][i]
    return s
print('LATENCIA POR LLAMADA = a + b*(contexto en 100k) + c*(salida en 1k tokens)')
coef={}
G=collections.defaultdict(list)
for r in rows:
    if r['tipo']=='modelo': G[(r['sub'],fam(r['modelo']))].append(r)
for (sub,f),grp in G.items():
    g=[r for r in grp if 0<float(r['seg'])<300 and r['ctx']]
    if len(g)<2000: continue
    X=[[1,int(r['ctx'])/1e5,int(r['salida'])/1e3] for r in g]; y=[float(r['seg']) for r in g]
    a,b,c=ols(X,y); coef[(sub,f)]=(a,b,c)
    ctx=st.mean(x[1] for x in X); o=st.mean(x[2] for x in X)
    print(f"  {('sub ' if sub=='1' else 'principal ')+f:16} n={len(g):6}  a={a:5.1f}s  b={b:5.2f}s/100k  c={c:5.1f}s/1k  | contexto medio {ctx*100:4.0f}k, salida media {o*1000:4.0f}, mediana {st.median(y):4.1f}s")
# por tramos de contexto, Opus principal
print('OPUS PRINCIPAL: mediana de segundos por tramo de contexto (misma salida ~ <500 tokens)')
tr=collections.defaultdict(list)
for r in rows:
    if r['tipo']=='modelo' and r['sub']=='0' and fam(r['modelo'])=='opus' and r['ctx'] and 0<float(r['seg'])<300 and int(r['salida'])<500:
        tr[min(int(r['ctx'])//100000,8)].append(float(r['seg']))
for k in sorted(tr): print(f"  {k*100:4}-{k*100+100}k: {st.median(tr[k]):5.1f}s  n={len(tr[k])}")
# --- tiempo de máquina del hilo principal (lo que el usuario espera)
ESPERA_USUARIO={'AskUserQuestion','mcp__ccd_directory__change_directory','mcp__computer-use__request_access','mcp__ccd_directory__request_directory','ExitPlanMode'}
mod=sum(float(r['seg']) for r in rows if r['sub']=='0' and r['tipo']=='modelo' and float(r['seg'])<1800)
her=collections.Counter()
for r in rows:
    if r['sub']=='0' and r['tipo']=='herramienta' and 0<float(r['seg'])<4*3600 and r['detalle'] not in ESPERA_USUARIO: her[r['detalle']]+=float(r['seg'])
usr=sum(float(r['seg']) for r in rows if r['sub']=='0' and r['tipo']=='usuario' and float(r['seg'])<=1800)
print(f"HILO PRINCIPAL: modelo {mod/3600:.0f} h + herramientas {sum(her.values())/3600:.0f} h = máquina {(mod+sum(her.values()))/3600:.0f} h ; usuario leyendo/pensando {usr/3600:.0f} h")
for k,v in her.most_common(12): print(f"  {k:30}{v/3600:6.0f} h")
# --- paralelismo de subagentes: por sesión padre, suma de duraciones / unión
ses=collections.defaultdict(list)
for r in rows:
    if r['sub']=='1' and r['tipo']=='modelo': ses[r['sesion']].append(float(r['inicio']))
# la sesión de un subagente es su propio archivo; agrupamos por archivo y reconstruimos intervalos
iv=[(min(v),max(v)) for v in ses.values() if len(v)>1]
iv.sort(); suma=sum(b-a for a,b in iv); union=0; cur=None
for a,b in iv:
    if cur and a<=cur[1]: cur=(cur[0],max(cur[1],b))
    else:
        if cur: union+=cur[1]-cur[0]
        cur=(a,b)
if cur: union+=cur[1]-cur[0]
print(f"SUBAGENTES: {len(iv)} subagentes, {suma/3600:.0f} h sumadas, {union/3600:.0f} h de reloj -> concurrencia media {suma/union:.2f}")
