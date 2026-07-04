"""app.py — Punto de entrada de la UI pywebview (Fase E).

Paso 3: streaming real. llamar_modelo vive en nucleo.py (verbatim de
asistente.py); aquí solo está la CAPA DE PRESENTACIÓN: el objeto PuenteUI
que empuja cada actualización al frontend con evaluate_js, y la Api que
recibe las acciones del usuario desde JS.

Lecciones del puente (Paso 1) que siguen vigentes:
- stdout de Windows en cp1252 tumba el hilo js_api si un print lleva
  caracteres fuera del mapa → reconfigure a UTF-8 con reemplazo.
- TODO argumento de evaluate_js debe serializarse con json.dumps
  (True/False/None de Python no son literales JS válidos).

INTERINO (se reemplaza en el Paso 4): pedir_confirmacion usa un MessageBox
nativo de Windows. Mismo contrato que el diálogo de C.3 — bloquea el hilo
del modelo y devuelve True SOLO tras el clic real del usuario — pero sin el
diseño coral, que es exactamente lo que el Paso 4 migra.

Pendiente para pasos 4/5 (paridad con asistente.py, NO olvidar):
- Heartbeat: scheduler + cola de propuestas al abrir + retención de
  hallazgos durante generación (_hallazgos_en_espera) + toast winotify.
- Renombrar/eliminar sesión (menú contextual del sidebar viejo).
- memoria.eliminar_sesion_indexada al eliminar una sesión.
"""

import ctypes
import json
import os
import sys
import threading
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


def _js(codigo):
    """Ejecuta JS en el frontend sin dejar que un fallo tumbe el hilo del modelo.

    Paridad con ventana.after(0, ...) de Tk, que tampoco propagaba errores
    al hilo llamador. Si el frontend no puede pintar, se loguea y el turno
    sigue: el mensaje ya está (o estará) persistido en la DB.
    """
    try:
        ventana.evaluate_js(codigo)
    except Exception as e:
        print(f"[ui] evaluate_js falló: {e}")


class PuenteUI:
    """Implementación pywebview de los callbacks de presentación de nucleo.

    Cada método reemplaza a un ventana.after(0, ...) de asistente.py.
    Se invoca desde el hilo del modelo (daemon); evaluate_js es seguro
    desde hilos de fondo (verificado en el Paso 1).
    """

    def iniciar_stream(self):
        _js("streamIniciar()")

    def actualizar_stream(self, texto):
        _js(f"streamActualizar({json.dumps(texto)})")

    def pedir_confirmacion(self, descripcion):
        """INTERINO Paso 3: MessageBox nativo, bloqueante, True solo con 'Sí'.

        El Paso 4 lo reemplaza por el diálogo coral in-app del diseño.
        El contrato es idéntico al _pedir_confirmacion de asistente.py:
        bloquea el hilo del modelo hasta la decisión real del usuario;
        ante cualquier error se responde False (nunca se confirma solo).
        """
        MB_YESNO, MB_ICONWARNING, MB_TOPMOST, IDYES = 0x4, 0x30, 0x40000, 6
        try:
            r = ctypes.windll.user32.MessageBoxW(
                0, str(descripcion), "Ascam — Confirmar acción",
                MB_YESNO | MB_ICONWARNING | MB_TOPMOST,
            )
            return r == IDYES
        except Exception as e:
            print(f"[confirmación] error mostrando el diálogo: {e}")
            return False

    def finalizar(self):
        # Paridad con finalizar_modo_generando: libera el candado que la
        # indexación en bg respeta y devuelve la UI a modo normal.
        nucleo._generacion_activa.clear()
        _js("streamFinalizar()")


PUENTE = PuenteUI()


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

    Las guardas `ocupado` son la paridad de bloquear_sidebar() de la UI
    vieja: cambiar de sesión a mitad del streaming corrompería `historial`.
    El frontend también deshabilita, pero la guarda del lado Python manda.
    """

    def listar_sesiones(self):
        return [{"id": sid, "nombre": nombre}
                for sid, nombre in nucleo.obtener_sesiones()]

    def cargar_sesion(self, sesion_id):
        if nucleo._generacion_activa.is_set():
            return {"ocupado": True}
        datos = nucleo.obtener_datos_sesion(sesion_id)
        if datos is None:
            return None  # la sesión se borró mientras tanto
        nombre, creada = datos
        mensajes = nucleo.activar_sesion(sesion_id)
        return {
            "id": sesion_id,
            "nombre": nombre,
            "creada": _fecha_local(creada),
            "mensajes": [{"rol": rol, "contenido": contenido}
                         for rol, contenido in mensajes],
        }

    def crear_sesion(self):
        if nucleo._generacion_activa.is_set():
            return {"ocupado": True}
        sesion_id, nombre = nucleo.nueva_sesion_db()
        return {"id": sesion_id, "nombre": nombre}

    def enviar_mensaje(self, mensaje):
        """Paridad con enviar_mensaje() de asistente.py: valida, marca el
        modo generando y lanza llamar_modelo en un hilo daemon."""
        mensaje = (mensaje or "").strip()
        if not mensaje or nucleo.sesion_actual_id is None:
            return {"ok": False}
        if nucleo._generacion_activa.is_set():
            return {"ok": False, "ocupado": True}
        nucleo._generacion_activa.set()  # la indexación en bg cede el paso
        threading.Thread(
            target=nucleo.llamar_modelo, args=(mensaje, PUENTE), daemon=True
        ).start()
        return {"ok": True}

    def detener_generacion(self):
        nucleo.cancelar_generacion.set()
        return True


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

    # Fase D: catch-up de memoria semántica (sesiones pendientes + vault).
    # Duerme 10s antes de empezar, así que lanzarlo aquí equivale al
    # ventana.after(1, _iniciar) de la UI vieja.
    threading.Thread(target=nucleo._indexar_pendientes_bg, daemon=True).start()

    webview.start()
