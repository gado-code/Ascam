#!/usr/bin/env python3
"""
test_tools.py — Evaluación de Tool Calling para ASCAM-B
====================================================================
Test rápido (origen: Fase C.1; actualizado post-C.3/C.4): somete al
modelo a 3 escenarios con las herramientas SEGURAS reales del proyecto
(monitor_sistema, notas_listar, resumen_dia) y verifica que elige la
correcta. El modelo ve las 8 herramientas (incluidas las destructivas),
igual que en producción, pero la ejecución pasa por
ejecutar_herramienta() sin confirmado=True: si eligiera una destructiva
por error, el decorador requiere_confirmacion la bloquea y aquí se ve
el bloqueo en lugar de tocar datos reales.
100 % offline, sin APIs externas.

Modos de ejecución:
  python test_tools.py                        # qwen3:14b, modo 1 (nativo Ollama)
  python test_tools.py --modo 2               # JSON forzado en system prompt
  python test_tools.py --modelo llama3.2:3b   # cambia el modelo
  python test_tools.py --verbose              # muestra la respuesta cruda completa
"""

import json
import re
import sys
import time
import argparse
from datetime import datetime
import ollama

# Windows: con la salida redirigida (p.ej. `> log.txt`) Python usa cp1252 y
# los caracteres de caja/emoji del reporte lanzan UnicodeEncodeError. En
# consola interactiva no ocurre (PEP 528). Reconfigurar a UTF-8 cubre ambos.
if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Las definiciones JSON-schema y las funciones reales vienen de herramientas.py.
# ejecutar_herramienta es la única vía de ejecución: filtra args alucinados y
# bloquea destructivas sin confirmado=True (misma ruta que usa asistente.py).
from herramientas import TOOLS, TOOL_REGISTRY, ejecutar_herramienta

# ── Configuración ──────────────────────────────────────────────────────────────

# Alineado con el modelo por defecto del proyecto desde C.4.
DEFAULT_MODEL = "qwen3:14b"

# System prompt para MODO 2 (JSON forzado, sin API nativa de tools)
SYSTEM_PROMPT_MODO2 = """You are a function-calling assistant. Your ONLY job is to call functions.

RULES — follow them without exception:
1. When the user asks something, respond ONLY with a JSON object in this exact format:
   {"name": "<function_name>", "arguments": {<key>: <value>, ...}}
2. Do NOT add any text before or after the JSON.
3. Do NOT explain yourself. Do NOT say "I will call...".
4. If no function fits, respond with: {"name": "none", "arguments": {}}

Available functions:
{tools_block}

Now respond to the user's request with a single JSON object."""

# ── Escenarios de prueba ───────────────────────────────────────────────────────
# Los expected_args están vacíos ({}) porque las 3 herramientas de C.1 no tienen
# argumentos obligatorios. El test verifica que el modelo llame la herramienta
# CORRECTA; si encima pasa args opcionales válidos, también se ejecutan.

SCENARIOS = [
    {
        "id": 1,
        "name": "💻  Monitor del sistema",
        "description": "Herramienta sin argumentos. ¿El modelo la identifica?",
        "message": "¿Cómo está el sistema? Dime cuánta RAM y CPU estoy usando.",
        "expected_tool": "monitor_sistema",
        "expected_args": {},
    },
    {
        "id": 2,
        "name": "📝  Listar notas pendientes",
        "description": "Herramienta con un arg opcional booleano.",
        "message": "Muéstrame mis notas y tareas pendientes.",
        "expected_tool": "notas_listar",
        "expected_args": {},
    },
    {
        "id": 3,
        "name": "📅  Resumen del día",
        "description": "Herramienta compuesta (fecha + sistema + tareas).",
        "message": "Dame un resumen de cómo va el día: estado del sistema y mis tareas.",
        "expected_tool": "resumen_dia",
        "expected_args": {},
    },
]

# ── Lógica de evaluación ───────────────────────────────────────────────────────

def evaluar_resultado(tool_name: str, tool_args: dict, scenario: dict) -> dict:
    """Compara el tool call del modelo con el esperado."""
    expected_tool = scenario["expected_tool"]
    expected_args = scenario["expected_args"]

    tool_ok = tool_name == expected_tool
    args_ok = {}
    for k, v in expected_args.items():
        model_val = tool_args.get(k, "⚠ MISSING")
        match = str(model_val).strip().lower() == str(v).strip().lower()
        args_ok[k] = {"expected": v, "got": model_val, "match": match}

    all_args_ok = all(info["match"] for info in args_ok.values())
    return {
        "tool_ok": tool_ok,
        "all_args_ok": all_args_ok,
        "args_detail": args_ok,
        "pass": tool_ok and all_args_ok,
    }

# ── Modo 1: API nativa de Ollama (tools=[...]) ─────────────────────────────────

def run_modo1(scenario: dict, model: str, verbose: bool) -> dict:
    """Usa el parámetro `tools` nativo de ollama.chat()."""
    start = time.perf_counter()
    response = ollama.chat(
        model=model,
        messages=[{"role": "user", "content": scenario["message"]}],
        tools=TOOLS,
    )
    elapsed = time.perf_counter() - start

    tool_calls = response.message.tool_calls or []
    raw_content = response.message.content or ""

    if verbose:
        print(f"\n  [RAW content]: {raw_content!r}")
        print(f"  [RAW tool_calls]: {tool_calls}")

    if not tool_calls:
        return {
            "status": "NO_TOOL_CALL",
            "raw": raw_content,
            "elapsed": elapsed,
            "pass": False,
        }

    # El modelo puede emitir varias tool-calls en una respuesta (caso real
    # visto en C.4). Estos escenarios esperan UNA sola: se evalúa la primera
    # y las demás quedan registradas como sobre-llamada.
    tc = tool_calls[0]
    tool_name = tc.function.name
    tool_args = dict(tc.function.arguments)
    extra_calls = [t.function.name for t in tool_calls[1:]]

    evaluation = evaluar_resultado(tool_name, tool_args, scenario)

    tool_result = None
    if tool_name in TOOL_REGISTRY:
        try:
            tool_result = ejecutar_herramienta(tool_name, tool_args)
        except Exception as e:
            tool_result = {"error": str(e)}

    return {
        "status": "TOOL_CALLED",
        "tool_name": tool_name,
        "tool_args": tool_args,
        "tool_calls_extra": extra_calls,
        "tool_result": tool_result,
        "evaluation": evaluation,
        "elapsed": elapsed,
        "pass": evaluation["pass"],
    }

# ── Modo 2: JSON forzado en system prompt ──────────────────────────────────────

def _extract_json(text: str) -> dict | None:
    """Intenta extraer el primer JSON válido de un string."""
    try:
        return json.loads(text.strip())
    except json.JSONDecodeError:
        pass

    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass

    return None


def run_modo2(scenario: dict, model: str, verbose: bool) -> dict:
    """Usa un system prompt que fuerza respuesta JSON (sin API nativa de tools)."""
    tools_block = json.dumps(
        [t["function"] for t in TOOLS], indent=2, ensure_ascii=False
    )
    system = SYSTEM_PROMPT_MODO2.format(tools_block=tools_block)

    start = time.perf_counter()
    response = ollama.chat(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": scenario["message"]},
        ],
    )
    elapsed = time.perf_counter() - start

    raw_content = response.message.content or ""
    if verbose:
        print(f"\n  [RAW content]: {raw_content!r}")

    parsed = _extract_json(raw_content)
    if not parsed:
        return {
            "status": "PARSE_ERROR",
            "raw": raw_content,
            "elapsed": elapsed,
            "pass": False,
        }

    tool_name = parsed.get("name", "")
    tool_args = parsed.get("arguments", {})

    evaluation = evaluar_resultado(tool_name, tool_args, scenario)

    tool_result = None
    if tool_name in TOOL_REGISTRY:
        try:
            tool_result = ejecutar_herramienta(tool_name, tool_args)
        except Exception as e:
            tool_result = {"error": str(e)}

    return {
        "status": "TOOL_CALLED",
        "tool_name": tool_name,
        "tool_args": tool_args,
        "tool_result": tool_result,
        "evaluation": evaluation,
        "elapsed": elapsed,
        "pass": evaluation["pass"],
    }

# ── Reporte en consola ─────────────────────────────────────────────────────────

VERDE    = "\033[92m"
ROJO     = "\033[91m"
AMARILLO = "\033[93m"
AZUL     = "\033[94m"
NEGRITA  = "\033[1m"
RESET    = "\033[0m"

def ok(msg):   return f"{VERDE}✔ {msg}{RESET}"
def fail(msg): return f"{ROJO}✘ {msg}{RESET}"


def _truncar_resultado(resultado: dict, max_chars: int = 300) -> str:
    """Serializa el resultado real y lo trunca para que no tape el reporte."""
    texto = json.dumps(resultado, ensure_ascii=False, default=str)
    if len(texto) > max_chars:
        return texto[:max_chars] + "…}"
    return texto


def imprimir_resultado(scenario: dict, result: dict):
    passed = result.get("pass", False)
    sid    = scenario["id"]
    name   = scenario["name"]
    banner = f"{NEGRITA}{'═'*60}{RESET}"

    print(f"\n{banner}")
    print(f"  Escenario {sid}: {name}")
    print(f"  {scenario['description']}")
    print(f"  Consulta: «{scenario['message'][:80]}»")
    print(f"{'-'*60}")

    elapsed = result.get("elapsed", 0)
    status  = result.get("status", "?")

    if status == "NO_TOOL_CALL":
        print(f"  {fail('SIN TOOL CALL')} — el modelo respondió en texto libre")
        print(f"  Respuesta: {result.get('raw','')[:150]!r}")
    elif status == "PARSE_ERROR":
        print(f"  {fail('ERROR DE PARSEO')} — no se pudo extraer JSON")
        print(f"  Respuesta raw: {result.get('raw','')[:200]!r}")
    else:
        ev      = result.get("evaluation", {})
        tool_ok = ev.get("tool_ok", False)
        tn      = result.get("tool_name", "?")
        print(f"  Herramienta llamada : {ok(tn) if tool_ok else fail(tn)}")
        print(f"  Esperada            : {scenario['expected_tool']}")

        extras = result.get("tool_calls_extra") or []
        if extras:
            print(f"  {AMARILLO}⚠ Tool-calls extra (no evaluadas): {', '.join(extras)}{RESET}")

        args_detail = ev.get("args_detail", {})
        if args_detail:
            print("  Argumentos:")
            for k, info in args_detail.items():
                estado = ok(k) if info["match"] else fail(k)
                print(f"    {estado}")
                if not info["match"]:
                    print(f"      esperado : {info['expected']!r}")
                    print(f"      recibido : {info['got']!r}")
        else:
            ta = result.get("tool_args", {})
            print(f"  Args recibidos      : {ta if ta else '(ninguno)'}")

        if result.get("tool_result"):
            print(f"  Resultado real      : {_truncar_resultado(result['tool_result'])}")

    print(f"  Tiempo de respuesta : {elapsed:.2f}s")
    print(f"  {'─'*20}")
    veredicto = ok("PASSED") if passed else fail("FAILED")
    print(f"  Veredicto           : {veredicto}")


def imprimir_resumen(resultados: list, model: str, modo: int):
    total  = len(resultados)
    passed = sum(1 for r in resultados if r.get("pass"))
    pct    = (passed / total * 100) if total else 0

    print(f"\n{'═'*60}")
    print(f"  {NEGRITA}RESUMEN FINAL{RESET}")
    print(f"  Modelo : {AZUL}{model}{RESET}  |  Modo : {modo}")
    print(f"  Resultado : {passed}/{total} escenarios ({pct:.0f}%)")
    print("─" * 60)
    for i, r in enumerate(resultados):
        sc     = SCENARIOS[i]
        estado = ok("PASS") if r.get("pass") else fail("FAIL")
        print(f"  [{estado}]  Escenario {sc['id']}: {sc['name']}")

    if pct == 100:
        print(f"\n  {VERDE}{NEGRITA}🎉 TOOL CALLING ESTABLE — Modelo apto para producción{RESET}")
    elif pct >= 66:
        print(f"\n  {AMARILLO}{NEGRITA}⚠ PARCIALMENTE FUNCIONAL — Revisar descripciones en TOOLS o probar otro modelo (--modelo){RESET}")
    else:
        print(f"\n  {ROJO}{NEGRITA}🚨 INESTABLE — El modelo no elige bien las herramientas; revisar TOOLS o el modelo{RESET}")
    print(f"{'═'*60}\n")

# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Evaluación de tool calling con herramientas reales para ASCAM-B"
    )
    parser.add_argument(
        "--modelo", default=DEFAULT_MODEL,
        help=f"Nombre del modelo Ollama (default: {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--modo", type=int, choices=[1, 2], default=1,
        help="1 = API nativa de tools (default)  |  2 = JSON forzado en system prompt",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="Muestra la respuesta cruda completa del modelo",
    )
    args = parser.parse_args()

    print(f"\n{NEGRITA}{'═'*60}")
    print(f"  ASCAM-B — Test de Tool Calling (herramientas seguras)")
    print(f"  Modelo : {args.modelo}  |  Modo : {args.modo}")
    print(f"  Fecha  : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'═'*60}{RESET}")

    try:
        modelos_disponibles = [m.model for m in ollama.list().models]
        modelo_base = args.modelo.split(":")[0] if ":" in args.modelo else args.modelo
        match = next(
            (m for m in modelos_disponibles
             if m.startswith(args.modelo) or m.startswith(modelo_base)),
            None,
        )
        if not match:
            print(f"{ROJO}Error: el modelo '{args.modelo}' no está disponible en Ollama.{RESET}")
            print(f"Modelos disponibles: {', '.join(modelos_disponibles)}")
            sys.exit(1)
        args.modelo = match
    except Exception as e:
        print(f"{AMARILLO}No se pudo verificar la lista de modelos: {e}{RESET}")

    run_fn = run_modo1 if args.modo == 1 else run_modo2

    resultados = []
    for scenario in SCENARIOS:
        print(f"\n  ⏳ Ejecutando escenario {scenario['id']}...", end="", flush=True)
        try:
            result = run_fn(scenario, args.modelo, args.verbose)
        except Exception as e:
            result = {"status": "EXCEPTION", "raw": str(e), "pass": False, "elapsed": 0}
        resultados.append(result)
        imprimir_resultado(scenario, result)

    imprimir_resumen(resultados, args.modelo, args.modo)


if __name__ == "__main__":
    main()
