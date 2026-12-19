"""Simulación de escenarios de mezcla de modelos sobre el consumo real (transcripciones locales ago-dic 2026).
Costo = equivalente API con precios oficiales del 19-dic-2026 (el plan Max de US$200 es cupo, no factura: el
equivalente API mide cuánto cupo se gasta). Todos los supuestos están aquí arriba y se pueden mover."""
import csv, json, collections
exec(open('costos.py').read().split('agg=')[0])      # P (precios) y proyecto()

# --- 1. costo real por proyecto, separando conversación principal (main) y subagentes (sub)
real = collections.defaultdict(lambda: {'main':0.,'sub':0.,'calls_main':0,'calls_sub':0})
for r in csv.DictReader(open('uso.csv')):
    m=r['modelo']
    if m not in P: continue
    e,w,l,o=P[m]; usd=(int(r['entrada'])*e+int(r['cache_escr'])*w+int(r['cache_lect'])*l+int(r['salida'])*o)/1e6
    k='sub' if r['subagente']=='1' else 'main'; p=proyecto(r['proyecto'])
    real[p][k]+=usd; real[p]['calls_'+k]+=int(r['mensajes'])

# --- 2. qué hace la conversación principal (medido: 133.116 llamadas de Opus; 78.564 comandos clasificados)
MEZCLA = {            # fracción de llamadas principales ; delegable ; éxito de Nemotron en primer intento
 'diseño y decisión':  (0.28, 0.00, 0.00),
 'exploración':        (0.20, 0.70, 0.75),   # 75 % medido en agentes.py (414 de 551 tareas sin escalar)
 'implementación':     (0.07, 0.70, 0.30),   # supuesto: Nemotron escribe código pobre
 'verificación':       (0.16, 0.80, 0.80),
 'operaciones/datos':  (0.27, 0.40, 0.60),
 'esperas/sondeos':    (0.02, 1.00, 1.00),   # se eliminan con run_in_background
}
C_OPUS, C_SON, C_HAI = 0.145, 0.052, 0.0024     # US$ por llamada medidos (Opus principal, Sonnet y Haiku subagente)
OVER = 0.15            # llamadas principales extra por llamada delegada (encargar y leer el resumen)
REDO = 1.2             # un subagente con contexto nuevo necesita ~20 % más llamadas
HIGIENE = 0.55         # costo por llamada principal con contexto medio ~150k en vez de 345k (una etapa por sesión)
SONNET_MAIN = 0.5      # Sonnet 5.5 cuesta la mitad que Opus 5.5 en todas las tarifas
ETAPAS_EJEC = 0.5      # fracción de sesiones que son de ejecución (no de diseño)

def escenario(main, sub, calls_main, nombre):
    per = main/max(calls_main,1)            # costo real por llamada principal del proyecto
    base_sub_calls = sub/C_SON if sub else 0
    if nombre=='S1 Solo Opus':
        return main + base_sub_calls*per, 1.15
    deleg = sum(f*d for f,d,_ in MEZCLA.values())
    resto = 1-deleg
    calls_deleg = calls_main*deleg*REDO
    if nombre=='S0 Real': return main+sub, 1.0
    if nombre=='S2 Opus + Claude barato':
        ejec = calls_deleg*(0.6*C_HAI*1.25 + 0.4*C_SON)          # Haiku falla 25 % y se repite en Sonnet
        m = calls_main*(resto+deleg*OVER)*per*0.85               # menos basura en el contexto principal
        return m + ejec + sub*0.5, 0.85
    if nombre=='S2b Escalera Claude':
        ejec = calls_deleg*(C_HAI + 0.15*C_SON)                  # Haiku primero; 15 % sube a Sonnet
        m = calls_main*(resto+deleg*OVER)*per*0.85
        return m + ejec + sub*0.3, 0.85
    if nombre in ('S3 Escalera local','S4 Escalera + higiene','S5 Reina'):
        ejec=0
        for f,d,ok in MEZCLA.values():
            n=calls_main*f*d*REDO
            ejec += n*(1-ok)*(0.85*C_HAI*1.0 + 0.15*C_SON)       # lo que Nemotron no resuelve sube
        m = calls_main*(resto+deleg*OVER)*per*0.85
        t = 0.90
        if nombre!='S3 Escalera local': m*=HIGIENE; t=0.80
        if nombre=='S5 Reina':
            m*= (1-ETAPAS_EJEC) + ETAPAS_EJEC*SONNET_MAIN; t=0.75
        return m + ejec + sub*0.3, t
ESC=['S0 Real','S1 Solo Opus','S2 Opus + Claude barato','S2b Escalera Claude','S3 Escalera local','S4 Escalera + higiene','S5 Reina']
filas={}; tot=collections.Counter()
for p,a in sorted(real.items(), key=lambda x:-(x[1]['main']+x[1]['sub'])):
    filas[p]={e:escenario(a['main'],a['sub'],a['calls_main'],e)[0] for e in ESC}
    for e in ESC: tot[e]+=filas[p][e]
print(f"{'proyecto':38}"+''.join(f"{e.split()[0]:>7}" for e in ESC))
for p,f in filas.items(): print(f"{p:38}"+''.join(f"{f[e]:7.0f}" for e in ESC))
print(f"{'TOTAL':38}"+''.join(f"{tot[e]:7.0f}" for e in ESC))
print('índice de tiempo', {e:escenario(1,1,10,e)[1] for e in ESC})
if __name__=='__main__': json.dump({'filas':filas,'total':tot},open('escenarios.json','w'),indent=1)
