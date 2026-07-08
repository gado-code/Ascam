#!/usr/bin/env python3
"""test_c3.py — Suite headless de C.3 (confirmación de acciones destructivas).

100% offline, sin GUI, sin Ollama. Ejercita TOOL_REGISTRY, el decorador
requiere_confirmacion, el parser multi-tool-call y la validación de
argumentos (incluidos los "vacíos disfrazados" como el string "null").

Ejecutar con:  python test_c3.py

La prueba de GUI (diálogo de confirmación real, requiere click humano)
vive aparte en test_c3_gui_manual.py — no la corre run_all_tests.py.
"""

import inspect
import json as _json
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

VERDE   = "\033[92m"
ROJO    = "\033[91m"
NEGRITA = "\033[1m"
RESET   = "\033[0m"

_resultados: list[tuple[str, bool, str]] = []


def check(nombre: str, condicion: bool, detalle: str = ""):
    _resultados.append((nombre, condicion, detalle))
    marca = f"{VERDE}✔{RESET}" if condicion else f"{ROJO}✘{RESET}"
    print(f"  {marca} {nombre}")
    if not condicion and detalle:
        print(f"      → {detalle}")


def seccion(titulo: str):
    print(f"\n{NEGRITA}{'═' * 60}\n  {titulo}\n{'═' * 60}{RESET}")


# ── PARTE 1 — herramientas.py (sin GUI) ──────────────────────────────────────

def test_registro_y_schemas():
    seccion("PARTE 1 — herramientas.py")

    try:
        from herramientas import TOOL_REGISTRY, ejecutar_herramienta, TOOLS
    except Exception as e:
        check("import herramientas.py", False, str(e))
        return

    SEGURAS      = {"monitor_sistema", "notas_listar", "resumen_dia"}
    DESTRUCTIVAS = {"notas_completar", "notas_borrar", "organizar", "programar_crear", "programar_eliminar"}
    TODAS        = SEGURAS | DESTRUCTIVAS

    faltantes = TODAS - TOOL_REGISTRY.keys()
    check("TOOL_REGISTRY tiene las 8 herramientas", not faltantes,
          f"faltantes: {faltantes}")

    errores_flag = []
    for n in SEGURAS:
        if TOOL_REGISTRY[n]["destructiva"]:
            errores_flag.append(f"{n}: debería ser destructiva=False")
    for n in DESTRUCTIVAS:
        if not TOOL_REGISTRY[n]["destructiva"]:
            errores_flag.append(f"{n}: debería ser destructiva=True")
    check("Flags destructiva correctos en las 8 herramientas", not errores_flag,
          "; ".join(errores_flag))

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
    check("Lambdas descripcion_humana generan texto correcto", not errores_desc,
          "; ".join(errores_desc))

    res = ejecutar_herramienta("herramienta_inventada", {})
    check("ejecutar_herramienta devuelve error para herramienta desconocida",
          "error" in res, str(res))

    nombres_tools = {t["function"]["name"] for t in TOOLS}
    faltantes_tools = TODAS - nombres_tools
    check("TOOLS contiene los 8 JSON-schemas", not faltantes_tools,
          f"faltantes: {faltantes_tools}")

    try:
        ejecutar_herramienta("monitor_sistema", {"arg_inventado": True, "otro": 42})
        check("ejecutar_herramienta filtra args inválidos sin lanzar excepción", True)
    except Exception as e:
        check("ejecutar_herramienta filtra args inválidos sin lanzar excepción", False, str(e))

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

def test_decorador_requiere_confirmacion():
    seccion("PARTE 1.5 — decorador requiere_confirmacion (aislado)")

    try:
        from herramientas import requiere_confirmacion
    except Exception as e:
        check("import requiere_confirmacion", False, str(e))
        return

    _llamadas_reales = []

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
        check("confirmado ausente -> PermissionError, lógica real nunca se ejecutó", False,
              "se ejecutó sin bloquear")
    except PermissionError:
        check("confirmado ausente -> PermissionError, lógica real nunca se ejecutó",
              not _llamadas_reales, "PermissionError se lanzó PERO la lógica real igual corrió")

    # 1.5.2 — confirmado=False explícito
    reset_mock()
    try:
        dummy_destructiva(id_objetivo=2, confirmado=False)
        check("confirmado=False -> PermissionError, lógica real nunca se ejecutó", False,
              "se ejecutó sin bloquear")
    except PermissionError:
        check("confirmado=False -> PermissionError, lógica real nunca se ejecutó",
              not _llamadas_reales, "PermissionError se lanzó PERO la lógica real igual corrió")

    # 1.5.3 — confirmado=True real (la única forma legítima de ejecutar)
    reset_mock()
    try:
        r = dummy_destructiva(id_objetivo=3, confirmado=True)
        check("confirmado=True real -> ejecuta correctamente",
              r == {"ok": True, "id_objetivo": 3} and _llamadas_reales == [3],
              f"resultado inesperado {r}")
    except Exception as e:
        check("confirmado=True real -> ejecuta correctamente", False,
              f"lanzó excepción inesperada {e}")

    # 1.5.4 — origen falso/simulado: el modelo intenta colar "confirmado": True
    # dentro de args, exactamente como lo haría ejecutar_herramienta() al filtrar
    # por inspect.signature antes de llamar a la función decorada.
    reset_mock()
    args_modelo = {"id_objetivo": 4, "confirmado": True}  # el modelo "alucina" este campo
    params_validos = inspect.signature(dummy_destructiva).parameters
    args_filtrados = {k: v for k, v in args_modelo.items() if k in params_validos}
    if "confirmado" in args_filtrados:
        check("origen falso: 'confirmado' inyectado vía args fue filtrado y bloqueado", False,
              "'confirmado' sobrevivió al filtrado por inspect.signature")
    else:
        try:
            dummy_destructiva(**args_filtrados)
            check("origen falso: 'confirmado' inyectado vía args fue filtrado y bloqueado", False,
                  "el confirmado inyectado via args logró ejecutar la función")
        except PermissionError:
            check("origen falso: 'confirmado' inyectado vía args fue filtrado y bloqueado",
                  not _llamadas_reales,
                  "PermissionError se lanzó PERO la lógica real igual corrió")

    # 1.5.5 — sanity check: una herramienta SEGURA (sin decorador) no se ve afectada
    def dummy_segura(x: int) -> dict:
        return {"x": x}

    try:
        r = dummy_segura(x=5)
        check("función sin decorador (segura) funciona normalmente, sin requerir confirmado",
              r == {"x": 5})
    except Exception as e:
        check("función sin decorador (segura) funciona normalmente, sin requerir confirmado",
              False, str(e))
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

def _parsear_tool_calls_texto(content: str) -> list:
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


_VALORES_VACIOS_TEXTO = {"null", "none", "nil", "n/a", "undefined", ""}


def _valor_vacio(valor) -> bool:
    if valor is None:
        return True
    if isinstance(valor, str):
        return valor.strip().lower() in _VALORES_VACIOS_TEXTO
    if isinstance(valor, (list, dict)):
        return len(valor) == 0
    return False


def _validar_args_tool_call(nombre: str, args: dict, tool_registry, tools):
    if nombre not in tool_registry:
        return f"Herramienta desconocida: '{nombre}'"
    schema = next((t["function"] for t in tools if t["function"]["name"] == nombre), None)
    if schema is None:
        return f"Herramienta sin definición: '{nombre}'"
    requeridos = schema["parameters"].get("required", [])
    faltantes = [c for c in requeridos if c not in args or _valor_vacio(args[c])]
    if faltantes:
        return f"Faltan argumentos requeridos para '{nombre}': {', '.join(faltantes)}"
    return None


def test_parser_multi_tool_call():
    seccion("PARTE 1.6 — parser multi-tool-call + validación de argumentos")

    from herramientas import TOOL_REGISTRY, TOOLS

    # 1.6.1 — detecta las 4 tool-calls del caso real (no solo la primera)
    CASO_REAL = (
        '{"name":"notas_completar","parameters":{"id_nota":1}}\n'
        '{"name":"notas_borrar","parameters":{}}\n'
        '{"name":"organizar","parameters":{}}\n'
        '{"name":"programar_crear","parameters":{}}'
    )
    llamadas = _parsear_tool_calls_texto(CASO_REAL)
    check("parser detecta las 4 tool-calls del caso real (no solo la primera)",
          len(llamadas) == 4, f"detectó {len(llamadas)}, esperaba 4")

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
        error = _validar_args_tool_call(nombre, args, TOOL_REGISTRY, TOOLS)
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

    check("solo notas_completar (con id_nota) pasa validación; las otras 3 se rechazan",
          observado == esperado, f"clasificación inesperada: {observado}")
    check("un único diálogo de confirmación mostrado (solo para la tool-call válida)",
          _dialogos == ["Marcar nota #1 como completada"], f"diálogos: {_dialogos}")
    check("cero ejecuciones reales (la única válida fue cancelada en el stub, las demás ni llegaron)",
          _ejecuciones == [], f"ejecuciones inesperadas: {_ejecuciones}")

    # 1.6.3 — sanity: una sola tool-call válida sigue funcionando igual que antes
    una_sola = _parsear_tool_calls_texto('{"name":"resumen_dia","parameters":{}}')
    check("caso de una sola tool-call (regresión) sigue detectándose correctamente",
          len(una_sola) == 1 and una_sola[0][0] == "resumen_dia", f"{una_sola}")

    # 1.6.4 — prosa normal no genera falsos positivos
    sin_tool = _parsear_tool_calls_texto("De nada, que tengas un buen día.")
    check("texto de prosa normal no se confunde con tool-calls", sin_tool == [], f"{sin_tool}")
    print()


# ── PARTE 1.7 — valores "vacíos disfrazados" en campos requeridos ────────────
#
# Caso real reportado: el diálogo de notas_borrar mostró "nota #null" — el
# modelo mandó el STRING literal "null" (no el JSON null real) como id_nota.
# La validación anterior solo comparaba contra (None, "", []) y dejaba pasar
# cualquier string no vacío, incluido "null". Estos tests verifican que
# _valor_vacio() (y por extensión _validar_args_tool_call) rechazan también
# estos disfraces de "vacío", sin tocar notas reales.

def test_valores_vacios_disfrazados():
    seccion('PARTE 1.7 — valores "vacíos disfrazados" (null como string, espacios, etc.)')

    from herramientas import TOOL_REGISTRY, TOOLS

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

    todos_ok = True
    for etiqueta, args, debe_rechazar in CASOS_1_7:
        error = _validar_args_tool_call("notas_borrar", args, TOOL_REGISTRY, TOOLS)
        rechazado = error is not None
        if rechazado != debe_rechazar:
            todos_ok = False
    check(f"los {len(CASOS_1_7)} casos de _valor_vacio (incluido el reportado en vivo: "
          'id_nota="null") se clasifican correctamente', todos_ok)

    # Verifica explícitamente que el caso real reportado nunca llegaría al diálogo:
    # la descripción humana ya no se construye porque _validar_args_tool_call
    # rechaza antes de que llamar_modelo llegue a llamar descripcion_humana().
    error_real = _validar_args_tool_call("notas_borrar", {"id_nota": "null"}, TOOL_REGISTRY, TOOLS)
    check('caso real ("nota #null" en el diálogo) queda rechazado por validación, '
          "nunca llegaría a mostrar el diálogo modal",
          bool(error_real and "id_nota" in error_real), f"{error_real!r}")
    print()


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{NEGRITA}{'═' * 60}")
    print("  ASCAM-B — Suite headless de C.3 (confirmación destructiva)")
    print(f"{'═' * 60}{RESET}")

    test_registro_y_schemas()
    test_decorador_requiere_confirmacion()
    test_parser_multi_tool_call()
    test_valores_vacios_disfrazados()

    total = len(_resultados)
    passed = sum(1 for _, ok_, _ in _resultados if ok_)
    print(f"{'═' * 60}")
    print(f"  {NEGRITA}RESUMEN: {passed}/{total} checks{RESET}")
    if passed == total:
        print(f"  {VERDE}{NEGRITA}✔ TODO OK — C.3 headless listo{RESET}")
    else:
        print(f"  {ROJO}{NEGRITA}✘ HAY FALLOS — revisar arriba{RESET}")
        for nombre, ok_, _ in _resultados:
            if not ok_:
                print(f"    ✘ {nombre}")
    print(f"{'═' * 60}\n")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
