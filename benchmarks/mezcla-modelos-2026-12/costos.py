import csv,collections,re,json
P={ # entrada, escritura cache 1h, lectura cache, salida (USD/MTok, docs 19-dic-2026)
 'claude-opus-5-5':(4,8,.2,20),'claude-sonnet-5-5':(2,4,.1,10),'claude-haiku-5-5':(.1,.2,.01,.5),
 'claude-opus-5':(5,10,.5,25),'claude-fable-5-2':(8,16,.2,40),'claude-fable-5-1':(10,20,.25,50),
 'claude-haiku-4-5-20251001':(1,2,.1,5),'claude-sonnet-5':(2,4,.2,10)}
def proyecto(d):
    s=d.lower()
    if 'eya-herramientas' in s:
        w=s.split('worktrees-')[-1] if 'worktrees-' in s else ''
        if re.search(r'erwin|jurid|nerson|law|norma|corpus|jurisp|fuente|trampa|calculador|banco|tribunal|laudo|derecho|mcp',w): return 'EyA · Erwin/Nerson'
        if re.search(r'ultraquote|cotiz|quote|precio|apu|costo|material|presupuesto|firma',w): return 'EyA · UltraQuote/costos'
        if re.search(r'scala',w): return 'EyA · Scala'
        if re.search(r'3d|visor|tekton|l5|losa|ciment|valar|estructur|viga|muro|embrujo|sism|nsr|columna|zapata|placa|q5|dado|pilot',w): return 'EyA · Tekton/estructuras'
        return 'EyA · herramientas (sin clasificar)'
    for k,v in [('fultr','FULTR'),('erp','ERP EyA'),('elector','Elector'),('openfinance','OpenFinance'),('ventanita','Ventanita TV'),
                ('trading','Bot de trading'),('agencia','Agencia de marketing'),('marketing','Agencia de marketing'),('nativo','NATIVO / Nati'),
                ('turnos','TUNOM'),('tunom','TUNOM'),('equipo-agente','EyA · equipo-agente'),('video-emma','Video Emma'),
                ('eya-estudio','EyA · estudio/web'),('web-eya','EyA · estudio/web'),('amenaza','EyA · Tekton/estructuras'),('m1','M1'),
                ('skills','Infra (skills/devops)'),('devops','Infra (skills/devops)'),('embrujo','EyA · Tekton/estructuras'),('elector','Elector')]:
        if k in s: return v
    return 'Otros / scratch'
agg=collections.defaultdict(lambda: collections.defaultdict(float))
for r in csv.DictReader(open('uso.csv')):
    m=r['modelo']
    if m not in P: continue
    e,w,l,o=P[m]; t=[int(r[k]) for k in ('entrada','cache_escr','cache_lect','salida')]
    usd=(t[0]*e+t[1]*w+t[2]*l+t[3]*o)/1e6
    p=proyecto(r['proyecto']); fam=m.split('-')[1]
    rol='sub' if r['subagente']=='1' else 'main'
    a=agg[p]
    a['usd']+=usd; a[f'usd_{fam}']+=usd; a[f'usd_{rol}']+=usd
    a['out']+=t[3]; a['in_total']+=sum(t[:3]); a['msgs']+=int(r['mensajes'])
    a[f'msgs_{fam}']+=int(r['mensajes'])
    for k in ('bash','editar','leer','buscar','agente','web'): a[k]+=int(r[k])
    if rol=='main': a['usuario']+=int(r['usuario_msgs'])
    d=r['desde'][:10]; h=r['hasta'][:10]
    a.setdefault('dias',set()) if False else None
json.dump({k:dict(v) for k,v in agg.items()},open('por_proyecto.json','w'),indent=1)
tot=collections.defaultdict(float)
print(f"{'proyecto':38}{'USD':>9}{'opus':>8}{'sonnet':>8}{'haiku':>7}{'fable':>7}{'%sub':>6}{'MTok in':>9}{'Mout':>6}{'edits':>7}{'bash':>6}{'agent':>6}{'turnos':>7}")
for p,a in sorted(agg.items(),key=lambda x:-x[1]['usd']):
    print(f"{p:38}{a['usd']:9.0f}{a['usd_opus']:8.0f}{a['usd_sonnet']:8.0f}{a['usd_haiku']:7.0f}{a['usd_fable']:7.0f}{100*a['usd_sub']/a['usd']:6.0f}{a['in_total']/1e6:9.0f}{a['out']/1e6:6.1f}{a['editar']:7.0f}{a['bash']:6.0f}{a['agente']:6.0f}{a['usuario']:7.0f}")
    for k,v in a.items(): tot[k]+=v
print(f"{'TOTAL':38}{tot['usd']:9.0f}{tot['usd_opus']:8.0f}{tot['usd_sonnet']:8.0f}{tot['usd_haiku']:7.0f}{tot['usd_fable']:7.0f}{100*tot['usd_sub']/tot['usd']:6.0f}{tot['in_total']/1e6:9.0f}{tot['out']/1e6:6.1f}{tot['editar']:7.0f}{tot['bash']:6.0f}{tot['agente']:6.0f}{tot['usuario']:7.0f}")
