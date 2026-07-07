"""herramientas_ventanas.py — Control de ventanas de Windows (Fase H.6).

Dos herramientas, alcance ESTRICTO de esta fase:

  - ventanas_listar : lista las ventanas abiertas (título, proceso, id)
  - ventana_enfocar : cambia el foco a una ventana existente (alt-tab
                      programático) — por título parcial, por nombre de
                      proceso, o por id exacto de un listado previo

FUERA DE ALCANCE (H.6, decisión cerrada): mover, redimensionar, minimizar,
maximizar y cerrar ventanas. Lo único que hace ventana_enfocar es traer al
frente una ventana YA abierta (restaurándola si estaba minimizada, único
cambio de estado necesario para poder darle foco).

⚠ AVISO PARA QUIEN EXTIENDA ESTE MÓDULO EN EL FUTURO ⚠
Si en una fase posterior se agrega CERRAR ventanas, matar procesos o
cualquier acción que destruya estado del usuario (WM_CLOSE,
TerminateProcess, EndTask, etc.), esa función DEBE pasar por el gate de
confirmación de C.3 igual que cualquier acción destructiva:
destructiva=True en el registro + decorador de confirmación (ver
requiere_confirmacion en herramientas.py y su copia sincronizada en
herramientas_obsidian.py) + descripcion_humana real para el diálogo.
Cerrar una ventana puede descartar trabajo sin guardar: es DESTRUCTIVE,
no SYSTEM_ACTION. No lo pases por alto.

Categoría (nueva variante, documentada en herramientas.py):
  · ventanas_listar  → SAFE_READONLY (solo lee, no cambia nada).
  · ventana_enfocar  → SYSTEM_ACTION: actúa sobre el sistema operativo
    (cambia qué ventana tiene el foco) pero NO es destructiva (no cierra
    ni modifica nada, todo es reversible con un alt-tab del usuario) ni
    de exposición (nada sale de la máquina, no captura contenido).
    Por eso no pasa por el gate C.3 ni necesita toggle/log de H.4/H.5.

Implementación: API Win32 por ctypes (mismo criterio que el portapapeles
de H.1: cero dependencias nuevas; pywin32 no está instalado).
  · Enumeración: EnumWindows filtrando lo que un usuario NO ve como
    "ventana": invisibles, sin título, tool windows (WS_EX_TOOLWINDOW),
    ventanas "cloaked" de DWM (fantasmas de apps UWP suspendidas) y el
    "Program Manager" del escritorio.
  · Proceso: GetWindowThreadProcessId → OpenProcess(QUERY_LIMITED) →
    QueryFullProcessImageNameW (funciona sin privilegios de admin para
    procesos del propio usuario; para procesos elevados devuelve "?").
  · Foco: Windows bloquea SetForegroundWindow a procesos en segundo
    plano (anti focus-stealing). Secuencia usada: restaurar si está
    minimizada (SW_RESTORE) → pulso de tecla ALT sintético (desbloquea
    SetForegroundWindow, truco estándar) → SetForegroundWindow →
    verificar con GetForegroundWindow → si no quedó, fallback
    SwitchToThisWindow (el alt-tab programático clásico) y re-verificar.
    Si aun así el foco no cambió, se informa como error honesto.

El id de ventana es el HWND: estable mientras la ventana exista, pero se
invalida al cerrarla — por eso ventana_enfocar por id re-enumera y avisa
"volvé a listar" si ya no está.
"""

import ctypes
import time
from ctypes import wintypes
from pathlib import Path

# ── API Win32 (ctypes) ─────────────────────────────────────────────────────────

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    _dwmapi = ctypes.WinDLL("dwmapi")
except OSError:
    _dwmapi = None

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
]

_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_DWMWA_CLOAKED = 14
_SW_RESTORE = 9
_VK_MENU = 0x12          # tecla ALT
_KEYEVENTF_KEYUP = 0x02
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# Ventanas que existen siempre pero el usuario no percibe como abiertas.
_TITULOS_IGNORADOS = {"program manager"}


def _nombre_proceso(hwnd: int) -> str:
    """Nombre del ejecutable dueño de la ventana ('chrome.exe') o '?'."""
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return "?"
    proceso = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not proceso:
        return "?"  # típico: proceso elevado y Ascam sin admin
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        tamano = wintypes.DWORD(1024)
        if _kernel32.QueryFullProcessImageNameW(proceso, 0, buffer, ctypes.byref(tamano)):
            return Path(buffer.value).name
        return "?"
    finally:
        _kernel32.CloseHandle(proceso)


def _esta_cloaked(hwnd: int) -> bool:
    """True para ventanas fantasma de DWM (apps UWP suspendidas)."""
    if _dwmapi is None:
        return False
    valor = wintypes.DWORD(0)
    resultado = _dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd), _DWMWA_CLOAKED,
        ctypes.byref(valor), ctypes.sizeof(valor),
    )
    return resultado == 0 and valor.value != 0


def _ventanas_abiertas() -> list[dict]:
    """Ventanas top-level reales, en orden Z (la del frente primero)."""
    encontradas: list[dict] = []

    @_WNDENUMPROC
    def _callback(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            largo = _user32.GetWindowTextLengthW(hwnd)
            if largo == 0:
                return True
            if _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
                return True
            if _esta_cloaked(hwnd):
                return True
            buffer = ctypes.create_unicode_buffer(largo + 1)
            _user32.GetWindowTextW(hwnd, buffer, largo + 1)
            titulo = buffer.value
            proceso = _nombre_proceso(hwnd)
            if titulo.strip().lower() in _TITULOS_IGNORADOS and proceso.lower() == "explorer.exe":
                return True
            encontradas.append({
                "id": int(hwnd) if hwnd else 0,
                "titulo": titulo,
                "proceso": proceso,
                "minimizada": bool(_user32.IsIconic(hwnd)),
            })
        except Exception:
            pass  # una ventana rara no debe abortar la enumeración
        return True

    _user32.EnumWindows(_callback, 0)
    return encontradas


def _dar_foco(hwnd: int) -> tuple[bool, bool]:
    """(quedó_en_foco, fue_restaurada). Nunca lanza."""
    restaurada = False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
        restaurada = True
        time.sleep(0.15)

    # Pulso ALT sintético: Windows le niega SetForegroundWindow a procesos
    # en segundo plano (anti focus-stealing); un evento de teclado propio
    # nos vuelve "el proceso con input" y desbloquea la llamada.
    _user32.keybd_event(_VK_MENU, 0, 0, 0)
    _user32.keybd_event(_VK_MENU, 0, _KEYEVENTF_KEYUP, 0)
    _user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    if int(_user32.GetForegroundWindow() or 0) == hwnd:
        return True, restaurada

    # Fallback: el alt-tab programático clásico.
    _user32.SwitchToThisWindow(hwnd, True)
    time.sleep(0.15)
    return int(_user32.GetForegroundWindow() or 0) == hwnd, restaurada


def _normalizar_proceso(nombre: str) -> str:
    """'Chrome' / 'chrome.exe' / ' CHROME.EXE ' → 'chrome.exe'."""
    limpio = nombre.strip().lower()
    if limpio and not limpio.endswith(".exe"):
        limpio += ".exe"
    return limpio


# ── Herramientas ───────────────────────────────────────────────────────────────

def ventanas_listar() -> dict:
    """Lista las ventanas abiertas visibles, la del frente primero."""
    try:
        ventanas = _ventanas_abiertas()
    except Exception as e:
        return {"error": f"No se pudieron enumerar las ventanas: {e}"}
    return {"total": len(ventanas), "ventanas": ventanas}


def ventana_enfocar(titulo: str = "", proceso: str = "", id_ventana: int = 0) -> dict:
    """Trae al frente una ventana abierta (por título, proceso o id)."""
    titulo = str(titulo).strip()
    proceso_norm = _normalizar_proceso(str(proceso)) if str(proceso).strip() else ""
    try:
        id_ventana = int(id_ventana or 0)
    except (TypeError, ValueError):
        id_ventana = 0

    if not titulo and not proceso_norm and not id_ventana:
        return {"error": (
            "Indicá qué ventana enfocar: por titulo (parcial), por proceso "
            "(p.ej. 'chrome.exe') o por id de un listado previo."
        )}

    try:
        ventanas = _ventanas_abiertas()
    except Exception as e:
        return {"error": f"No se pudieron enumerar las ventanas: {e}"}

    if id_ventana:
        candidatas = [v for v in ventanas if v["id"] == id_ventana]
        if not candidatas:
            return {"error": (
                f"No existe ninguna ventana abierta con id {id_ventana} "
                "(quizás se cerró). Volvé a listar con ventanas_listar."
            )}
    else:
        candidatas = [
            v for v in ventanas
            if (not titulo or titulo.casefold() in v["titulo"].casefold())
            and (not proceso_norm or v["proceso"].lower() == proceso_norm)
        ]
        if not candidatas:
            criterio = " y ".join(filtro for filtro in (
                f"título que contenga '{titulo}'" if titulo else "",
                f"proceso '{proceso_norm}'" if proceso_norm else "",
            ) if filtro)
            return {"error": (
                f"No hay ninguna ventana abierta con {criterio}. "
                "Usá ventanas_listar para ver las disponibles."
            )}

    if len(candidatas) > 1:
        return {
            "error": (
                f"Hay {len(candidatas)} ventanas que coinciden — no voy a "
                "adivinar cuál. Precisá con el id exacto (parámetro "
                "id_ventana) o con un título más específico."
            ),
            "coincidencias": candidatas[:15],
        }

    objetivo = candidatas[0]
    try:
        enfocada, restaurada = _dar_foco(objetivo["id"])
    except Exception as e:
        return {"error": f"No se pudo enfocar '{objetivo['titulo']}': {e}"}

    if not enfocada:
        return {"error": (
            f"Windows no permitió darle el foco a '{objetivo['titulo']}' "
            f"({objetivo['proceso']}). Puede estar bloqueada por una app "
            "elevada o un diálogo modal; probá con alt-tab manual."
        )}

    resultado = {"ok": True, **objetivo, "minimizada": False}
    if restaurada:
        resultado["restaurada"] = True
    return resultado


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# ventanas_listar: SAFE_READONLY (sin campo categoria, como el resto).
# ventana_enfocar: categoria="SYSTEM_ACTION" — nueva variante: actúa sobre
# el SO (foco) pero es reversible y local; ni C.3 ni toggle/log de H.4/H.5.
# ⚠ Si algún día se agrega cerrar/matar: destructiva=True + gate C.3 (ver
# aviso grande en el docstring del módulo).

VENTANAS_TOOL_REGISTRY: dict = {
    "ventanas_listar": {
        "fn": ventanas_listar,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "ventana_enfocar": {
        "fn": ventana_enfocar,
        "destructiva": False,
        "categoria": "SYSTEM_ACTION",
        "descripcion_humana": lambda _: "",
    },
}

# ── Definiciones JSON-schema para ollama.chat(tools=[...]) ────────────────────

VENTANAS_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "ventanas_listar",
            "description": (
                "Lista las ventanas abiertas en Windows (título, proceso, id, "
                "si está minimizada), la que está al frente primero. Úsala "
                "cuando el usuario pregunte qué tiene abierto, o antes de "
                "ventana_enfocar si no sabés el título exacto."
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
            "name": "ventana_enfocar",
            "description": (
                "Cambia el foco a una ventana YA abierta (como alt-tab). "
                "Identificala por título parcial (case-insensitive), por "
                "proceso ('chrome.exe') o por el id de ventanas_listar. "
                "Si hay varias coincidencias devuelve la lista y NO enfoca "
                "ninguna: mostrale las opciones al usuario y pedí precisión. "
                "No cierra, mueve ni redimensiona nada."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "titulo": {
                        "type": "string",
                        "description": "Fragmento del título de la ventana (case-insensitive).",
                    },
                    "proceso": {
                        "type": "string",
                        "description": "Nombre del ejecutable, con o sin .exe (p.ej. 'notepad').",
                    },
                    "id_ventana": {
                        "type": "integer",
                        "description": "Id exacto devuelto por ventanas_listar (para desambiguar).",
                    },
                },
                "required": [],
            },
        },
    },
]
