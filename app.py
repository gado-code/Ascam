"""app.py — Punto de entrada de la UI pywebview (Fase E).

Paso 1: prueba de arquitectura mínima. Sin diseño, sin lógica de negocio.
Verifica los DOS sentidos del puente:

  JS → Python : el botón llama pywebview.api.ping(...) y espera la respuesta
                (así viajarán "enviar mensaje", "cambiar sesión", etc.)
  Python → JS : un hilo de fondo empuja mensajes con ventana.evaluate_js(...)
                (así viajará el streaming token a token en el Paso 3)

Las llamadas js_api NO corren en el hilo principal: pywebview las atiende en
hilos propios. El método ping() devuelve el nombre del hilo para comprobarlo
a ojo — es la misma razón por la que el patrón de hilos de asistente.py
(modelo en daemon, GUI aparte) se traslada sin cambios.
"""

import json
import os
import sys
import threading
import time

import webview

# La consola de Windows usa cp1252 cuando stdout va redirigido: cualquier
# print con caracteres fuera de ese mapa (→, emojis) tumbaría el hilo que
# atiende la llamada js_api. UTF-8 con reemplazo: un log nunca rompe el puente.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

RUTA_UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "index.html")

ventana = None


class Api:
    """Métodos expuestos a JS como window.pywebview.api.*"""

    def ping(self, mensaje):
        """Ida y vuelta simple: JS manda un texto, Python responde con eco."""
        return {
            "eco": f"Python recibió: {mensaje}",
            "hilo": threading.current_thread().name,
            "hora": time.strftime("%H:%M:%S"),
        }

    def probar_stream(self):
        """Simula el streaming del Paso 3: un hilo de fondo empuja 5 mensajes.

        Es la parte de mayor riesgo de la migración, así que se prueba desde
        el Paso 1: Python llamando a una función global de JS vía evaluate_js,
        desde un hilo que NO es el principal.
        """
        def _empujar():
            for i in range(1, 6):
                time.sleep(0.4)
                # SIEMPRE serializar los argumentos con json.dumps: los
                # literales de Python (True/False/None) no son JS válido.
                texto = json.dumps(f"mensaje {i} de 5 (empujado por Python)")
                ultimo = json.dumps(i == 5)
                ventana.evaluate_js(f"recibirEmpuje({texto}, {ultimo})")
        threading.Thread(target=_empujar, daemon=True).start()
        return "stream iniciado"

    def reportar(self, texto):
        """Deja rastro en la consola de Python (para verificación automática)."""
        print(f"[puente] {texto}", flush=True)
        return True


if __name__ == "__main__":
    ventana = webview.create_window(
        "Ascam — Paso 1: prueba del puente JS↔Python",
        RUTA_UI,
        js_api=Api(),
        width=560,
        height=460,
    )
    webview.start()
