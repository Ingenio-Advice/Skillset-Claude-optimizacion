"""¿Hay campo en la tarjeta del Mac para un modelo grande? Todo lo decide el código, sin modelo.

28-dic-2026: gpt-oss (13,8 GB) se cargó junto a Blender y tumbó tomas de un video. Antes de cargar
un modelo grande se mira si hay un render, cuánto trabaja la tarjeta y cuánta memoria queda.
Ante un error propio, o fuera de macOS, contesta que está libre: el control no debe frenar por dudas.
"""
import json
import re
import subprocess
import statistics
import sys
import time
import urllib.request

GRANDE_GB = 8.0     # Nemotron (7,2 GB) convive con lo demás; Qwen (9,3) y gpt-oss (13,8) no
USO_RENDER = 40     # % de tarjeta con un programa de render abierto
USO_AJENO = 70      # % de tarjeta sin ningún modelo cargado: la está usando otro programa
FRACCION_LIBRE = 0.6  # parte del modelo que debe caber sin sacar a otros de la memoria
EN_FONDO = re.compile(r"\bblender\b.*\s(?:-b|--background)\b", re.I)
DE_RENDER = re.compile(r"/Blender\.app/|/Final Cut Pro\.app/|/Compressor\.app/|/DaVinci Resolve\.app/", re.I)


def _salida(*orden):
    return subprocess.run(orden, capture_output=True, text=True, timeout=5).stdout


def procesos():
    return _salida("ps", "-Ao", "args=").splitlines()


def uso_tarjeta():
    """% de uso de la tarjeta (el mayor si hay varias), o 0 si no se puede leer."""
    texto = _salida("ioreg", "-r", "-d", "1", "-c", "IOAccelerator")
    return max([int(x) for x in re.findall(r'"Device Utilization %"=(\d+)', texto)] or [0])


def uso_sostenido(tope, muestras=5, pausa=0.3):
    """% de uso, sin tomar un pico por trabajo: una sola lectura en reposo ha dado 94 %. Si la primera
    pasa del tope se mide varias veces y vale la mediana."""
    uso = uso_tarjeta()
    if uso < tope:
        return uso
    lecturas = [uso]
    for _ in range(muestras - 1):
        time.sleep(pausa)
        lecturas.append(uso_tarjeta())
    return int(statistics.median(lecturas))


def memoria_libre_gb():
    texto = _salida("vm_stat")
    pagina = int(re.search(r"page size of (\d+)", texto).group(1))
    paginas = sum(int(n) for n in re.findall(r"^Pages (?:free|inactive|speculative):\s+(\d+)", texto, re.M))
    return paginas * pagina / 1e9


def _ollama(url, ruta):
    with urllib.request.urlopen(url + ruta, timeout=3) as r:
        return json.loads(r.read().decode("utf-8")).get("models") or []


def ocupada(modelo, url="http://127.0.0.1:11434"):
    """Motivo por el que no se debe cargar `modelo` ahora, o None si hay campo."""
    if sys.platform != "darwin":
        return None
    try:
        cargados = [m.get("name") for m in _ollama(url, "/api/ps")]
        if modelo in cargados:  # ya está en memoria: usarlo no carga nada
            return None
        gb = next((m.get("size", 0) / 1e9 for m in _ollama(url, "/api/tags") if m.get("name") == modelo), 0)
        if gb < GRANDE_GB:
            return None
        motivo = render()
        if motivo:
            return motivo
        uso = uso_sostenido(USO_AJENO)
        if uso >= USO_AJENO and not cargados:
            return f"otro programa usa la tarjeta al {uso} %"
        libre = memoria_libre_gb() + sum(m.get("size", 0) / 1e9 for m in _ollama(url, "/api/ps"))
        if libre < gb * FRACCION_LIBRE:
            return f"quedan {libre:.0f} GB de memoria y el modelo pesa {gb:.0f} GB"
    except Exception:
        return None
    return None


def render():
    """Motivo si hay un render en curso, o None."""
    try:
        lista = procesos()
        if any(EN_FONDO.search(p) for p in lista):
            return "hay un render de Blender en curso"
        if any(DE_RENDER.search(p) for p in lista):
            uso = uso_sostenido(USO_RENDER)
            if uso >= USO_RENDER:
                return f"un programa de video o render usa la tarjeta al {uso} %"
    except Exception:
        return None
    return None
