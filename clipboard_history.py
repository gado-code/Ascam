"""clipboard_history.py — Historial de portapapeles con captura MANUAL (Fase H.1).

Tres herramientas NO destructivas (leen el portapapeles y una tabla local;
nunca modifican el portapapeles ni borran nada que el usuario vea):

  - portapapeles_capturar  : guarda AHORA el texto que haya en el portapapeles
  - portapapeles_historial : lista las últimas capturas (con filtro opcional)
  - portapapeles_ver       : contenido completo de una captura por su ID

Sigue el mismo patrón que herramientas_obsidian.py: funciones que RETORNAN
un dict, schemas en CLIPBOARD_TOOLS, registro en CLIPBOARD_TOOL_REGISTRY,
y herramientas.py fusiona ambos en TOOLS / TOOL_REGISTRY.

Decisiones de diseño (Fase H.1, cerradas):

  · Captura MANUAL únicamente. No hay polling, hilos ni vigilancia del
    portapapeles: solo se lee cuando el usuario lo pide en el chat.

  · Privacidad primero: antes de guardar se comprueba, con el portapapeles
    ABIERTO (para que nada cambie entre comprobar y leer), si el contenido
    está marcado con un formato de exclusión que usan los gestores de
    contraseñas (Bitwarden, 1Password, KeePass…). Si el formato está
    presente, O si su registro falla por cualquier motivo, NO se guarda
    nada: siempre se falla hacia el lado seguro.

  · Solo texto (CF_UNICODETEXT). Imágenes, archivos o portapapeles vacío
    → no se guarda y se explica por qué.

  · Retención: máximo MAX_ENTRADAS o MAX_DIAS, lo que ocurra primero.
    La purga corre en cada captura; no hace falta ningún proceso aparte.

  · Acceso Win32 por ctypes (stdlib) en lugar de pywin32: cero dependencias
    nuevas y sin atarse a la disponibilidad de builds de pywin32 para la
    versión de Python instalada. Son 6 llamadas de API, todas documentadas.

  · Los datos viven en memoria.db (misma base que sesiones/mensajes), que
    ya está en .gitignore — crítico: el repo es público y el portapapeles
    puede contener cualquier cosa. Las marcas de tiempo se guardan en hora
    LOCAL con formato ISO (a diferencia de mensajes.enviado, que usa
    CURRENT_TIMESTAMP en UTC) porque la pregunta típica es "¿qué copié
    esta mañana?" y el formato ordena bien lexicográficamente.

DB_PATH es una variable de módulo (no argumento de las funciones), igual
que VAULT_PATH en herramientas_obsidian.py: los tests la sobrescriben con
una base temporal sin tocar la real, y el modelo no puede redirigirla.
"""

import ctypes
import os
import sqlite3
import time
from ctypes import wintypes
from datetime import datetime, timedelta

# ── Configuración ──────────────────────────────────────────────────────────────

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memoria.db")

MAX_ENTRADAS = 500   # se conservan como mucho las 500 capturas más recientes…
MAX_DIAS = 30        # …y nunca nada con más de 30 días, lo que ocurra primero

# Tope de tamaño por captura: un portapapeles puede traer megabytes (un CSV
# entero, un log). Se guarda el inicio y se marca como truncado.
_MAX_CARACTERES = 100_000

# Vista previa en los listados; el contenido completo se pide con portapapeles_ver.
_PREVIEW_CHARS = 200

CF_UNICODETEXT = 13

# Formatos-marcador con los que las apps piden que su contenido NO se guarde.
# El primero es el estándar documentado por Microsoft (lo usan Bitwarden,
# 1Password, el propio historial Win+V lo respeta); el segundo es la
# convención anterior que aún usan KeePass y otros. Comprobar ambos solo
# puede hacer que guardemos MENOS, nunca más: dirección segura.
_FORMATOS_EXCLUSION = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "Clipboard Viewer Ignore",
)

# ── API Win32 (ctypes) ─────────────────────────────────────────────────────────

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
_user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterClipboardFormatW.restype = wintypes.UINT
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL


def _abrir_portapapeles(intentos: int = 5, espera: float = 0.15) -> bool:
    """OpenClipboard con reintentos.

    El portapapeles es un recurso global exclusivo: si otra app lo tiene
    abierto en este instante (algo copiando, un gestor de portapapeles),
    OpenClipboard falla. Suele liberarse en milisegundos, así que se
    reintenta unas veces antes de rendirse — nunca se lanza excepción.
    """
    for i in range(intentos):
        if _user32.OpenClipboard(None):
            return True
        if i < intentos - 1:
            time.sleep(espera)
    return False


def _leer_texto_portapapeles() -> tuple[str | None, str | None]:
    """Lee el texto del portapapeles aplicando las reglas de privacidad.

    Devuelve (texto, None) si hay texto guardable, o (None, motivo) si no.
    Todas las comprobaciones ocurren dentro de una sola sesión
    OpenClipboard/CloseClipboard: entre "¿está excluido?" y "dame el texto"
    ninguna otra app puede cambiar el contenido.
    """
    if not _abrir_portapapeles():
        return None, (
            "El portapapeles está bloqueado por otro proceso en este momento. "
            "No se guardó nada; probá de nuevo en unos segundos."
        )
    try:
        # 1. Exclusión por privacidad — si el registro del formato falla
        #    (devuelve 0) no podemos saber si el contenido es sensible,
        #    así que se trata como si lo fuera: no se guarda.
        for nombre_formato in _FORMATOS_EXCLUSION:
            fmt = _user32.RegisterClipboardFormatW(nombre_formato)
            if fmt == 0:
                return None, (
                    "No se pudo verificar si el contenido del portapapeles está "
                    "marcado como sensible; por seguridad no se guardó nada."
                )
            if _user32.IsClipboardFormatAvailable(fmt):
                return None, (
                    "El contenido actual del portapapeles está marcado como "
                    "excluido de monitoreo (típico de gestores de contraseñas). "
                    "Por privacidad NO se guardó."
                )

        # 2. Solo texto.
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None, (
                "El portapapeles no contiene texto (puede estar vacío o tener "
                "una imagen/archivo). Solo se captura texto; no se guardó nada."
            )

        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None, "No se pudo leer el texto del portapapeles; no se guardó nada."

        puntero = _kernel32.GlobalLock(handle)
        if not puntero:
            return None, "No se pudo acceder a la memoria del portapapeles; no se guardó nada."
        try:
            # CF_UNICODETEXT garantiza terminación en NUL; wstring_at lee hasta ahí.
            texto = ctypes.wstring_at(puntero)
        finally:
            _kernel32.GlobalUnlock(handle)

        if not texto.strip():
            return None, "El portapapeles solo contiene espacios en blanco; no se guardó nada."
        return texto, None
    except Exception as e:
        # Cualquier fallo inesperado en la lectura → lado seguro: no guardar.
        return None, f"Fallo leyendo el portapapeles ({e}); por seguridad no se guardó nada."
    finally:
        _user32.CloseClipboard()


# ── Base de datos ──────────────────────────────────────────────────────────────

def _conexion() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS clipboard_entries (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            contenido TEXT    NOT NULL,
            capturado TEXT    NOT NULL
        )
    """)
    return con


def _purgar(con: sqlite3.Connection) -> None:
    """Aplica la retención: nada de más de MAX_DIAS ni más de MAX_ENTRADAS."""
    limite_fecha = (datetime.now() - timedelta(days=MAX_DIAS)).strftime("%Y-%m-%d %H:%M:%S")
    con.execute("DELETE FROM clipboard_entries WHERE capturado < ?", (limite_fecha,))
    con.execute("""
        DELETE FROM clipboard_entries WHERE id NOT IN (
            SELECT id FROM clipboard_entries ORDER BY id DESC LIMIT ?
        )
    """, (MAX_ENTRADAS,))


# ── Herramientas ───────────────────────────────────────────────────────────────

def portapapeles_capturar() -> dict:
    """Guarda el texto actual del portapapeles en el historial local."""
    texto, motivo = _leer_texto_portapapeles()
    if texto is None:
        return {"guardado": False, "motivo": motivo}

    truncado = len(texto) > _MAX_CARACTERES
    if truncado:
        texto = texto[:_MAX_CARACTERES]

    try:
        with _conexion() as con:
            # Si es idéntico a la última captura no se duplica: capturar dos
            # veces seguidas lo mismo es un gesto repetido, no dos entradas.
            ultima = con.execute(
                "SELECT id, contenido FROM clipboard_entries ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if ultima and ultima[1] == texto:
                return {
                    "guardado": False,
                    "motivo": f"Este texto ya es la última captura del historial (entrada #{ultima[0]}).",
                    "duplicado": True,
                }

            cur = con.execute(
                "INSERT INTO clipboard_entries (contenido, capturado) VALUES (?, ?)",
                (texto, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            _purgar(con)
            total = con.execute("SELECT COUNT(*) FROM clipboard_entries").fetchone()[0]

        return {
            "guardado": True,
            "id": cur.lastrowid,
            "vista_previa": texto[:_PREVIEW_CHARS],
            "longitud": len(texto),
            "truncado": truncado,
            "total_entradas": total,
        }
    except Exception as e:
        return {"error": f"No se pudo guardar en el historial: {e}"}


def portapapeles_historial(limite: int = 10, buscar: str = "") -> dict:
    """Lista las capturas más recientes, opcionalmente filtradas por texto."""
    try:
        limite = max(1, min(int(limite), 50))
    except (TypeError, ValueError):
        limite = 10

    try:
        with _conexion() as con:
            if buscar:
                # ESCAPE para que % y _ del término se busquen literalmente.
                patron = "%" + str(buscar).replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
                filas = con.execute(
                    "SELECT id, contenido, capturado FROM clipboard_entries "
                    "WHERE contenido LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?",
                    (patron, limite),
                ).fetchall()
            else:
                filas = con.execute(
                    "SELECT id, contenido, capturado FROM clipboard_entries "
                    "ORDER BY id DESC LIMIT ?",
                    (limite,),
                ).fetchall()
            total = con.execute("SELECT COUNT(*) FROM clipboard_entries").fetchone()[0]

        return {
            "total_en_historial": total,
            "mostradas": len(filas),
            "buscar": buscar or None,
            "entradas": [
                {
                    "id": fila[0],
                    "capturado": fila[2],
                    "contenido": fila[1][:_PREVIEW_CHARS],
                    "longitud": len(fila[1]),
                    "recortado_en_listado": len(fila[1]) > _PREVIEW_CHARS,
                }
                for fila in filas
            ],
        }
    except Exception as e:
        return {"error": f"No se pudo leer el historial: {e}"}


def portapapeles_ver(id_entrada: int) -> dict:
    """Contenido completo de una entrada del historial dado su ID."""
    try:
        with _conexion() as con:
            fila = con.execute(
                "SELECT id, contenido, capturado FROM clipboard_entries WHERE id = ?",
                (id_entrada,),
            ).fetchone()
        if fila is None:
            return {"error": f"No existe la entrada #{id_entrada} en el historial."}
        return {"id": fila[0], "capturado": fila[2], "contenido": fila[1]}
    except Exception as e:
        return {"error": f"No se pudo leer el historial: {e}"}


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# Las tres son SAFE_READONLY de cara al gate de C.3 (destructiva=False):
# leen el portapapeles y una tabla propia; no borran ni modifican nada que
# el usuario vea, así que NO pasan por el diálogo de confirmación.

CLIPBOARD_TOOL_REGISTRY: dict = {
    "portapapeles_capturar": {
        "fn": portapapeles_capturar,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "portapapeles_historial": {
        "fn": portapapeles_historial,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "portapapeles_ver": {
        "fn": portapapeles_ver,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
}

# ── Definiciones JSON-schema para ollama.chat(tools=[...]) ────────────────────

CLIPBOARD_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "portapapeles_capturar",
            "description": (
                "Guarda AHORA en el historial local el texto que el usuario tiene "
                "copiado en el portapapeles de Windows. Úsala cuando el usuario diga "
                "'guardá esto que copié', 'capturá el portapapeles' o similar. "
                "Solo guarda texto; el contenido marcado como sensible por gestores "
                "de contraseñas se rechaza automáticamente."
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
            "name": "portapapeles_historial",
            "description": (
                "Lista las capturas guardadas del portapapeles, de más reciente a "
                "más antigua, con vista previa de cada una. Úsala cuando el usuario "
                "pregunte qué copió antes o busque algo que había copiado. "
                "Acepta un texto de búsqueda para filtrar."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limite": {
                        "type": "integer",
                        "description": "Cuántas entradas devolver (1-50). Por defecto 10.",
                    },
                    "buscar": {
                        "type": "string",
                        "description": (
                            "Texto a buscar dentro de las capturas. "
                            "Vacío = listar todas las recientes."
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "portapapeles_ver",
            "description": (
                "Devuelve el contenido COMPLETO de una captura del portapapeles dado "
                "su ID numérico. Úsala cuando el usuario quiera recuperar el texto "
                "entero de algo que copió; obtené el ID con portapapeles_historial."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "id_entrada": {
                        "type": "integer",
                        "description": "ID numérico de la entrada (de portapapeles_historial).",
                    }
                },
                "required": ["id_entrada"],
            },
        },
    },
]
