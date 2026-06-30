"""herramientas.py — Registro de tools para ASCAM-B (Fase C).

Tres herramientas SEGURAS (Fase C.1):
  - monitor_sistema : CPU, RAM, discos y batería
  - notas_listar   : notas pendientes (o todas)
  - resumen_dia    : dashboard compacto (fecha + sistema + tareas)

Cada herramienta tiene:
  · Una función Python que RETORNA un dict (nunca imprime).
  · Una definición JSON-schema en TOOLS para pasarla a ollama.chat(tools=...).
  · Una entrada en TOOL_REGISTRY para ejecutarla por nombre.

Estrategia de importación:
  centro-comando vive como carpeta hermana de ASCAM-B en el mismo directorio.
  Añadimos su raíz a sys.path aquí, una sola vez, para poder hacer imports
  directos de sus módulos sin subprocess ni instalación de paquetes.
"""

import inspect
import sys
from pathlib import Path

# ── Localizar centro-comando ───────────────────────────────────────────────────
# __file__  →  .../Desktop/Ascam/herramientas.py
# parent    →  .../Desktop/Ascam
# parent    →  .../Desktop
# / "centro-comando"  →  .../Desktop/centro-comando
_CENTRO = Path(__file__).resolve().parent.parent / "centro-comando"

if not _CENTRO.exists():
    raise RuntimeError(
        f"No se encontró centro-comando en:\n  {_CENTRO}\n"
        "Asegúrate de que el proyecto esté clonado como carpeta hermana de ASCAM-B."
    )

if str(_CENTRO) not in sys.path:
    sys.path.insert(0, str(_CENTRO))

# ── Funciones wrapper ──────────────────────────────────────────────────────────
# Importes perezosos (dentro de cada función) igual que en cli.py:
# solo cargamos psutil, json, etc. cuando realmente se necesitan.

def monitor_sistema() -> dict:
    """Estado actual del hardware: CPU, RAM, discos y batería."""
    from modulos import monitor

    datos = monitor.obtener_datos()
    ram = datos["ram"]

    resultado = {
        "cpu_porcentaje": datos["cpu_porcentaje"],
        "nucleos": datos["nucleos"],
        "ram_porcentaje": round(ram.percent, 1),
        "ram_usada_gb": round(ram.used / (1024 ** 3), 1),
        "ram_total_gb": round(ram.total / (1024 ** 3), 1),
        "discos": [
            {
                "dispositivo": dev,
                "porcentaje": round(uso.percent, 1),
                "libre_gb": round(uso.free / (1024 ** 3), 1),
            }
            for dev, uso in datos["discos"]
        ],
        "bateria": None,
    }

    if datos["bateria"]:
        b = datos["bateria"]
        resultado["bateria"] = {
            "porcentaje": round(b.percent, 1),
            "enchufada": b.power_plugged,
        }

    return resultado


def notas_listar(mostrar_todas: bool = False) -> dict:
    """Lista de notas guardadas. Por defecto solo las pendientes."""
    from modulos import notas

    lista = notas.todas() if mostrar_todas else notas.pendientes()
    return {
        "total": len(lista),
        "mostrar_todas": mostrar_todas,
        "notas": lista,
    }


def resumen_dia() -> dict:
    """Dashboard compacto: fecha/hora, CPU, RAM y tareas pendientes."""
    from datetime import datetime
    from modulos import monitor, notas

    datos_sistema = monitor.obtener_datos()
    pendientes = notas.pendientes()
    ahora = datetime.now()

    _DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]

    return {
        "fecha": ahora.strftime("%Y-%m-%d"),
        "hora": ahora.strftime("%H:%M"),
        "dia_semana": _DIAS[ahora.weekday()],
        "cpu_porcentaje": datos_sistema["cpu_porcentaje"],
        "ram_porcentaje": round(datos_sistema["ram"].percent, 1),
        "notas_pendientes": len(pendientes),
        "notas": pendientes,
    }


# ── Registro (nombre → función) ────────────────────────────────────────────────

TOOL_REGISTRY: dict = {
    "monitor_sistema": monitor_sistema,
    "notas_listar": notas_listar,
    "resumen_dia": resumen_dia,
}

# ── Ejecutor seguro ────────────────────────────────────────────────────────────

def ejecutar_herramienta(nombre: str, args: dict) -> dict:
    """Llama la herramienta `nombre` filtrando args que no acepta.

    El modelo a veces alucina argumentos de otras herramientas (p.ej. manda
    `mostrar_todas` a `monitor_sistema`). Filtrar con inspect evita el
    TypeError y hace que el loop de C.2 también sea robusto.
    """
    if nombre not in TOOL_REGISTRY:
        return {"error": f"Herramienta desconocida: '{nombre}'"}

    fn = TOOL_REGISTRY[nombre]
    params_validos = inspect.signature(fn).parameters
    args_filtrados = {k: v for k, v in args.items() if k in params_validos}
    return fn(**args_filtrados)

# ── Definiciones JSON-schema para ollama.chat(tools=[...]) ────────────────────

TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "monitor_sistema",
            "description": (
                "Consulta el estado actual del hardware: porcentaje de uso de CPU, "
                "memoria RAM, espacio libre en discos y nivel de batería. "
                "Úsala cuando el usuario pregunte por el rendimiento, los recursos "
                "del equipo o cuánta memoria/CPU está consumiendo."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "notas_listar",
            "description": (
                "Devuelve la lista de notas y tareas guardadas del usuario. "
                "Por defecto muestra solo las pendientes; pasa mostrar_todas=true "
                "para incluir también las ya completadas."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mostrar_todas": {
                        "type": "boolean",
                        "description": (
                            "Si es true, incluye también las notas completadas. "
                            "Por defecto false (solo pendientes)."
                        ),
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resumen_dia",
            "description": (
                "Dashboard del día: fecha, hora actual, uso de CPU y RAM, "
                "y lista de tareas pendientes, todo en un solo resultado. "
                "Úsala cuando el usuario pida un resumen, quiera saber cómo va el día "
                "o pida un pantallazo general de su situación."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
]
