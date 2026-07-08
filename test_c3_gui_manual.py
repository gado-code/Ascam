#!/usr/bin/env python3
"""test_c3_gui_manual.py — Prueba MANUAL del diálogo de confirmación (C.3).

Requiere un humano frente a la pantalla: abre una ventana con un botón por
herramienta destructiva y hay que hacer click en Confirmar / Cancelar / X
para cada caso. NO es headless — por eso NO forma parte de run_all_tests.py
ni de los hooks de git. La suite automática equivalente (sin GUI) vive en
test_c3.py.

Ejecutar con:  python test_c3_gui_manual.py

  · Pulsa cada botón para simular la herramienta que llamaría el modelo.
  · Prueba Confirmar, Cancelar y la X del diálogo.
  · Solo puede haber un diálogo abierto a la vez.
"""

import threading

from herramientas import TOOL_REGISTRY
import customtkinter as ctk
import tema
from tema import FUENTE, ACENTO, ACENTO_HOVER

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

ventana = ctk.CTk()
ventana.title("Test C.3 — Confirmación destructiva (manual)")
ventana.geometry("560x420")
ventana.resizable(False, False)

_ev_conf  = threading.Event()
_res_conf = [False]   # lista para mutación desde closures internas


def _mostrar_dialogo(descripcion: str, cb_resultado) -> None:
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
        _res_conf[0] = True
        dialogo.destroy()
        _ev_conf.set()

    def _cancelar():
        _res_conf[0] = False
        dialogo.destroy()
        _ev_conf.set()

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


def _simular_herramienta(nombre: str, args: dict, resultado_lbl) -> None:
    """Corre en hilo separado — reproduce exactamente lo que hace llamar_modelo."""
    _ev_conf.clear()
    _res_conf[0] = False

    entrada = TOOL_REGISTRY[nombre]
    desc    = entrada["descripcion_humana"](args)

    ventana.after(0, _mostrar_dialogo, desc, None)
    _ev_conf.wait()

    confirmado = _res_conf[0]
    if confirmado:
        texto = "CONFIRMADO ✓ — ejecutaría la herramienta"
        color = "#28C840"
    else:
        texto = "CANCELADO ✗ — devolvería {cancelado: True}"
        color = "#FF5F57"

    ventana.after(0, lambda: resultado_lbl.configure(text=texto, text_color=color))


# ── Widgets ────────────────────────────────────────────────────────────────────

main = ctk.CTkFrame(ventana, fg_color="transparent")
main.pack(fill="both", expand=True, padx=28, pady=24)

ctk.CTkLabel(
    main,
    text="Pruebas de diálogo de confirmación",
    font=(FUENTE, 16, "bold"),
).pack(anchor="w")

ctk.CTkLabel(
    main,
    text=(
        "Cada botón simula el momento en que el modelo decide llamar esa herramienta. "
        "El diálogo es idéntico al que verá el usuario en el asistente real."
    ),
    font=(FUENTE, 12),
    wraplength=500,
    justify="left",
    text_color=tema.TEXTO_SECUNDARIO,
).pack(anchor="w", pady=(4, 18))

CASOS = [
    ("notas_completar",  {"id_nota": 5}),
    ("notas_borrar",     {"id_nota": 2}),
    ("organizar",        {"carpeta": r"C:\Descargas"}),
    ("programar_crear",  {"carpeta": r"C:\Descargas", "hora": "09:00", "frecuencia": "diaria"}),
    ("programar_eliminar", {}),
]

for nombre, args in CASOS:
    fila = ctk.CTkFrame(main, fg_color="transparent")
    fila.pack(fill="x", pady=5)

    resultado_lbl = ctk.CTkLabel(
        fila, text="—", font=(FUENTE, 11),
        text_color=tema.TEXTO_SECUNDARIO, anchor="w",
    )

    ctk.CTkButton(
        fila,
        text=nombre,
        width=210,
        font=(FUENTE, 12),
        fg_color=ACENTO,
        hover_color=ACENTO_HOVER,
        command=lambda n=nombre, a=args, lbl=resultado_lbl: threading.Thread(
            target=_simular_herramienta, args=(n, a, lbl), daemon=True
        ).start(),
    ).pack(side="left", padx=(0, 14))

    resultado_lbl.pack(side="left", fill="x", expand=True)

ventana.mainloop()
