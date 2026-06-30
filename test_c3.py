#!/usr/bin/env python3
"""test_c3.py — Entorno de prueba para C.3 (confirmación de acciones destructivas).

Ejecutar con:  python test_c3.py

  Parte 1 (consola): verifica TOOL_REGISTRY, flags destructiva, lambdas y TOOLS.
  Parte 2 (GUI): ventana con un botón por herramienta destructiva para probar
                 el diálogo de confirmación con las rutas Confirmar, Cancelar y X.
"""

import sys
import threading
from pathlib import Path

# ── PARTE 1 — herramientas.py (sin GUI) ──────────────────────────────────────

print("=" * 60)
print("PARTE 1 — herramientas.py")
print("=" * 60)

try:
    from herramientas import TOOL_REGISTRY, ejecutar_herramienta, TOOLS
except Exception as e:
    print(f"[ERROR] No se pudo importar herramientas.py: {e}")
    sys.exit(1)

SEGURAS      = {"monitor_sistema", "notas_listar", "resumen_dia"}
DESTRUCTIVAS = {"notas_completar", "notas_borrar", "organizar", "programar_crear", "programar_eliminar"}
TODAS        = SEGURAS | DESTRUCTIVAS


def ok(msg):  print(f"  [OK]    {msg}")
def fallo(msg): print(f"  [FALLO] {msg}")


# 1.1 Todas las herramientas presentes
faltantes = TODAS - TOOL_REGISTRY.keys()
if faltantes:
    fallo(f"Herramientas faltantes en TOOL_REGISTRY: {faltantes}")
else:
    ok("TOOL_REGISTRY tiene las 8 herramientas")

# 1.2 Flag destructiva
errores_flag = []
for n in SEGURAS:
    if TOOL_REGISTRY[n]["destructiva"]:
        errores_flag.append(f"{n}: debería ser destructiva=False")
for n in DESTRUCTIVAS:
    if not TOOL_REGISTRY[n]["destructiva"]:
        errores_flag.append(f"{n}: debería ser destructiva=True")

if errores_flag:
    for e in errores_flag: fallo(e)
else:
    ok("Flags destructiva correctos en las 8 herramientas")

# 1.3 lambdas descripcion_humana
DESC_TESTS = {
    "notas_completar":   ({"id_nota": 7},                                                   "7"),
    "notas_borrar":      ({"id_nota": 3},                                                   "3"),
    "organizar":         ({"carpeta": r"C:\Descargas"},                                     "Descargas"),
    "programar_crear":   ({"carpeta": r"C:\Descargas", "hora": "09:30", "frecuencia": "diaria"}, "09:30"),
    "programar_eliminar":({},                                                               "tarea"),
}
errores_desc = []
for nombre, (args, substr) in DESC_TESTS.items():
    try:
        desc = TOOL_REGISTRY[nombre]["descripcion_humana"](args)
        if substr.lower() not in desc.lower():
            errores_desc.append(f"{nombre}: '{desc}' no contiene '{substr}'")
    except Exception as e:
        errores_desc.append(f"{nombre}: lambda lanzó {e}")

if errores_desc:
    for e in errores_desc: fallo(e)
else:
    ok("Lambdas descripcion_humana generan texto correcto")

# 1.4 ejecutar_herramienta — herramienta desconocida
res = ejecutar_herramienta("herramienta_inventada", {})
if "error" in res:
    ok("ejecutar_herramienta devuelve error para herramienta desconocida")
else:
    fallo(f"No devolvió error para herramienta desconocida: {res}")

# 1.5 JSON-schemas en TOOLS
nombres_tools = {t["function"]["name"] for t in TOOLS}
faltantes_tools = TODAS - nombres_tools
if faltantes_tools:
    fallo(f"Schemas faltantes en TOOLS: {faltantes_tools}")
else:
    ok("TOOLS contiene los 8 JSON-schemas")

# 1.6 Filtrado de args inválidos (inspect)
try:
    ejecutar_herramienta("monitor_sistema", {"arg_inventado": True, "otro": 42})
    ok("ejecutar_herramienta filtra args inválidos sin lanzar excepción")
except Exception as e:
    fallo(f"ejecutar_herramienta lanzó excepción con arg inválido: {e}")

print()
print("  Descripciones que verá el usuario:")
for nombre in sorted(DESTRUCTIVAS):
    args_ejemplo = DESC_TESTS[nombre][0]
    desc = TOOL_REGISTRY[nombre]["descripcion_humana"](args_ejemplo)
    print(f"    {nombre:22s}  ->  {desc}")

print()

# ── PARTE 1.5 — decorador requiere_confirmacion (aislado, sin tocar datos) ───
#
# IMPORTANTE: estos tests NUNCA llaman a notas_borrar, organizar, etc. reales.
# Solo importan el decorador requiere_confirmacion y lo aplican a funciones
# mock locales (dummy_*). Así se verifica la red de seguridad en aislamiento,
# sin riesgo de tocar notas, archivos o tareas programadas reales.

print("=" * 60)
print("PARTE 1.5 — decorador requiere_confirmacion (aislado)")
print("=" * 60)

try:
    from herramientas import requiere_confirmacion
except Exception as e:
    print(f"[ERROR] No se pudo importar requiere_confirmacion: {e}")
    sys.exit(1)

_llamadas_reales = []  # registra si la lógica "real" del mock llegó a ejecutarse


@requiere_confirmacion
def dummy_destructiva(id_objetivo: int) -> dict:
    """Mock de una herramienta destructiva — NUNCA toca datos reales."""
    _llamadas_reales.append(id_objetivo)
    return {"ok": True, "id_objetivo": id_objetivo}


def reset_mock():
    _llamadas_reales.clear()


# 1.5.1 — confirmado ausente (caso por defecto, el más común si algo olvida pasarlo)
reset_mock()
try:
    dummy_destructiva(id_objetivo=1)
    fallo("confirmado ausente: se ejecutó sin bloquear")
except PermissionError:
    if _llamadas_reales:
        fallo("confirmado ausente: PermissionError se lanzó PERO la lógica real igual corrió")
    else:
        ok("confirmado ausente -> PermissionError, lógica real nunca se ejecutó")

# 1.5.2 — confirmado=False explícito
reset_mock()
try:
    dummy_destructiva(id_objetivo=2, confirmado=False)
    fallo("confirmado=False: se ejecutó sin bloquear")
except PermissionError:
    if _llamadas_reales:
        fallo("confirmado=False: PermissionError se lanzó PERO la lógica real igual corrió")
    else:
        ok("confirmado=False -> PermissionError, lógica real nunca se ejecutó")

# 1.5.3 — confirmado=True real (la única forma legítima de ejecutar)
reset_mock()
try:
    r = dummy_destructiva(id_objetivo=3, confirmado=True)
    if r == {"ok": True, "id_objetivo": 3} and _llamadas_reales == [3]:
        ok("confirmado=True real -> ejecuta correctamente")
    else:
        fallo(f"confirmado=True real: resultado inesperado {r}")
except Exception as e:
    fallo(f"confirmado=True real: lanzó excepción inesperada {e}")

# 1.5.4 — origen falso/simulado: el modelo intenta colar "confirmado": True
# dentro de args, exactamente como lo haría ejecutar_herramienta() al filtrar
# por inspect.signature antes de llamar a la función decorada.
reset_mock()
import inspect
args_modelo = {"id_objetivo": 4, "confirmado": True}  # el modelo "alucina" este campo
params_validos = inspect.signature(dummy_destructiva).parameters
args_filtrados = {k: v for k, v in args_modelo.items() if k in params_validos}
if "confirmado" in args_filtrados:
    fallo("origen falso: 'confirmado' sobrevivió al filtrado por inspect.signature "
          "(no debería — la firma vista por inspect debe ser la de la función "
          "ORIGINAL gracias a functools.wraps, sin el kwarg del wrapper)")
else:
    try:
        dummy_destructiva(**args_filtrados)  # confirmado fue filtrado, no debería ejecutar
        fallo("origen falso: el confirmado inyectado via args logró ejecutar la función")
    except PermissionError:
        if _llamadas_reales:
            fallo("origen falso: PermissionError se lanzó PERO la lógica real igual corrió")
        else:
            ok("origen falso: 'confirmado' inyectado vía args fue filtrado y bloqueado")

# 1.5.5 — sanity check: una herramienta SEGURA (sin decorador) no se ve afectada
def dummy_segura(x: int) -> dict:
    return {"x": x}

try:
    r = dummy_segura(x=5)
    assert r == {"x": 5}
    ok("función sin decorador (segura) funciona normalmente, sin requerir confirmado")
except Exception as e:
    fallo(f"función segura: comportamiento inesperado {e}")

print()

# ── PARTE 1.6 — parser multi-tool-call + validación de argumentos ────────────
#
# Caso real reportado en producción: el modelo emitió 4 tool-calls en una
# sola respuesta de texto plano (notas_completar, notas_borrar, organizar,
# programar_crear — las últimas 3 con argumentos vacíos). Solo la primera
# debe sobrevivir hasta el diálogo de confirmación; las otras 3 deben
# rechazarse por validación de argumentos ANTES de llegar ahí. Reproduce la
# lógica de llamar_modelo() con stubs — nunca llama a notas_borrar,
# organizar ni programar_crear reales.

print("=" * 60)
print("PARTE 1.6 — parser multi-tool-call + validación de argumentos")
print("=" * 60)


def _parsear_tool_calls_texto(content: str) -> list:
    import json as _json
    if not content:
        return []
    texto = content.strip()
    if not texto.startswith("{"):
        return []
    decoder = _json.JSONDecoder()
    candidatos = []
    i, n = 0, len(texto)
    while i < n:
        while i < n and texto[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        try:
            obj, fin = decoder.raw_decode(texto, i)
        except _json.JSONDecodeError:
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


def _validar_args_tool_call(nombre: str, args: dict):
    if nombre not in TOOL_REGISTRY:
        return f"Herramienta desconocida: '{nombre}'"
    schema = next((t["function"] for t in TOOLS if t["function"]["name"] == nombre), None)
    if schema is None:
        return f"Herramienta sin definición: '{nombre}'"
    requeridos = schema["parameters"].get("required", [])
    faltantes = [c for c in requeridos if c not in args or args[c] in (None, "", [])]
    if faltantes:
        return f"Faltan argumentos requeridos para '{nombre}': {', '.join(faltantes)}"
    return None


# 1.6.1 — detecta las 4 tool-calls del caso real (no solo la primera)
CASO_REAL = (
    '{"name":"notas_completar","parameters":{"id_nota":1}}\n'
    '{"name":"notas_borrar","parameters":{}}\n'
    '{"name":"organizar","parameters":{}}\n'
    '{"name":"programar_crear","parameters":{}}'
)
llamadas = _parsear_tool_calls_texto(CASO_REAL)
if len(llamadas) == 4:
    ok("parser detecta las 4 tool-calls del caso real (no solo la primera)")
else:
    fallo(f"parser detectó {len(llamadas)} tool-calls, esperaba 4")

# 1.6.2 — solo la primera (notas_completar con id_nota) pasa la validación;
# las otras 3 se rechazan por argumentos faltantes, con stubs para verificar
# que ningún diálogo ni ejecución real ocurre para las rechazadas.
_dialogos = []
_ejecuciones = []

def _confirmar_stub(desc):
    _dialogos.append(desc)
    return False  # cancelamos siempre — no debe importar para este test

def _ejecutar_stub(nombre, args, confirmado=False):
    _ejecuciones.append((nombre, args, confirmado))
    return {"ok": True}

esperado = [
    ("notas_completar", "valida"),
    ("notas_borrar", "rechazada"),
    ("organizar", "rechazada"),
    ("programar_crear", "rechazada"),
]
observado = []
for nombre, args in llamadas:
    error = _validar_args_tool_call(nombre, args)
    if error:
        observado.append((nombre, "rechazada"))
    else:
        entrada = TOOL_REGISTRY[nombre]
        if entrada.get("destructiva", False):
            desc = entrada["descripcion_humana"](args)
            if _confirmar_stub(desc):
                _ejecutar_stub(nombre, args, confirmado=True)
            observado.append((nombre, "valida"))
        else:
            _ejecutar_stub(nombre, args)
            observado.append((nombre, "valida"))

if observado == esperado:
    ok("solo notas_completar (con id_nota) pasa validación; las otras 3 se rechazan")
else:
    fallo(f"clasificación inesperada: {observado} (esperado {esperado})")

if _dialogos == ["Marcar nota #1 como completada"]:
    ok("un único diálogo de confirmación mostrado (solo para la tool-call válida)")
else:
    fallo(f"diálogos mostrados inesperados: {_dialogos}")

if _ejecuciones == []:
    ok("cero ejecuciones reales (la única válida fue cancelada en el stub, las demás ni llegaron)")
else:
    fallo(f"se registraron ejecuciones inesperadas: {_ejecuciones}")

# 1.6.3 — sanity: una sola tool-call válida sigue funcionando igual que antes
una_sola = _parsear_tool_calls_texto('{"name":"resumen_dia","parameters":{}}')
if len(una_sola) == 1 and una_sola[0][0] == "resumen_dia":
    ok("caso de una sola tool-call (regresión) sigue detectándose correctamente")
else:
    fallo(f"regresión en caso de una sola tool-call: {una_sola}")

# 1.6.4 — prosa normal no genera falsos positivos
sin_tool = _parsear_tool_calls_texto("De nada, que tengas un buen día.")
if sin_tool == []:
    ok("texto de prosa normal no se confunde con tool-calls")
else:
    fallo(f"falso positivo sobre prosa normal: {sin_tool}")

print()

# ── PARTE 1.7 — valores "vacíos disfrazados" en campos requeridos ────────────
#
# Caso real reportado: el diálogo de notas_borrar mostró "nota #null" — el
# modelo mandó el STRING literal "null" (no el JSON null real) como id_nota.
# La validación anterior solo comparaba contra (None, "", []) y dejaba pasar
# cualquier string no vacío, incluido "null". Estos tests verifican que
# _valor_vacio() (y por extensión _validar_args_tool_call) rechazan también
# estos disfraces de "vacío", sin tocar notas reales.

print("=" * 60)
print('PARTE 1.7 — valores "vacíos disfrazados" (null como string, espacios, etc.)')
print("=" * 60)

_VALORES_VACIOS_TEXTO = {"null", "none", "nil", "n/a", "undefined", ""}


def _valor_vacio(valor) -> bool:
    if valor is None:
        return True
    if isinstance(valor, str):
        return valor.strip().lower() in _VALORES_VACIOS_TEXTO
    if isinstance(valor, (list, dict)):
        return len(valor) == 0
    return False


def _validar_args_tool_call(nombre: str, args: dict):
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


CASOS_1_7 = [
    ("id_nota=None (json null real)",       {"id_nota": None},  True),
    ('id_nota="null" (caso real reportado)', {"id_nota": "null"}, True),
    ('id_nota="NULL" (mayúsculas)',          {"id_nota": "NULL"}, True),
    ('id_nota="None" (string)',              {"id_nota": "None"}, True),
    ('id_nota="  " (solo espacios)',         {"id_nota": "  "},  True),
    ('id_nota="n/a"',                        {"id_nota": "n/a"}, True),
    ('id_nota="" (vacío)',                   {"id_nota": ""},    True),
    ("id_nota=[] (lista vacía)",             {"id_nota": []},    True),
    ("id_nota=5 (válido)",                   {"id_nota": 5},     False),
    ('id_nota="5" (string numérico válido)', {"id_nota": "5"},   False),
    ("id_nota=0 (cero — no se bloquea sin evidencia de que sea inválido)", {"id_nota": 0}, False),
]

todos_1_7_ok = True
for etiqueta, args, debe_rechazar in CASOS_1_7:
    error = _validar_args_tool_call("notas_borrar", args)
    rechazado = error is not None
    if rechazado != debe_rechazar:
        fallo(f"{etiqueta}: rechazado={rechazado}, esperado={debe_rechazar}")
        todos_1_7_ok = False

if todos_1_7_ok:
    ok(f"los {len(CASOS_1_7)} casos de _valor_vacio (incluido el reportado en vivo: "
       "id_nota=\"null\") se clasifican correctamente")

# Verifica explícitamente que el caso real reportado nunca llegaría al diálogo:
# la descripción humana ya no se construye porque _validar_args_tool_call
# rechaza antes de que llamar_modelo llegue a llamar descripcion_humana().
error_real = _validar_args_tool_call("notas_borrar", {"id_nota": "null"})
if error_real and "id_nota" in error_real:
    ok('caso real ("nota #null" en el diálogo) queda rechazado por validación, '
       "nunca llegaría a mostrar el diálogo modal")
else:
    fallo(f"el caso real reportado NO fue rechazado: {error_real!r}")

print()

# ── PARTE 2 — Diálogo de confirmación (GUI interactiva) ──────────────────────

print("=" * 60)
print("PARTE 2 — Diálogo de confirmación (GUI interactiva)")
print("=" * 60)
print("  Abriendo ventana de prueba...")
print("  · Pulsa cada botón para simular la herramienta que llamaría el modelo.")
print("  · Prueba Confirmar, Cancelar y la X del diálogo.")
print("  · Solo puede haber un diálogo abierto a la vez.")
print()

import customtkinter as ctk
import tema
from tema import FUENTE, ACENTO, ACENTO_HOVER

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

ventana = ctk.CTk()
ventana.title("Test C.3 — Confirmación destructiva")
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
    ("organizar",        {"carpeta": r"C:\Users\<usuario>\Descargas"}),
    ("programar_crear",  {"carpeta": r"C:\Users\<usuario>\Descargas", "hora": "09:00", "frecuencia": "diaria"}),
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
