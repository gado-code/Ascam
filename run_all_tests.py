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


def descubrir_suites() -> list[Path]:
    suites = sorted(
        p for p in RAIZ.glob("test_*.py")
        if p.name not in EXCLUIDOS
    )
    return suites


def correr_suite(script: Path, verbose: bool) -> tuple[bool, float, str]:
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
    if verbose or not ok:
        print(salida)
    return ok, elapsed, salida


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
        ok, elapsed, _ = correr_suite(script, verbose)
        estado = f"{VERDE}✔ PASS{RESET}" if ok else f"{ROJO}✘ FAIL{RESET}"
        print(f"  {estado}  ({elapsed:.1f}s)")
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
