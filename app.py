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

Paso 5: scheduler periódico del heartbeat (entrega de hallazgos en el chat
+ toast winotify si la ventana está en segundo plano) y menú contextual de
sesiones (renombrar / eliminar, con memoria.eliminar_sesion_indexada).
Con esto la UI nueva alcanza paridad completa con asistente.py.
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

# Fase I.4: navegador_ejecutar_tarea pide confirmación de pasos irreversibles
# DESDE DENTRO de su propia ejecución (no vía el gate externo de
# destructiva=True) — necesita el MISMO canal real (modal + clic del
# usuario) que C.3 ya usa, sin que herramientas_tarea.py importe app.py
# (ciclo UI→herramientas). Se registra una sola vez, acá.
import herramientas_tarea
herramientas_tarea.registrar_confirmador(PUENTE.pedir_confirmacion)


# ── Fase D — Heartbeat: entrega de resultados del scheduler ───────────────────

def _ventana_en_fondo():
    """True si la app NO tiene el foco (minimizada o detrás de otra ventana).

    Paridad con el heurístico de la UI vieja (state()=='iconic' o
    focus_displayof() is None). document.hasFocus() cubre ambos casos en
    WebView2; ante cualquier duda se asume fondo → mejor un toast de más
    que un hallazgo perdido.
    """
    try:
        return not bool(ventana.evaluate_js("document.hasFocus()"))
    except Exception:
        return True


def _entregar_resultado_heartbeat(resultado):
    """Callback que recibe el resultado de cada ciclo (hilo del scheduler).

    Extraído verbatim de asistente.py; sin ventana.after porque
    mostrar_mensaje_heartbeat ya es seguro desde este hilo (evaluate_js).
    """
    print(f"[heartbeat] ciclo: {resultado}")
    texto = nucleo.heartbeat.formatear_resultado(resultado)
    if not texto:
        return  # nada que reportar: silencio, sin ruido en el chat

    nucleo.mostrar_mensaje_heartbeat(texto, PUENTE)
    # Notificación nativa solo si la app está minimizada o sin foco —
    # si el usuario está mirando el chat, el mensaje basta.
    if _ventana_en_fondo():
        hallazgos = resultado.get("hallazgos", [])
        resumen = hallazgos[0] if hallazgos else \
            "Tienes propuestas pendientes de confirmar."
        # El toast lanza un proceso de Windows: fuera del hilo del scheduler.
        threading.Thread(
            target=nucleo.heartbeat.notificar_windows,
            args=("Ascam — revisión automática", resumen),
            daemon=True,
        ).start()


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

    def renombrar_sesion(self, sesion_id, nuevo_nombre):
        """Paridad con renombrar_sesion() de asistente.py: vacío no renombra."""
        nuevo_nombre = (nuevo_nombre or "").strip()
        if not nuevo_nombre:
            return {"ok": False}
        nucleo.renombrar_sesion_db(sesion_id, nuevo_nombre)
        return {"ok": True, "nombre": nuevo_nombre}

    def eliminar_sesion(self, sesion_id):
        """Borra la sesión (DB + índice semántico). La confirmación ya
        ocurrió en el frontend; la selección de la siguiente la hace JS."""
        if nucleo._generacion_activa.is_set():
            return {"ocupado": True}
        nucleo.eliminar_sesion(sesion_id)
        return {"ok": True}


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
        # El default de pywebview (False) inyecta user-select:none GLOBAL y
        # hacía imposible seleccionar/copiar los mensajes del chat. Con True
        # la selección funciona; estilos.css la apaga solo en los controles
        # (sidebar, cabecera, botones, menú contextual).
        text_select=True,
    )
    ventana.events.shown += _aplicar_icono

    # Fase D: catch-up de memoria semántica (sesiones pendientes + vault).
    # Duerme 10s antes de empezar, así que lanzarlo aquí equivale al
    # ventana.after(1, _iniciar) de la UI vieja.
    threading.Thread(target=nucleo._indexar_pendientes_bg, daemon=True).start()

    # Fase D: heartbeat — primero las propuestas que quedaron en cola de
    # ejecuciones anteriores (diálogo de C.3, una por una), luego el
    # scheduler periódico. Ambos en el evento `loaded` (DOM listo) para
    # que confirmacionMostrar/mensajeAsistente existan sí o sí cuando un
    # hilo los invoque. Hilos daemon: mueren con la app (paridad D.3).
    if nucleo.HEARTBEAT_DISPONIBLE:
        def _lanzar_heartbeat(*_):
            threading.Thread(
                target=nucleo.procesar_propuestas_bg, args=(PUENTE,), daemon=True
            ).start()
            nucleo.heartbeat.iniciar(_entregar_resultado_heartbeat)
        ventana.events.loaded += _lanzar_heartbeat

    webview.start()
