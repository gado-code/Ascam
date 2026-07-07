"""herramientas_tarea.py — Orquestación de alto nivel: navegar + localizar +
clickear/escribir/scroll, con gate de irreversibilidad integrado a C.3
(Fase I.4).

Una sola herramienta, PRIMER punto de entrada de toda la Fase I al modelo:

  - navegador_ejecutar_tarea(pasos) : ejecuta una lista ordenada de pasos
    de alto nivel (navegar / click / escribir / scroll), expresados en
    términos de TEXTO A BUSCAR, nunca coordenadas.

USA, sin duplicar, las tres fases anteriores:
  · herramientas_navegador.py (I.3) — navegador_abrir() para los pasos
    "navegar" (allowlist de dominios + verificación OCR de la barra de
    direcciones, ya resuelto ahí).
  · herramientas_pantalla.py (I.2) — pantalla_localizar_texto() para
    encontrar coordenadas por texto, con una captura FRESCA antes de
    CADA paso "click" (nunca se reusa una lectura vieja: la página pudo
    haber cambiado).
  · herramientas_cursor.py (I.1) — cursor_ejecutar_secuencia() para
    mover+clickear como una sola unidad protegida por un freno de
    emergencia continuo, y cursor_escribir()/cursor_scroll() para los
    pasos "escribir"/"scroll".

⚠ EL GATE DE IRREVERSIBILIDAD — la pieza nueva de esta fase ⚠
Un paso "click" se considera IRREVERSIBLE (y pasa por confirmación real
del usuario, igual que cualquier acción DESTRUCTIVE de C.3) si CUALQUIERA
de estas dos capas lo marca — ninguna desactiva a la otra:
  1. Palabras clave (`_PALABRAS_IRREVERSIBLES`, español + inglés) que
     aparecen en el texto del elemento resuelto por OCR: comprar/buy,
     pagar/pay, enviar/send, eliminar/borrar/delete/remove,
     confirmar/confirm, aceptar/accept, suscribir/subscribe, cancelar
     suscripción/unsubscribe, transferir/transfer, donar/donate. Esta
     capa NUNCA se puede desactivar ni saltar, la declare o no el modelo.
  2. El modelo puede declarar CUALQUIER paso (no solo "click") como
     `"irreversible": true` explícitamente en el schema, por si reconoce
     un caso que la lista de palabras clave no cubre.

⚠ INTERACCIÓN FRENO DE EMERGENCIA (I.1) ↔ GATE DE CONFIRMACIÓN (C.3) ⚠
Son, a propósito, mecanismos CONTRARIOS: el freno aborta ante input
físico NO inyectado; el gate de confirmación EXIGE input físico real
del usuario (el clic en "Confirmar"). Mezclarlos mal significaría que
el propio clic de confirmación dispara el freno como si fuera una
interferencia. La solución NO es un flag especial: es que ESTE módulo
nunca invoca `_pedir_confirmacion_real()` mientras haya un hook de
freno activo. Cada primitiva de cursor (`cursor_ejecutar_secuencia`,
`cursor_escribir`, `cursor_scroll`) instala su PROPIO
`_FrenoEmergencia` y lo desinstala (`UnhookWindowsHookEx`, hilo unido)
ANTES de devolver el control — nunca queda un hook instalado entre una
llamada y la siguiente. Como este orquestador SIEMPRE pide
confirmación ANTES de invocar cualquier primitiva de cursor para el
paso en cuestión (nunca durante ni con una en curso), en el momento
exacto de `_pedir_confirmacion_real()` no hay NINGÚN hook activo — el
clic real del usuario en el modal no lo ve ningún freno, y recién
DESPUÉS de confirmar se instala un freno COMPLETAMENTE NUEVO para
ejecutar ÚNICAMENTE ese paso. Si el usuario rechaza, se aborta el RESTO
de la tarea completa (no solo ese paso) y no se instala freno alguno
para nada más. Verificado en vivo (ver commit): el clic real de
confirmación no dispara ningún abort, y el paso confirmado que sigue
se ejecuta bajo un freno nuevo y funcional.

Canal de confirmación (independiente de C.3 pero MISMO contrato): este
módulo no importa `app.py` (evitaría un ciclo UI→herramientas y rompería
scripts/tests que no levantan la ventana) — en cambio expone
`registrar_confirmador(fn)`, que `app.py` llama UNA vez al arrancar con
`PUENTE.pedir_confirmacion` (el mismo modal que ya usa C.3 para
`notas_borrar` y compañía). Fail-closed: sin canal registrado (script,
test, o cualquier fallo), `_pedir_confirmacion_real` devuelve False —
igual que `PuenteUI.pedir_confirmacion` cuando el diálogo no se pudo
mostrar: sin consentimiento verificable, nunca se asume "sí".

Re-verificación tras confirmar: el usuario puede tardar en decidir —
la pantalla pudo cambiar mientras el modal esperaba. Antes de ejecutar
el click confirmado se vuelve a leer la pantalla con OCR y se
re-localiza el mismo texto; si ya no está donde estaba, se aborta con
un mensaje claro en vez de clickear a ciegas la coordenada vieja.

Elemento no encontrado o ambiguo: la herramienta se detiene (nunca
adivina) y devuelve al modelo qué SÍ hay visible en pantalla ahora
mismo (reutilizando la misma lectura de pantalla_localizar_texto), para
que pueda reformular el paso con texto más preciso.

Ventana activa: `navegador_ejecutar_tarea` NO persiste estado entre
llamadas — cada invocación es autocontenida. Si el primer paso no es
"navegar", o si un paso "click"/"escribir"/"scroll" llega sin que haya
habido un "navegar" exitoso antes EN LA MISMA lista de pasos, se
rechaza con un mensaje claro.

Límite de pasos: `_MAX_PASOS_TAREA = 12` (constante, techo duro en
código) — número prudente para que una tarea no se descontrole en
cantidad de acciones encadenadas sin supervisión; cada paso ya implica
red, OCR y posible espera de confirmación, así que una tarea de 12
pasos ya es una sesión larga en la práctica.

Categoría: CURSOR_CONTROL — y esta es la ÚNICA herramienta de toda la
Fase I que se expone al modelo (`NAVEGADOR_TAREA_TOOLS` deja de estar
vacía). Ninguna primitiva de I.1/I.2 (salvo pantalla_localizar_texto,
ya expuesta desde I.2 por ser de solo lectura) ni I.3 se expone
directamente — el modelo solo ve esta orquestadora.

Logging: cada paso queda en `tarea_navegador.log` (cubierto por
`*.log` del .gitignore) con timestamp, tipo, si fue marcado
irreversible y por qué (palabra clave o declaración del modelo), la
respuesta del usuario en el gate (si aplicó), y el resultado. Las
llamadas internas a navegador_abrir/pantalla_localizar_texto además
dejan SU PROPIO rastro en navegador.log/capturas_pantalla.log — dos
capas de auditoría, no una que reemplace a la otra.
"""

import ctypes
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

# ── Configuración / rutas ───────────────────────────────────────────────────────

_RAIZ_PROYECTO = Path(__file__).resolve().parent
_LOG_PATH = _RAIZ_PROYECTO / "tarea_navegador.log"
_FORMATO_FECHA = "%Y-%m-%d %H:%M:%S"

_MAX_PASOS_TAREA = 12
_MAX_CARACTERES_LOG = 300

_TIPOS_PASO_VALIDOS = ("navegar", "click", "escribir", "scroll")
_DIRECCIONES_VALIDAS = ("arriba", "abajo")

# Español + inglés. Case-insensitive, substring sobre el texto del elemento
# resuelto por OCR. Esta lista NUNCA se puede desactivar (a diferencia del
# flag "irreversible" del modelo, que es aditivo, no un reemplazo de esto).
_PALABRAS_IRREVERSIBLES = (
    "comprar", "buy",
    "pagar", "pay",
    "enviar", "send",
    "eliminar", "borrar", "delete", "remove",
    "confirmar", "confirm",
    "aceptar", "accept",
    "suscribir", "subscribe",
    "cancelar suscripción", "cancelar suscripcion", "unsubscribe",
    "transferir", "transfer",
    "donar", "donate",
)


# ── Canal de confirmación (independiente de C.3, mismo contrato) ─────────────

_confirmador = None  # callable(descripcion: str) -> bool, registrado en runtime


def registrar_confirmador(fn) -> None:
    """Registra el canal REAL de confirmación (p.ej. PUENTE.pedir_confirmacion
    de app.py). Se llama UNA vez al arrancar la app."""
    global _confirmador
    _confirmador = fn


def _pedir_confirmacion_real(descripcion: str) -> bool:
    """Bloquea hasta que el usuario confirme/cancele en el MISMO modal de
    C.3. Fail-closed: sin canal registrado, NUNCA se asume consentimiento."""
    if _confirmador is None:
        return False
    try:
        return bool(_confirmador(descripcion))
    except Exception:
        return False


# ── Log de auditoría ───────────────────────────────────────────────────────────

def _recortar(texto: str) -> str:
    plano = " ".join(str(texto).split("\n"))
    if len(plano) > _MAX_CARACTERES_LOG:
        plano = plano[:_MAX_CARACTERES_LOG] + " (recortado)"
    return plano


def _registrar(linea: str) -> None:
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().strftime(_FORMATO_FECHA)} | {linea}\n")
    except OSError:
        pass


def _detalle_paso(paso: dict) -> str:
    tipo = paso.get("tipo")
    if tipo == "navegar":
        return f"NAVEGAR {paso.get('url')}"
    if tipo == "click":
        return f"CLICK buscar='{paso.get('buscar_texto')}'"
    if tipo == "escribir":
        return f"ESCRIBIR '{_recortar(paso.get('texto', ''))}'"
    if tipo == "scroll":
        return f"SCROLL {paso.get('direccion', 'abajo')} x{paso.get('cantidad', 3)}"
    return f"PASO {tipo}"


def _registrar_paso(indice: int, total: int, paso: dict, resultado,
                     irreversible: bool, motivo: str, confirmado) -> None:
    estado_confirmacion = "-" if confirmado is None else ("CONFIRMADO" if confirmado else "RECHAZADO")
    resultado_txt = "-" if resultado is None else _recortar(resultado)
    _registrar(
        f"paso {indice + 1}/{total} | {_detalle_paso(paso)} | "
        f"irreversible={irreversible}" + (f" ({motivo})" if motivo else "") +
        f" | confirmacion={estado_confirmacion} | resultado={resultado_txt}"
    )


# ── Validación de pasos ────────────────────────────────────────────────────────

def _validar_paso(paso) -> str:
    if not isinstance(paso, dict):
        return "cada paso debe ser un objeto"
    tipo = paso.get("tipo")
    if tipo not in _TIPOS_PASO_VALIDOS:
        return f"tipo desconocido: '{tipo}' (usar {', '.join(_TIPOS_PASO_VALIDOS)})"
    if tipo == "navegar":
        if not isinstance(paso.get("url"), str) or not paso["url"].strip():
            return "navegar necesita 'url' no vacía"
    elif tipo == "click":
        if not isinstance(paso.get("buscar_texto"), str) or not paso["buscar_texto"].strip():
            return "click necesita 'buscar_texto' no vacío"
    elif tipo == "escribir":
        if not isinstance(paso.get("texto"), str) or not paso["texto"]:
            return "escribir necesita 'texto' no vacío"
    elif tipo == "scroll":
        if paso.get("direccion", "abajo") not in _DIRECCIONES_VALIDAS:
            return f"'direccion' debe ser una de: {', '.join(_DIRECCIONES_VALIDAS)}"
    if "irreversible" in paso and not isinstance(paso["irreversible"], bool):
        return "'irreversible' debe ser true/false"
    return None


# ── Irreversibilidad ───────────────────────────────────────────────────────────

def _palabra_irreversible_en(texto: str):
    """Devuelve la palabra clave que matcheó, o None."""
    texto_norm = texto.lower()
    for palabra in _PALABRAS_IRREVERSIBLES:
        if palabra in texto_norm:
            return palabra
    return None


def _resolver_irreversibilidad(paso: dict, texto_elemento: str = ""):
    """(es_irreversible: bool, motivo: str|None)."""
    motivo_palabra = _palabra_irreversible_en(texto_elemento) if texto_elemento else None
    if motivo_palabra:
        return True, f"palabra clave: '{motivo_palabra}'"
    if bool(paso.get("irreversible")):
        return True, "declarado explícitamente por el modelo"
    return False, None


# ── Búsqueda de elemento por texto (líneas primero, palabras como respaldo) ───

def _buscar_elemento(resultado_ocr: dict, buscar_texto: str) -> dict:
    objetivo = buscar_texto.strip().lower()

    candidatas = [l for l in resultado_ocr.get("lineas", []) if objetivo in l["texto"].lower()]
    origen = "linea"
    if not candidatas:
        candidatas = [w for w in resultado_ocr.get("palabras", []) if objetivo in w["texto"].lower()]
        origen = "palabra"

    if len(candidatas) == 1:
        c = candidatas[0]
        return {
            "encontrado": True, "ambiguo": False,
            "texto": c["texto"], "centro_x": c["centro_x"], "centro_y": c["centro_y"],
            "origen": origen,
        }
    if len(candidatas) > 1:
        return {"encontrado": False, "ambiguo": True, "candidatas": candidatas}
    return {"encontrado": False, "ambiguo": False}


def _resumen_visible(resultado_ocr: dict, maximo: int = 40) -> list:
    return [l["texto"] for l in resultado_ocr.get("lineas", [])[:maximo]]


# ── Rectángulo real de la ventana activa (duplicado deliberado y chico de
#    herramientas_navegador._rect_ventana: mismo criterio que otros helpers
#    de 10 líneas en el proyecto — evita acoplar módulos por un detalle Win32) ──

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


def _leer_pantalla_ventana(hwnd: int) -> tuple:
    """(resultado_ocr, error). Captura FRESCA de la ventana activa completa.

    Re-confirma el foco (H.6) ANTES de leer, no solo antes de escribir: en
    una tarea de varios pasos, cualquier cosa puede haberle robado el foco
    a la ventana entre un paso y el siguiente (otra ventana del usuario,
    una notificación, etc.) — leer sin volver a verificar arriesgaría OCR
    de la ventana EQUIVOCADA en vez de un error claro.
    """
    from herramientas_pantalla import pantalla_localizar_texto
    from herramientas_ventanas import ventana_enfocar

    resultado_foco = ventana_enfocar(id_ventana=hwnd)
    if not resultado_foco.get("ok"):
        return None, f"No se pudo confirmar el foco de la ventana antes de leerla: {resultado_foco.get('error')}"

    rect = _rect_ventana(hwnd)
    if rect is None:
        return None, "No se pudo leer la ventana activa (¿se cerró?)."
    wx, wy, ww, wh = rect
    resultado = pantalla_localizar_texto(modo="region", x=wx, y=wy, ancho=ww, alto=wh, max_elementos=200)
    if "error" in resultado:
        return None, resultado["error"]
    return resultado, None


# ── Herramienta ────────────────────────────────────────────────────────────────

def navegador_ejecutar_tarea(pasos: list) -> dict:
    """Ejecuta una lista ordenada de pasos de alto nivel: navegar, click
    (por texto visible, no coordenadas), escribir o scroll. Pasos
    irreversibles (por palabra clave o declaración explícita) pausan y
    piden confirmación real antes de ejecutarse."""
    if not isinstance(pasos, list) or not pasos:
        return {"error": "'pasos' debe ser una lista no vacía de pasos."}
    if len(pasos) > _MAX_PASOS_TAREA:
        return {"error": f"Máximo {_MAX_PASOS_TAREA} pasos por tarea (se pidieron {len(pasos)})."}

    for i, paso in enumerate(pasos):
        error = _validar_paso(paso)
        if error:
            _registrar(f"RECHAZADA (paso {i + 1}/{len(pasos)} inválido) | {error}")
            return {"error": f"Paso #{i + 1} inválido: {error}"}

    _registrar(f"INICIO tarea | {len(pasos)} paso(s)")

    from herramientas_cursor import cursor_ejecutar_secuencia, cursor_escribir, cursor_scroll
    from herramientas_navegador import navegador_abrir

    ventana_hwnd = None
    resultados = []

    for i, paso in enumerate(pasos):
        tipo = paso["tipo"]

        if tipo == "navegar":
            r = navegador_abrir(paso["url"])
            resultados.append(r)
            if not r.get("ok"):
                _registrar_paso(i, len(pasos), paso, r, False, None, None)
                _registrar("FIN tarea | fallida en paso de navegación")
                return {"error": f"Paso #{i + 1} (navegar) falló: {r.get('error')}",
                        "pasos_completados": i, "resultados": resultados}
            ventana_hwnd = r["hwnd"]
            _registrar_paso(i, len(pasos), paso, r, False, None, None)
            continue

        if ventana_hwnd is None:
            _registrar(f"RECHAZADA (paso {i + 1}/{len(pasos)} sin ventana activa)")
            return {"error": (
                f"Paso #{i + 1} ({tipo}) no tiene ninguna ventana activa — "
                "el primer paso de la tarea debe ser 'navegar'."
            ), "pasos_completados": i, "resultados": resultados}

        if tipo == "click":
            resultado_ocr, error_ocr = _leer_pantalla_ventana(ventana_hwnd)
            if error_ocr:
                _registrar(f"FALLIDA (paso {i + 1}/{len(pasos)}: lectura de pantalla) | {error_ocr}")
                return {"error": f"Paso #{i + 1}: no se pudo leer la pantalla ({error_ocr}).",
                        "pasos_completados": i, "resultados": resultados}

            hallazgo = _buscar_elemento(resultado_ocr, paso["buscar_texto"])
            if not hallazgo["encontrado"]:
                motivo_txt = "es ambiguo (varias coincidencias)" if hallazgo["ambiguo"] else "no se encontró"
                _registrar(f"DETENIDA (paso {i + 1}/{len(pasos)}: '{paso['buscar_texto']}' {motivo_txt})")
                return {
                    "error": f"Paso #{i + 1}: el texto '{paso['buscar_texto']}' {motivo_txt} en la pantalla actual.",
                    "visible_en_pantalla": _resumen_visible(resultado_ocr),
                    "candidatas": hallazgo.get("candidatas"),
                    "pasos_completados": i, "resultados": resultados,
                }

            es_irreversible, motivo = _resolver_irreversibilidad(paso, hallazgo["texto"])
            confirmado = None

            if es_irreversible:
                desc = f"Click en '{hallazgo['texto']}' ({motivo})"
                confirmado = _pedir_confirmacion_real(desc)
                if not confirmado:
                    _registrar_paso(i, len(pasos), paso, None, True, motivo, False)
                    _registrar("FIN tarea | usuario rechazó paso irreversible, resto abortado")
                    return {
                        "error": f"Paso #{i + 1} cancelado por el usuario: {desc}. Se abortó el resto de la tarea.",
                        "pasos_completados": i, "resultados": resultados,
                    }
                # La pantalla pudo cambiar mientras se esperaba la confirmación:
                # re-verificar antes de ejecutar, nunca clickear a ciegas.
                resultado_ocr2, error_ocr2 = _leer_pantalla_ventana(ventana_hwnd)
                if error_ocr2:
                    _registrar_paso(i, len(pasos), paso, {"error": error_ocr2}, True, motivo, True)
                    return {"error": f"Paso #{i + 1}: no se pudo re-verificar tras la confirmación ({error_ocr2}).",
                            "pasos_completados": i, "resultados": resultados}
                hallazgo = _buscar_elemento(resultado_ocr2, paso["buscar_texto"])
                if not hallazgo["encontrado"]:
                    _registrar_paso(i, len(pasos), paso, {"error": "elemento ya no está"}, True, motivo, True)
                    return {"error": f"Paso #{i + 1}: el elemento ya no está donde se confirmó (la pantalla cambió).",
                            "pasos_completados": i, "resultados": resultados}

            r = cursor_ejecutar_secuencia([
                {"tipo": "mover", "x": hallazgo["centro_x"], "y": hallazgo["centro_y"]},
                {"tipo": "click", "boton": "izquierdo", "tipo_click": "simple"},
            ])
            resultados.append(r)
            _registrar_paso(i, len(pasos), paso, r, es_irreversible, motivo, confirmado)
            if not r.get("ok"):
                _registrar("FIN tarea | fallida/abortada en paso de click")
                return {"error": f"Paso #{i + 1} (click) falló o fue abortado por el freno de emergencia.",
                        "detalle": r, "pasos_completados": i, "resultados": resultados}
            continue

        if tipo == "escribir":
            es_irreversible, motivo = _resolver_irreversibilidad(paso)
            confirmado = None
            if es_irreversible:
                desc = f"Escribir texto: '{_recortar(paso['texto'])}' ({motivo})"
                confirmado = _pedir_confirmacion_real(desc)
                if not confirmado:
                    _registrar_paso(i, len(pasos), paso, None, True, motivo, False)
                    _registrar("FIN tarea | usuario rechazó paso irreversible, resto abortado")
                    return {"error": f"Paso #{i + 1} cancelado por el usuario: {desc}. Se abortó el resto de la tarea.",
                            "pasos_completados": i, "resultados": resultados}

            r = cursor_escribir(paso["texto"])
            resultados.append(r)
            _registrar_paso(i, len(pasos), paso, r, es_irreversible, motivo, confirmado)
            if r.get("error") or r.get("abortada"):
                _registrar("FIN tarea | fallida/abortada en paso de escritura")
                return {"error": f"Paso #{i + 1} (escribir) falló o fue abortado por el freno de emergencia.",
                        "detalle": r, "pasos_completados": i, "resultados": resultados}
            continue

        if tipo == "scroll":
            es_irreversible, motivo = _resolver_irreversibilidad(paso)
            confirmado = None
            if es_irreversible:
                desc = f"Scroll {paso.get('direccion', 'abajo')} ({motivo})"
                confirmado = _pedir_confirmacion_real(desc)
                if not confirmado:
                    _registrar_paso(i, len(pasos), paso, None, True, motivo, False)
                    _registrar("FIN tarea | usuario rechazó paso irreversible, resto abortado")
                    return {"error": f"Paso #{i + 1} cancelado por el usuario: {desc}. Se abortó el resto de la tarea.",
                            "pasos_completados": i, "resultados": resultados}

            r = cursor_scroll(paso.get("direccion", "abajo"), int(paso.get("cantidad", 3)))
            resultados.append(r)
            _registrar_paso(i, len(pasos), paso, r, es_irreversible, motivo, confirmado)
            if r.get("error") or r.get("abortada"):
                _registrar("FIN tarea | fallida/abortada en paso de scroll")
                return {"error": f"Paso #{i + 1} (scroll) falló o fue abortado por el freno de emergencia.",
                        "detalle": r, "pasos_completados": i, "resultados": resultados}
            continue

    _registrar(f"FIN tarea | {len(pasos)}/{len(pasos)} pasos completados")
    return {"ok": True, "pasos_completados": len(pasos), "resultados": resultados}


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# categoria="CURSOR_CONTROL" — la ÚNICA de toda la Fase I expuesta al
# modelo (NAVEGADOR_TAREA_TOOLS deja de estar vacía). destructiva=False a
# nivel TOOL_REGISTRY: el gate de C.3 no se aplica a la herramienta
# COMPLETA sino a pasos INDIVIDUALES dentro de su propia ejecución (ver
# docstring del módulo) — por eso este flag global sería incorrecto acá.

TAREA_TOOL_REGISTRY: dict = {
    "navegador_ejecutar_tarea": {
        "fn": navegador_ejecutar_tarea,
        "destructiva": False,
        "categoria": "CURSOR_CONTROL",
        "descripcion_humana": lambda _: "",
    },
}

# ── Definición JSON-schema para ollama.chat(tools=[...]) ──────────────────────

TAREA_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "navegador_ejecutar_tarea",
            "description": (
                "Ejecuta una tarea de navegación web de varios pasos: abrir una "
                "página, hacer click en algo, escribir texto o hacer scroll. "
                "Describí cada paso en términos de QUÉ TEXTO buscar en la "
                "pantalla (nunca coordenadas) — la herramienta localiza el "
                "elemento y mueve el cursor por vos. Solo funciona con dominios "
                "permitidos (se rechaza antes de abrir nada si no lo están). "
                "Si un paso 'click' menciona algo potencialmente irreversible "
                "(comprar, pagar, enviar, eliminar, confirmar, aceptar, "
                "suscribir, transferir, donar, o su equivalente en inglés) la "
                "herramienta SIEMPRE se detiene a pedir confirmación real del "
                "usuario antes de ejecutarlo, la hayas marcado vos o no — si la "
                "rechaza, se cancela el resto de la tarea. También podés marcar "
                "vos cualquier paso como 'irreversible': true si te parece "
                "sensible aunque no tenga ninguna de esas palabras. Si un paso "
                "no encuentra el texto pedido (o hay varias coincidencias), la "
                "herramienta se detiene y te devuelve qué SÍ hay visible en "
                "pantalla ahora mismo: usalo para reformular el paso, nunca "
                "inventes una coordenada. El primer paso debe ser 'navegar'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pasos": {
                        "type": "array",
                        "description": f"Lista ordenada de pasos (máximo {_MAX_PASOS_TAREA}).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "tipo": {
                                    "type": "string",
                                    "enum": list(_TIPOS_PASO_VALIDOS),
                                    "description": "Qué hacer en este paso.",
                                },
                                "url": {
                                    "type": "string",
                                    "description": "Para tipo='navegar': la URL a abrir (dominio debe estar permitido).",
                                },
                                "buscar_texto": {
                                    "type": "string",
                                    "description": "Para tipo='click': el texto visible del elemento a clickear, tal como aparece en pantalla.",
                                },
                                "texto": {
                                    "type": "string",
                                    "description": "Para tipo='escribir': el texto a tipear en el foco actual.",
                                },
                                "direccion": {
                                    "type": "string",
                                    "enum": list(_DIRECCIONES_VALIDAS),
                                    "description": "Para tipo='scroll'.",
                                },
                                "cantidad": {
                                    "type": "integer",
                                    "description": "Para tipo='scroll': cuántas 'muescas' (por defecto 3).",
                                },
                                "irreversible": {
                                    "type": "boolean",
                                    "description": (
                                        "Marcá true si este paso te parece sensible/irreversible "
                                        "aunque no contenga ninguna palabra clave obvia — se va a "
                                        "pedir confirmación real del usuario antes de ejecutarlo."
                                    ),
                                },
                            },
                            "required": ["tipo"],
                        },
                    },
                },
                "required": ["pasos"],
            },
        },
    },
]
