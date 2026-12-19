"""Tiempo de máquina del hilo principal (lo que Juan espera) por escenario, con latencias MEDIDAS
(tiempos.csv, paralelismo.py, registro de agentes.py). Uso: python3 simular_tiempo.py [P] [paso_nemotron]"""
import csv, sys, collections
P   = float(sys.argv[1]) if len(sys.argv)>1 else 1.58   # agentes a la vez por sesión (medido: 1,58 ponderado)
NEM = float(sys.argv[2]) if len(sys.argv)>2 else 2.0    # s por paso de Nemotron como agente (registro: 1,34 s media)
rows=list(csv.DictReader(open('tiempos.csv')))
CAT={'leer/buscar':'exploración','Read':'exploración','Grep':'exploración','Glob':'exploración',
     'Edit':'implementación','Write':'implementación','editar shell':'implementación',
     'pruebas/build':'verificación','git/gh':'verificación',
     'vps/ssh':'operaciones/datos','scripts':'operaciones/datos','red':'operaciones/datos','otros':'operaciones/datos',
     'esperas':'esperas/sondeos'}
USR={'AskUserQuestion','mcp__ccd_directory__change_directory','mcp__computer-use__request_access','mcp__ccd_directory__request_directory','ExitPlanMode'}
herr=collections.Counter(); n_main=0; t_main=0.
for r in rows:
    if r['sub']!='0': continue
    s=float(r['seg'])
    if r['tipo']=='modelo' and r['modelo'].startswith('claude-opus') and 0<s<1800: n_main+=1; t_main+=s
    if r['tipo']=='herramienta' and 0<s<4*3600 and r['detalle'] not in USR: herr[CAT.get(r['detalle'],'diseño y decisión')]+=s
L_OPUS=t_main/n_main
#                     fracción llamadas, delegable, éxito Nemotron (igual que simular.py)
MEZCLA={'diseño y decisión':(0.28,0.00,0.00),'exploración':(0.20,0.70,0.75),'implementación':(0.07,0.70,0.30),
        'verificación':(0.16,0.80,0.80),'operaciones/datos':(0.27,0.40,0.60),'esperas/sondeos':(0.02,1.00,1.00)}
L_HAI, L_SON = 8.4, 9.0        # s por llamada de subagente, medidos
REDO, OVER = 1.2, 0.15
D_CTX = 0.32*(3.59-1.5)        # s ahorrados por llamada al bajar contexto medio de 359k a 150k (regresión)
L_SON_MAIN = 1.9+0.07*3.59+6.0*0.774   # Sonnet principal con la misma salida que Opus (regresión)
L_OPUS_FIT = 0.9+0.32*3.59+9.3*0.774
def tiempo(esc):
    T=0.
    for c,(f,d,ok) in MEZCLA.items():
        calls=n_main*f; tool=herr[c]
        if esc in ('S0 Real','S1 Solo Opus'): d=0
        if esc=='S1 Solo Opus': pass
        keep=calls*(1-d); dele=calls*d
        lm=L_OPUS
        if esc in ('S4 Escalera + higiene','S5 Reina'): lm-=D_CTX; keep*=1.03
        if esc=='S5 Reina': lm=0.5*lm+0.5*(L_SON_MAIN*lm/L_OPUS_FIT)
        T+=keep*lm + dele*OVER*lm + tool*(1-d)
        if d:
            if esc=='S2 Opus + Claude barato': ex=dele*REDO*(0.6*L_HAI*1.25+0.4*L_SON)
            elif esc=='S2b Escalera Claude':   ex=dele*REDO*(L_HAI+0.15*L_SON)
            else:                               ex=dele*REDO*(NEM+(1-ok)*(L_HAI+0.15*L_SON))
            T+=(ex+tool*d)/P
    if esc=='S1 Solo Opus':   # el trabajo que hicieron los subagentes lo habría hecho Opus en serie
        sub=sum(float(r['seg']) for r in rows if r['sub']=='1' and r['tipo'] in('modelo','herramienta') and 0<float(r['seg'])<1800)
        T+=sub*(L_OPUS/8.9)/1 if False else sub*1.0
    return T/3600
ESC=['S0 Real','S1 Solo Opus','S2 Opus + Claude barato','S2b Escalera Claude','S3 Escalera local','S4 Escalera + higiene','S5 Reina']
base=tiempo('S0 Real')
if __name__=='__main__':
    print(f"Opus principal: {n_main} llamadas, {L_OPUS:.1f} s/llamada; herramientas {sum(herr.values())/3600:.0f} h: "+', '.join(f'{k} {v/3600:.0f}h' for k,v in herr.most_common()))
    for e in ESC: t=tiempo(e); print(f"  {e:26}{t:7.0f} h   {100*(t/base-1):+5.0f} %")
