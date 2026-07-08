"""herramientas_cursor.py — Primitivas de control de cursor + freno de
emergencia (Fase I.1; extendido en I.3 con atajos de teclado).

Seis funciones, alcance ESTRICTO de estas fases:

  - cursor_mover              : mueve el cursor a coordenadas x/y absolutas
  - cursor_click              : click (izquierdo/derecho, simple/doble) en
                                la posición ACTUAL del cursor
  - cursor_escribir           : simula tecleo de texto en el foco actual
  - cursor_scroll             : scroll (arriba/abajo) en la posición actual
  - cursor_atajo_teclado      : (I.3) envía una combinación de teclas (p.ej.
                                ['ctrl','l'], ['enter']) al foco actual —
                                cursor_escribir solo tipea texto Unicode
                                literal y no puede expresar atajos/teclas de
                                control; esto completa el vocabulario que el
                                propio docstring de I.1 preveía que fases
                                futuras construirían encima, sin duplicar
                                nada: reusa el mismo SendInput, la misma
                                validación y el MISMO freno de emergencia.
  - cursor_ejecutar_secuencia : corre una lista de las acciones anteriores
                                bajo UN SOLO freno de emergencia continuo

FUERA DE ALCANCE (I.1, decisión cerrada): localizar elementos en pantalla
por OCR (I.2), allowlist de dominios/ventanas para navegación (I.3), y el
gate de irreversibilidad integrado con C.3 (I.4). Esas fases deciden qué
subset de estas primitivas exponer al modelo y con qué gobernanza extra.

⚠ CATEGORÍA NUEVA: CURSOR_CONTROL — más sensible que SYSTEM_ACTION ⚠
SYSTEM_ACTION (H.6 ventana_enfocar, H.7 musica_controlar) actúa sobre un
OBJETIVO ACOTADO y conocido de antemano (una ventana ya abierta, una sesión
de medios activa): el universo de efectos posibles es chico y reversible
por diseño de la propia API que se usa.
CURSOR_CONTROL es distinto en naturaleza, no solo en grado: mueve el mouse
y simula teclas EN CUALQUIER LUGAR de la pantalla, dentro de CUALQUIER
aplicación que tenga el foco en ese momento — Ascam no tiene forma de saber
de antemano qué hay debajo del cursor ni qué campo va a recibir el texto.
Un click o un texto tecleado pueden aterrizar sobre un botón "Eliminar",
un formulario de banca, o un chat real, sin que la API en sí misma acote
nada. Por eso esta fase NO expone estas primitivas al modelo todavía (ver
"Invocación" más abajo) y exige, como mínimo indispensable antes de que
cualquier fase futura las use de verdad:
  · toggle fail-closed en config_cursor.json (config ausente o rota =
    control de cursor desactivado por completo, igual que H.4/H.5),
  · log de auditoría detallado de cada acción individual
    (cursor_control.log, cubierto por el patrón *.log del .gitignore),
  · el FRENO DE EMERGENCIA (ver más abajo) activo durante TODA la duración
    de cualquier secuencia de acciones, no una sola vez al principio.
Lo que SIGUE faltando y es responsabilidad de fases posteriores: acotar
QUÉ puede tocar (I.2 localización por elemento en vez de coordenadas a
ciegas, I.3 allowlist), y el gate de confirmación para acciones
potencialmente irreversibles (I.4, integrado con el C.3 existente).
Hasta que eso exista, estas primitivas son deliberadamente de bajo nivel.

⚠ EL FRENO DE EMERGENCIA — la pieza de seguridad central de esta fase ⚠
Mecanismo: todo evento de mouse/teclado generado por SendInput (o
cualquier otra API de inyección de Windows) llega marcado por el sistema
operativo con una bandera de "sintético": LLMHF_INJECTED para mouse,
LLKHF_INJECTED para teclado. Un hook de bajo nivel a nivel de SISTEMA
(SetWindowsHookExW con WH_MOUSE_LL / WH_KEYBOARD_LL, instalado con
hMod=NULL y dwThreadId=0) recibe TODOS los eventos de entrada de la
sesión, vengan de donde vengan, antes de que lleguen a ninguna ventana.
Cualquier evento que llegue a ese hook SIN la bandera de inyectado es,
por construcción, entrada física real del usuario tocando el mouse o el
teclado — y dispara el abort inmediato de la secuencia en curso.
Detalles de implementación que importan:
  · El hook se instala en un hilo DEDICADO que corre su propio message
    loop (GetMessageW). Los hooks WH_*_LL de Windows se despachan a
    través de la cola de mensajes del hilo que los instaló: sin un hilo
    bombeando mensajes, el hook nunca se dispara.
  · El hook NUNCA bloquea ni consume el evento real del usuario: siempre
    llama CallNextHookEx para dejarlo pasar. El freno solo OBSERVA y
    marca un threading.Event; no interfiere con el uso normal de la PC.
  · Vive exactamente lo que dura la secuencia: se instala al entrar al
    context manager _FrenoEmergencia y se desinstala (UnhookWindowsHookEx)
    al salir, sea por éxito, error o abort. Nunca queda un hook huérfano.
  · Fail-closed real: si SetWindowsHookExW falla (permisos, límite de
    hooks del sistema, lo que sea) o el hilo no confirma la instalación
    dentro de _TIMEOUT_INSTALACION segundos, __enter__ lanza RuntimeError
    y _ejecutar_con_freno NO ejecuta ninguna acción — nunca se procede
    "a ciegas" sin la protección activa.
  · El freno se chequea ANTES de cada paso de una secuencia (para no
    arrancar el siguiente paso si ya hubo input físico) y, en el caso de
    cursor_escribir, TAMBIÉN entre cada carácter tecleado (un texto largo
    puede tardar; el abort corta a mitad de la palabra, no espera a que
    termine).

Invocación (decisión de alcance I.1): estas primitivas quedan registradas
en TOOL_REGISTRY (para que fases futuras y pruebas puedan invocarlas por
nombre vía ejecutar_herramienta), pero CURSOR_TOOLS —la lista de
definiciones JSON-schema que el modelo ve— queda VACÍA a propósito: el
modelo no debe poder llamarlas todavía, ni por iniciativa propia ni como
paso intermedio de otra tarea. I.2/I.3/I.4 decidirán qué subset exponer.

Implementación: API Win32 por ctypes, función SendInput (mismo criterio de
"cero dependencias nuevas" que el resto del proyecto — pywin32 no está
instalado). Movimiento absoluto vía MOUSEEVENTF_ABSOLUTE con coordenadas
normalizadas a 0-65535 sobre la pantalla virtual completa (MOUSEEVENTF_
VIRTUALDESK, mismo cálculo de límites que _limites_pantalla_virtual en
herramientas_pantalla.py para multi-monitor). Tecleo vía KEYEVENTF_UNICODE
por unidad UTF-16 (soporta cualquier carácter, incluyendo pares
subrogados/emoji, sin depender de códigos de tecla virtuales ni de la
distribución de teclado activa).

Manejo de errores: coordenadas fuera de la pantalla virtual, SendInput que
falla, o el freno de emergencia que no logra instalarse — nunca crashean
Ascam; siempre se traducen a {"error": "..."} y, ante cualquier duda sobre
si la protección está activa, la acción se RECHAZA sin ejecutar nada.

Formato del log (cursor_control.log):
  2026-07-07 01:00:00 | EJECUTADA | MOVER (500,300) | ok
  2026-07-07 01:00:01 | EJECUTADA | CLICK izquierdo simple | ok
  2026-07-07 01:00:02 | EJECUTADA | ESCRIBIR 'hola mundo' | ok
  2026-07-07 01:00:03 | ABORTADA_FRENO_EMERGENCIA | paso 2/4 | mouse físico detectado
  2026-07-07 01:00:04 | RECHAZADA (cursor deshabilitado) | MOVER (0,0) | -
"""

import ctypes
import json
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

# ── Configuración / rutas ───────────────────────────────────────────────────────

_RAIZ_PROYECTO = Path(__file__).resolve().parent
_CONFIG_PATH = _RAIZ_PROYECTO / "config_cursor.json"
_LOG_PATH = _RAIZ_PROYECTO / "cursor_control.log"

_FORMATO_FECHA = "%Y-%m-%d %H:%M:%S"

_TIMEOUT_INSTALACION_FRENO = 2.0  # segundos para confirmar el hook activo

_TIPOS_VALIDOS = ("mover", "click", "escribir", "scroll", "atajo")
_BOTONES_VALIDOS = ("izquierdo", "derecho")
_CLICS_VALIDOS = ("simple", "doble")
_DIRECCIONES_VALIDAS = ("arriba", "abajo")
_MAX_TEXTO = 5000
_MAX_SCROLL_CANTIDAD = 50
_MAX_CARACTERES_LOG = 200
_MAX_TECLAS_ATAJO = 5

# Nombres de tecla -> código de tecla virtual Win32 (VK_*). Letras y
# dígitos se resuelven aparte (ord() coincide con el VK en Win32).
_TECLAS_VK_NOMBRE = {
    "ctrl": 0x11, "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "enter": 0x0D, "return": 0x0D, "intro": 0x0D,
    "escape": 0x1B, "esc": 0x1B,
    "tab": 0x09,
    "backspace": 0x08,
    "delete": 0x2E, "supr": 0x2E, "del": 0x2E,
    "espacio": 0x20, "space": 0x20,
    "home": 0x24, "end": 0x23,
    "arriba": 0x26, "abajo": 0x28, "izquierda": 0x25, "derecha": 0x27,
}


def _vk_de_tecla(tecla: str):
    """Nombre de tecla -> código VK, o None si no se reconoce."""
    t = tecla.strip().lower()
    if t in _TECLAS_VK_NOMBRE:
        return _TECLAS_VK_NOMBRE[t]
    if len(t) == 1 and (t.isalpha() or t.isdigit()):
        return ord(t.upper())
    return None


def _cargar_config() -> tuple[dict | None, str | None]:
    """(config, None) o (None, motivo). Ausente/rota = fail-closed (deshabilitado)."""
    try:
        crudo = json.loads(Path(_CONFIG_PATH).read_text(encoding="utf-8"))
        habilitado = crudo["cursor_habilitado"]
        if not isinstance(habilitado, bool):
            raise ValueError("'cursor_habilitado' debe ser true o false")
    except FileNotFoundError:
        return None, (
            f"No existe la configuración de control de cursor "
            f"({_CONFIG_PATH.name}); el control de cursor queda desactivado."
        )
    except Exception as e:
        return None, (
            f"La configuración de cursor ({_CONFIG_PATH.name}) no se pudo "
            f"leer ({e}). Por seguridad el control de cursor queda "
            "desactivado hasta corregirla."
        )
    return {"cursor_habilitado": habilitado}, None


# ── Log de auditoría ───────────────────────────────────────────────────────────

def _registrar(estado: str, detalle: str, resultado: str) -> None:
    """Una línea por evento. Nunca lanza."""
    linea = f"{datetime.now().strftime(_FORMATO_FECHA)} | {estado} | {detalle} | {resultado}\n"
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(linea)
    except OSError:
        pass


def _detalle_accion(accion: dict) -> str:
    tipo = accion.get("tipo")
    if tipo == "mover":
        return f"MOVER ({accion.get('x')},{accion.get('y')})"
    if tipo == "click":
        return f"CLICK {accion.get('boton', 'izquierdo')} {accion.get('tipo_click', 'simple')}"
    if tipo == "escribir":
        plano = str(accion.get("texto", "")).replace("\n", "⏎")
        if len(plano) > _MAX_CARACTERES_LOG:
            plano = plano[:_MAX_CARACTERES_LOG] + " (recortado)"
        return f"ESCRIBIR '{plano}'"
    if tipo == "scroll":
        return f"SCROLL {accion.get('direccion', 'abajo')} x{accion.get('cantidad', 3)}"
    if tipo == "atajo":
        return f"ATAJO {'+'.join(str(t) for t in accion.get('teclas', []))}"
    return f"ACCION {tipo}"


def _registrar_resultado_accion(accion: dict, resultado: dict) -> None:
    detalle = _detalle_accion(accion)
    if "error" in resultado:
        _registrar("ERROR", detalle, resultado["error"])
    elif resultado.get("abortada_durante"):
        _registrar(
            "PARCIAL_ANTES_DE_ABORTAR", detalle,
            f"{resultado.get('caracteres_escritos')}/{resultado.get('caracteres_totales')} caracteres",
        )
    else:
        _registrar("EJECUTADA", detalle, "ok")


# ── API Win32 (ctypes) — SendInput ─────────────────────────────────────────────

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120

KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP = 0x0002

# SM_XVIRTUALSCREEN/SM_YVIRTUALSCREEN/SM_CXVIRTUALSCREEN/SM_CYVIRTUALSCREEN
_SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN = 76, 77
_SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN = 78, 79


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
_user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]


def _limites_pantalla_virtual() -> tuple[int, int, int, int]:
    """(x, y, ancho, alto) de la pantalla virtual en píxeles físicos."""
    return (
        _user32.GetSystemMetrics(_SM_XVIRTUALSCREEN),
        _user32.GetSystemMetrics(_SM_YVIRTUALSCREEN),
        _user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN),
        _user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN),
    )


def _normalizar_coordenada(valor: int, origen: int, tamano: int) -> int:
    """Píxel real → rango 0-65535 que espera MOUSEEVENTF_ABSOLUTE."""
    if tamano <= 1:
        return 0
    return int(round((valor - origen) * 65535 / (tamano - 1)))


def _enviar_mouse_input(dx: int, dy: int, datos: int, flags: int) -> int:
    inp = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx, dy, datos & 0xFFFFFFFF, flags, 0, 0))
    return _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _enviar_tecla_unicode(codigo_utf16: int, presionar: bool) -> int:
    flags = KEYEVENTF_UNICODE if presionar else (KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
    inp = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(0, codigo_utf16, flags, 0, 0))
    return _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _enviar_tecla_vk(vk: int, presionar: bool) -> int:
    """Tecla de CONTROL/VIRTUAL (no texto): wVk en vez de KEYEVENTF_UNICODE."""
    flags = 0 if presionar else KEYEVENTF_KEYUP
    inp = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, 0, flags, 0, 0))
    return _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# ── API Win32 (ctypes) — hooks de bajo nivel (freno de emergencia) ────────────

WH_MOUSE_LL = 14
WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_QUIT = 0x0012

LLMHF_INJECTED = 0x00000001
LLKHF_INJECTED = 0x00000010


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


_HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
_user32.CallNextHookEx.restype = ctypes.c_long
_user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD


class _FrenoEmergencia:
    """Context manager: mientras está activo, cualquier evento de mouse o
    teclado SIN la bandera *_INJECTED (= entrada física real del usuario)
    dispara self.abortado(). Fail-closed: si el hook no se instala, __enter__
    lanza RuntimeError y el llamador NO debe ejecutar ninguna acción.
    """

    def __init__(self):
        self._abortado = threading.Event()
        self._instalado = threading.Event()
        self._fallo_instalacion: str | None = None
        self._motivo_abort: str | None = None
        self._thread_id: int | None = None
        self._hilo: threading.Thread | None = None
        self._hook_mouse = None
        self._hook_teclado = None
        # Referencias vivas: si se recolecta el HOOKPROC, el callback nativo
        # apunta a memoria liberada -> crash del proceso al dispararse.
        self._cb_mouse = _HOOKPROC(self._proc_mouse)
        self._cb_teclado = _HOOKPROC(self._proc_teclado)

    def _proc_mouse(self, nCode, wParam, lParam):
        if nCode == HC_ACTION:
            datos = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if not (datos.flags & LLMHF_INJECTED):
                self._disparar("mouse físico detectado")
        return _user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _proc_teclado(self, nCode, wParam, lParam):
        if nCode == HC_ACTION:
            datos = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if not (datos.flags & LLKHF_INJECTED):
                self._disparar("teclado físico detectado")
        return _user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _disparar(self, motivo: str) -> None:
        if not self._abortado.is_set():
            self._motivo_abort = motivo
        self._abortado.set()

    def _bucle(self) -> None:
        self._thread_id = _kernel32.GetCurrentThreadId()
        self._hook_mouse = _user32.SetWindowsHookExW(WH_MOUSE_LL, self._cb_mouse, None, 0)
        self._hook_teclado = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._cb_teclado, None, 0)
        if not self._hook_mouse or not self._hook_teclado:
            # Uno de los dos hooks pudo instalarse aunque el otro fallara. Si
            # se retornara sin desinstalarlo quedaría un hook global de bajo
            # nivel VIVO pero sin este message loop bombeándolo — un leak: el
            # __enter__ va a lanzar RuntimeError (fail-closed) y __exit__ NO
            # corre cuando __enter__ falla, así que nadie más lo limpiaría.
            # Se captura get_last_error() ANTES de desinstalar (UnhookWindows-
            # HookEx pisa el último error) para no perder el código real.
            error = ctypes.get_last_error()
            if self._hook_mouse:
                _user32.UnhookWindowsHookEx(self._hook_mouse)
                self._hook_mouse = None
            if self._hook_teclado:
                _user32.UnhookWindowsHookEx(self._hook_teclado)
                self._hook_teclado = None
            self._fallo_instalacion = f"SetWindowsHookExW falló (error {error})"
            self._instalado.set()
            return
        self._instalado.set()
        msg = wintypes.MSG()
        while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        if self._hook_mouse:
            _user32.UnhookWindowsHookEx(self._hook_mouse)
        if self._hook_teclado:
            _user32.UnhookWindowsHookEx(self._hook_teclado)

    def __enter__(self) -> "_FrenoEmergencia":
        self._hilo = threading.Thread(target=self._bucle, daemon=True, name="freno-emergencia-cursor")
        self._hilo.start()
        if not self._instalado.wait(timeout=_TIMEOUT_INSTALACION_FRENO):
            raise RuntimeError("el freno de emergencia no respondió al instalarse (timeout)")
        if self._fallo_instalacion:
            raise RuntimeError(self._fallo_instalacion)
        return self

    def __exit__(self, *_exc) -> bool:
        if self._thread_id:
            _user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._hilo:
            self._hilo.join(timeout=_TIMEOUT_INSTALACION_FRENO)
        return False

    def abortado(self) -> bool:
        return self._abortado.is_set()

    def motivo(self) -> str | None:
        return self._motivo_abort


# ── Validación (todo-o-nada, antes de instalar el freno) ──────────────────────

def _validar_accion(accion) -> str | None:
    """None si es válida, o el motivo del rechazo."""
    if not isinstance(accion, dict):
        return "cada acción debe ser un objeto"
    tipo = accion.get("tipo")
    if tipo not in _TIPOS_VALIDOS:
        return f"tipo desconocido: '{tipo}' (usar {', '.join(_TIPOS_VALIDOS)})"

    if tipo == "mover":
        try:
            x, y = int(accion["x"]), int(accion["y"])
        except (KeyError, TypeError, ValueError):
            return "mover necesita 'x' e 'y' enteros"
        vx, vy, vancho, valto = _limites_pantalla_virtual()
        if not (vx <= x < vx + vancho and vy <= y < vy + valto):
            return (
                f"coordenadas ({x},{y}) fuera de la pantalla virtual "
                f"({vancho}x{valto} desde {vx},{vy})"
            )
    elif tipo == "click":
        if accion.get("boton", "izquierdo") not in _BOTONES_VALIDOS:
            return f"'boton' debe ser uno de: {', '.join(_BOTONES_VALIDOS)}"
        if accion.get("tipo_click", "simple") not in _CLICS_VALIDOS:
            return f"'tipo_click' debe ser uno de: {', '.join(_CLICS_VALIDOS)}"
    elif tipo == "escribir":
        texto = accion.get("texto")
        if not isinstance(texto, str) or not texto:
            return "escribir necesita 'texto' no vacío"
        if len(texto) > _MAX_TEXTO:
            return f"texto demasiado largo (máximo {_MAX_TEXTO} caracteres)"
    elif tipo == "scroll":
        if accion.get("direccion", "abajo") not in _DIRECCIONES_VALIDAS:
            return f"'direccion' debe ser una de: {', '.join(_DIRECCIONES_VALIDAS)}"
        try:
            cantidad = int(accion.get("cantidad", 3))
        except (TypeError, ValueError):
            return "'cantidad' debe ser un entero"
        if not (1 <= cantidad <= _MAX_SCROLL_CANTIDAD):
            return f"'cantidad' debe estar entre 1 y {_MAX_SCROLL_CANTIDAD}"
    elif tipo == "atajo":
        teclas = accion.get("teclas")
        if not isinstance(teclas, list) or not teclas or len(teclas) > _MAX_TECLAS_ATAJO:
            return f"'teclas' debe ser una lista de 1 a {_MAX_TECLAS_ATAJO} nombres de tecla"
        for t in teclas:
            if _vk_de_tecla(str(t)) is None:
                return f"tecla desconocida: '{t}'"
    return None


# ── Ejecución de una acción individual (sin gestión de freno) ─────────────────

def _mover_impl(x: int, y: int) -> dict:
    vx, vy, vancho, valto = _limites_pantalla_virtual()
    nx = _normalizar_coordenada(x, vx, vancho)
    ny = _normalizar_coordenada(y, vy, valto)
    enviado = _enviar_mouse_input(
        nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    )
    if enviado != 1:
        return {"error": f"SendInput rechazó el movimiento (error {ctypes.get_last_error()})."}
    time.sleep(0.02)
    punto = POINT()
    _user32.GetCursorPos(ctypes.byref(punto))
    return {
        "ok": True, "tipo": "mover",
        "x_pedido": x, "y_pedido": y,
        "x_final": punto.x, "y_final": punto.y,
    }


def _click_evento(boton: str, presionar: bool) -> int:
    flags = {
        ("izquierdo", True): MOUSEEVENTF_LEFTDOWN,
        ("izquierdo", False): MOUSEEVENTF_LEFTUP,
        ("derecho", True): MOUSEEVENTF_RIGHTDOWN,
        ("derecho", False): MOUSEEVENTF_RIGHTUP,
    }[(boton, presionar)]
    return _enviar_mouse_input(0, 0, 0, flags)


def _click_impl(boton: str, tipo_click: str) -> dict:
    ciclos = 2 if tipo_click == "doble" else 1
    for i in range(ciclos):
        if _click_evento(boton, True) != 1 or _click_evento(boton, False) != 1:
            return {"error": f"SendInput rechazó el click (error {ctypes.get_last_error()})."}
        if i < ciclos - 1:
            time.sleep(0.05)
    punto = POINT()
    _user32.GetCursorPos(ctypes.byref(punto))
    return {
        "ok": True, "tipo": "click",
        "boton": boton, "tipo_click": tipo_click,
        "x": punto.x, "y": punto.y,
    }


def _escribir_impl(texto: str, freno: _FrenoEmergencia | None) -> dict:
    unidades = texto.encode("utf-16-le")
    total = len(unidades) // 2
    escritas = 0
    for i in range(total):
        if freno is not None and freno.abortado():
            return {
                "ok": True, "tipo": "escribir",
                "caracteres_escritos": escritas, "caracteres_totales": total,
                "abortada_durante": True,
            }
        unidad = int.from_bytes(unidades[i * 2:i * 2 + 2], "little")
        if _enviar_tecla_unicode(unidad, True) != 1 or _enviar_tecla_unicode(unidad, False) != 1:
            return {"error": f"SendInput rechazó una tecla (error {ctypes.get_last_error()})."}
        escritas += 1
        time.sleep(0.01)
    return {"ok": True, "tipo": "escribir", "caracteres_escritos": escritas, "caracteres_totales": total}


def _scroll_impl(direccion: str, cantidad: int) -> dict:
    monto = WHEEL_DELTA * cantidad
    datos = monto if direccion == "arriba" else -monto
    if _enviar_mouse_input(0, 0, datos, MOUSEEVENTF_WHEEL) != 1:
        return {"error": f"SendInput rechazó el scroll (error {ctypes.get_last_error()})."}
    return {"ok": True, "tipo": "scroll", "direccion": direccion, "cantidad": cantidad}


def _atajo_impl(teclas: list) -> dict:
    """Envía una combinación de teclas: modificadores presionados en orden,
    tecla principal presionada+soltada, modificadores soltados en orden
    inverso. Atómico (no hay chequeo de freno a mitad — el chord dura pocos
    ms, igual que mover/click/scroll)."""
    vks = [_vk_de_tecla(str(t)) for t in teclas]
    if any(vk is None for vk in vks):
        return {"error": "una o más teclas del atajo son desconocidas"}

    presionadas = []
    try:
        for vk in vks:
            if _enviar_tecla_vk(vk, True) != 1:
                return {"error": f"SendInput rechazó una tecla del atajo (error {ctypes.get_last_error()})."}
            presionadas.append(vk)
            time.sleep(0.015)
        time.sleep(0.02)
    finally:
        for vk in reversed(presionadas):
            _enviar_tecla_vk(vk, False)
            time.sleep(0.015)
    return {"ok": True, "tipo": "atajo", "teclas": list(teclas)}


def _ejecutar_una(accion: dict, freno: _FrenoEmergencia) -> dict:
    tipo = accion["tipo"]
    try:
        if tipo == "mover":
            return _mover_impl(int(accion["x"]), int(accion["y"]))
        if tipo == "click":
            return _click_impl(accion.get("boton", "izquierdo"), accion.get("tipo_click", "simple"))
        if tipo == "escribir":
            return _escribir_impl(str(accion["texto"]), freno)
        if tipo == "scroll":
            return _scroll_impl(accion.get("direccion", "abajo"), int(accion.get("cantidad", 3)))
        if tipo == "atajo":
            return _atajo_impl(accion["teclas"])
        return {"error": f"tipo de acción desconocido: '{tipo}'"}
    except Exception as e:
        return {"error": f"falló la acción '{tipo}': {e}"}


# ── Orquestador: freno instalado UNA vez para toda la secuencia ───────────────

def _ejecutar_con_freno(acciones: list) -> dict:
    config, motivo = _cargar_config()
    if config is None:
        _registrar("RECHAZADA (config ausente o rota)", f"{len(acciones)} acción(es)", "-")
        return {"error": motivo}
    if not config["cursor_habilitado"]:
        _registrar("RECHAZADA (cursor deshabilitado)", f"{len(acciones)} acción(es)", "-")
        return {"error": (
            "El control de cursor está deshabilitado en config_cursor.json. "
            "Para habilitarlo, poné \"cursor_habilitado\": true en ese archivo."
        )}

    # Todo-o-nada: se valida CADA acción antes de tocar nada.
    for i, accion in enumerate(acciones):
        error = _validar_accion(accion)
        if error:
            _registrar("RECHAZADA (acción inválida)", f"paso {i + 1}/{len(acciones)}: {error}", "-")
            return {"error": f"Acción #{i + 1} inválida: {error}"}

    try:
        with _FrenoEmergencia() as freno:
            resultados = []
            for i, accion in enumerate(acciones):
                if freno.abortado():
                    _registrar(
                        "ABORTADA_FRENO_EMERGENCIA",
                        f"paso {i + 1}/{len(acciones)} (antes de ejecutar)", freno.motivo(),
                    )
                    return {
                        "ok": False, "abortada": True, "motivo_aborto": freno.motivo(),
                        "pasos_completados": i, "total_pasos": len(acciones), "resultados": resultados,
                    }

                resultado = _ejecutar_una(accion, freno)
                resultados.append(resultado)
                _registrar_resultado_accion(accion, resultado)

                if resultado.get("abortada_durante") or freno.abortado():
                    _registrar(
                        "ABORTADA_FRENO_EMERGENCIA",
                        f"paso {i + 1}/{len(acciones)} (durante la ejecución)", freno.motivo(),
                    )
                    return {
                        "ok": False, "abortada": True, "motivo_aborto": freno.motivo(),
                        "pasos_completados": i, "total_pasos": len(acciones), "resultados": resultados,
                    }
    except RuntimeError as e:
        _registrar("RECHAZADA (freno no instalado)", f"{len(acciones)} acción(es)", str(e))
        return {"error": (
            f"No se pudo activar el freno de emergencia — por seguridad, "
            f"ninguna acción se ejecutó: {e}"
        )}

    return {"ok": True, "pasos_completados": len(acciones), "total_pasos": len(acciones), "resultados": resultados}


def _una_accion(accion: dict) -> dict:
    """Ejecuta una única acción bajo el freno y aplana el resultado."""
    lote = _ejecutar_con_freno([accion])
    if "error" in lote:
        return lote
    if lote.get("abortada"):
        return {"ok": False, "abortada": True, "motivo_aborto": lote["motivo_aborto"]}
    return lote["resultados"][0]


# ── Herramientas ───────────────────────────────────────────────────────────────

def cursor_mover(x: int, y: int) -> dict:
    """Mueve el cursor a coordenadas x/y absolutas de la pantalla virtual."""
    return _una_accion({"tipo": "mover", "x": x, "y": y})


def cursor_click(boton: str = "izquierdo", tipo: str = "simple") -> dict:
    """Click (izquierdo/derecho, simple/doble) en la posición actual del cursor."""
    return _una_accion({"tipo": "click", "boton": str(boton).strip().lower(), "tipo_click": str(tipo).strip().lower()})


def cursor_escribir(texto: str) -> dict:
    """Simula tecleo de `texto` en el foco actual (soporta Unicode completo)."""
    return _una_accion({"tipo": "escribir", "texto": str(texto)})


def cursor_scroll(direccion: str = "abajo", cantidad: int = 3) -> dict:
    """Scroll arriba/abajo en la posición actual del cursor."""
    return _una_accion({
        "tipo": "scroll",
        "direccion": str(direccion).strip().lower(),
        "cantidad": cantidad,
    })


def cursor_atajo_teclado(teclas: list) -> dict:
    """Envía una combinación de teclas (p.ej. ['ctrl','l'], ['enter']) al
    foco actual. Para atajos/teclas de control — texto literal es
    cursor_escribir."""
    return _una_accion({"tipo": "atajo", "teclas": list(teclas)})


def cursor_ejecutar_secuencia(acciones: list) -> dict:
    """Ejecuta una lista de acciones (mover/click/escribir/scroll/atajo)
    bajo UN solo freno de emergencia continuo durante toda la secuencia."""
    if not isinstance(acciones, list) or not acciones:
        return {"error": "'acciones' debe ser una lista no vacía de acciones."}
    return _ejecutar_con_freno(acciones)


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# categoria="CURSOR_CONTROL" — nueva variante, más sensible que SYSTEM_ACTION
# (ver docstring del módulo): actúa sobre CUALQUIER punto de la pantalla y
# CUALQUIER aplicación con foco, sin acotar el objetivo. destructiva=False
# por ahora (I.4 decidirá el gate de irreversibilidad con C.3); la
# contención real de esta fase es el toggle fail-closed + freno de
# emergencia + log, no el decorador de confirmación.

CURSOR_TOOL_REGISTRY: dict = {
    "cursor_mover": {
        "fn": cursor_mover,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
    "cursor_click": {
        "fn": cursor_click,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
    "cursor_escribir": {
        "fn": cursor_escribir,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
    "cursor_scroll": {
        "fn": cursor_scroll,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
    "cursor_atajo_teclado": {
        "fn": cursor_atajo_teclado,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
    "cursor_ejecutar_secuencia": {
        "fn": cursor_ejecutar_secuencia,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
}

# I.1: intencionalmente VACÍA. El modelo no debe poder invocar estas
# primitivas todavía (ver "Invocación" en el docstring del módulo) — recién
# se completa en fases futuras (I.2/I.3/I.4) cuando exista el resto de la
# gobernanza (localización por elemento, allowlist, gate de irreversibilidad).
CURSOR_TOOLS: list = []
