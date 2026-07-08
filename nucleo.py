"""nucleo.py — Lógica de Ascam sin GUI (Fase E).

asistente.py construye la ventana CustomTkinter al nivel del módulo, así que
no se puede importar desde la UI nueva sin abrir la GUI vieja. Este módulo
recibe la lógica EXTRAÍDA VERBATIM de asistente.py — mismas funciones, mismos
nombres, mismo comportamiento — para que app.py (pywebview) la consuma.

Paso 3: se suma el loop del modelo (llamar_modelo, verbatim salvo que las
llamadas de PINTADO — ventana.after(...) — se vuelven callbacks `ui.*`), la
memoria semántica y la indexación en segundo plano. La única dependencia de
presentación es el objeto `ui` que recibe llamar_modelo:

    ui.iniciar_stream()            ← antes ventana.after(0, iniciar_mensaje_streaming)
    ui.actualizar_stream(texto)    ← antes ventana.after(0, actualizar_mensaje_streaming, t)
    ui.pedir_confirmacion(desc)    ← antes _pedir_confirmacion(desc); mismo contrato:
                                     BLOQUEA el hilo y devuelve True/False del usuario
    ui.finalizar()                 ← antes ventana.after(0, finalizar_modo_generando)

asistente.py queda intacto como fallback hasta el Paso 5.
"""

import json
import os
import sqlite3
import threading
import time
from datetime import datetime

import ollama

from herramientas import TOOLS, TOOL_REGISTRY, ejecutar_herramienta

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

# ── Base de datos (extraído verbatim de asistente.py) ─────────────────────────

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memoria.db")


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


# ── System prompt (extraído verbatim de asistente.py) ─────────────────────────

SYSTEM_PROMPT = """Eres un asistente personal local llamado Ascam.
La persona que te escribe es el usuario: él pregunta, tú respondes.
Nunca confundas los roles: tú eres el asistente, no el usuario.
Si el usuario te dice su nombre u otro dato personal, recuérdalo y úsalo.
Responde siempre en español, de forma clara, directa y útil.
No te presentes en cada respuesta; solo hazlo si el usuario te lo pide.
Tienes herramientas para consultar el sistema, las notas y el resumen del día; úsalas cuando el usuario lo necesite.
También puedes listar, leer y buscar en las notas del vault de Obsidian del usuario, y crear notas nuevas allí (nunca modificas ni borras las existentes).
También puedes completar o borrar notas, organizar carpetas y programar tareas automáticas — para estas acciones el usuario debe confirmar antes de que se ejecuten.
También manejas un historial local del portapapeles con captura manual: si el usuario pide guardar lo que copió usa portapapeles_capturar, y si pregunta qué copió antes usa portapapeles_historial (o portapapeles_ver para el texto completo de una entrada).
También puedes leer archivos de texto y listar carpetas del equipo con archivos_leer y archivos_listar, pero SOLO dentro de las carpetas permitidas (Documentos, Escritorio, Descargas y el proyecto Ascam); si una ruta está fuera de esa lista, la herramienta la rechazará y debes explicárselo al usuario, no reintentar con trucos.
También puedes comparar dos archivos o dos versiones de una nota con archivos_comparar (mismas carpetas permitidas): devuelve un unified diff crudo — resúmelo en lenguaje natural para el usuario en vez de pegarlo entero, salvo que pida el diff literal.
También puedes buscar en internet con web_buscar — es la ÚNICA herramienta que envía datos fuera de esta computadora (solo la consulta): úsala únicamente cuando la información local no alcance o el usuario pida buscar en la web, cita las URLs de los resultados que uses, y si la búsqueda es rechazada (modo offline estricto o límite por hora) explícale el motivo al usuario tal como viene en el error.
También puedes leer la pantalla con pantalla_leer (OCR 100% local, nada sale de la computadora) — REGLA ESTRICTA: es de invocación manual únicamente; llámala SOLO si el usuario pide explícitamente en su mensaje actual leer, capturar o extraer texto de su pantalla, jamás por iniciativa propia ni como paso intermedio de otra tarea.
También puedes ver qué ventanas están abiertas (ventanas_listar) y cambiar el foco a una (ventana_enfocar, por título parcial, proceso o id) — solo enfocar: no puedes cerrar, mover ni redimensionar ventanas. Si hay varias coincidencias, la herramienta te las devuelve: muéstraselas al usuario y pedile que precise en vez de adivinar.
También puedes ver qué se está reproduciendo (musica_estado) y controlar play/pause/siguiente/anterior (musica_controlar) en cualquier reproductor de música o vídeo del usuario (Spotify, navegador, VLC, etc.) vía los controles multimedia de Windows. Si hay varias sesiones de medios activas a la vez, la herramienta no adivina cuál controlar: te devuelve la lista para que le pidas precisión al usuario.
También puedes ejecutar tareas de navegación web de varios pasos con navegador_ejecutar_tarea (navegar, click, escribir, scroll) — describí cada paso en términos del TEXTO que hay que buscar en la pantalla, nunca en coordenadas: la herramienta localiza el elemento y mueve el cursor por vos. Solo funciona con los dominios de la allowlist. Algunos pasos (los que mencionan algo potencialmente irreversible como comprar, pagar, enviar, eliminar, confirmar, aceptar, suscribir, transferir o donar, o cualquiera que vos mismo marques como "irreversible") detienen la tarea y piden confirmación real del usuario antes de ejecutarse — si la rechaza, se cancela el resto de la tarea y debés explicárselo con claridad, sin reintentar el mismo paso. Si un paso no encuentra el texto pedido (o hay varias coincidencias), la herramienta te devuelve qué SÍ hay visible en pantalla: usalo para reformular el paso en la próxima llamada, nunca inventes una coordenada ni asumas que un click funcionó si la herramienta no lo confirma.
A veces recibirás un mensaje de sistema con información recuperada de tu memoria de largo plazo (conversaciones pasadas o notas de Obsidian): úsala solo si es relevante al mensaje actual y no la menciones si no aplica."""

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

# Variables globales de estado (extraídas verbatim de asistente.py)
sesion_actual_id    = None   # ID de la sesión visible en el chat
historial           = []     # Mensajes de la sesión activa (lo que recibe Ollama)

cancelar_generacion = threading.Event()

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
# (Extraído verbatim de asistente.py D.3; los ventana.after(...) son ahora
# llamadas directas a `ui`, igual que en llamar_modelo.)
# Si hay una generación en curso, el mensaje del heartbeat se RETIENE
# (_hallazgos_en_espera) y se muestra al terminar el turno — la UI vieja lo
# hacía porque insertar texto durante el streaming rompía el textbox; la regla
# se conserva porque también evita ensuciar el turno activo en el DOM.

_hallazgos_en_espera = []  # mensajes retenidos mientras hay generación activa


def mostrar_mensaje_heartbeat(texto, ui):
    """Muestra un mensaje del heartbeat en el chat, o lo retiene si hay turno activo."""
    if _generacion_activa.is_set():
        _hallazgos_en_espera.append(texto)
        return
    ui.mostrar_mensaje_asistente(texto)
    # También entra al historial y a la DB: cuando el usuario pregunte
    # "¿qué encontraste?", el modelo debe ver su propio aviso en contexto.
    if sesion_actual_id is not None:
        historial.append({"role": "assistant", "content": texto})
        insertar_mensaje(sesion_actual_id, "assistant", texto)


def vaciar_hallazgos_en_espera(ui):
    """Entrega los mensajes retenidos. Llamar al FINALIZAR cada generación
    (paridad con el bloque de finalizar_modo_generando de asistente.py)."""
    if _hallazgos_en_espera:
        pendientes = _hallazgos_en_espera[:]
        _hallazgos_en_espera.clear()
        for texto in pendientes:
            mostrar_mensaje_heartbeat(texto, ui)


def procesar_propuestas_bg(ui):
    """Al abrir Ascam: propuestas destructivas encoladas → diálogo de C.3.

    Una por una, con el MISMO ui.pedir_confirmacion del flujo normal (mismo
    diálogo, mismo gate). confirmado=True solo se pasa tras el clic real del
    usuario. Si cierra la app a mitad, las no respondidas siguen 'pendiente'
    y se preguntan en la próxima apertura.
    """
    time.sleep(3)  # dejar que la GUI termine de asentarse antes del diálogo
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
        if ui.pedir_confirmacion(pregunta):
            resultado = ejecutar_herramienta(nombre, args, confirmado=True)
            heartbeat.resolver_propuesta(p["id"], "confirmada")
            texto = (f"✅ Propuesta del heartbeat ejecutada: {desc}\n"
                     f"Resultado: {json.dumps(resultado, ensure_ascii=False, default=str)}")
        else:
            heartbeat.resolver_propuesta(p["id"], "cancelada")
            texto = f"🚫 Propuesta del heartbeat cancelada: {desc}"
        mostrar_mensaje_heartbeat(texto, ui)


# ── Sesión activa ──────────────────────────────────────────────────────────────

def activar_sesion(sesion_id):
    """Parte NO visual de seleccionar_sesion() de asistente.py.

    Indexa la sesión anterior en segundo plano (Fase D), fija la sesión
    activa y reconstruye `historial` desde la DB (ventana de 20, igual que
    la UI vieja). Devuelve los mensajes para que la capa de UI los pinte.
    """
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

    mensajes = obtener_ultimos_mensajes(sesion_id)
    for rol, contenido in mensajes:
        historial.append({"role": rol, "content": contenido})
    return mensajes


def eliminar_sesion(sesion_id):
    """Parte NO visual de eliminar_sesion() de asistente.py: borra de la DB
    y saca la sesión del índice de memoria semántica. La selección de la
    siguiente sesión la orquesta la capa de UI."""
    eliminar_sesion_db(sesion_id)
    if MEMORIA_DISPONIBLE:
        memoria.eliminar_sesion_indexada(sesion_id)


# ── Parser y validación de tool-calls (extraído verbatim de asistente.py) ─────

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


# ── Modelo (loop de tool-calling de C.2, extraído verbatim de asistente.py) ───

def llamar_modelo(mensaje_usuario, ui):
    """Llama al modelo, maneja tool calls y muestra la respuesta en streaming.

    Flujo con herramienta:
      1. Primera llamada sin streaming → detectar tool_calls
      2. Ejecutar la herramienta con ejecutar_herramienta()
      3. Reinyectar resultado (role:"tool") y segunda llamada en streaming

    Flujo sin herramienta:
      1. Primera llamada sin streaming → respuesta de texto directa
      2. Mostrar el texto (ya disponible, sin streaming)

    Corre en un hilo separado; `ui` encapsula las llamadas de presentación
    (ver docstring del módulo) — es el ÚNICO cambio respecto a asistente.py,
    donde estas líneas eran ventana.after(0, ...).
    """
    global historial

    cancelar_generacion.clear()

    try:
        # La burbuja de streaming se crea ANTES que nada: cualquier error
        # posterior (incluida la DB) tiene dónde mostrarse en el chat.
        ui.iniciar_stream()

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
            ui.actualizar_stream("(Generación detenida)")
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
                    ui.actualizar_stream(f"⚠ {prefijo}{error_validacion}")
                    resultado = {"error": error_validacion, "rechazada_por_validacion": True}
                else:
                    entrada = TOOL_REGISTRY[nombre]
                    es_destructiva = entrada.get("destructiva", False)

                    if es_destructiva:
                        desc = entrada["descripcion_humana"](args)
                        ui.actualizar_stream(f"⏳ {prefijo}Esperando confirmación…")
                        if not ui.pedir_confirmacion(desc):
                            resultado = {"cancelado": True, "motivo": "El usuario canceló la acción."}
                        else:
                            ui.actualizar_stream(f"⚙ {prefijo}Ejecutando {nombre}…")
                            # confirmado=True solo llega aquí porque ui.pedir_confirmacion()
                            # devolvió True desde el diálogo real (clic del usuario).
                            # Nunca se deriva de args (el dict que controla el modelo).
                            resultado = ejecutar_herramienta(nombre, args, confirmado=True)
                    else:
                        ui.actualizar_stream(f"⚙ {prefijo}Consultando {nombre}…")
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
                ui.actualizar_stream(texto_completo)

            if not texto_completo:
                # Sin esto, el último estado ("⚙ Consultando…") quedaría
                # congelado en el chat como si la app siguiera trabajando.
                aviso = ("(Generación detenida)" if cancelar_generacion.is_set()
                         else "(El modelo no devolvió respuesta)")
                ui.actualizar_stream(aviso)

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
            ui.actualizar_stream(texto_directo or "(El modelo no devolvió respuesta)")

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
        ui.actualizar_stream(aviso)

    finally:
        ui.finalizar()
