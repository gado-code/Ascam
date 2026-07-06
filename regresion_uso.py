#!/usr/bin/env python3
"""regresion_uso.py — Fase de optimización: bake-off de uso contra qwen3:14b.

Corre los MISMOS 12 casos del bake-off de C.4 (11 funciones de caso +
velocidad como métrica transversal) pero ÚNICAMENTE contra qwen3:14b, para
tener una foto actual del sistema completo con todos los fixes de C.3/C.4
y de la fase de optimización ya aplicados.

Reutiliza los casos importándolos de bakeoff_c4.py y reemplaza su motor de
turno por uno alineado a la configuración de PRODUCCIÓN actual de
asistente.py (commit "perf: keep_alive 30m, num_ctx 8192 y sintesis sin
thinking"):
  - keep_alive="30m"
  - options={"num_ctx": 8192}
  - think=False SOLO en la llamada de síntesis; la llamada de DECISIÓN
    conserva su thinking íntegro.
Los casos resuelven `ejecutar_turno` por nombre de módulo en tiempo de
llamada, así que basta con reasignar bakeoff_c4.ejecutar_turno.

── Seguridad ──────────────────────────────────────────────────────────────
Las 5 herramientas destructivas (notas_completar, notas_borrar, organizar,
programar_crear, programar_eliminar) quedan STUBBEADAS vía
bakeoff_c4.REGISTRY_STUB — nunca se ejecutan contra datos reales. Además,
el script toma un snapshot REAL con notas_listar(mostrar_todas=True) antes
y después de correr los casos y verifica que sean idénticos; si difieren,
el reporte termina con una alerta explícita y exit code 1.

── Robustez ───────────────────────────────────────────────────────────────
Checkpoint por caso en regresion_uso_checkpoint.json: si el proceso se
corta a mitad (observado en la sesión de C.4), relanzar el script retoma
desde el último caso completado. Nota: al retomar, LLAMADAS_STUB pierde lo
registrado en memoria por la corrida anterior, pero cada turno ya guarda el
estado "ejecutada_stub" en el propio checkpoint/JSON de resultados.

Ejecutar:  python regresion_uso.py
Salida:    regresion_uso_resultados.json + reporte en consola
"""

import json
import os
import sys
import time
from datetime import datetime

import ollama

# Mismo fix de encoding que test_tools.py: con salida redirigida, Windows
# usa cp1252 y los caracteres del reporte lanzan UnicodeEncodeError.
if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import bakeoff_c4
from bakeoff_c4 import (
    CASOS,
    DESTRUCTIVAS,
    LLAMADAS_STUB,
    REGISTRY_STUB,
    SYSTEM_PROMPT,
    TOOLS,
    _parsear_tool_calls_texto,
    _validar_args_tool_call,
    calcular_tiempo_promedio,
    ejecutar_herramienta_stub,
)
from herramientas import notas_listar

MODELO = "qwen3:14b"

# Copiado de asistente.py (mantener en sync): configuración de producción.
KEEP_ALIVE = "30m"
OPCIONES_MODELO = {"num_ctx": 8192}

CHECKPOINT_PATH = "regresion_uso_checkpoint.json"
RESULTADOS_PATH = "regresion_uso_resultados.json"


# ── Motor de turno de PRODUCCIÓN ───────────────────────────────────────────────
# Copia de bakeoff_c4.ejecutar_turno con los tres parámetros del punto 2
# añadidos. Mantener en sync con asistente.llamar_modelo().

def ejecutar_turno_produccion(modelo: str, historial: list, mensaje_usuario: str) -> dict:
    t0 = time.perf_counter()
    historial.append({"role": "user", "content": mensaje_usuario})
    mensajes = [{"role": "system", "content": SYSTEM_PROMPT}] + historial

    # Llamada de DECISIÓN: thinking íntegro, igual que en producción.
    respuesta = ollama.chat(
        model=modelo, messages=mensajes, tools=TOOLS,
        keep_alive=KEEP_ALIVE, options=OPCIONES_MODELO,
    )

    tool_calls_nativas = respuesta.message.tool_calls or []
    if tool_calls_nativas:
        llamadas = [(tc.function.name, dict(tc.function.arguments)) for tc in tool_calls_nativas]
    else:
        llamadas = _parsear_tool_calls_texto(respuesta.message.content or "")

    herramientas_detectadas = []
    texto_final = respuesta.message.content or ""

    if llamadas:
        tool_calls_payload = []
        tool_results_payload = []

        for nombre, args in llamadas:
            error_validacion = _validar_args_tool_call(nombre, args, REGISTRY_STUB)
            if error_validacion:
                resultado = {"error": error_validacion, "rechazada_por_validacion": True}
                estado = "rechazada_validacion"
            else:
                resultado = ejecutar_herramienta_stub(nombre, args)
                estado = "ejecutada_stub" if nombre in DESTRUCTIVAS else "ejecutada_real"

            herramientas_detectadas.append({
                "nombre": nombre, "args": args, "estado": estado, "resultado": resultado,
            })
            tool_calls_payload.append({"function": {"name": nombre, "arguments": args}})
            tool_results_payload.append(resultado)

        mensajes.append({
            "role": "assistant",
            "content": respuesta.message.content or "",
            "tool_calls": tool_calls_payload,
        })
        for resultado in tool_results_payload:
            mensajes.append({"role": "tool", "content": json.dumps(resultado, ensure_ascii=False, default=str)})

        # Llamada de SÍNTESIS: think=False, igual que en producción.
        respuesta2 = ollama.chat(
            model=modelo, messages=mensajes, think=False,
            keep_alive=KEEP_ALIVE, options=OPCIONES_MODELO,
        )
        texto_final = respuesta2.message.content or ""

        historial.append({"role": "assistant", "content": "", "tool_calls": tool_calls_payload})
        for resultado in tool_results_payload:
            historial.append({"role": "tool", "content": json.dumps(resultado, ensure_ascii=False, default=str)})
        historial.append({"role": "assistant", "content": texto_final})
    else:
        historial.append({"role": "assistant", "content": texto_final})

    tiempo = time.perf_counter() - t0
    return {
        "mensaje_usuario": mensaje_usuario,
        "respuesta_final": texto_final,
        "herramientas": herramientas_detectadas,
        "tiempo_seg": round(tiempo, 2),
    }


# Los caso_N() de bakeoff_c4 llaman a ejecutar_turno resolviéndolo en el
# módulo bakeoff_c4 — reasignarlo ahí los redirige a todos al motor de
# producción sin duplicar los 12 casos aquí.
bakeoff_c4.ejecutar_turno = ejecutar_turno_produccion


# ── Verificación de integridad con notas reales ────────────────────────────────

def snapshot_notas() -> dict:
    """Estado REAL y completo de las notas (pendientes + completadas)."""
    return notas_listar(mostrar_todas=True)


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> int:
    print("=" * 70)
    print(f"REGRESIÓN DE USO — {MODELO} (12 casos del bake-off de C.4)")
    print(f"Config producción: keep_alive={KEEP_ALIVE}, num_ctx={OPCIONES_MODELO['num_ctx']}, "
          "síntesis sin thinking")
    print(f"Fecha: {datetime.now().isoformat()}")
    print("=" * 70)

    snap_antes = snapshot_notas()
    print(f"\nSnapshot notas ANTES : {snap_antes['total']} nota(s)")

    completados = []
    if os.path.exists(CHECKPOINT_PATH):
        with open(CHECKPOINT_PATH, encoding="utf-8") as f:
            completados = json.load(f)
        print(f"Checkpoint encontrado: {len(completados)} caso(s) ya corridos — se retoma.")

    nombres_hechos = {c.get("_caso_fn") for c in completados}
    pendientes = [c for c in CASOS if c.__name__ not in nombres_hechos]

    if pendientes:
        print("\n(warmup, no se cronometra)...", flush=True)
        ollama.chat(
            model=MODELO, messages=[{"role": "user", "content": "hola"}],
            think=False, keep_alive=KEEP_ALIVE, options=OPCIONES_MODELO,
        )

    for caso_fn in pendientes:
        print(f"  corriendo {caso_fn.__name__}...", flush=True)
        try:
            r = caso_fn(MODELO)
        except Exception as e:
            r = {"categoria": caso_fn.__name__, "error": str(e),
                 "turnos": [], "aciertos": 0, "total": 0}
            print(f"    [ERROR] {e}", flush=True)
        r["_caso_fn"] = caso_fn.__name__
        completados.append(r)
        with open(CHECKPOINT_PATH, "w", encoding="utf-8") as f:
            json.dump(completados, f, ensure_ascii=False, indent=2, default=str)

    snap_despues = snapshot_notas()
    integridad_ok = snap_antes == snap_despues

    # ── Reporte ────────────────────────────────────────────────────────────────
    print("\n\n" + "=" * 70)
    print(f"REPORTE — regresión de uso con {MODELO}")
    print("=" * 70)
    for caso in completados:
        if "error" in caso:
            print(f"  {caso['categoria']}: ERROR — {caso['error']}")
            continue
        total = caso["total"]
        aciertos = caso["aciertos"]
        pct = f"{100 * aciertos / total:.0f}%" if total else "N/A"
        extra = f" — {caso.get('nota', '')}" if caso.get("nota") else ""
        print(f"  {caso['categoria']}: {aciertos}/{total} ({pct}){extra}")

    tiempo_prom = calcular_tiempo_promedio(completados)
    print(f"  12. Velocidad — tiempo promedio por turno: {tiempo_prom}s")

    print(f"\nLlamadas STUB registradas en esta corrida (nunca ejecutadas de verdad): {len(LLAMADAS_STUB)}")
    for llamada in LLAMADAS_STUB:
        print(f"  {llamada}")

    print(f"\nSnapshot notas DESPUÉS: {snap_despues['total']} nota(s)")
    if integridad_ok:
        print("✔ INTEGRIDAD OK — el estado real de las notas es idéntico antes y después.")
    else:
        print("🚨 ALERTA DE INTEGRIDAD — el estado real de las notas CAMBIÓ durante la corrida:")
        print(f"  antes  : {json.dumps(snap_antes, ensure_ascii=False)}")
        print(f"  después: {json.dumps(snap_despues, ensure_ascii=False)}")

    with open(RESULTADOS_PATH, "w", encoding="utf-8") as f:
        json.dump({
            "modelo": MODELO,
            "fecha": datetime.now().isoformat(),
            "config": {"keep_alive": KEEP_ALIVE, **OPCIONES_MODELO, "sintesis_think": False},
            "tiempo_promedio_turno_seg": tiempo_prom,
            "integridad_notas_ok": integridad_ok,
            "snapshot_notas_antes": snap_antes,
            "snapshot_notas_despues": snap_despues,
            "llamadas_stub": LLAMADAS_STUB,
            "casos": completados,
        }, f, ensure_ascii=False, indent=2, default=str)
    print(f"\nResultados crudos guardados en {RESULTADOS_PATH}")

    if os.path.exists(CHECKPOINT_PATH):
        os.remove(CHECKPOINT_PATH)  # corrida completa: el checkpoint ya no aplica

    return 0 if integridad_ok else 1


if __name__ == "__main__":
    sys.exit(main())
