#!/usr/bin/env python3
"""run_all_tests.py — Corre toda la regresión headless de Ascam en un comando.

Descubre automáticamente los test_*.py del repo raíz y corre cada uno como
subproceso independiente (aislamiento total: nada de estado global de un
módulo filtrándose a otro). Cada suite ya termina con sys.exit(0) si todo
pasó o sys.exit(distinto de 0) si algo falló — este script agrega esos
códigos de salida y produce un resumen único.

Uso:
  python run_all_tests.py            # corre todo
  python run_all_tests.py -v         # además muestra la salida completa de cada suite

Salida: código 0 si TODAS las suites pasan, distinto de 0 si alguna falla.

── Exclusiones deliberadas (no son regresión determinista) ──────────────────
  test_c3_gui_manual.py  — requiere un humano haciendo click en una ventana.
                            Ejecutar a mano cuando haga falta verificar la GUI.
  test_tools.py           — evaluación contra el modelo qwen3:14b REAL vía
                            Ollama: lenta (varias inferencias), no determinista
                            (depende del modelo) y requiere Ollama corriendo.
                            Es una evaluación de comportamiento del modelo, no
                            una regresión de código — correr a mano con
                            `python test_tools.py` cuando se cambie el modelo
                            o el prompting.
  bakeoff_c4.py, regresion_uso.py — bake-offs de modelos, no tests.
"""

import subprocess
import sys
import time
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

RAIZ = Path(__file__).resolve().parent

EXCLUIDOS = {
    "test_c3_gui_manual.py",  # requiere humano — ver docstring arriba
    "test_tools.py",          # requiere Ollama + modelo real — ver docstring arriba
}

VERDE   = "\033[92m"
ROJO    = "\033[91m"
AMARILLO = "\033[93m"
NEGRITA = "\033[1m"
RESET   = "\033[0m"

# Cuántas veces se reintenta una suite que falló ÚNICAMENTE por un transitorio
# de infraestructura conocido (ver TRANSITORIOS_INFRA). Cada reintento es un
# subproceso fresco.
_MAX_REINTENTOS_TRANSITORIO = 2

# Firmas de fallos que NO son bugs del proyecto sino ruido de infraestructura
# ajena, reproducible pero no determinista. Un fallo cuya salida contiene una
# de estas cadenas se reintenta en un proceso nuevo en vez de darse por FAIL.
#
# · "Nothing found on disk": bug del core Rust de chromadb 1.5.9 — al consultar
#   una colección chica recién reconstruida, su segmento HNSW a veces no está
#   en disco todavía y el planner falla. Ocurre ~1 de cada 12 corridas de
#   test_memoria y NO se recupera dentro del mismo proceso (verificado en la
#   auditoría: ni reintento, ni reabrir el cliente, ni reindexar lo arreglan;
#   un proceso nuevo con un store fresco sí funciona). En PRODUCCIÓN el mismo
#   error se degrada con gracia (el turno sigue sin memoria, buscar_contexto
#   devuelve {"error": ...}); acá solo evita que ese ruido tumbe la regresión
#   y comprometa el circuit breaker del loop de auditoría. Documentado como
#   backlog conocido: la solución real es actualizar/cambiar el motor vectorial.
TRANSITORIOS_INFRA = (
    "Nothing found on disk",
)


def descubrir_suites() -> list[Path]:
    suites = sorted(
        p for p in RAIZ.glob("test_*.py")
        if p.name not in EXCLUIDOS
    )
    return suites


def _correr_una_vez(script: Path) -> tuple[bool, float, str]:
    inicio = time.monotonic()
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(RAIZ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = time.monotonic() - inicio
    ok = proc.returncode == 0
    salida = (proc.stdout or "") + (proc.stderr or "")
    return ok, elapsed, salida


def correr_suite(script: Path, verbose: bool) -> tuple[bool, float, str, int]:
    """Corre una suite; si falla SOLO por un transitorio de infra conocido,
    la reintenta en un proceso nuevo. Devuelve (ok, segundos_totales, salida,
    reintentos_usados)."""
    ok, elapsed, salida = _correr_una_vez(script)
    reintentos = 0
    while (not ok
           and reintentos < _MAX_REINTENTOS_TRANSITORIO
           and any(firma in salida for firma in TRANSITORIOS_INFRA)):
        reintentos += 1
        print(f"  {AMARILLO}↻ transitorio de infra conocido; reintento "
              f"{reintentos}/{_MAX_REINTENTOS_TRANSITORIO} en proceso nuevo…{RESET}",
              flush=True)
        ok, elapsed_retry, salida = _correr_una_vez(script)
        elapsed += elapsed_retry
    if verbose or not ok:
        print(salida)
    return ok, elapsed, salida, reintentos


def main() -> int:
    verbose = "-v" in sys.argv or "--verbose" in sys.argv

    suites = descubrir_suites()
    if not suites:
        print(f"{ROJO}No se encontró ningún test_*.py en {RAIZ}{RESET}")
        return 1

    print(f"\n{NEGRITA}{'═' * 64}")
    print("  ASCAM-B — Regresión headless completa")
    print(f"  {len(suites)} suites  (excluidas: {', '.join(sorted(EXCLUIDOS))})")
    print(f"{'═' * 64}{RESET}\n")

    resultados = []
    for script in suites:
        print(f"{NEGRITA}▶ {script.name}{RESET}", end="", flush=True)
        ok, elapsed, _, reintentos = correr_suite(script, verbose)
        estado = f"{VERDE}✔ PASS{RESET}" if ok else f"{ROJO}✘ FAIL{RESET}"
        nota_retry = f" {AMARILLO}(tras {reintentos} reintento(s) por infra){RESET}" if ok and reintentos else ""
        print(f"  {estado}  ({elapsed:.1f}s){nota_retry}")
        resultados.append((script.name, ok, elapsed))

    total = len(resultados)
    passed = sum(1 for _, ok, _ in resultados if ok)
    duracion_total = sum(e for _, _, e in resultados)

    print(f"\n{NEGRITA}{'═' * 64}")
    print(f"  RESUMEN: {passed}/{total} suites OK  ({duracion_total:.1f}s totales)")
    print(f"{'═' * 64}{RESET}")
    if passed != total:
        print(f"\n  {ROJO}{NEGRITA}✘ Suites con fallos:{RESET}")
        for nombre, ok, _ in resultados:
            if not ok:
                print(f"    ✘ {nombre}")
        print(f"\n  {AMARILLO}Corré con -v o `python <suite>` directamente para ver el detalle.{RESET}\n")
        return 1

    print(f"\n  {VERDE}{NEGRITA}✔ TODO OK — regresión headless completa en verde{RESET}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
