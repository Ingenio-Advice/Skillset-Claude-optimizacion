#!/usr/bin/env python3
"""Control local para hooks Codex. Solo conserva métricas, nunca contenido."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import unicodedata

TOOLS = ('local_resumir', 'local_clasificar', 'local_extraer', 'local_cuentas', 'local_segunda_opinion')
DAY = 86400


def norm(s):
    return ''.join(c for c in unicodedata.normalize('NFD', s.lower()) if unicodedata.category(c) != 'Mn')


def classify(prompt):
    s = norm(prompt.strip())
    if re.search(r'\b(nomina|nominas|cedula|cedulas|expediente|expedientes|contrasena|clave privada|secreto)\b', s) and not re.match(r'^(?:por favor\s+)?(?:implementa|programa|crea un script|escribe codigo|disena un hook|define una regla)\b', s):
        return 'confidencial'
    head = s.split(':', 1)[0]
    head = re.sub(r'^(?:[¿?]\s*)?(?:por favor,?\s+)?(?:(?:puedes|podrias)\s+)?', '', head)
    if not head or re.search(r'\b(como|por que|que significa|explica|implementa|programa|codigo|script|hook|api|skill|instrucciones|configura|instala|prueba|test|debug|arregla|edita|crea una app)\b', re.sub(r'/\S+', '', head)):
        return None
    if re.search(r'\b(sin usar|no uses|evita|omite)\b.{0,35}\b(local|ollama|herramienta)\b', s):
        return None
    patterns = (
        ('local_segunda_opinion', r'\b(compara|comparar|contrasta|elige entre)\b', r'\b(dos respuestas|2 respuestas|ambas respuestas|respuestas de dos modelos|las respuestas a .+ y b)\b'),
        ('local_cuentas', r'\b(calcula|calcular|cuanto es|suma|resta|multiplica|divide)\b', r'\d'),
        ('local_extraer', r'\b(extrae|extraer|saca|obten)\b', r'\b(campos|datos|json|nombre|fecha|importe|precio|proveedor|factura|de este|del siguiente)\b'),
        ('local_clasificar', r'\b(clasifica|clasificar|categoriza|etiqueta)\b', r'\b(etiquetas|categorias|lista|estos|siguientes|en .+ o .+)\b'),
        ('local_resumir', r'\b(resume|resumir|haz(?:me)? un resumen|sintetiza)\b', r'\b(archivo|documento|texto|contenido|adjunto|siguiente|estos|parrafo)\b|/[^ ]+'),
    )
    for tool, verb, subject in patterns:
        if re.match(verb, head):
            if not re.search(subject, s) and tool != 'local_resumir':
                continue
            if tool == 'local_clasificar' and not re.search(r'\b(etiquetas|categorias|en .+ o .+)\b', s):
                continue
            if tool == 'local_resumir' and not (re.search(subject, s) or re.search(r'\b(?:readme|[\w.-]+\.(?:txt|md|pdf|docx))\b', s)):
                continue
            if tool == 'local_resumir' and ('siguiente' in s or 'texto' in s) and len(s) < 80 and ':' not in s and 'adjunto' not in s:
                continue
            return tool
    return None


def state_dir():
    return Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'local-primero'


def db_open(start=True):
    folder = state_dir()
    if folder.is_symlink() or (folder / 'estado.sqlite3').is_symlink():
        raise RuntimeError('Estado local inseguro')
    if not start and not (folder / 'estado.sqlite3').exists():
        return None
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    db = folder / 'estado.sqlite3'
    conn = sqlite3.connect(db, timeout=3)
    os.chmod(db, 0o600)
    conn.execute('PRAGMA busy_timeout=3000')
    conn.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER)')
    conn.execute('CREATE TABLE IF NOT EXISTS turns (key TEXT PRIMARY KEY, created INTEGER, tool TEXT, status TEXT, blocked INTEGER DEFAULT 0, denied INTEGER DEFAULT 0, scope TEXT)')
    if 'scope' not in [column[1] for column in conn.execute('PRAGMA table_info(turns)')]:
        conn.execute('ALTER TABLE turns ADD COLUMN scope TEXT')
    conn.execute('CREATE TABLE IF NOT EXISTS aliases (key TEXT PRIMARY KEY, parent TEXT, created INTEGER)')
    conn.execute('CREATE TABLE IF NOT EXISTS attempts (key TEXT, at INTEGER, tool TEXT, success INTEGER, model TEXT, model_origin TEXT, elapsed_ms INTEGER, required INTEGER)')
    conn.execute('CREATE TABLE IF NOT EXISTS pending (key TEXT, call_key TEXT, at INTEGER, tool TEXT, PRIMARY KEY(key, call_key))')
    now = int(time.time())
    if start:
        conn.execute('INSERT OR IGNORE INTO meta VALUES (?, ?)', ('start', now))
    start_row = conn.execute("SELECT value FROM meta WHERE key='start'").fetchone()
    if start_row:
        conn.execute('DELETE FROM turns WHERE created < ? AND created >= ?', (now - DAY, start_row[0] + 7 * DAY))
    conn.execute('DELETE FROM pending WHERE at < ?', ((now - DAY) * 1000,))
    conn.execute('DELETE FROM aliases WHERE created < ?', (now - DAY,))
    return conn


def key(event):
    fields = [str(event.get(k) or '') for k in ('session_id', 'turn_id', 'agent_id')]
    if not fields[0] or not fields[1]:
        return None
    return hashlib.sha256('\0'.join(fields).encode()).hexdigest()


def scope(event):
    return hashlib.sha256((str(event.get('session_id') or '') + '\0' + str(event.get('agent_id') or '')).encode()).hexdigest()


def excluded_cwd(cwd):
    if not isinstance(cwd, str) or not cwd:
        return False
    current = Path(cwd)
    while True:
        if (current / '.sin-codex').exists():
            return True
        if (current / '.git').exists() or current == current.parent:
            return False
        current = current.parent


def tool_from(name):
    for tool in TOOLS:
        if name == 'mcp__local__' + tool:
            return tool
    return None


def deny(reason):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': reason}}


def context(event, message):
    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': message}}


def successful(response):
    if not isinstance(response, dict) or response.get('isError') is True or response.get('error') or response.get('success') is False:
        return False
    if isinstance(response.get('structuredContent'), dict):
        sc = response['structuredContent']
        if sc.get('isError') or sc.get('error') or sc.get('success') is False:
            return False
    content = response.get('content')
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get('text'), str):
                try:
                    parsed = json.loads(block['text'])
                except ValueError:
                    continue
                if isinstance(parsed, dict) and (parsed.get('error') or parsed.get('isError') or parsed.get('success') is False):
                    return False
    return bool(content or response.get('structuredContent'))


def model_info(response, event):
    tool = tool_from(str(event.get('tool_name') or ''))
    expected = {'local_cuentas': 'qwen3:14b', 'local_segunda_opinion': 'gpt-oss:20b', 'local_clasificar': 'nemotron-intenciones:int8', 'local_resumir': 'nemotron-3.5-bolt:e4b', 'local_extraer': 'nemotron-3.5-bolt:e4b'}.get(tool, 'desconocido')
    if isinstance(response, dict):
        for block in response.get('content', []):
            if not isinstance(block, dict) or not isinstance(block.get('text'), str):
                continue
            try:
                data, _ = json.JSONDecoder().raw_decode(block['text'].lstrip())
            except ValueError:
                continue
            if isinstance(data, dict) and tool != 'local_extraer':
                value = data.get('modelo') or data.get('model')
                if isinstance(value, str) and value == expected:
                    return value, 'reportado'
    return expected, 'previsto'


def handle(event, conn):
    kind = event.get('hook_event_name')
    if excluded_cwd(event.get('cwd')):
        return {'decision': 'block', 'reason': 'Proyecto excluido por .sin-codex; continúa en Claude.'} if kind == 'UserPromptSubmit' else {}
    k = key(event)
    if not k:
        return {}
    start = conn.execute("SELECT value FROM meta WHERE key='start'").fetchone()[0]
    measuring = int(time.time()) < start + 7 * DAY
    alias = conn.execute('SELECT parent FROM aliases WHERE key=?', (k,)).fetchone()
    if alias:
        k = alias[0]
    if kind == 'UserPromptSubmit':
        prompt = str(event.get('prompt') or '')
        continuation = re.fullmatch(r'Antes de finalizar, intenta mcp__local__(local_\w+) con privado:true\. Si no es posible, explica el motivo\. \[local-primero:([0-9a-f]{64})\]', prompt)
        if continuation:
            parent = continuation[2]
            valid = conn.execute('SELECT tool FROM turns WHERE key=? AND scope=? AND blocked=1', (parent, scope(event))).fetchone()
            if valid and valid[0] == continuation[1]:
                conn.execute('INSERT OR REPLACE INTO aliases VALUES (?,?,?)', (key(event), parent, int(time.time())))
                return {}
        selected = classify(prompt)
        if selected == 'confidencial':
            return {'decision': 'block', 'reason': 'Material confidencial; continúa en Claude.'}
        # A Stop continuation may submit a synthetic prompt on the same turn.
        exists = conn.execute('SELECT 1 FROM turns WHERE key=?', (k,)).fetchone()
        if exists:
            return {}
        if selected:
            conn.execute('INSERT INTO turns(key,created,tool,status,scope) VALUES (?,?,?,?,?)', (k, int(time.time()), selected, 'pendiente', scope(event)))
        elif measuring:
            conn.execute('INSERT INTO turns(key,created,tool,status,scope) VALUES (?,?,?,?,?)', (k, int(time.time()), None, 'omitido', scope(event)))
        if selected:
            return context(kind, f'Antes de resolver esta petición, usa mcp__local__{selected} con privado:true. Si falla, informa el fallo y continúa sin forzar Haiku.')
        return {}
    row = conn.execute('SELECT tool,status,blocked FROM turns WHERE key=?', (k,)).fetchone()
    required = row[0] if row else None
    if kind == 'PreToolUse':
        name = str(event.get('tool_name') or '')
        local = tool_from(name)
        if not required or (row[1] != 'pendiente' and row[1] != 'bloqueado'):
            return {}
        args = event.get('tool_input')
        if local == required:
            if not isinstance(args, dict) or args.get('privado') is not True:
                if measuring:
                    conn.execute('UPDATE turns SET denied=denied+1 WHERE key=?', (k,))
                return deny(f'Usa {required} con privado:true antes de continuar.')
            call = str(event.get('tool_use_id') or '')
            if call:
                conn.execute('INSERT OR REPLACE INTO pending VALUES (?,?,?,?)', (k, hashlib.sha256(call.encode()).hexdigest(), int(time.time() * 1000), local))
            return {}
        safe = ('message_user', 'request_user_input', 'update_plan', 'yield_control', 'clock__curr_time')
        if name in safe or name.startswith('functions.') and name.split('.')[-1] in safe:
            return {}
        if measuring:
            conn.execute('UPDATE turns SET denied=denied+1 WHERE key=?', (k,))
        return deny(f'Primero usa mcp__local__{required} con privado:true; si no es posible, acláralo al usuario.')
    if kind == 'PostToolUse':
        local = tool_from(str(event.get('tool_name') or ''))
        args = event.get('tool_input')
        if not local or not isinstance(args, dict) or args.get('privado') is not True:
            return {}
        response = event.get('tool_response')
        success = successful(response)
        model, origin = model_info(response, event)
        call = str(event.get('tool_use_id') or '')
        call_key = hashlib.sha256(call.encode()).hexdigest() if call else ''
        pending = conn.execute('SELECT at FROM pending WHERE key=? AND call_key=?', (k, call_key)).fetchone()
        elapsed = max(0, int(time.time() * 1000) - pending[0]) if pending else None
        if measuring:
            conn.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)', (k, int(time.time()), local, int(success), model, origin, elapsed, int(local == required)))
        conn.execute('DELETE FROM pending WHERE key=? AND call_key=?', (k, call_key))
        if local == required and row and row[1] in ('pendiente', 'bloqueado'):
            conn.execute('UPDATE turns SET status=? WHERE key=?', ('cumplido' if success else 'fallido', k))
            if not measuring:
                conn.execute('DELETE FROM turns WHERE key=? AND created >= ?', (k, start + 7 * DAY))
            if not success:
                return context(kind, f'{local} falló. Puedes continuar e informar el fallo; no fuerces Haiku.')
        return {}
    if kind == 'Stop' and required and row[1] in ('pendiente', 'bloqueado'):
        if event.get('stop_hook_active') or row[2]:
            conn.execute('UPDATE turns SET status=? WHERE key=?', ('incumplido', k))
            if not measuring:
                conn.execute('DELETE FROM turns WHERE key=? AND created >= ?', (k, start + 7 * DAY))
            return {}
        conn.execute('UPDATE turns SET status=?, blocked=1 WHERE key=?', ('bloqueado', k))
        return {'decision': 'block', 'reason': f'Antes de finalizar, intenta mcp__local__{required} con privado:true. Si no es posible, explica el motivo. [local-primero:{k}]'}
    if kind == 'Stop' and not measuring:
        conn.execute('DELETE FROM turns WHERE key=? AND created >= ?', (k, start + 7 * DAY))
    return {}


def report(conn):
    start = conn.execute("SELECT value FROM meta WHERE key='start'").fetchone()[0]
    end = start + 7 * DAY
    eligible = conn.execute("SELECT COUNT(*) FROM turns WHERE tool IS NOT NULL AND created >= ? AND created < ?", (start, end)).fetchone()[0]
    tried = conn.execute("SELECT COUNT(DISTINCT key) FROM attempts WHERE required=1 AND at >= ? AND at < ?", (start, end)).fetchone()[0]
    failures = conn.execute("SELECT COUNT(*) FROM attempts WHERE required=1 AND success=0 AND at >= ? AND at < ?", (start, end)).fetchone()[0]
    blocked, omitted, violation, denied = conn.execute("SELECT COALESCE(SUM(blocked),0), SUM(CASE WHEN status='omitido' THEN 1 ELSE 0 END), SUM(CASE WHEN status='incumplido' THEN 1 ELSE 0 END), COALESCE(SUM(denied),0) FROM turns WHERE created >= ? AND created < ?", (start, end)).fetchone()
    from datetime import datetime
    date = lambda value: datetime.fromtimestamp(value).strftime('%Y-%m-%d %H:%M')
    lines = [f'Ventana: {date(start)} a {date(end)}', f'Turnos elegibles: {eligible}', f'Con intento: {tried} ({tried / eligible * 100:.1f} %)' if eligible else 'Con intento: 0 (0.0 %)', f'Fallos: {failures}', f'Bloqueos Stop: {blocked}; denegaciones PreToolUse: {denied}; incumplimientos: {violation}; omisiones: {omitted}']
    for model, origin, count in conn.execute('SELECT model,model_origin,COUNT(*) FROM attempts WHERE at >= ? AND at < ? GROUP BY model,model_origin', (start, end)):
        lines.append(f'Modelo {model} ({origin}): {count}')
    times = conn.execute('SELECT elapsed_ms FROM attempts WHERE at >= ? AND at < ? AND elapsed_ms IS NOT NULL', (start, end)).fetchall()
    lines.append(f'Tiempo medio de intento: {sum(x[0] for x in times) / len(times):.0f} ms' if times else 'Tiempo medio de intento: sin datos')
    return '\n'.join(lines)


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else ''
    event = None if arg else json.load(sys.stdin)
    if event and excluded_cwd(event.get('cwd')):
        print(json.dumps({'decision': 'block', 'reason': 'Proyecto excluido por .sin-codex; continúa en Claude.'} if event.get('hook_event_name') == 'UserPromptSubmit' else {}, ensure_ascii=False))
        return
    if event and event.get('hook_event_name') == 'UserPromptSubmit' and classify(str(event.get('prompt') or '')) == 'confidencial':
        print(json.dumps({'decision': 'block', 'reason': 'Material confidencial; continúa en Claude.'}, ensure_ascii=False))
        return
    conn = db_open(start=arg != '--informe')
    if conn is None:
        print('No hay ventana iniciada; --informe no inicia el conteo.')
        return
    try:
        with conn:
            if arg == '--iniciar':
                print('Ventana de siete días iniciada o ya existente.')
            elif arg == '--informe':
                print(report(conn))
            else:
                print(json.dumps(handle(event, conn), ensure_ascii=False))
    finally:
        conn.close()


if __name__ == '__main__':
    main()
