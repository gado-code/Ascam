"""nucleo.py — Lógica de Ascam sin GUI (Fase E).

asistente.py construye la ventana CustomTkinter al nivel del módulo, así que
no se puede importar desde la UI nueva sin abrir la GUI vieja. Este módulo
recibe la lógica EXTRAÍDA VERBATIM de asistente.py — mismas funciones, mismos
nombres, mismo comportamiento — para que app.py (pywebview) la consuma.

Paso 2: solo la capa de base de datos (sesiones, mensajes, config).
El loop del modelo (llamar_modelo) y la confirmación de C.3 se suman en los
pasos 3 y 4. asistente.py queda intacto como fallback hasta el Paso 5.
"""

import os
import sqlite3
from datetime import datetime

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
