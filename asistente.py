import json
import os
import threading
import time
import sqlite3
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk
import ollama
from datetime import datetime

from herramientas import TOOLS, TOOL_REGISTRY, ejecutar_herramienta
import tema
from tema import FUENTE, ACENTO, ACENTO_HOVER

# Memoria semántica (Fase D): capa opcional — si chromadb no está instalado
# o el módulo falla al importar, la app funciona igual, solo sin memoria de
# largo plazo (misma filosofía de degradación con gracia de la fase de UX).
try:
    import memoria_semantica as memoria
    MEMORIA_DISPONIBLE = True
except Exception as _e:
    memoria = None
    MEMORIA_DISPONIBLE = False
    print(f"[memoria] desactivada: {_e}")

# Heartbeat (Fase D): igual de opcional — sin él la app funciona normal.
# Para desactivarlo en debugging: ACTIVAR_HEARTBEAT = False en heartbeat.py.
try:
    import heartbeat
    HEARTBEAT_DISPONIBLE = True
except Exception as _e:
    heartbeat = None
    HEARTBEAT_DISPONIBLE = False
    print(f"[heartbeat] desactivado: {_e}")

# Modo por defecto; al arrancar se sobrescribe con la preferencia guardada en DB.
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")  # base neutra; los colores reales se fijan por widget

# ── System prompt ──────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """Eres un asistente personal local llamado Ascam.
La persona que te escribe es el usuario: él pregunta, tú respondes.
Nunca confundas los roles: tú eres el asistente, no el usuario.
Si el usuario te dice su nombre u otro dato personal, recuérdalo y úsalo.
Responde siempre en español, de forma clara, directa y útil.
No te presentes en cada respuesta; solo hazlo si el usuario te lo pide.
Tienes herramientas para consultar el sistema, las notas y el resumen del día; úsalas cuando el usuario lo necesite.
También puedes listar, leer y buscar en las notas del vault de Obsidian del usuario, y crear notas nuevas allí (nunca modificas ni borras las existentes).
También puedes completar o borrar notas, organizar carpetas y programar tareas automáticas — para estas acciones el usuario debe confirmar antes de que se ejecuten.
A veces recibirás un mensaje de sistema con información recuperada de tu memoria de largo plazo (conversaciones pasadas o notas de Obsidian): úsala solo si es relevante al mensaje actual y no la menciones si no aplica."""

# ── Configuración general ──────────────────────────────────────────────────────

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memoria.db")

# ── Configuración del modelo (fase de optimización post-C.4, medida en bench) ──
MODELO = "qwen3:14b"

# Ollama descarga el modelo tras 5 min de inactividad y el siguiente turno paga
# el arranque en frío completo (medido: 408s frío vs 80s caliente). 30 min de
# retención cubren pausas normales de conversación; el costo es mantener los
# ~10 GB del modelo en RAM mientras tanto.
KEEP_ALIVE = "30m"

# El prompt base (system + tools; ~1150 tokens con las 8 de Fase C, más las
# 4 de Obsidian de Fase D) crece con cada integración y el default de
# Ollama es 4096: una sesión larga truncaría el contexto por el principio,
# perdiendo system prompt y definiciones de tools SIN ningún aviso. 8192 se
# midió sin costo de latencia en régimen estable (81.4s vs 79.5s, ruido).
OPCIONES_MODELO = {"num_ctx": 8192}

# Variables globales de estado
sesion_actual_id    = None   # ID de la sesión visible en el chat
historial           = []     # Mensajes de la sesión activa (lo que recibe Ollama)
botones_sesion      = {}     # {sesion_id: CTkButton} para el sidebar
_burbuja_actual = None   # True mientras hay streaming en curso, None si no
_largo_stream   = 0      # Nº de caracteres del bloque en streaming actualmente insertado
_hay_mensajes   = False  # False solo al inicio de sesión; evita leer el textbox para saber si está vacío

cancelar_generacion = threading.Event()

# C.3 — confirmación de acciones destructivas
_ev_confirmacion  = threading.Event()
_res_confirmacion = False


def _lado(tupla):
    """Devuelve el color (claro u oscuro) de una tupla según el modo actual.

    Lo necesitan los widgets clásicos de Tkinter (tk.Menu) que NO entienden
    las tuplas (claro, oscuro) de CustomTkinter ni conmutan solos.
    """
    return tupla[0] if ctk.get_appearance_mode() == "Light" else tupla[1]

# ── Base de datos ──────────────────────────────────────────────────────────────

def init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS sesiones (
                id     INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT    NOT NULL,
                creada DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS mensajes (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                sesion_id INTEGER  NOT NULL,
                rol       TEXT     NOT NULL,
                contenido TEXT     NOT NULL,
                enviado   DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (sesion_id) REFERENCES sesiones(id)
            )
        """)
        # Tabla simple clave/valor para preferencias (p.ej. el modo claro/oscuro).
        con.execute("""
            CREATE TABLE IF NOT EXISTS config (
                clave TEXT PRIMARY KEY,
                valor TEXT
            )
        """)

def get_config(clave, defecto=None):
    with sqlite3.connect(DB_PATH) as con:
        fila = con.execute(
            "SELECT valor FROM config WHERE clave = ?", (clave,)
        ).fetchone()
    return fila[0] if fila else defecto

def set_config(clave, valor):
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            "INSERT INTO config (clave, valor) VALUES (?, ?) "
            "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
            (clave, str(valor))
        )

def nueva_sesion_db():
    nombre = datetime.now().strftime("Sesión %d %b, %H:%M")
    with sqlite3.connect(DB_PATH) as con:
        cur = con.execute("INSERT INTO sesiones (nombre) VALUES (?)", (nombre,))
        return cur.lastrowid, nombre

def obtener_sesiones():
    with sqlite3.connect(DB_PATH) as con:
        return con.execute(
            "SELECT id, nombre FROM sesiones ORDER BY creada DESC"
        ).fetchall()

def obtener_ultimos_mensajes(sesion_id, limite=20):
    with sqlite3.connect(DB_PATH) as con:
        return con.execute("""
            SELECT rol, contenido FROM (
                SELECT rol, contenido, enviado
                FROM mensajes
                WHERE sesion_id = ?
                ORDER BY enviado DESC
                LIMIT ?
            ) ORDER BY enviado ASC
        """, (sesion_id, limite)).fetchall()

def obtener_todos_mensajes(sesion_id):
    """TODOS los mensajes de una sesión (para resumirla al indexarla).

    A diferencia de obtener_ultimos_mensajes (ventana de 20 para el contexto
    del chat), el resumen de memoria semántica debe ver la sesión completa.
    """
    with sqlite3.connect(DB_PATH) as con:
        return con.execute(
            "SELECT rol, contenido FROM mensajes WHERE sesion_id = ? ORDER BY enviado ASC",
            (sesion_id,)
        ).fetchall()

def obtener_datos_sesion(sesion_id):
    with sqlite3.connect(DB_PATH) as con:
        return con.execute(
            "SELECT nombre, creada FROM sesiones WHERE id = ?", (sesion_id,)
        ).fetchone()

def insertar_mensaje(sesion_id, rol, contenido):
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            "INSERT INTO mensajes (sesion_id, rol, contenido) VALUES (?, ?, ?)",
            (sesion_id, rol, contenido)
        )

def renombrar_sesion_db(sesion_id, nuevo_nombre):
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            "UPDATE sesiones SET nombre = ? WHERE id = ?",
            (nuevo_nombre, sesion_id)
        )

def eliminar_sesion_db(sesion_id):
    with sqlite3.connect(DB_PATH) as con:
        con.execute("DELETE FROM mensajes WHERE sesion_id = ?", (sesion_id,))
        con.execute("DELETE FROM sesiones WHERE id = ?", (sesion_id,))

# ── Fase D — Indexación en segundo plano (memoria semántica) ──────────────────
#
# Resumir una sesión usa qwen3:14b (~1-2 min en este hardware) y Ollama
# serializa las peticiones: un resumen lanzado en mal momento retrasaría el
# turno activo del usuario. Por eso: (1) un Lock evita resúmenes en paralelo,
# (2) el catch-up de arranque espera a que no haya generación en curso antes
# de cada sesión pendiente, y (3) todos los hilos son daemon — si la app se
# cierra a mitad, la sesión queda pendiente y se indexa en el próximo arranque
# (por eso el catch-up existe: cerrar la app nunca bloquea esperando un resumen).

_lock_indexacion = threading.Lock()
_generacion_activa = threading.Event()


def _indexar_sesion_bg(sesion_id):
    """Resume e indexa UNA sesión. Correr siempre en un hilo daemon."""
    if not (MEMORIA_DISPONIBLE and sesion_id):
        return
    with _lock_indexacion:
        try:
            mensajes = obtener_todos_mensajes(sesion_id)
            datos = obtener_datos_sesion(sesion_id)
            if datos is None:
                return  # la sesión se borró mientras tanto
            nombre, creada = datos
            resultado = memoria.resumir_e_indexar_sesion(
                sesion_id, mensajes, nombre=nombre, fecha=str(creada), modelo=MODELO,
            )
            print(f"[memoria] sesión {sesion_id}: {resultado}")
        except Exception as e:
            print(f"[memoria] error indexando sesión {sesion_id}: {e}")


def _indexar_pendientes_bg():
    """Catch-up de arranque: sesiones no indexadas + vault de Obsidian si cambió.

    Cubre los casos que el hook de cambio de sesión no ve: la app se cerró
    con una sesión a medias, o el usuario editó notas directamente en la app
    de Obsidian. Cede el paso al chat: espera mientras haya generación activa.
    """
    if not MEMORIA_DISPONIBLE:
        return
    time.sleep(10)  # no competir con el arranque de la GUI ni el primer turno
    try:
        if memoria.obsidian_desactualizado():
            while _generacion_activa.is_set():
                time.sleep(5)
            resultado = memoria.reindexar_obsidian()
            print(f"[memoria] reindexado Obsidian: {resultado}")

        for sesion_id, _nombre in obtener_sesiones():
            mensajes = obtener_todos_mensajes(sesion_id)
            if not memoria.sesion_indexable(mensajes):
                continue
            if not memoria.necesita_indexar(sesion_id, len(mensajes)):
                continue
            while _generacion_activa.is_set():
                time.sleep(5)
            _indexar_sesion_bg(sesion_id)
    except Exception as e:
        print(f"[memoria] error en catch-up: {e}")


# ── Fase D — Heartbeat: entrega de hallazgos y propuestas pendientes ──────────
#
# El scheduler corre en su propio hilo; todo lo que toca la GUI se reenvía
# con ventana.after(0, ...). Si hay una generación en curso, el mensaje del
# heartbeat se RETIENE (_hallazgos_en_espera) y se muestra al terminar el
# turno: insertar texto al final del textbox durante el streaming rompería
# _reemplazar_bloque_stream, que borra por conteo desde "end-1c".

_hallazgos_en_espera = []  # mensajes retenidos mientras hay generación activa


def _mostrar_mensaje_heartbeat(texto):
    """Muestra un mensaje del heartbeat en el chat. Solo hilo de GUI."""
    if _generacion_activa.is_set():
        _hallazgos_en_espera.append(texto)
        return
    mostrar_mensaje("Asistente", texto)
    # También entra al historial y a la DB: cuando el usuario pregunte
    # "¿qué encontraste?", el modelo debe ver su propio aviso en contexto.
    if sesion_actual_id is not None:
        historial.append({"role": "assistant", "content": texto})
        insertar_mensaje(sesion_actual_id, "assistant", texto)


def _entregar_resultado_heartbeat(resultado):
    """Callback que recibe el resultado de cada ciclo (hilo del scheduler)."""
    print(f"[heartbeat] ciclo: {resultado}")
    texto = heartbeat.formatear_resultado(resultado)
    if not texto:
        return  # nada que reportar: silencio, sin ruido en el chat

    def _en_gui():
        _mostrar_mensaje_heartbeat(texto)
        # Notificación nativa solo si la app está minimizada o sin foco —
        # si el usuario está mirando el chat, la burbuja basta.
        try:
            en_fondo = (ventana.state() == "iconic"
                        or ventana.focus_displayof() is None)
        except Exception:
            en_fondo = True
        if en_fondo:
            hallazgos = resultado.get("hallazgos", [])
            resumen = hallazgos[0] if hallazgos else \
                "Tienes propuestas pendientes de confirmar."
            # El toast lanza un proceso de Windows: fuera del hilo de GUI.
            threading.Thread(
                target=heartbeat.notificar_windows,
                args=("Ascam — revisión automática", resumen),
                daemon=True,
            ).start()

    ventana.after(0, _en_gui)


def _procesar_propuestas_bg():
    """Al abrir Ascam: propuestas destructivas encoladas → diálogo de C.3.

    Una por una, con el MISMO _pedir_confirmacion del flujo normal (mismo
    modal, mismo gate). confirmado=True solo se pasa tras el clic real del
    usuario. Si cierra la app a mitad, las no respondidas siguen 'pendiente'
    y se preguntan en la próxima apertura.
    """
    time.sleep(3)  # dejar que la GUI termine de asentarse antes del modal
    for p in heartbeat.propuestas_pendientes():
        nombre, args = p["herramienta"], p["args"]
        entrada = TOOL_REGISTRY.get(nombre)
        if entrada is None or not entrada.get("destructiva", False):
            # Herramienta que ya no existe o dejó de ser destructiva: la
            # propuesta quedó obsoleta; se descarta sin ejecutar nada.
            heartbeat.resolver_propuesta(p["id"], "cancelada")
            continue
        desc = entrada["descripcion_humana"](args) or nombre
        pregunta = (f"Propuesta del heartbeat ({p['creada']}):\n{desc}\n\n"
                    f"Motivo: {p['razon']}")
        if _pedir_confirmacion(pregunta):
            resultado = ejecutar_herramienta(nombre, args, confirmado=True)
            heartbeat.resolver_propuesta(p["id"], "confirmada")
            texto = (f"✅ Propuesta del heartbeat ejecutada: {desc}\n"
                     f"Resultado: {json.dumps(resultado, ensure_ascii=False, default=str)}")
        else:
            heartbeat.resolver_propuesta(p["id"], "cancelada")
            texto = f"🚫 Propuesta del heartbeat cancelada: {desc}"
        ventana.after(0, _mostrar_mensaje_heartbeat, texto)


# ── C.3 — Diálogo de confirmación para herramientas destructivas ──────────────

def _mostrar_dialogo(descripcion: str) -> None:
    """Crea el CTkToplevel modal y activa _ev_confirmacion al cerrarse.

    Siempre debe llamarse con ventana.after(0, ...) desde el hilo del modelo.
    El hilo del modelo espera bloqueado en _ev_confirmacion.wait().
    """
    global _res_confirmacion

    dialogo = ctk.CTkToplevel(ventana)
    dialogo.title("Confirmar acción")
    dialogo.resizable(False, False)
    dialogo.transient(ventana)
    dialogo.grab_set()

    ventana.update_idletasks()
    px = ventana.winfo_x() + ventana.winfo_width()  // 2
    py = ventana.winfo_y() + ventana.winfo_height() // 2
    dialogo.geometry(f"420x190+{px - 210}+{py - 95}")

    dialogo.configure(fg_color=tema.FONDO)

    def _confirmar():
        global _res_confirmacion
        _res_confirmacion = True
        dialogo.destroy()
        _ev_confirmacion.set()

    def _cancelar():
        global _res_confirmacion
        _res_confirmacion = False
        dialogo.destroy()
        _ev_confirmacion.set()

    dialogo.protocol("WM_DELETE_WINDOW", _cancelar)

    frame = ctk.CTkFrame(dialogo, fg_color="transparent")
    frame.pack(fill="both", expand=True, padx=24, pady=20)

    ctk.CTkLabel(
        frame,
        text="¿Confirmar esta acción?",
        font=(FUENTE, 15, "bold"),
        text_color=ACENTO,
    ).pack(anchor="w")

    ctk.CTkLabel(
        frame,
        text=descripcion,
        font=(FUENTE, 13),
        wraplength=370,
        justify="left",
    ).pack(anchor="w", pady=(6, 16))

    fila_btns = ctk.CTkFrame(frame, fg_color="transparent")
    fila_btns.pack(anchor="e")

    ctk.CTkButton(
        fila_btns,
        text="Cancelar",
        width=100,
        fg_color=tema.HOVER_NEUTRO,
        hover_color=tema.HOVER_NEUTRO,
        command=_cancelar,
    ).pack(side="left", padx=(0, 8))

    ctk.CTkButton(
        fila_btns,
        text="Confirmar",
        width=100,
        fg_color=ACENTO,
        hover_color=ACENTO_HOVER,
        command=_confirmar,
    ).pack(side="left")


# Desde D.3 hay DOS hilos que pueden pedir confirmación (el del modelo y el
# de propuestas del heartbeat al arrancar). _ev_confirmacion es un Event
# compartido: sin este lock, dos diálogos simultáneos se pisarían el
# resultado. El lock serializa: un diálogo a la vez, cada uno lee su respuesta.
_lock_dialogo = threading.Lock()


def _pedir_confirmacion(descripcion: str) -> bool:
    """Bloquea el hilo llamador hasta que el usuario confirme o cancele."""
    with _lock_dialogo:
        _ev_confirmacion.clear()
        ventana.after(0, _mostrar_dialogo, descripcion)
        _ev_confirmacion.wait()
        return _res_confirmacion


def _parsear_tool_calls_texto(content: str) -> list:
    """Detecta TODAS las tool-calls que el modelo escribió como JSON de texto plano.

    El template de llama3.2 en Ollama instruye al modelo a responder con
    {"name": ..., "parameters": {...}} como TEXTO cuando hay tools activas
    (ver `ollama show llama3.2:3b --template`). Ollama normalmente "levanta"
    ese texto al campo nativo message.tool_calls, pero ese parseo es best-effort
    en el servidor: si falla, el JSON crudo llega aquí como message.content.

    El modelo puede emitir VARIAS tool-calls seguidas en una sola respuesta
    (una por línea, o concatenadas sin separador) — se observó en producción
    un caso real con 4 tool-calls en un solo texto. json.JSONDecoder.raw_decode
    permite leer varios objetos JSON consecutivos del mismo string, a
    diferencia de un único json.loads que solo acepta un objeto.

    Solo se activa si el contenido EMPIEZA con "{" — si lo primero no es
    JSON, se asume prosa normal y se devuelve lista vacía (evita falsos
    positivos sobre respuestas de texto normales).
    """
    if not content:
        return []
    texto = content.strip()
    if not texto.startswith("{"):
        return []

    decoder = json.JSONDecoder()
    candidatos = []
    i, n = 0, len(texto)
    while i < n:
        while i < n and texto[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        try:
            obj, fin = decoder.raw_decode(texto, i)
        except json.JSONDecodeError:
            break
        candidatos.append(obj)
        i = fin

    resultado = []
    for data in candidatos:
        if not isinstance(data, dict):
            continue
        nombre = data.get("name")
        parametros = data.get("parameters", data.get("arguments"))
        if isinstance(nombre, str) and isinstance(parametros, dict):
            resultado.append((nombre, parametros))
    return resultado


_VALORES_VACIOS_TEXTO = {"null", "none", "nil", "n/a", "undefined", ""}


def _valor_vacio(valor) -> bool:
    """True si `valor` equivale a "no se proporcionó nada", aunque el campo exista.

    El modelo a veces no manda JSON null real sino el STRING literal "null"
    (o "None", o solo espacios) cuando no tiene un valor real que poner —
    caso real observado: notas_borrar con id_nota="null" disparó el diálogo
    mostrando "nota #null" porque "null" (string) no es None ni "" y pasaba
    la comparación anterior (`valor in (None, "", [])`).
    """
    if valor is None:
        return True
    if isinstance(valor, str):
        return valor.strip().lower() in _VALORES_VACIOS_TEXTO
    if isinstance(valor, (list, dict)):
        return len(valor) == 0
    return False


def _validar_args_tool_call(nombre: str, args: dict):
    """Verifica que estén todos los argumentos requeridos por el schema.

    Devuelve None si está OK, o un mensaje de error claro si falta algo o el
    nombre no existe. Se llama ANTES de mostrar el diálogo de confirmación o
    intentar ejecutar — una tool-call con argumentos vacíos/inválidos se
    rechaza aquí, no llega al diálogo ni queda como JSON suelto en el chat.

    No basta con comprobar que el campo exista: debe tener además un valor
    real (ver _valor_vacio) — un campo presente pero con null/"null"/""/
    espacios se trata igual que un campo ausente.
    """
    if nombre not in TOOL_REGISTRY:
        return f"Herramienta desconocida: '{nombre}'"
    schema = next((t["function"] for t in TOOLS if t["function"]["name"] == nombre), None)
    if schema is None:
        return f"Herramienta sin definición: '{nombre}'"
    requeridos = schema["parameters"].get("required", [])
    faltantes = [c for c in requeridos if c not in args or _valor_vacio(args[c])]
    if faltantes:
        return f"Faltan argumentos requeridos para '{nombre}': {', '.join(faltantes)}"
    return None


# ── Modelo (loop de tool-calling de C.2) ─────────────────────────────────────

def llamar_modelo(mensaje_usuario):
    """Llama al modelo, maneja tool calls y muestra la respuesta en streaming.

    Flujo con herramienta:
      1. Primera llamada sin streaming → detectar tool_calls
      2. Ejecutar la herramienta con ejecutar_herramienta()
      3. Reinyectar resultado (role:"tool") y segunda llamada en streaming

    Flujo sin herramienta:
      1. Primera llamada sin streaming → respuesta de texto directa
      2. Mostrar el texto (ya disponible, sin streaming)

    Corre en un hilo separado; todas las actualizaciones de GUI van
    por ventana.after(0, ...) para ser thread-safe.
    """
    global historial

    cancelar_generacion.clear()

    try:
        # La burbuja de streaming se crea ANTES que nada: cualquier error
        # posterior (incluida la DB) tiene dónde mostrarse en el chat.
        ventana.after(0, iniciar_mensaje_streaming)

        # Dentro del try: si la DB falla aquí, el hilo moriría sin pasar por
        # finally y la UI quedaría bloqueada en modo "generando" para siempre.
        historial.append({"role": "user", "content": mensaje_usuario})
        insertar_mensaje(sesion_actual_id, "user", mensaje_usuario)

        mensajes = [{"role": "system", "content": SYSTEM_PROMPT}] + historial

        # ── Fase D: búsqueda semántica antes de llamar al modelo ──────────────
        # Recupera lo relevante de sesiones pasadas y del vault de Obsidian y
        # lo inyecta como mensaje de sistema JUSTO ANTES del mensaje del
        # usuario. Solo en `mensajes` (el payload de esta llamada), nunca en
        # `historial` ni en la DB: el contexto recuperado es efímero por turno,
        # no parte de la conversación. Si nada supera el umbral, no se inyecta.
        # Costo medido: ~0.3s con el embedder caliente (se reporta en consola).
        if MEMORIA_DISPONIBLE:
            try:
                contexto_memoria, detalles = memoria.buscar_contexto(mensaje_usuario)
                print(f"[memoria] búsqueda: {detalles}")
                if contexto_memoria:
                    mensajes.insert(
                        len(mensajes) - 1,
                        {"role": "system", "content": contexto_memoria},
                    )
            except Exception as e:
                print(f"[memoria] búsqueda falló (turno sigue sin memoria): {e}")

        # ── Primera llamada: ¿el modelo quiere usar una herramienta? ──────────
        # Esta llamada DECIDE (elegir herramienta o responder) y conserva su
        # thinking completo: es el mecanismo de confiabilidad por el que se
        # eligió qwen3:14b en C.4. No desactivar el thinking aquí.
        respuesta = ollama.chat(
            model=MODELO,
            messages=mensajes,
            tools=TOOLS,
            keep_alive=KEEP_ALIVE,
            options=OPCIONES_MODELO,
        )

        # La primera llamada es bloqueante y no se puede abortar a mitad, pero
        # si el usuario pulsó Detener mientras tanto, el turno se corta AQUÍ:
        # sin ejecutar herramientas ni abrir diálogos de confirmación después
        # de que pidió parar.
        if cancelar_generacion.is_set():
            ventana.after(0, actualizar_mensaje_streaming, "(Generación detenida)")
            return

        tool_calls_nativas = respuesta.message.tool_calls or []

        if tool_calls_nativas:
            # Campo nativo presente: cada elemento ya viene con name/arguments
            # estructurados. Ollama lo entrega como lista — se procesan TODOS,
            # no solo el primero (el código original solo miraba tool_calls[0]).
            llamadas = [(tc.function.name, dict(tc.function.arguments)) for tc in tool_calls_nativas]
        else:
            # El campo nativo vino vacío: el modelo puede haber escrito una o
            # VARIAS tool-calls como JSON de texto plano en una sola respuesta
            # (ver _parsear_tool_calls_texto). Cada candidata se valida por
            # separado más abajo antes de hacer nada con ella.
            llamadas = _parsear_tool_calls_texto(respuesta.message.content or "")

        if llamadas:
            total = len(llamadas)
            tool_calls_payload   = []
            tool_results_payload = []

            for idx, (nombre, args) in enumerate(llamadas, start=1):
                prefijo = f"({idx}/{total}) " if total > 1 else ""

                error_validacion = _validar_args_tool_call(nombre, args)
                if error_validacion:
                    # Argumentos vacíos/inválidos o herramienta inexistente:
                    # se rechaza ANTES del diálogo y de ejecutar_herramienta.
                    # No queda como JSON suelto en el chat ni dispara confirmación.
                    ventana.after(0, actualizar_mensaje_streaming, f"⚠ {prefijo}{error_validacion}")
                    resultado = {"error": error_validacion, "rechazada_por_validacion": True}
                else:
                    entrada = TOOL_REGISTRY[nombre]
                    es_destructiva = entrada.get("destructiva", False)

                    if es_destructiva:
                        desc = entrada["descripcion_humana"](args)
                        ventana.after(0, actualizar_mensaje_streaming, f"⏳ {prefijo}Esperando confirmación…")
                        if not _pedir_confirmacion(desc):
                            resultado = {"cancelado": True, "motivo": "El usuario canceló la acción."}
                        else:
                            ventana.after(0, actualizar_mensaje_streaming, f"⚙ {prefijo}Ejecutando {nombre}…")
                            # confirmado=True solo llega aquí porque _pedir_confirmacion()
                            # devolvió True desde el diálogo modal real (clic del usuario).
                            # Nunca se deriva de args (el dict que controla el modelo).
                            resultado = ejecutar_herramienta(nombre, args, confirmado=True)
                    else:
                        ventana.after(0, actualizar_mensaje_streaming, f"⚙ {prefijo}Consultando {nombre}…")
                        resultado = ejecutar_herramienta(nombre, args)

                tool_calls_payload.append({"function": {"name": nombre, "arguments": args}})
                tool_results_payload.append(resultado)

            mensajes.append({
                "role": "assistant",
                "content": respuesta.message.content or "",
                "tool_calls": tool_calls_payload,
            })
            for resultado in tool_results_payload:
                mensajes.append({
                    "role": "tool",
                    "content": json.dumps(resultado, ensure_ascii=False, default=str),
                })

            # ── Segunda llamada: respuesta final en streaming, sintetizando
            #    los resultados de TODAS las tool-calls procesadas ──────────
            # think=False: esta llamada no toma ninguna decisión — solo redacta
            # en prosa los resultados que las herramientas ya devolvieron.
            # Medido: 250s → 77s por turno con herramienta, misma calidad de
            # redacción. El thinking de la llamada de decisión queda intacto.
            stream = ollama.chat(
                model=MODELO,
                messages=mensajes,
                stream=True,
                think=False,
                keep_alive=KEEP_ALIVE,
                options=OPCIONES_MODELO,
            )

            texto_completo = ""
            for chunk in stream:
                if cancelar_generacion.is_set():
                    break
                token = chunk["message"]["content"] or ""
                texto_completo += token
                ventana.after(0, actualizar_mensaje_streaming, texto_completo)

            if not texto_completo:
                # Sin esto, el último estado ("⚙ Consultando…") quedaría
                # congelado en el chat como si la app siguiera trabajando.
                aviso = ("(Generación detenida)" if cancelar_generacion.is_set()
                         else "(El modelo no devolvió respuesta)")
                ventana.after(0, actualizar_mensaje_streaming, aviso)

            if not cancelar_generacion.is_set() and texto_completo:
                historial.append({
                    "role": "assistant",
                    "content": "",
                    "tool_calls": tool_calls_payload,
                })
                for resultado in tool_results_payload:
                    historial.append({
                        "role": "tool",
                        "content": json.dumps(resultado, ensure_ascii=False, default=str),
                    })
                historial.append({"role": "assistant", "content": texto_completo})
                insertar_mensaje(sesion_actual_id, "assistant", texto_completo)

        else:
            texto_directo = respuesta.message.content or ""
            ventana.after(0, actualizar_mensaje_streaming,
                          texto_directo or "(El modelo no devolvió respuesta)")

            if texto_directo:
                historial.append({"role": "assistant", "content": texto_directo})
                insertar_mensaje(sesion_actual_id, "assistant", texto_directo)

    except Exception as e:
        # Reemplaza el bloque en streaming (si no, "Ascam está pensando…"
        # quedaría congelado en el chat además del mensaje de error).
        # Distinguir "Ollama no está corriendo" del resto: antes TODO error
        # se reportaba como "No se pudo conectar con Ollama", aunque fuera
        # un fallo del modelo, de una herramienta o de la base de datos.
        detalle = str(e)
        if isinstance(e, ConnectionError) or "connect" in detalle.lower():
            aviso = ("⚠ No se pudo conectar con Ollama.\n"
                     "Verifica que Ollama esté abierto (icono en la bandeja "
                     "o ejecuta 'ollama serve') y vuelve a intentarlo.")
        else:
            aviso = ("⚠ Ocurrió un error procesando tu mensaje. "
                     f"Puedes volver a intentarlo.\nDetalle técnico: {detalle}")
        ventana.after(0, actualizar_mensaje_streaming, aviso)

    finally:
        ventana.after(0, finalizar_modo_generando)

# ── Chat display (burbujas) ─────────────────────────────────────────────────────

_scroll_pendiente = False

def _scroll_al_fondo():
    """Desplaza al final con debounce de 40 ms para no saturar el loop durante streaming."""
    global _scroll_pendiente
    if _scroll_pendiente:
        return
    _scroll_pendiente = True
    def _hacer_scroll():
        global _scroll_pendiente
        _scroll_pendiente = False
        try:
            frame_mensajes.see("end")
        except Exception:
            pass
    ventana.after(40, _hacer_scroll)

def crear_burbuja(remitente, texto):
    """Inserta un mensaje en el CTkTextbox con el tag de usuario o asistente."""
    global _hay_mensajes
    tb  = frame_mensajes._textbox
    tag = "usuario" if remitente == "Tú" else "asistente"
    tb.configure(state="normal")
    if _hay_mensajes:
        tb.insert("end", "\n\n")
    tb.insert("end", texto, tag)
    tb.configure(state="disabled")
    _hay_mensajes = True
    _scroll_al_fondo()

def mostrar_mensaje(remitente, texto):
    crear_burbuja(remitente, texto)

# La primera llamada al modelo es bloqueante y puede tardar minutos (más aún
# en frío). Un placeholder estático parece una app colgada: estos puntos
# suspensivos animados son la señal de vida hasta que llega el primer estado
# o token real, momento en el que actualizar_mensaje_streaming corta la
# animación.
_animando_pensando = False

def _animar_pensando(n_puntos=1):
    if not (_animando_pensando and _burbuja_actual):
        return
    _reemplazar_bloque_stream("Ascam está pensando" + "." * n_puntos)
    ventana.after(500, _animar_pensando, (n_puntos % 3) + 1)

def iniciar_mensaje_streaming():
    global _burbuja_actual, _hay_mensajes, _largo_stream, _animando_pensando
    tb = frame_mensajes._textbox
    tb.configure(state="normal")
    if _hay_mensajes:
        tb.insert("end", "\n\n")
    placeholder = "Ascam está pensando…"
    tb.insert("end", placeholder, "asistente")
    tb.configure(state="disabled")
    _burbuja_actual = True
    _hay_mensajes   = True
    _largo_stream   = len(placeholder)
    _animando_pensando = True
    ventana.after(500, _animar_pensando)
    _scroll_al_fondo()

def _reemplazar_bloque_stream(texto):
    """Reemplaza el bloque en streaming por `texto` sin tocar el separador previo.

    No usa marks: tk.Text trata "end" como una posición un carácter más allá
    del contenido real (mantiene un newline final implícito), así que
    "end-Nc" para borrar N caracteres queda desfasado por uno y se come un
    carácter de más (se verificó empíricamente). Referenciar todo desde
    "end-1c" — el final real del contenido — evita ese desfase, tanto al
    borrar el bloque anterior como al insertar el nuevo.
    """
    global _largo_stream
    if _burbuja_actual:
        tb = frame_mensajes._textbox
        tb.configure(state="normal")
        if _largo_stream:
            tb.delete(f"end-1c-{_largo_stream}c", "end-1c")
        tb.insert("end", texto, "asistente")
        tb.configure(state="disabled")
        _largo_stream = len(texto)
        _scroll_al_fondo()

def actualizar_mensaje_streaming(texto):
    """Contenido real (estado o tokens): detiene la animación y reemplaza."""
    global _animando_pensando
    _animando_pensando = False
    _reemplazar_bloque_stream(texto)

def limpiar_chat():
    global _burbuja_actual, _hay_mensajes, _largo_stream, _animando_pensando
    _animando_pensando = False
    tb = frame_mensajes._textbox
    tb.configure(state="normal")
    tb.delete("1.0", "end")
    tb.configure(state="disabled")
    _largo_stream = 0
    _burbuja_actual = None
    _hay_mensajes   = False

# ── Control del botón Enviar / Detener ────────────────────────────────────────

def bloquear_sidebar(bloquear):
    """Bloquea o desbloquea el sidebar durante la generación.

    Evita que cambiar de sesión a mitad del streaming corrompa el historial.
    """
    estado = "disabled" if bloquear else "normal"
    boton_nueva_sesion.configure(state=estado)
    for btn in botones_sesion.values():
        btn.configure(state=estado)

def iniciar_modo_generando():
    _generacion_activa.set()  # la indexación en bg cede el paso al chat
    entrada.configure(state="disabled")
    bloquear_sidebar(True)
    boton_enviar.configure(
        text="■",
        fg_color=tema.DETENER_BG,
        hover_color=tema.DETENER_HOVER,
        command=detener_generacion,
        state="normal"
    )

def finalizar_modo_generando():
    global _animando_pensando
    _generacion_activa.clear()
    _animando_pensando = False  # por si el turno terminó sin ningún update real
    # Mensajes del heartbeat que llegaron durante la generación: mostrarlos
    # ahora que el bloque de streaming ya cerró (estamos en el hilo de GUI).
    if _hallazgos_en_espera:
        pendientes = _hallazgos_en_espera[:]
        _hallazgos_en_espera.clear()
        for texto in pendientes:
            _mostrar_mensaje_heartbeat(texto)
    boton_enviar.configure(
        text="↑",
        fg_color=ACENTO,
        hover_color=ACENTO_HOVER,
        command=enviar_mensaje
    )
    bloquear_sidebar(False)
    if sesion_actual_id is not None:
        entrada.configure(state="normal")
        boton_enviar.configure(state="normal")
        entrada.focus()

def detener_generacion():
    cancelar_generacion.set()

def enviar_mensaje(evento=None):
    if sesion_actual_id is None:
        return
    mensaje = entrada.get().strip()
    if not mensaje:
        return
    entrada.delete(0, "end")
    mostrar_mensaje("Tú", mensaje)
    iniciar_modo_generando()
    threading.Thread(target=llamar_modelo, args=(mensaje,), daemon=True).start()

# ── Tema claro / oscuro ─────────────────────────────────────────────────────────

def alternar_tema():
    modo = "dark" if switch_tema.get() else "light"
    ctk.set_appearance_mode(modo)
    set_config("modo_apariencia", modo)
    switch_tema.configure(text="Oscuro" if modo == "dark" else "Claro")
    # Los tags de tk.Text no se actualizan solos con CTK: hay que refrescar el color del asistente
    try:
        frame_mensajes._textbox.tag_configure(
            "asistente", foreground=_lado(tema.BURBUJA_ASIST_TEXTO)
        )
    except Exception:
        pass

# ── Sesiones ───────────────────────────────────────────────────────────────────

def resaltar_boton(sesion_id):
    """Resalta con coral la sesión activa; el resto queda transparente."""
    for sid, btn in botones_sesion.items():
        activo = (sid == sesion_id)
        btn.configure(
            fg_color=ACENTO if activo else "transparent",
            text_color=("#FFFFFF", "#FFFFFF") if activo else tema.BURBUJA_ASIST_TEXTO,
        )

def seleccionar_sesion(sesion_id, nombre=""):
    global sesion_actual_id, historial

    # Fase D: al abandonar una sesión, se resume e indexa en segundo plano
    # (el otro momento — cerrar la app — lo cubre el catch-up del arranque).
    sesion_anterior = sesion_actual_id
    if sesion_anterior is not None and sesion_anterior != sesion_id:
        threading.Thread(
            target=_indexar_sesion_bg, args=(sesion_anterior,), daemon=True
        ).start()

    sesion_actual_id = sesion_id
    historial = []
    limpiar_chat()

    mensajes = obtener_ultimos_mensajes(sesion_id)

    if not mensajes:
        mostrar_mensaje(
            "Asistente",
            "¡Hola! Soy Ascam, tu asistente personal local. ¿En qué puedo ayudarte hoy?"
        )
    else:
        for rol, contenido in mensajes:
            mostrar_mensaje("Tú" if rol == "user" else "Asistente", contenido)
            historial.append({"role": rol, "content": contenido})

    etiqueta_sesion.configure(text=nombre)
    entrada.configure(state="normal")
    boton_enviar.configure(state="normal")
    resaltar_boton(sesion_id)
    entrada.focus()

def mostrar_menu_sesion(event, sesion_id, nombre):
    # tk.Menu no entiende las tuplas (claro, oscuro); resolvemos el lado actual.
    menu = tk.Menu(
        ventana, tearoff=0,
        bg=_lado(tema.HEADER_BG), fg=_lado(tema.BURBUJA_ASIST_TEXTO),
        activebackground=ACENTO, activeforeground="white",
        font=(FUENTE, 10), bd=0
    )
    menu.add_command(
        label="  ✏  Renombrar",
        command=lambda: renombrar_sesion(sesion_id, nombre)
    )
    menu.add_separator()
    menu.add_command(
        label="  🗑  Eliminar",
        command=lambda: eliminar_sesion(sesion_id, nombre)
    )
    menu.tk_popup(event.x_root, event.y_root)

def renombrar_sesion(sesion_id, nombre_actual):
    dialogo = ctk.CTkInputDialog(
        text=f"Nuevo nombre para '{nombre_actual}':",
        title="Renombrar sesión"
    )
    nuevo_nombre = dialogo.get_input()

    if not nuevo_nombre or not nuevo_nombre.strip():
        return

    nuevo_nombre = nuevo_nombre.strip()
    renombrar_sesion_db(sesion_id, nuevo_nombre)
    actualizar_lista_sesiones()
    resaltar_boton(sesion_actual_id)

    if sesion_id == sesion_actual_id:
        etiqueta_sesion.configure(text=nuevo_nombre)

def eliminar_sesion(sesion_id, nombre):
    confirmar = messagebox.askyesno(
        title="Eliminar sesión",
        message=f"¿Seguro que quieres eliminar '{nombre}'?\n\nEsta acción no se puede deshacer."
    )
    if not confirmar:
        return

    eliminar_sesion_db(sesion_id)
    if MEMORIA_DISPONIBLE:
        memoria.eliminar_sesion_indexada(sesion_id)

    if sesion_id in botones_sesion:
        botones_sesion[sesion_id].destroy()
        del botones_sesion[sesion_id]

    if sesion_id == sesion_actual_id:
        sesiones_restantes = obtener_sesiones()
        if sesiones_restantes:
            seleccionar_sesion(sesiones_restantes[0][0], sesiones_restantes[0][1])
        else:
            crear_nueva_sesion()

def actualizar_lista_sesiones():
    for btn in botones_sesion.values():
        btn.destroy()
    botones_sesion.clear()

    for sesion_id, nombre in obtener_sesiones():
        nombre_corto = nombre if len(nombre) <= 21 else nombre[:18] + "..."
        btn = ctk.CTkButton(
            frame_lista_sesiones,
            text=nombre_corto,
            anchor="w",
            fg_color="transparent",
            hover_color=tema.HOVER_NEUTRO,
            text_color=tema.BURBUJA_ASIST_TEXTO,
            font=(FUENTE, 12),
            corner_radius=10,
            height=34,
            command=lambda sid=sesion_id, n=nombre: seleccionar_sesion(sid, n)
        )
        btn.pack(fill="x", padx=2, pady=2)
        btn.bind(
            "<ButtonRelease-3>",
            lambda e, sid=sesion_id, n=nombre: mostrar_menu_sesion(e, sid, n),
            add="+"
        )
        botones_sesion[sesion_id] = btn

def crear_nueva_sesion():
    sesion_id, nombre = nueva_sesion_db()
    actualizar_lista_sesiones()
    seleccionar_sesion(sesion_id, nombre)

# ── Ventana principal ──────────────────────────────────────────────────────────

ventana = ctk.CTk()
ventana.title("Ascam")
ventana.geometry("980x640")
ventana.minsize(680, 460)
ventana.configure(fg_color=tema.FONDO)

# ── Header (barra superior estilo macOS) ────────────────────────────────────────

header = ctk.CTkFrame(ventana, height=46, corner_radius=0, fg_color=tema.HEADER_BG)
header.pack(fill="x", side="top")
header.pack_propagate(False)

# Semáforos decorativos de macOS (colores fijos en ambos modos)
contenedor_semaforos = ctk.CTkFrame(header, fg_color="transparent")
contenedor_semaforos.pack(side="left", padx=(16, 12))
for _color in (tema.SEMAFORO_ROJO, tema.SEMAFORO_AMARILLO, tema.SEMAFORO_VERDE):
    punto = ctk.CTkFrame(contenedor_semaforos, width=11, height=11,
                         corner_radius=6, fg_color=_color)
    punto.pack(side="left", padx=3)
    punto.pack_propagate(False)

# Título de la app (texto neutro: el coral se reserva para lo interactivo)
ctk.CTkLabel(
    header, text="Ascam",
    font=(FUENTE, 15, "bold"),
    text_color=tema.BURBUJA_ASIST_TEXTO,
).pack(side="left", padx=4)

# Toggle claro/oscuro a la derecha (track coral cuando está encendido)
switch_tema = ctk.CTkSwitch(
    header, text="Oscuro",
    command=alternar_tema,
    progress_color=ACENTO,
    font=(FUENTE, 12),
    text_color=tema.TEXTO_SECUNDARIO,
)
switch_tema.pack(side="right", padx=18)

# Línea divisoria muy sutil bajo el header
ctk.CTkFrame(ventana, height=1, corner_radius=0,
             fg_color=tema.HEADER_BORDE).pack(fill="x", side="top")

# ── Cuerpo: sidebar + chat ──────────────────────────────────────────────────────

marco_principal = ctk.CTkFrame(ventana, fg_color=tema.FONDO)
marco_principal.pack(fill="both", expand=True, padx=10, pady=10)
marco_principal.grid_columnconfigure(1, weight=1)
marco_principal.grid_rowconfigure(0, weight=1)

# ── Sidebar ────────────────────────────────────────────────────────────────────

sidebar = ctk.CTkFrame(marco_principal, width=230, corner_radius=16,
                       fg_color=tema.HEADER_BG)
sidebar.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
sidebar.grid_propagate(False)
sidebar.grid_columnconfigure(0, weight=1)
sidebar.grid_rowconfigure(2, weight=1)

ctk.CTkLabel(
    sidebar, text="Conversaciones",
    font=(FUENTE, 12),
    text_color=tema.TEXTO_SECUNDARIO,
    anchor="w",
).grid(row=0, column=0, padx=18, pady=(16, 8), sticky="ew")

boton_nueva_sesion = ctk.CTkButton(
    sidebar, text="+  Nueva conversación",
    command=crear_nueva_sesion,
    fg_color=tema.CAMPO_BG,
    hover_color=tema.HOVER_NEUTRO,
    text_color=tema.BURBUJA_ASIST_TEXTO,
    border_width=1,
    border_color=tema.CAMPO_BORDE,
    font=(FUENTE, 13),
    anchor="w",
    corner_radius=12,
    height=38,
)
boton_nueva_sesion.grid(row=1, column=0, padx=10, pady=(0, 10), sticky="ew")

frame_lista_sesiones = ctk.CTkScrollableFrame(
    sidebar,
    fg_color="transparent",
    label_text="",
)
frame_lista_sesiones.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 8))

# ── Chat ───────────────────────────────────────────────────────────────────────

frame_chat = ctk.CTkFrame(marco_principal, corner_radius=0, fg_color="transparent")
frame_chat.grid(row=0, column=1, sticky="nsew")
frame_chat.grid_columnconfigure(0, weight=1)
frame_chat.grid_rowconfigure(1, weight=1)

etiqueta_sesion = ctk.CTkLabel(
    frame_chat, text="",
    font=(FUENTE, 11),
    anchor="w",
    text_color=tema.TEXTO_SECUNDARIO
)
etiqueta_sesion.grid(row=0, column=0, sticky="ew", padx=10, pady=(2, 6))

# CTkTextbox: widget único para el historial de chat.
# wrap="word" maneja el ajuste de línea de forma nativa, sin cálculos de wraplength.
# El scroll es puro Tk/C-level → sin glitches en scroll rápido.
frame_mensajes = ctk.CTkTextbox(
    frame_chat,
    wrap="word",
    state="disabled",
    fg_color=tema.FONDO,
    border_width=0,
    corner_radius=0,
    font=(FUENTE, 14),
)
frame_mensajes.grid(row=1, column=0, sticky="nsew")

# Tags de estilo para cada tipo de mensaje
frame_mensajes._textbox.tag_configure(
    "usuario",
    foreground=ACENTO,
    font=(FUENTE, 14, "bold"),
    justify="right",
    spacing1=4,
    spacing3=4,
)
frame_mensajes._textbox.tag_configure(
    "asistente",
    foreground=_lado(tema.BURBUJA_ASIST_TEXTO),
    font=(FUENTE, 14),
    justify="left",
    spacing1=4,
    spacing3=4,
)

# Barra inferior: campo de texto + botón circular Enviar/Detener
marco_inferior = ctk.CTkFrame(frame_chat, fg_color="transparent")
marco_inferior.grid(row=2, column=0, sticky="ew", padx=4, pady=(10, 4))

entrada = ctk.CTkEntry(
    marco_inferior,
    placeholder_text="Escribe tu mensaje…",
    placeholder_text_color=tema.PLACEHOLDER,
    font=(FUENTE, 13),
    fg_color=tema.CAMPO_BG,
    text_color=tema.BURBUJA_ASIST_TEXTO,
    border_color=tema.CAMPO_BORDE,
    border_width=1,
    corner_radius=14,
    height=44,
    state="disabled"
)
entrada.pack(side="left", fill="x", expand=True, padx=(0, 8))
entrada.bind("<Return>", enviar_mensaje)

# Botón circular (estilo iOS): flecha al enviar, cuadrado al detener
boton_enviar = ctk.CTkButton(
    marco_inferior,
    text="↑",
    width=44,
    height=44,
    corner_radius=22,
    font=(FUENTE, 18, "bold"),
    fg_color=ACENTO,
    hover_color=ACENTO_HOVER,
    text_color="#FFFFFF",
    command=enviar_mensaje,
    state="disabled"
)
boton_enviar.pack(side="right")

# ── Arranque ───────────────────────────────────────────────────────────────────

init_db()

# Aplica el modo de apariencia guardado (por defecto oscuro) y sincroniza el switch
modo_guardado = get_config("modo_apariencia", "dark")
ctk.set_appearance_mode(modo_guardado)
if modo_guardado == "dark":
    switch_tema.select()
    switch_tema.configure(text="Oscuro")
else:
    switch_tema.deselect()
    switch_tema.configure(text="Claro")

actualizar_lista_sesiones()

def _iniciar():
    """Carga la primera sesión después del primer ciclo del mainloop.

    Diferir 1 ms garantiza que el layout de CTk ya se procesó y que
    frame_chat.winfo_width() devuelve el ancho real (no 0 ni el fallback).
    """
    sesiones = obtener_sesiones()
    if sesiones:
        seleccionar_sesion(sesiones[0][0], sesiones[0][1])
    else:
        crear_nueva_sesion()

    # Fase D: catch-up de memoria semántica (sesiones pendientes + vault).
    threading.Thread(target=_indexar_pendientes_bg, daemon=True).start()

    # Fase D: heartbeat — primero las propuestas que quedaron en cola de
    # ejecuciones anteriores (diálogo de C.3, una por una), luego el
    # scheduler periódico. Ambos son hilos daemon: mueren con la app.
    if HEARTBEAT_DISPONIBLE:
        threading.Thread(target=_procesar_propuestas_bg, daemon=True).start()
        heartbeat.iniciar(_entregar_resultado_heartbeat)

ventana.after(1, _iniciar)
ventana.mainloop()
