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

import functools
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


# ── Red de seguridad (C.3.1) — segunda capa, independiente del parser ─────────
#
# Por qué existe: el flujo de confirmación en asistente.py (_pedir_confirmacion)
# es una decisión que toma el LLAMADOR antes de invocar ejecutar_herramienta().
# Es "seguridad por convención": cualquier código nuevo que llame a una función
# destructiva directamente (un script de test, una futura feature, un bug en
# asistente.py) se saltaría el diálogo sin que nada lo impida. Este decorador
# mueve la garantía a la función misma: sin confirmado=True explícito, no
# ejecuta nada, sin importar quién la llame ni cómo.
#
# confirmado nunca debe salir de args (el dict que genera el modelo). Por eso
# es keyword-only y functools.wraps preserva la firma ORIGINAL de la función
# de cara a inspect.signature (ver ejecutar_herramienta): si el modelo
# alucina {"confirmado": true} dentro de sus argumentos, el filtrado por
# inspect.signature lo descarta porque "confirmado" no es parte de la firma
# real (p.ej. de notas_borrar(id_nota)) — solo del wrapper.

# ⚠ DUPLICADO A PROPÓSITO: herramientas_obsidian._requiere_confirmacion es una
# copia byte-a-byte de esta función (mismo bytecode; solo difieren nombre y
# docstring). No se importa allí para evitar el ciclo con el import de fusión
# del final de este archivo. Si cambias ESTA función, sincroniza LA OTRA a
# mano — verificación: python test_obsidian_avanzado.py (check de identidad).
def requiere_confirmacion(fn):
    """Bloquea la ejecución de `fn` salvo que se reciba confirmado=True real."""
    @functools.wraps(fn)
    def wrapper(*args, confirmado: bool = False, **kwargs):
        if not confirmado:
            raise PermissionError(
                f"'{fn.__name__}' es una acción destructiva y requiere "
                "confirmación explícita (confirmado=True). No se ejecutó nada."
            )
        return fn(*args, **kwargs)
    return wrapper


# ── Herramientas destructivas (C.3) ───────────────────────────────────────────

@requiere_confirmacion
def notas_completar(id_nota: int) -> dict:
    """Marca una nota como completada."""
    from modulos import notas
    try:
        notas.completar(id_nota)
        return {"ok": True, "id_nota": id_nota}
    except Exception as e:
        return {"error": str(e)}


@requiere_confirmacion
def notas_borrar(id_nota: int) -> dict:
    """Borra permanentemente una nota."""
    from modulos import notas
    try:
        notas.borrar(id_nota)
        return {"ok": True, "id_nota": id_nota}
    except Exception as e:
        return {"error": str(e)}


@requiere_confirmacion
def organizar_carpeta(carpeta: str) -> dict:
    """Organiza los archivos de una carpeta moviéndolos a subcarpetas por tipo."""
    import organizador
    ruta = Path(carpeta).resolve()
    try:
        organizador.organizar(ruta)
        return {"ok": True, "carpeta": str(ruta)}
    except Exception as e:
        return {"error": str(e)}


@requiere_confirmacion
def programar_crear(carpeta: str, hora: str, frecuencia: str) -> dict:
    """Crea la tarea programada del organizador en el Programador de tareas de Windows."""
    from modulos import automatizacion
    try:
        automatizacion.crear(carpeta, hora, frecuencia)
        return {"ok": True, "carpeta": carpeta, "hora": hora, "frecuencia": frecuencia}
    except Exception as e:
        return {"error": str(e)}


@requiere_confirmacion
def programar_eliminar() -> dict:
    """Elimina la tarea programada del organizador."""
    from modulos import automatizacion
    try:
        automatizacion.eliminar()
        return {"ok": True}
    except Exception as e:
        return {"error": str(e)}


# ── Registro (nombre → {fn, destructiva, descripcion_humana}) ─────────────────
#
# destructiva=True → asistente.py pide confirmación antes de ejecutar.
# descripcion_humana es un callable(args: dict) → str para el diálogo.

TOOL_REGISTRY: dict = {
    "monitor_sistema": {
        "fn": monitor_sistema,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "notas_listar": {
        "fn": notas_listar,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "resumen_dia": {
        "fn": resumen_dia,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "notas_completar": {
        "fn": notas_completar,
        "destructiva": True,
        "descripcion_humana": lambda a: f"Marcar nota #{a.get('id_nota', '?')} como completada",
    },
    "notas_borrar": {
        "fn": notas_borrar,
        "destructiva": True,
        "descripcion_humana": lambda a: f"Borrar permanentemente la nota #{a.get('id_nota', '?')}",
    },
    "organizar": {
        "fn": organizar_carpeta,
        "destructiva": True,
        "descripcion_humana": lambda a: f"Organizar archivos en: {a.get('carpeta', '?')}",
    },
    "programar_crear": {
        "fn": programar_crear,
        "destructiva": True,
        "descripcion_humana": lambda a: (
            f"Programar organización de '{a.get('carpeta', '?')}' "
            f"— {a.get('frecuencia', '?')} a las {a.get('hora', '?')}"
        ),
    },
    "programar_eliminar": {
        "fn": programar_eliminar,
        "destructiva": True,
        "descripcion_humana": lambda _: "Eliminar la tarea programada del organizador",
    },
}

# ── Ejecutor seguro ────────────────────────────────────────────────────────────

def ejecutar_herramienta(nombre: str, args: dict, *, confirmado: bool = False) -> dict:
    """Llama la herramienta `nombre` filtrando args que no acepta.

    El modelo a veces alucina argumentos de otras herramientas (p.ej. manda
    `mostrar_todas` a `monitor_sistema`). Filtrar con inspect evita el
    TypeError y hace que el loop de C.2 también sea robusto.

    `confirmado` es keyword-only y NUNCA debe derivarse de `args` (el dict
    que controla el modelo) — solo el llamador (asistente.py, después de que
    _pedir_confirmacion() devuelva True desde el diálogo real) puede pasarlo
    en True. Para herramientas destructivas, requiere_confirmacion() en
    herramientas.py es quien aplica la garantía real; aquí solo se reenvía.
    """
    if nombre not in TOOL_REGISTRY:
        return {"error": f"Herramienta desconocida: '{nombre}'"}

    entrada = TOOL_REGISTRY[nombre]
    fn = entrada["fn"]
    params_validos = inspect.signature(fn).parameters
    args_filtrados = {k: v for k, v in args.items() if k in params_validos}

    try:
        if entrada.get("destructiva", False):
            return fn(**args_filtrados, confirmado=confirmado)
        return fn(**args_filtrados)
    except PermissionError as e:
        return {"error": str(e), "bloqueado_por_seguridad": True}
    except Exception as e:
        # Una herramienta que falla (import roto, psutil, disco, etc.) no debe
        # tumbar el turno completo: se devuelve como resultado y el modelo
        # se lo explica al usuario en la síntesis.
        return {"error": f"La herramienta '{nombre}' falló: {e}"}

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
    {
        "type": "function",
        "function": {
            "name": "notas_completar",
            "description": (
                "Marca una nota o tarea como completada dado su ID numérico. "
                "Úsala cuando el usuario quiera marcar una tarea como hecha o finalizada. "
                "Primero usa notas_listar para obtener el ID correcto si no lo sabes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "id_nota": {
                        "type": "integer",
                        "description": "ID numérico de la nota a completar.",
                    }
                },
                "required": ["id_nota"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "notas_borrar",
            "description": (
                "Borra permanentemente una nota dado su ID numérico. "
                "Esta acción es irreversible: la nota desaparece para siempre. "
                "Úsala solo cuando el usuario pida explícitamente borrar o eliminar una nota. "
                "Primero usa notas_listar para obtener el ID correcto si no lo sabes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "id_nota": {
                        "type": "integer",
                        "description": "ID numérico de la nota a borrar permanentemente.",
                    }
                },
                "required": ["id_nota"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "organizar",
            "description": (
                "Mueve los archivos de una carpeta a subcarpetas organizadas por tipo "
                "(Imágenes, Documentos, Vídeos, etc.). "
                "Úsala cuando el usuario pida organizar, ordenar o clasificar archivos de una carpeta. "
                "Pide la ruta de la carpeta al usuario si no la ha indicado."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "carpeta": {
                        "type": "string",
                        "description": "Ruta absoluta o relativa de la carpeta a organizar.",
                    }
                },
                "required": ["carpeta"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "programar_crear",
            "description": (
                "Crea una tarea programada en Windows que organiza automáticamente "
                "una carpeta a la hora y frecuencia indicadas. "
                "Úsala cuando el usuario quiera que la organización se ejecute sola de forma periódica."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "carpeta": {
                        "type": "string",
                        "description": "Ruta de la carpeta que se organizará automáticamente.",
                    },
                    "hora": {
                        "type": "string",
                        "description": "Hora de ejecución en formato HH:MM de 24 horas (ej. 09:30).",
                    },
                    "frecuencia": {
                        "type": "string",
                        "enum": ["diaria", "semanal", "cada-hora"],
                        "description": "Frecuencia de ejecución: 'diaria', 'semanal' o 'cada-hora'.",
                    },
                },
                "required": ["carpeta", "hora", "frecuencia"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "programar_eliminar",
            "description": (
                "Elimina la tarea programada del organizador del Programador de tareas de Windows. "
                "Úsala cuando el usuario quiera desactivar o cancelar la organización automática."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
]

# ── Fase D — Integraciones con herramientas locales ───────────────────────────
#
# Cada integración vive en su propio módulo (centro-comando aquí arriba,
# Obsidian en herramientas_obsidian.py) y aporta su registro y sus schemas,
# que se fusionan en TOOL_REGISTRY/TOOLS. asistente.py y ejecutar_herramienta()
# no distinguen de dónde viene cada herramienta.

from herramientas_obsidian import OBSIDIAN_TOOL_REGISTRY, OBSIDIAN_TOOLS

TOOL_REGISTRY.update(OBSIDIAN_TOOL_REGISTRY)
TOOLS.extend(OBSIDIAN_TOOLS)

# ── Fase H.1 — Historial de portapapeles (captura manual) ─────────────────────

from clipboard_history import CLIPBOARD_TOOL_REGISTRY, CLIPBOARD_TOOLS

TOOL_REGISTRY.update(CLIPBOARD_TOOL_REGISTRY)
TOOLS.extend(CLIPBOARD_TOOLS)

# ── Fase H.2 — Lectura de archivos con allowlist ──────────────────────────────

from herramientas_archivos import ARCHIVOS_TOOL_REGISTRY, ARCHIVOS_TOOLS

TOOL_REGISTRY.update(ARCHIVOS_TOOL_REGISTRY)
TOOLS.extend(ARCHIVOS_TOOLS)

# ── Fase H.3 — Comparador de archivos y notas (reusa el gate de H.2) ──────────

from herramientas_diff import DIFF_TOOL_REGISTRY, DIFF_TOOLS

TOOL_REGISTRY.update(DIFF_TOOL_REGISTRY)
TOOLS.extend(DIFF_TOOLS)

# ── Fase H.4 — Búsqueda web controlada (categoría EXTERNAL_EXPOSURE) ──────────
#
# Primera herramienta que SALE de esta computadora — excepción consciente a
# la regla "100% local" del proyecto, contenida en herramientas_web.py.
#
# Categorías del registro a partir de H.4 (campo opcional "categoria"):
#   · sin campo, destructiva=False → SAFE_READONLY  (local, solo lectura)
#   · sin campo, destructiva=True  → DESTRUCTIVE    (gate C.3: diálogo +
#                                                    decorador confirmado=True)
#   · "EXTERNAL_EXPOSURE"          → no modifica nada local (C.3 no aplica),
#     pero envía datos hacia afuera; su contención vive DENTRO de la
#     herramienta: toggle offline estricto en config_web.json, límite por
#     hora y log de auditoría obligatorio (busquedas_web.log).

from herramientas_web import WEB_TOOL_REGISTRY, WEB_TOOLS

TOOL_REGISTRY.update(WEB_TOOL_REGISTRY)
TOOLS.extend(WEB_TOOLS)

# ── Fase H.5 — Lectura de pantalla con OCR local ──────────────────────────────
#
# EXTERNAL_EXPOSURE variante LOCAL: no toca la red (OCR nativo de Windows),
# pero ve todo lo visible en pantalla → misma gobernanza que web_buscar
# (toggle en config_pantalla.json, log auditable, retención corta) y además
# INVOCACIÓN EXCLUSIVAMENTE MANUAL (nunca heartbeat, nunca background).
#
# Extendido en Fase I.2: pantalla_localizar_texto (mismo módulo, misma
# categoría y mismo toggle/log) devuelve líneas y palabras con coordenadas
# ABSOLUTAS de pantalla — el "ver con coordenadas" que necesita un modelo
# sin visión para saber DÓNDE está algo, sin ejecutar ninguna acción. A
# diferencia de CURSOR_CONTROL (I.1), esta SÍ se expone al modelo (solo
# lectura, no mueve/clickea nada).

from herramientas_pantalla import PANTALLA_TOOL_REGISTRY, PANTALLA_TOOLS

TOOL_REGISTRY.update(PANTALLA_TOOL_REGISTRY)
TOOLS.extend(PANTALLA_TOOLS)

# ── Fase H.6 — Control de ventanas (listar + enfocar únicamente) ──────────────
#
# Nueva categoría SYSTEM_ACTION (ventana_enfocar): acción sobre el sistema
# operativo — cambia el foco entre ventanas ya abiertas — pero reversible y
# 100% local: ni destructiva (no cierra ni modifica nada → sin gate C.3) ni
# de exposición (nada sale de la máquina → sin toggle/log de H.4/H.5).
# ventanas_listar es SAFE_READONLY normal. ⚠ Cerrar ventanas o matar
# procesos quedó explícitamente fuera de H.6: si se agrega en el futuro es
# DESTRUCTIVE con gate C.3 obligatorio (aviso grande en herramientas_ventanas.py).

from herramientas_ventanas import VENTANAS_TOOL_REGISTRY, VENTANAS_TOOLS

TOOL_REGISTRY.update(VENTANAS_TOOL_REGISTRY)
TOOLS.extend(VENTANAS_TOOLS)

# ── Fase H.7 — Control de reproductor de música (SMTC, sin API de terceros) ───
#
# musica_controlar usa la categoría SYSTEM_ACTION (mismo criterio que
# ventana_enfocar de H.6): actúa sobre el sistema (play/pause/siguiente/
# anterior) pero es reversible y no destruye nada del usuario → sin gate
# C.3. musica_estado es SAFE_READONLY normal. Control vía System Media
# Transport Controls (Windows.Media.Control, familia pywinrt de H.5) —
# funciona con cualquier app que se integre con los controles multimedia
# de Windows (Spotify, VLC, navegadores, etc.) sin API keys ni código
# específico por app: ver docstring de herramientas_musica.py.

from herramientas_musica import MUSICA_TOOL_REGISTRY, MUSICA_TOOLS

TOOL_REGISTRY.update(MUSICA_TOOL_REGISTRY)
TOOLS.extend(MUSICA_TOOLS)

# ── Fase I.1 — Primitivas de control de cursor + freno de emergencia ─────────
#
# Nueva categoría CURSOR_CONTROL — MÁS sensible que SYSTEM_ACTION: no actúa
# sobre un objetivo acotado (una ventana, una sesión de medios) sino sobre
# CUALQUIER punto de la pantalla y CUALQUIER aplicación con foco (ver aviso
# grande en el docstring de herramientas_cursor.py). Gobernanza mínima antes
# de que cualquier fase futura las use de verdad: toggle fail-closed en
# config_cursor.json, log detallado (cursor_control.log) y, sobre todo, el
# FRENO DE EMERGENCIA — hooks WH_MOUSE_LL/WH_KEYBOARD_LL que detectan input
# físico real del usuario (sin bandera *_INJECTED) y abortan la secuencia
# en curso de inmediato.
#
# CURSOR_TOOLS está intencionalmente vacía: el modelo NO puede invocar estas
# primitivas todavía. Solo quedan en TOOL_REGISTRY para que I.2 (localización
# por OCR), I.3 (allowlist) y I.4 (gate de irreversibilidad con C.3) puedan
# construir sobre ellas.

from herramientas_cursor import CURSOR_TOOL_REGISTRY, CURSOR_TOOLS

TOOL_REGISTRY.update(CURSOR_TOOL_REGISTRY)
TOOLS.extend(CURSOR_TOOLS)

# ── Fase I.3 — Navegación de Brave con allowlist + verificación OCR ─────────
#
# navegador_abrir: categoría CURSOR_CONTROL (mismo criterio que I.1, no
# I.2 — es una acción real sobre un navegador de verdad, no una lectura
# pasiva). USA sin duplicar: herramientas_cursor.py (I.1, extendido acá
# con cursor_atajo_teclado para Ctrl+L/Enter), herramientas_pantalla.py
# (I.2, pantalla_localizar_texto para verificar la barra de direcciones
# real por OCR) y herramientas_ventanas.py (H.6, para identificar y
# enfocar la ventana nueva). Doble validación de dominio (allowlist en
# dominios_permitidos.json ANTES de escribir la URL + OCR DESPUÉS de
# navegar) y ventana en modo invitado (--guest --new-window: nunca toca
# el perfil/sesión real del usuario). NAVEGADOR_TOOLS vacía a propósito
# — se expone recién en I.4 (gate de irreversibilidad con C.3).

from herramientas_navegador import NAVEGADOR_TOOL_REGISTRY, NAVEGADOR_TOOLS

TOOL_REGISTRY.update(NAVEGADOR_TOOL_REGISTRY)
TOOLS.extend(NAVEGADOR_TOOLS)

# ── Fase I.4 — Orquestación de alto nivel + gate de irreversibilidad ─────────
#
# navegador_ejecutar_tarea: ÚNICA herramienta de toda la Fase I expuesta al
# modelo (TAREA_TOOLS deja de estar vacía) — orquesta I.3 (navegar) + I.2
# (localizar por texto) + I.1 (mover/click/escribir/scroll) en pasos de alto
# nivel. Categoría CURSOR_CONTROL: destructiva=False a nivel TOOL_REGISTRY
# (el gate de C.3 no aplica a la herramienta completa, sino a pasos
# INDIVIDUALES marcados irreversibles dentro de su propia ejecución — ver
# el docstring de herramientas_tarea.py para el diseño completo de esa
# integración con C.3 y su interacción con el freno de emergencia de I.1).

from herramientas_tarea import TAREA_TOOL_REGISTRY, TAREA_TOOLS

TOOL_REGISTRY.update(TAREA_TOOL_REGISTRY)
TOOLS.extend(TAREA_TOOLS)
