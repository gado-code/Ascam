import json
import os
import threading
import sqlite3
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk
import ollama
from datetime import datetime

from herramientas import TOOLS, ejecutar_herramienta
import tema
from tema import FUENTE, ACENTO, ACENTO_HOVER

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
Tienes herramientas para consultar el sistema, las notas y el resumen del día; úsalas cuando el usuario lo necesite."""

# ── Configuración general ──────────────────────────────────────────────────────

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memoria.db")

# Variables globales de estado
sesion_actual_id    = None   # ID de la sesión visible en el chat
historial           = []     # Mensajes de la sesión activa (lo que recibe Ollama)
botones_sesion      = {}     # {sesion_id: CTkButton} para el sidebar
_burbuja_actual     = None   # CTkLabel de la respuesta en curso (destino del streaming)
_etiquetas_burbujas = []     # Todos los CTkLabel de contenido (para actualizar wraplength)

cancelar_generacion = threading.Event()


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

# ── Modelo (loop de tool-calling de C.2 — NO modificar aquí) ────────────────────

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

    historial.append({"role": "user", "content": mensaje_usuario})
    insertar_mensaje(sesion_actual_id, "user", mensaje_usuario)

    try:
        mensajes = [{"role": "system", "content": SYSTEM_PROMPT}] + historial
        ventana.after(0, iniciar_mensaje_streaming)

        # ── Primera llamada: ¿el modelo quiere usar una herramienta? ──────────
        respuesta = ollama.chat(
            model="llama3.2:3b",
            messages=mensajes,
            tools=TOOLS,
        )

        tool_calls = respuesta.message.tool_calls or []

        if tool_calls:
            tc     = tool_calls[0]
            nombre = tc.function.name
            args   = dict(tc.function.arguments)

            ventana.after(0, actualizar_mensaje_streaming, f"⚙ Consultando {nombre}…")

            resultado = ejecutar_herramienta(nombre, args)

            mensajes.append({
                "role": "assistant",
                "content": respuesta.message.content or "",
                "tool_calls": [
                    {"function": {"name": nombre, "arguments": args}}
                ],
            })
            mensajes.append({
                "role": "tool",
                "content": json.dumps(resultado, ensure_ascii=False, default=str),
            })

            # ── Segunda llamada: respuesta final en streaming ─────────────────
            stream = ollama.chat(
                model="llama3.2:3b",
                messages=mensajes,
                stream=True,
            )

            texto_completo = ""
            for chunk in stream:
                if cancelar_generacion.is_set():
                    break
                token = chunk["message"]["content"]
                texto_completo += token
                ventana.after(0, actualizar_mensaje_streaming, texto_completo)

            if not cancelar_generacion.is_set() and texto_completo:
                historial.append({
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": nombre, "arguments": args}}
                    ],
                })
                historial.append({
                    "role": "tool",
                    "content": json.dumps(resultado, ensure_ascii=False, default=str),
                })
                historial.append({"role": "assistant", "content": texto_completo})
                insertar_mensaje(sesion_actual_id, "assistant", texto_completo)

        else:
            texto_directo = respuesta.message.content or ""
            ventana.after(0, actualizar_mensaje_streaming, texto_directo)

            if texto_directo:
                historial.append({"role": "assistant", "content": texto_directo})
                insertar_mensaje(sesion_actual_id, "assistant", texto_directo)

    except Exception as e:
        ventana.after(0, mostrar_mensaje, "Error", f"No se pudo conectar con Ollama: {e}")

    finally:
        ventana.after(0, finalizar_modo_generando)

# ── Chat display (burbujas) ─────────────────────────────────────────────────────

def _scroll_al_fondo():
    frame_mensajes.update_idletasks()
    try:
        frame_mensajes._parent_canvas.yview_moveto(1.0)
    except Exception:
        pass

def _wrap_actual():
    """Wraplength inicial; frame_chat provee el ancho visible real sin retroalimentación."""
    w = frame_chat.winfo_width()
    if w > 10:
        return max(200, int(w * 0.68))
    v = ventana.winfo_width()
    if v > 10:
        return max(200, int((v - 282) * 0.68))  # 282 ≈ sidebar + márgenes fijos
    return 472  # seguro para ventana por defecto (980 px)

def crear_burbuja(remitente, texto):
    """Crea una burbuja de chat y devuelve su etiqueta de texto.

    Usuario → coral a la derecha; asistente/otros → superficie neutra a la
    izquierda. La etiqueta se devuelve para poder actualizarla en streaming.
    """
    es_usuario = (remitente == "Tú")

    fila = ctk.CTkFrame(frame_mensajes, fg_color="transparent")
    fila.pack(fill="x", padx=6, pady=5)

    burbuja = ctk.CTkFrame(
        fila,
        fg_color=tema.BURBUJA_USER_BG if es_usuario else tema.BURBUJA_ASIST_BG,
        corner_radius=18,
        border_width=0 if es_usuario else 1,
        border_color=tema.BURBUJA_ASIST_BORDE,
    )
    burbuja.pack(side="right" if es_usuario else "left", padx=4)

    etiqueta = ctk.CTkLabel(
        burbuja,
        text=texto,
        justify="left",
        wraplength=_wrap_actual(),
        font=(FUENTE, 14),
        text_color=tema.BURBUJA_USER_TEXTO if es_usuario else tema.BURBUJA_ASIST_TEXTO,
    )
    etiqueta.pack(padx=14, pady=10)

    _etiquetas_burbujas.append(etiqueta)
    _scroll_al_fondo()
    return etiqueta

def mostrar_mensaje(remitente, texto):
    crear_burbuja(remitente, texto)

def iniciar_mensaje_streaming():
    global _burbuja_actual
    _burbuja_actual = crear_burbuja("Asistente", "…")

def actualizar_mensaje_streaming(texto):
    """Reemplaza el texto de la burbuja en curso.

    Con burbujas no hay índices ni marcas que manejar: basta con reescribir
    el texto de la etiqueta. Imposible que se acumule.
    """
    if _burbuja_actual is not None:
        _burbuja_actual.configure(text=texto)
        _scroll_al_fondo()

def limpiar_chat():
    global _burbuja_actual
    for hijo in frame_mensajes.winfo_children():
        hijo.destroy()
    _burbuja_actual = None
    _etiquetas_burbujas.clear()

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

# Contenedor scrollable de burbujas (fondo transparente: se ven sobre la ventana)
frame_mensajes = ctk.CTkScrollableFrame(
    frame_chat,
    fg_color="transparent",
    label_text="",
)
frame_mensajes.grid(row=1, column=0, sticky="nsew")

# Actualiza wraplength de todas las burbujas cuando frame_chat cambia de tamaño.
# frame_chat está FUERA del scrollable: su ancho es siempre el ancho visible real
# y no tiene retroalimentación con el contenido de las burbujas.
def _on_chat_resize(event):
    wrap = max(200, int(event.width * 0.68))
    for et in _etiquetas_burbujas:
        try:
            et.configure(wraplength=wrap)
        except Exception:
            pass

frame_chat.bind("<Configure>", _on_chat_resize, add="+")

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
else:
    switch_tema.deselect()

actualizar_lista_sesiones()

sesiones = obtener_sesiones()
if sesiones:
    seleccionar_sesion(sesiones[0][0], sesiones[0][1])
else:
    crear_nueva_sesion()

ventana.mainloop()
