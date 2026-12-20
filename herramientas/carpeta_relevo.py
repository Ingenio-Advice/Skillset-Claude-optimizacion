"""Aísla las ediciones de un relevo sin cambiar la rama ni el árbol de Claude."""
import os
import re
import subprocess
from pathlib import Path


FUENTES = {".py", ".js", ".jsx", ".ts", ".tsx", ".css", ".html", ".vue", ".svelte",
           ".go", ".rs", ".java", ".kt", ".swift", ".rb", ".c", ".cpp", ".h", ".cs"}
SENSIBLE = re.compile(r"(?i)(?:^|/)[.]|secret|credencial|credential|password|contrase[ñn]a|"
                      r"privad[oa]|confidencial|n[oó]mina|c[eé]dula|expediente|token|auth")


def _modificados(origen, estado):
    """Solo cambios a fuentes ya versionadas. Ante dudas se mantiene el original en lectura."""
    rutas = []
    for fila in estado.split("\0"):
        if not fila:
            continue
        nombre = fila[3:]
        ruta = origen / nombre
        if (fila[:3] not in (" M ", "M  ", "MM ") or SENSIBLE.search(nombre)
                or ruta.suffix.lower() not in FUENTES or not ruta.is_file()
                or ruta.resolve() != ruta or not ruta.is_relative_to(origen)
                or any((p / ".sin-codex").exists() for p in ruta.parents)
                or ruta.stat().st_size > 2_000_000):
            return None
        rutas.append(nombre)
    return rutas


def preparar(carpeta, clave):
    """Crea una rama codex/ en un árbol hermano o indica que toca seguir en lectura."""
    origen = Path(carpeta).resolve()
    if (not re.fullmatch(r"[0-9a-f]{64}", clave) or ".claude" in origen.parts or
            any((p / ".sin-codex").exists() for p in (origen, *origen.parents))):
        return None

    def git(*args, timeout=5, cwd=origen, entrada=None, binario=False):
        # Sin hooks de checkout ni descarga de objetos de repos parciales.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
                   GIT_ALLOW_PROTOCOL="", GIT_LFS_SKIP_SMUDGE="1", GIT_OPTIONAL_LOCKS="0")
        salida = subprocess.run(["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null",
                               "-c", "core.fsmonitor=false", *args],
                              input=entrada or b"", stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=True, timeout=timeout,
                              env=env).stdout
        return salida if binario else salida.decode("utf-8").rstrip("\n")

    try:
        if Path(git("rev-parse", "--show-toplevel")).resolve() != origen:
            return None
        rama = git("symbolic-ref", "--short", "HEAD")
        if rama != "main" and not rama.startswith("claude/"):
            return None
        estado = git("status", "--porcelain=v1", "-z", "--untracked-files=normal",
                     "--ignore-submodules=none")
        cambios = _modificados(origen, estado)
        if cambios is None or len(cambios) > 50:
            return None
        commit = git("rev-parse", "--verify", "HEAD^{commit}")
        git("merge-base", "--is-ancestor", "refs/heads/main", commit)
        if git("branch", "-r", "--list", "origin/main"):
            git("merge-base", "--is-ancestor", "refs/remotes/origin/main", commit)
        parche = b""
        if cambios:
            parche = git("--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                         "--no-renames", "--no-color", "--src-prefix=a/", "--dst-prefix=b/",
                         commit, "--", *cambios, binario=True)
            if (len(parche) > 4_000_000 or re.search(
                    rb"(?m)^(Binary files |(?:old|new) mode 120000|(?:deleted|new) file mode )", parche)):
                return None
        nombre = "relevo-" + clave[:16]
        destino = origen.with_name(origen.name + "-codex-" + nombre)
        if os.path.lexists(destino):
            return None
        git("worktree", "add", "--quiet", "--no-track", "-b", "codex/" + nombre,
            str(destino), commit, timeout=60)
        if parche:
            git("apply", "--whitespace=nowarn", "-", cwd=destino, entrada=parche)
        return str(destino)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
