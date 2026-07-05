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

Paso 4: el diálogo de confirmación de C.3 vive en el frontend (recuadro
coral in-app) y la cola de propuestas del heartbeat se pregunta al abrir.
La sincronización es la MISMA de asistente.py: el hilo que pide (modelo o
propuestas) se bloquea en un Event hasta que el usuario decide, y un Lock
serializa los dos hilos que pueden preguntar a la vez (D.3).

Pendiente para el Paso 5 (paridad con asistente.py, NO olvidar):
- Heartbeat: scheduler periódico (heartbeat.iniciar) + formatear_resultado
  + toast winotify si la ventana está en segundo plano.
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


# ── C.3 — Confirmación de acciones destructivas (extraído verbatim) ───────────
#
# El hilo que pide (modelo o propuestas del heartbeat) se bloquea en
# _ev_confirmacion.wait() hasta que el usuario decide en el diálogo del
# frontend, que responde vía Api.responder_confirmacion.
#
# Desde D.3 hay DOS hilos que pueden pedir confirmación (el del modelo y el
# de propuestas del heartbeat al arrancar). _ev_confirmacion es un Event
# compartido: sin este lock, dos diálogos simultáneos se pisarían el
# resultado. El lock serializa: un diálogo a la vez, cada uno lee su respuesta.

_ev_confirmacion  = threading.Event()
_res_confirmacion = False
_lock_dialogo = threading.Lock()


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

    def mostrar_mensaje_asistente(self, texto):
        """Mensaje suelto de Ascam fuera de un turno (heartbeat)."""
        _js(f"mensajeAsistente({json.dumps(texto)})")

    def pedir_confirmacion(self, descripcion):
        """Bloquea el hilo llamador hasta que el usuario confirme o cancele.

        Contrato idéntico al _pedir_confirmacion de asistente.py. True SOLO
        puede venir del clic real en Confirmar (Api.responder_confirmacion);
        si el diálogo no se pudo mostrar, se responde False — jamás se
        confirma solo.
        """
        global _res_confirmacion
        with _lock_dialogo:
            _ev_confirmacion.clear()
            _res_confirmacion = False
            try:
                ventana.evaluate_js(
                    f"confirmacionMostrar({json.dumps(str(descripcion))})"
                )
            except Exception as e:
                # Sin diálogo no hay consentimiento: cancelar, no colgarse
                # esperando un Event que nadie va a activar.
                print(f"[confirmación] no se pudo mostrar el diálogo: {e}")
                return False
            _ev_confirmacion.wait()
            return _res_confirmacion

    def finalizar(self):
        # Paridad con finalizar_modo_generando: libera el candado que la
        # indexación en bg respeta, entrega los hallazgos del heartbeat
        # retenidos durante el turno y devuelve la UI a modo normal.
        nucleo._generacion_activa.clear()
        _js("streamFinalizar()")
        nucleo.vaciar_hallazgos_en_espera(self)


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

    def responder_confirmacion(self, confirmado):
        """Respuesta del diálogo de confirmación (clic real del usuario)."""
        global _res_confirmacion
        _res_confirmacion = bool(confirmado)
        _ev_confirmacion.set()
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

    # Fase D: propuestas del heartbeat que quedaron en cola de ejecuciones
    # anteriores → diálogo de C.3, una por una. Se lanza en el evento
    # `loaded` (DOM listo) para que confirmacionMostrar exista sí o sí
    # cuando el hilo pida el primer diálogo (además duerme 3s, paridad
    # con la UI vieja). El scheduler periódico llega en el Paso 5.
    if nucleo.HEARTBEAT_DISPONIBLE:
        def _lanzar_propuestas(*_):
            threading.Thread(
                target=nucleo.procesar_propuestas_bg, args=(PUENTE,), daemon=True
            ).start()
        ventana.events.loaded += _lanzar_propuestas

    webview.start()
