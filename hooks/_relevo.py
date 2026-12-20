"""Guardas locales para el relevo automático. No lee contenido del proyecto."""
import hashlib
import json
import os
import re

PROHIBIDO = re.compile(
    r"(?i)(\.env\b|\.ssh\b|(?:api[_ -]?key|token|password|contrase[ñn]a|"
    r"\b(?:sk-|gh[pousr]_|github_pat_|AKIA|Bearer\s+)|PRIVATE KEY|\.pem\b|\.p12\b|"
    r"auth\.json|\.claude\.json|\.aws\b|\.gnupg\b|clave\s+de\s+acceso|"
    r"secret[oa]?|credencial|n[oó]mina|c[eé]dula|expediente|confidencial|privad[oa]|"
    r"producci[oó]n|\bVPS\b|\bSSH\b|dinero|pago|factur|"
    r"borr\w*|elimin\w*|\bdelete\b|\bdrop\b|\brm\s+-|"
    r"\b(?:sube|env[ií]a|publica|despliega|transfiere|paga|cobra)\b|"
    r"\.claude/worktrees|<[^>]+>|\[\s*(?:image|file|attachment|imagen|archivo)[^]]*\]))"
)


def carpeta_segura(cwd):
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return False
    ruta = os.path.realpath(cwd)
    if not os.path.isdir(ruta) or PROHIBIDO.search(ruta):
        return False
    hogar = os.path.realpath(os.path.expanduser("~"))
    if ruta in ("/", hogar) or ruta.startswith(os.path.join(hogar, ".claude") + os.sep) or ruta.startswith(os.path.join(hogar, ".codex") + os.sep):
        return False
    while True:
        if os.path.exists(os.path.join(ruta, ".sin-codex")):
            return False
        padre = os.path.dirname(ruta)
        if padre == ruta:
            return True
        ruta = padre


def texto_seguro(texto):
    return isinstance(texto, str) and bool(texto.strip()) and not PROHIBIDO.search(texto)


def clave(sesion, ventana, resets_at, pedido):
    partes = [sesion, ventana, str(resets_at), pedido]
    datos = json.dumps(partes, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(datos).hexdigest()


def escritura_solicitada(pedido):
    if re.search(r"(?i)\b(?:no\s+(?:edites|modifiques|escribas|cambies|implementes)|"
                 r"solo\s+lectura|read.only|do\s+not\s+(?:edit|write|modify))\b", pedido):
        return False
    return bool(re.search(r"(?i)\b(?:edita|modifica|corrige|implementa|arregla|crea|escribe|"
                          r"actualiza|a[ñn]ade|refactoriza|fix|implement|edit|write|update)\b", pedido))
