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

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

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

MARCA_RESPUESTA = "inicio_respuesta"

COLOR_ENVIAR_FG    = ("#3B8ED0", "#1F6AA5")
COLOR_ENVIAR_HOVER = ("#36719F", "#144870")
COLOR_DETENER_FG    = ("#c0392b", "#922b21")
COLOR_DETENER_HOVER = ("#a93226", "#7b241c")

# Variables globales de estado
sesion_actual_id    = None
historial           = []
botones_sesion      = {}

cancelar_generacion = threading.Event()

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

# ── Modelo (C.2: tool-calling loop) ───────────────────────────────────────────

def llamar_modelo(mensaje_usuario):
    """Detecta tool_calls en la primera llamada; ejecuta y rein yecta si los hay.

    Flujo con herramienta:
      1. Primera llamada sin streaming → detectar tool_calls
      2. Ejecutar la herramienta con ejecutar_herramienta()
      3. Reinyectar resultado (role:"tool") y segunda llamada en streaming

    Flujo sin herramienta:
      1. Primera llamada sin streaming → respuesta de texto directa
      2. Mostrar el texto (ya disponible, sin streaming)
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
                "tool_calls": [{"function": {"name": nombre, "arguments": args}}],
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
                    "tool_calls": [{"function": {"name": nombre, "arguments": args}}],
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

# ── Chat display ───────────────────────────────────────────────────────────────

def mostrar_mensaje(remitente, texto):
    area_chat.configure(state="normal")
    etiqueta = {"Tú": "▶ Tú:\n", "Asistente": "🤖 Asistente:\n"}.get(
        remitente, f"⚠ {remitente}:\n"
    )
    area_chat.insert("end", etiqueta + texto + "\n\n")
    area_chat.configure(state="disabled")
    area_chat.see("end")

def iniciar_mensaje_streaming():
    area_chat.configure(state="normal")
    area_chat.insert("end", "🤖 Asistente:\n")
    # end-1c coloca la marca ANTES del \n final; con gravedad "left" la marca
    # queda fija aunque insertemos texto después — garantía de no-acumulación.
    area_chat.mark_set(MARCA_RESPUESTA, "end-1c")
    area_chat.mark_gravity(MARCA_RESPUESTA, "left")
    area_chat.configure(state="disabled")

def actualizar_mensaje_streaming(texto):
    area_chat.configure(state="normal")
    area_chat.delete(MARCA_RESPUESTA, "end")
    # El \n inicial restaura el salto de línea que borramos al hacer delete hasta "end"
    area_chat.insert(MARCA_RESPUESTA, "\n" + texto + "\n\n")
    area_chat.configure(state="disabled")
    area_chat.see("end")

def limpiar_chat():
    area_chat.configure(state="normal")
    area_chat.delete("1.0", "end")
    area_chat.configure(state="disabled")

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
        text="■ Detener",
        fg_color=COLOR_DETENER_FG,
        hover_color=COLOR_DETENER_HOVER,
        command=detener_generacion,
        state="normal"
    )

def finalizar_modo_generando():
    boton_enviar.configure(
        text="Enviar",
        fg_color=COLOR_ENVIAR_FG,
        hover_color=COLOR_ENVIAR_HOVER,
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

# ── Sesiones ───────────────────────────────────────────────────────────────────

def resaltar_boton(sesion_id):
    for sid, btn in botones_sesion.items():
        color = ("#3a7ebf", "#1f6aa5") if sid == sesion_id else ("gray75", "gray25")
        btn.configure(fg_color=color)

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
    menu = tk.Menu(
        ventana, tearoff=0,
        bg="#2b2b2b", fg="white",
        activebackground="#3a7ebf", activeforeground="white",
        font=("Consolas", 11), bd=0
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
            fg_color=("gray75", "gray25"),
            hover_color=("#2d6fba", "#1a5a8f"),
            height=30,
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

marco_principal = ctk.CTkFrame(ventana)
marco_principal.pack(fill="both", expand=True, padx=8, pady=8)
marco_principal.grid_columnconfigure(1, weight=1)
marco_principal.grid_rowconfigure(0, weight=1)

# ── Sidebar ────────────────────────────────────────────────────────────────────

sidebar = ctk.CTkFrame(marco_principal, width=210, corner_radius=8)
sidebar.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
sidebar.grid_propagate(False)
sidebar.grid_columnconfigure(0, weight=1)
sidebar.grid_rowconfigure(2, weight=1)

ctk.CTkLabel(
    sidebar, text="Sesiones",
    font=("Consolas", 14, "bold")
).grid(row=0, column=0, padx=10, pady=(12, 8), sticky="ew")

boton_nueva_sesion = ctk.CTkButton(
    sidebar, text="+ Nueva sesión",
    command=crear_nueva_sesion,
    fg_color=("#2ea055", "#1e7a3e"),
    hover_color=("#259048", "#186634"),
    height=34
)
boton_nueva_sesion.grid(row=1, column=0, padx=8, pady=(0, 8), sticky="ew")

frame_lista_sesiones = ctk.CTkScrollableFrame(
    sidebar,
    label_text="Historial",
    label_font=("Consolas", 11)
)
frame_lista_sesiones.grid(row=2, column=0, sticky="nsew", padx=4, pady=(0, 6))

# ── Chat ───────────────────────────────────────────────────────────────────────

frame_chat = ctk.CTkFrame(marco_principal, corner_radius=8)
frame_chat.grid(row=0, column=1, sticky="nsew")
frame_chat.grid_columnconfigure(0, weight=1)
frame_chat.grid_rowconfigure(1, weight=1)

etiqueta_sesion = ctk.CTkLabel(
    frame_chat, text="",
    font=("Consolas", 11),
    anchor="w",
    text_color=("gray50", "gray65")
)
etiqueta_sesion.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 2))

area_chat = ctk.CTkTextbox(
    frame_chat,
    state="disabled",
    wrap="word",
    font=("Consolas", 13)
)
area_chat.grid(row=1, column=0, sticky="nsew", padx=6, pady=0)

marco_inferior = ctk.CTkFrame(frame_chat, fg_color="transparent")
marco_inferior.grid(row=2, column=0, sticky="ew", padx=6, pady=8)

entrada = ctk.CTkEntry(
    marco_inferior,
    placeholder_text="Escribe tu mensaje...",
    font=("Consolas", 13),
    state="disabled"
)
entrada.pack(side="left", fill="x", expand=True, padx=(0, 6))
entrada.bind("<Return>", enviar_mensaje)

boton_enviar = ctk.CTkButton(
    marco_inferior,
    text="Enviar",
    width=100,
    fg_color=COLOR_ENVIAR_FG,
    hover_color=COLOR_ENVIAR_HOVER,
    command=enviar_mensaje,
    state="disabled"
)
boton_enviar.pack(side="right")

# ── Arranque ───────────────────────────────────────────────────────────────────

init_db()
actualizar_lista_sesiones()

sesiones = obtener_sesiones()
if sesiones:
    seleccionar_sesion(sesiones[0][0], sesiones[0][1])
else:
    crear_nueva_sesion()

ventana.mainloop()
