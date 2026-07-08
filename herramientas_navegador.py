"""herramientas_navegador.py — Navegación de Brave con allowlist de dominios
y verificación por OCR (Fase I.3).

Una herramienta:

  - navegador_abrir(url) : abre una URL permitida en una ventana NUEVA y
                           dedicada de Brave (perfil invitado, aislado),
                           escribe la URL a través de la barra de
                           direcciones (nunca como argumento de línea de
                           comandos) y verifica por OCR que el dominio que
                           terminó cargado es efectivamente el pedido.

USA, no duplica, las tres fases anteriores:
  · herramientas_cursor.py (I.1)   — cursor_atajo_teclado (Ctrl+L, Enter;
    agregado en esta fase al vocabulario de I.1, ver su docstring) y
    cursor_escribir (tipear la URL). Ambas protegidas por el MISMO freno
    de emergencia de I.1 — si el usuario toca el mouse/teclado físico
    mientras Ascam está escribiendo la URL, se aborta igual que cualquier
    otra secuencia de cursor.
  · herramientas_pantalla.py (I.2) — pantalla_localizar_texto sobre la
    franja superior de la ventana (donde Brave dibuja pestañas + barra de
    direcciones) para LEER qué dominio quedó mostrado de verdad, sin
    confiar en que la navegación "debió" funcionar.
  · herramientas_ventanas.py (H.6) — ventanas_listar/ventana_enfocar para
    identificar la ventana NUEVA de Brave (no una que el usuario ya tenía
    abierta) y confirmar que tiene el foco antes de escribir nada ahí.

⚠ VALIDACIÓN EN DOS MOMENTOS, LAS DOS OBLIGATORIAS ⚠
  1. ANTES de tocar nada: se parsea el dominio de la URL pedida y se
     valida contra `dominios_permitidos.json`. Si no está permitido, se
     rechaza sin abrir NINGÚN navegador — el rechazo es puramente local,
     no hay ventana de por medio.
  2. DESPUÉS de navegar: se lee con OCR lo que Brave muestra en su barra
     de direcciones real y se confirma que el dominio visible coincide
     con el pedido. Si no coincide, o el OCR no reconoce nada parecido a
     una URL ahí, se trata como FALLO — nunca se asume que la navegación
     funcionó solo porque se envió el Enter. Ninguna acción posterior
     sobre esa página debe ejecutarse si esta verificación falla (esta
     fase no hace nada más sobre la página, pero el principio es el que
     regirá I.4).
Ambas capas son necesarias: la (1) sin la (2) confiaría ciegamente en que
el tecleo funcionó; la (2) sin la (1) permitiría escribir cualquier URL
mientras "algo" la lea después — el gate real es la combinación.

Aislamiento (decisión reforzada más allá de lo pedido): además de
`--new-window` (ventana dedicada, nunca reusar una existente), se lanza
Brave en modo INVITADO (`--guest`): la ventana no tiene acceso a
cookies/sesiones/contraseñas/historial reales del perfil del usuario y se
descarta sola al cerrarse. Decisión explícita del usuario ante la
pregunta "¿alcanza con --new-window o hace falta aislar también el
perfil?" — más cauteloso, coherente con el espíritu de toda la Fase I.
Costo asumido: si algún sitio permitido requiere estar logueado, esta
herramienta no lo va a estar (aceptable para I.3; I.4 podrá reconsiderarlo
si hace falta navegación autenticada).

Mecanismo de tipeo (decisión cerrada, no localizar la barra por
coordenadas): Ctrl+L es el atajo estándar de Chromium/Brave para enfocar
la barra de direcciones sin importar la resolución, el DPI o si la
ventana está maximizada — mucho más robusto que intentar ubicarla por
posición. Se envía vía `cursor_atajo_teclado`, se escribe la URL con
`cursor_escribir`, y se confirma con `cursor_atajo_teclado(["enter"])`
(no con un '\\n' embebido en el texto: un salto de línea inyectado como
carácter Unicode no dispara de forma confiable el mismo comportamiento
que un keydown/keyup real de VK_RETURN en un control de edición).

Identificación de la ventana nueva (sin asumir PIDs): Brave usa un modelo
de proceso donde, si YA hay una instancia corriendo, lanzar
`brave.exe --guest --new-window` a menudo delega en el proceso existente
y el proceso recién lanzado termina casi al toque — diferenciar "PID
antes/después" no es confiable. En cambio se comparan los HWND de
ventanas con proceso "brave.exe" ANTES de lanzar contra los que aparecen
DESPUÉS (`ventanas_listar` de H.6, que ya filtra ventanas reales visibles)
y se espera —con reintentos cortos— a que aparezca uno nuevo. Funciona
igual haya o no una instancia de Brave ya abierta.

Seguridad de esquema/URL: se exige http/https exclusivamente (se rechazan
`file://`, `javascript:`, `data:`, `chrome://`, etc. — un dominio "vacío"
o inexistente en esos esquemas volvería el allowlist inútil). Si la URL
pedida no trae esquema, se asume `https://`.

Logging obligatorio: cada intento (URL pedida, dominio parseado,
resultado de CADA validación, y el texto que efectivamente leyó el OCR al
verificar) va a `navegador.log` (cubierto por `*.log` del .gitignore).

Categoría CURSOR_CONTROL (igual que I.1) — MISMO criterio que I.1, no
I.2: aunque el allowlist + verificación OCR reduce mucho el riesgo frente
a una primitiva de cursor "pelada", esto sigue siendo una acción real
sobre una ventana de navegador de verdad (mueve el mouse, teclea, carga
una página) — no una lectura pasiva como pantalla_localizar_texto. Por
eso NAVEGADOR_TOOLS queda vacía a propósito: el modelo no puede invocar
navegador_abrir todavía. Se expone recién en I.4, junto con el gate de
irreversibilidad integrado a C.3 — el mismo criterio con el que I.1
mantuvo ocultas sus primitivas.
"""

import ctypes
import json
import os
import re
import subprocess  # nosec B404 — se usa solo para lanzar Brave con ruta validada y args fijos (ver navegador_abrir)
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

# ── Configuración / rutas ───────────────────────────────────────────────────────

_RAIZ_PROYECTO = Path(__file__).resolve().parent
_CONFIG_PATH = _RAIZ_PROYECTO / "dominios_permitidos.json"
_LOG_PATH = _RAIZ_PROYECTO / "navegador.log"

_FORMATO_FECHA = "%Y-%m-%d %H:%M:%S"

_ESQUEMAS_PERMITIDOS = ("http", "https")

_TIMEOUT_VENTANA_NUEVA = 8.0
_INTERVALO_POLL_VENTANA = 0.3
_ESPERA_TRAS_FOCO = 0.3
_ESPERA_ENTRE_PASOS = 0.2
_ESPERA_CARGA_PAGINA = 2.5
_ALTO_FRANJA_BARRA = 130   # px: pestañas + barra de direcciones de Brave

# Verificación OCR de la barra de direcciones: reintentos con espera corta.
# La barra puede tardar en pintar el dominio final tras la carga (redirects,
# render diferido) y el OCR nativo sobre esa franja es intermitente
# (limitación conocida desde I.4). Reintentar SOLO mejora el lado del éxito:
# si el dominio pedido nunca aparece, se sigue tratando como FALLO igual que
# antes — nunca se relaja la exigencia de que el dominio visible coincida.
_INTENTOS_VERIFICACION_OCR = 3
_ESPERA_REINTENTO_OCR = 0.7
_MAX_CARACTERES_LOG = 300

_RUTAS_BRAVE_CANDIDATAS = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
    Path(os.environ.get("LOCALAPPDATA", ""))
        / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
]


def _cargar_allowlist() -> tuple:
    """(dominios, None) o (None, motivo). Ausente/rota = fail-closed."""
    try:
        crudo = json.loads(Path(_CONFIG_PATH).read_text(encoding="utf-8"))
        dominios = crudo["dominios_permitidos"]
        if not isinstance(dominios, list) or not all(isinstance(d, str) for d in dominios):
            raise ValueError("'dominios_permitidos' debe ser una lista de strings")
    except FileNotFoundError:
        return None, (
            f"No existe la allowlist de dominios ({_CONFIG_PATH.name}); "
            "la navegación queda desactivada por completo."
        )
    except Exception as e:
        return None, (
            f"La allowlist de dominios ({_CONFIG_PATH.name}) no se pudo leer "
            f"({e}). Por seguridad la navegación queda desactivada hasta corregirla."
        )
    return [d.strip().lower() for d in dominios if d.strip()], None


def _dominio_permitido(host: str, permitidos: list) -> bool:
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in permitidos)


def _normalizar_url(url_pedida: str) -> tuple:
    """(url_normalizada, host, error)."""
    cruda = url_pedida.strip()
    if not cruda:
        return None, None, "La URL no puede estar vacía."
    if "://" not in cruda:
        cruda = "https://" + cruda
    try:
        partes = urlsplit(cruda)
    except ValueError as e:
        return None, None, f"URL malformada: {e}"
    if partes.scheme not in _ESQUEMAS_PERMITIDOS:
        return None, None, (
            f"Esquema no permitido: '{partes.scheme}'. Solo se admite http/https "
            "(file://, javascript:, data:, chrome:// y similares están bloqueados)."
        )
    host = (partes.hostname or "").lower()
    if not host:
        return None, None, "No se pudo determinar el dominio de la URL."
    return cruda, host, None


# ── Log de auditoría ───────────────────────────────────────────────────────────

def _registrar(estado: str, url: str, host: str, detalle: str) -> None:
    detalle_plano = " ".join(str(detalle).split("\n"))
    if len(detalle_plano) > _MAX_CARACTERES_LOG:
        detalle_plano = detalle_plano[:_MAX_CARACTERES_LOG] + " (recortado)"
    linea = (
        f"{datetime.now().strftime(_FORMATO_FECHA)} | {estado} | {url} | "
        f"{host or '-'} | {detalle_plano}\n"
    )
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(linea)
    except OSError:
        pass


# ── Detección de Brave ─────────────────────────────────────────────────────────

def _detectar_brave():
    for ruta in _RUTAS_BRAVE_CANDIDATAS:
        try:
            if ruta.is_file():
                return ruta
        except OSError:
            continue
    return None


# ── Ventana nueva de Brave (reusa H.6, sin asumir PIDs) ───────────────────────

def _hwnds_brave_actuales() -> set:
    from herramientas_ventanas import ventanas_listar
    r = ventanas_listar()
    if "error" in r:
        return set()
    return {v["id"] for v in r.get("ventanas", []) if v["proceso"].lower() == "brave.exe"}


def _esperar_ventana_nueva_brave(ids_antes: set, timeout: float):
    from herramientas_ventanas import ventanas_listar
    limite = time.time() + timeout
    while time.time() < limite:
        r = ventanas_listar()
        if "error" not in r:
            nuevas = [
                v for v in r.get("ventanas", [])
                if v["proceso"].lower() == "brave.exe" and v["id"] not in ids_antes
            ]
            if nuevas:
                return nuevas[0]["id"], None
        time.sleep(_INTERVALO_POLL_VENTANA)
    return None, f"No apareció ninguna ventana nueva de Brave en {timeout:.0f}s."


# ── Rectángulo real de una ventana (Win32, para acotar la región de OCR) ──────

_user32 = ctypes.WinDLL("user32", use_last_error=True)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG), ("top", wintypes.LONG),
        ("right", wintypes.LONG), ("bottom", wintypes.LONG),
    ]


_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]


def _rect_ventana(hwnd: int):
    r = _RECT()
    if not _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def _verificar_dominio_ocr(hwnd: int, host: str) -> tuple:
    """(ok, texto_leido, error): lee por OCR la franja superior de la ventana
    (pestañas + barra de direcciones) y confirma que el dominio `host` aparece.

    Reintenta unas pocas veces con una espera corta antes de dar por fallida
    la verificación: la barra puede tardar en pintar el dominio y el OCR de
    esa franja es intermitente (limitación conocida desde I.4). En cuanto el
    dominio aparece, corta y devuelve éxito; si tras todos los intentos no
    apareció, devuelve fallo con el último texto/erros leído. NO relaja la
    exigencia — un dominio que nunca se lee sigue siendo FALLO.
    """
    from herramientas_pantalla import pantalla_localizar_texto

    ultimo_texto = ""
    ultimo_error = None
    for intento in range(_INTENTOS_VERIFICACION_OCR):
        if intento:
            time.sleep(_ESPERA_REINTENTO_OCR)
        rect = _rect_ventana(hwnd)
        if rect is None:
            ultimo_error = "no se pudo leer el rectángulo de la ventana"
            continue
        wx, wy, ww, wh = rect
        resultado_ocr = pantalla_localizar_texto(
            modo="region", x=wx, y=wy, ancho=ww,
            alto=min(_ALTO_FRANJA_BARRA, wh), max_elementos=80,
        )
        if "error" in resultado_ocr:
            ultimo_error = resultado_ocr["error"]
            continue
        texto_barra = " ".join(l["texto"] for l in resultado_ocr.get("lineas", []))
        ultimo_texto = texto_barra
        if host in re.sub(r"\s+", "", texto_barra).lower():
            return True, texto_barra, None
    return False, ultimo_texto, ultimo_error


# ── Herramienta ────────────────────────────────────────────────────────────────

def navegador_abrir(url: str) -> dict:
    """Abre `url` en una ventana nueva de Brave (perfil invitado, aislada)
    si su dominio está en la allowlist, y verifica por OCR que el dominio
    que efectivamente cargó coincide con el pedido."""
    url_pedida = str(url).strip()

    # 1) Validar la URL y el dominio ANTES de tocar nada.
    url_normalizada, host, error = _normalizar_url(url_pedida)
    if error:
        _registrar("RECHAZADA (URL inválida)", url_pedida, host or "", error)
        return {"error": error}

    permitidos, error_allowlist = _cargar_allowlist()
    if permitidos is None:
        _registrar("RECHAZADA (allowlist ausente o rota)", url_pedida, host, error_allowlist)
        return {"error": error_allowlist}

    if not _dominio_permitido(host, permitidos):
        _registrar("RECHAZADA (dominio no permitido)", url_pedida, host, f"'{host}' no está en la allowlist")
        return {"error": (
            f"El dominio '{host}' no está permitido para navegación. "
            f"Dominios permitidos: {', '.join(sorted(permitidos))}."
        )}

    # 2) Detectar Brave.
    ruta_brave = _detectar_brave()
    if ruta_brave is None:
        _registrar("FALLIDA (Brave no encontrado)", url_pedida, host, "-")
        return {"error": "No se encontró Brave instalado en las rutas estándar de Windows."}

    # 3) Ventana NUEVA y dedicada, perfil invitado (aislado).
    ids_antes = _hwnds_brave_actuales()
    try:
        # nosec B603 — sin shell, argumentos como lista fija. `ruta_brave`
        # viene de _detectar_brave() (rutas hardcodeadas de Program Files,
        # validadas con .is_file()), no del modelo ni del usuario. Los args
        # son literales ("--guest", "--new-window"). La URL NUNCA se pasa como
        # argumento de línea de comandos: se teclea después vía Ctrl+L (decisión
        # de diseño de I.3). No hay input no confiable en esta invocación.
        subprocess.Popen([str(ruta_brave), "--guest", "--new-window"])  # nosec B603
    except Exception as e:
        _registrar("FALLIDA (no se pudo lanzar Brave)", url_pedida, host, str(e))
        return {"error": f"No se pudo abrir Brave: {e}"}

    hwnd, error_ventana = _esperar_ventana_nueva_brave(ids_antes, _TIMEOUT_VENTANA_NUEVA)
    if error_ventana:
        _registrar("FALLIDA (ventana nueva no apareció)", url_pedida, host, error_ventana)
        return {"error": error_ventana}

    # 4) Confirmar foco (H.6) antes de escribir nada.
    from herramientas_ventanas import ventana_enfocar
    resultado_foco = ventana_enfocar(id_ventana=hwnd)
    if not resultado_foco.get("ok"):
        _registrar("FALLIDA (no se pudo enfocar)", url_pedida, host, str(resultado_foco.get("error")))
        return {"error": (
            "Se abrió una ventana nueva de Brave pero no se pudo confirmar que "
            f"tuviera el foco: {resultado_foco.get('error')}"
        )}

    # 5) Ctrl+L -> escribir URL -> Enter (I.1, mismo freno de emergencia).
    from herramientas_cursor import cursor_atajo_teclado, cursor_escribir

    time.sleep(_ESPERA_TRAS_FOCO)
    r_atajo = cursor_atajo_teclado(["ctrl", "l"])
    if r_atajo.get("error") or r_atajo.get("abortada"):
        _registrar("ABORTADA (Ctrl+L)", url_pedida, host, str(r_atajo))
        return {"error": "No se pudo enfocar la barra de direcciones.", "detalle": r_atajo}

    time.sleep(_ESPERA_ENTRE_PASOS)
    r_escribir = cursor_escribir(url_normalizada)
    if r_escribir.get("error") or r_escribir.get("abortada") or r_escribir.get("abortada_durante"):
        _registrar("ABORTADA (escribir URL)", url_pedida, host, str(r_escribir))
        return {"error": "No se pudo escribir la URL (freno de emergencia o error).", "detalle": r_escribir}

    time.sleep(_ESPERA_ENTRE_PASOS)
    r_enter = cursor_atajo_teclado(["enter"])
    if r_enter.get("error") or r_enter.get("abortada"):
        _registrar("ABORTADA (Enter)", url_pedida, host, str(r_enter))
        return {"error": "No se pudo confirmar la navegación (Enter).", "detalle": r_enter}

    time.sleep(_ESPERA_CARGA_PAGINA)

    # 6) Verificación por OCR — nunca proceder "a ciegas". Con reintentos
    #    cortos (ver _verificar_dominio_ocr): la barra puede tardar en pintar
    #    el dominio y el OCR de esa franja es intermitente. La exigencia no se
    #    relaja: si el dominio nunca aparece, es FALLO.
    ok_ocr, texto_barra, error_ocr = _verificar_dominio_ocr(hwnd, host)
    if not ok_ocr:
        if error_ocr and not texto_barra:
            _registrar("FALLIDA (verificación OCR: error)", url_pedida, host, error_ocr)
            return {"error": (
                f"Se navegó pero no se pudo verificar por OCR: {error_ocr}. "
                "Se trata como fallo: no se confirma la navegación."
            )}
        _registrar("FALLIDA (OCR no coincide)", url_pedida, host, texto_barra or (error_ocr or "-"))
        return {"error": (
            f"La navegación no se pudo confirmar: el dominio '{host}' no aparece en "
            "la barra de direcciones leída por OCR. Se aborta cualquier acción "
            "posterior sobre esta página."
        ), "texto_ocr": texto_barra}

    _registrar("EXITOSA", url_pedida, host, texto_barra)
    return {
        "ok": True, "url": url_normalizada, "dominio": host,
        "hwnd": hwnd, "verificado_ocr": True,
    }


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# categoria="CURSOR_CONTROL" — mismo criterio que I.1: acción real sobre
# una ventana de navegador de verdad (aunque aislada en modo invitado y
# con doble validación de dominio), no una lectura pasiva. destructiva=
# False (no hay gate C.3: cerrar la ventana descarta todo, no hay nada que
# "deshacer"). NAVEGADOR_TOOLS vacía a propósito — ver docstring del
# módulo: se expone recién en I.4.

NAVEGADOR_TOOL_REGISTRY: dict = {
    "navegador_abrir": {
        "fn": navegador_abrir,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
}

# I.3: intencionalmente VACÍA, mismo criterio que CURSOR_TOOLS de I.1 — el
# modelo no puede invocar navegador_abrir todavía (ver "Categoría" en el
# docstring del módulo). Se completa en I.4 junto con el gate de
# irreversibilidad integrado a C.3.
NAVEGADOR_TOOLS: list = []
