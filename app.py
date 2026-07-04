"""app.py — Punto de entrada de la UI pywebview (Fase E).

Paso 2: chat estático. Layout completo (sidebar + panel) con el diseño
aprobado, leyendo sesiones y mensajes desde SQLite vía nucleo.py (lógica
extraída verbatim de asistente.py). Sin envío ni streaming todavía (Paso 3).

Lecciones del puente (Paso 1) que siguen vigentes:
- stdout de Windows en cp1252 tumba el hilo js_api si un print lleva
  caracteres fuera del mapa → reconfigure a UTF-8 con reemplazo.
- TODO argumento de evaluate_js debe serializarse con json.dumps
  (True/False/None de Python no son literales JS válidos).

Pendiente para el Paso 3 (paridad con asistente.py, NO olvidar):
- llamar_modelo + streaming vía evaluate_js.
- Al cambiar de sesión: indexar la anterior en segundo plano
  (seleccionar_sesion lanza _indexar_sesion_bg) + catch-up de arranque.
- Bloquear el cambio de sesión durante la generación (bloquear_sidebar).
"""

import ctypes
import os
import sys
from datetime import datetime, timezone

import webview

import nucleo

# La consola de Windows usa cp1252 cuando stdout va redirigido: cualquier
# print con caracteres fuera de ese mapa (→, emojis) tumbaría el hilo que
# atiende la llamada js_api. UTF-8 con reemplazo: un log nunca rompe el puente.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

RUTA_UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "index.html")
RUTA_ICONO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icono.ico")

ventana = None


def _aplicar_icono(*_):
    """Asigna icono.ico a la ventana nativa (WinForms) cuando ya existe.

    El parámetro icon= de pywebview solo funciona en GTK/QT; en Windows hay
    que ponerlo directo en la Form. Si falla, la app sigue con el ícono por
    defecto — nunca es motivo para no abrir.
    """
    try:
        import clr
        clr.AddReference("System.Drawing")
        from System.Drawing import Icon
        ventana.native.Icon = Icon(RUTA_ICONO)
    except Exception as e:
        print(f"[icono] no se pudo aplicar a la ventana: {e}")


def _fecha_local(creada):
    """SQLite guarda CURRENT_TIMESTAMP en UTC; para MOSTRAR se pasa a local.

    Solo formato de presentación — la DB no se toca. Si el valor no parsea
    (formato inesperado), se muestra tal cual antes que romper la carga.
    """
    try:
        utc = datetime.strptime(str(creada), "%Y-%m-%d %H:%M:%S")
        local = utc.replace(tzinfo=timezone.utc).astimezone()
        return local.strftime("%d %b %Y, %H:%M")
    except ValueError:
        return str(creada)


class Api:
    """Métodos expuestos a JS como window.pywebview.api.*

    Solo traducen entre el frontend y nucleo.py: aquí no vive lógica de
    negocio, únicamente el empaquetado a dicts serializables como JSON.
    """

    def listar_sesiones(self):
        return [{"id": sid, "nombre": nombre}
                for sid, nombre in nucleo.obtener_sesiones()]

    def cargar_sesion(self, sesion_id):
        datos = nucleo.obtener_datos_sesion(sesion_id)
        if datos is None:
            return None  # la sesión se borró mientras tanto
        nombre, creada = datos
        mensajes = nucleo.obtener_ultimos_mensajes(sesion_id)
        return {
            "id": sesion_id,
            "nombre": nombre,
            "creada": _fecha_local(creada),
            "mensajes": [{"rol": rol, "contenido": contenido}
                         for rol, contenido in mensajes],
        }

    def crear_sesion(self):
        sesion_id, nombre = nucleo.nueva_sesion_db()
        return {"id": sesion_id, "nombre": nombre}


if __name__ == "__main__":
    # Sin un AppUserModelID propio, la barra de tareas agrupa la app bajo
    # python.exe y muestra el ícono de Python en vez del de Ascam.
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Ascam.Ascam")
    except Exception:
        pass

    nucleo.init_db()
    ventana = webview.create_window(
        "Ascam",
        RUTA_UI,
        js_api=Api(),
        width=980,
        height=640,
        min_size=(680, 460),
    )
    ventana.events.shown += _aplicar_icono
    webview.start()
