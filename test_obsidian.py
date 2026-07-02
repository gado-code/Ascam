#!/usr/bin/env python3
"""
test_obsidian.py — Tests de las herramientas de Obsidian (Fase D)
====================================================================
Ejercita las 4 herramientas de herramientas_obsidian.py contra un vault
TEMPORAL creado con tempfile: crear una nota, leerla, buscarla, listarla,
y los casos de error (vault ausente, duplicados, títulos inválidos).

El vault real del usuario NO se toca en ningún test: VAULT_PATH se
sobrescribe con la carpeta temporal antes de cada escenario y la carpeta
se destruye al terminar. 100 % offline, sin Ollama ni APIs externas.

Ejecución:
  python test_obsidian.py
"""

import sys
import tempfile
from pathlib import Path

# Windows: con salida redirigida Python usa cp1252 y los caracteres del
# reporte lanzan UnicodeEncodeError (mismo caso que test_tools.py).
if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import herramientas_obsidian as ho
from herramientas_obsidian import (
    obsidian_buscar,
    obsidian_crear_nota,
    obsidian_leer_nota,
    obsidian_listar_notas,
)

# ── Reporte en consola (mismo estilo que test_tools.py) ────────────────────────

VERDE   = "\033[92m"
ROJO    = "\033[91m"
NEGRITA = "\033[1m"
RESET   = "\033[0m"

_resultados: list[tuple[str, bool, str]] = []


def check(nombre: str, condicion: bool, detalle: str = ""):
    """Registra e imprime un check individual."""
    _resultados.append((nombre, condicion, detalle))
    marca = f"{VERDE}✔{RESET}" if condicion else f"{ROJO}✘{RESET}"
    print(f"  {marca} {nombre}")
    if not condicion and detalle:
        print(f"      → {detalle}")


def seccion(titulo: str):
    print(f"\n{NEGRITA}{'═' * 60}\n  {titulo}\n{'═' * 60}{RESET}")


# ── Escenarios ─────────────────────────────────────────────────────────────────

def test_vault_inexistente():
    seccion("Vault inexistente → error claro, sin crash")
    ho.VAULT_PATH = Path(r"C:\ruta\que\no\existe\vault-fantasma")

    for nombre, fn in [
        ("listar", obsidian_listar_notas),
        ("buscar", lambda: obsidian_buscar("algo")),
        ("leer", lambda: obsidian_leer_nota("Nota")),
        ("crear", lambda: obsidian_crear_nota("Nota", "contenido")),
    ]:
        r = fn()
        check(
            f"{nombre}: devuelve dict con 'error' que menciona el vault",
            isinstance(r, dict) and "vault" in r.get("error", "").lower(),
            f"resultado: {r}",
        )


def test_ciclo_completo(vault: Path):
    seccion("Ciclo completo: crear → leer → buscar → listar")

    r = obsidian_crear_nota("Apuntes de Redes", "# Redes\n\nEl modelo OSI tiene 7 capas.")
    check("crear: ok=True", r.get("ok") is True, f"resultado: {r}")
    check(
        "crear: el archivo existe en el vault temporal",
        (vault / "Apuntes de Redes.md").is_file(),
    )

    r = obsidian_leer_nota("Apuntes de Redes")
    check("leer por nombre: devuelve el contenido", "7 capas" in r.get("contenido", ""), f"resultado: {r}")

    r = obsidian_leer_nota("apuntes de redes.md")
    check("leer: insensible a mayúsculas y acepta .md", "contenido" in r, f"resultado: {r}")

    r = obsidian_buscar("modelo osi")
    check(
        "buscar: encuentra la nota (case-insensitive)",
        r.get("total") == 1 and r["coincidencias"][0]["nombre"] == "Apuntes de Redes",
        f"resultado: {r}",
    )
    check(
        "buscar: incluye fragmento de contexto, no todo el archivo",
        "modelo OSI" in r["coincidencias"][0].get("fragmento", ""),
        f"resultado: {r}",
    )

    r = obsidian_buscar("texto-que-no-aparece-en-ninguna-parte")
    check("buscar sin resultados: total=0 sin error", r.get("total") == 0 and "error" not in r, f"resultado: {r}")

    r = obsidian_listar_notas()
    check(
        "listar: total=1 con nombre y ruta",
        r.get("total") == 1 and r["notas"][0]["ruta"] == "Apuntes de Redes.md",
        f"resultado: {r}",
    )


def test_no_sobrescritura(vault: Path):
    seccion("Protección contra sobrescritura")

    original = (vault / "Apuntes de Redes.md").read_text(encoding="utf-8")
    r = obsidian_crear_nota("Apuntes de Redes", "CONTENIDO QUE PISARÍA LA NOTA")
    check("crear duplicado: devuelve error", "error" in r and "existe" in r["error"].lower(), f"resultado: {r}")
    check(
        "crear duplicado: la nota original queda intacta",
        (vault / "Apuntes de Redes.md").read_text(encoding="utf-8") == original,
    )


def test_sanitizacion(vault: Path):
    seccion("Sanitización de títulos (caracteres inválidos en Windows)")

    r = obsidian_crear_nota('¿Redes: TCP/IP?', "contenido")
    check(
        "título con : / ? → se crea con nombre sanitizado y aviso",
        r.get("ok") is True and "aviso" in r and (vault / f"{r['nombre']}.md").is_file(),
        f"resultado: {r}",
    )
    check(
        "el nombre resultante no contiene caracteres inválidos",
        not set(r.get("nombre", "")) & set('\\/:*?"<>|'),
        f"nombre: {r.get('nombre')!r}",
    )

    r = obsidian_crear_nota("???", "contenido")
    check("título solo de caracteres inválidos → error claro", "error" in r, f"resultado: {r}")

    r = obsidian_crear_nota("CON", "contenido")
    check("nombre reservado de Windows (CON) → error claro", "error" in r, f"resultado: {r}")


def test_subcarpetas_e_ignoradas(vault: Path):
    seccion("Subcarpetas, carpetas internas y ambigüedad")

    (vault / "Semestre 2").mkdir()
    (vault / "Semestre 2" / "Apuntes de Redes.md").write_text("otra nota de redes", encoding="utf-8")
    (vault / ".obsidian").mkdir(exist_ok=True)
    (vault / ".obsidian" / "config.md").write_text("config interna", encoding="utf-8")
    (vault / ".trash").mkdir(exist_ok=True)
    (vault / ".trash" / "borrada.md").write_text("nota en papelera", encoding="utf-8")

    r = obsidian_listar_notas()
    rutas = {n["ruta"] for n in r.get("notas", [])}
    check(
        "listar: incluye la nota en subcarpeta",
        "Semestre 2/Apuntes de Redes.md" in rutas,
        f"rutas: {rutas}",
    )
    check(
        "listar: ignora .obsidian y .trash",
        not any(ruta.startswith(".") for ruta in rutas),
        f"rutas: {rutas}",
    )

    r = obsidian_leer_nota("Apuntes de Redes")
    check(
        "leer nombre ambiguo: pide la ruta exacta y lista opciones",
        "error" in r and len(r.get("opciones", [])) == 2,
        f"resultado: {r}",
    )

    r = obsidian_leer_nota("Semestre 2/Apuntes de Redes")
    check("leer por ruta relativa: desambigua", r.get("contenido") == "otra nota de redes", f"resultado: {r}")

    r = obsidian_leer_nota("Nota Inexistente")
    check("leer inexistente: error claro", "error" in r and "No existe" in r["error"], f"resultado: {r}")


def test_registro_integrado(vault: Path):
    seccion("Integración con TOOL_REGISTRY / TOOLS (herramientas.py)")

    from herramientas import TOOL_REGISTRY, TOOLS, ejecutar_herramienta

    nombres_obsidian = {
        "obsidian_listar_notas", "obsidian_leer_nota",
        "obsidian_buscar", "obsidian_crear_nota",
    }
    check(
        "las 4 herramientas están en TOOL_REGISTRY",
        nombres_obsidian <= set(TOOL_REGISTRY),
        f"faltan: {nombres_obsidian - set(TOOL_REGISTRY)}",
    )
    check(
        "las 4 tienen schema en TOOLS",
        nombres_obsidian <= {t["function"]["name"] for t in TOOLS},
    )
    check(
        "las 8 herramientas de C.1-C.4 siguen registradas",
        {"monitor_sistema", "notas_listar", "resumen_dia", "notas_completar",
         "notas_borrar", "organizar", "programar_crear", "programar_eliminar"}
        <= set(TOOL_REGISTRY),
    )
    check(
        "todas las de Obsidian son destructiva=False",
        all(not TOOL_REGISTRY[n]["destructiva"] for n in nombres_obsidian),
    )

    # Misma ruta de ejecución que asistente.py, incluyendo el filtrado de
    # args alucinados (id_nota no pertenece a obsidian_buscar).
    r = ejecutar_herramienta("obsidian_buscar", {"texto": "redes", "id_nota": 99})
    check(
        "ejecutar_herramienta: corre sin confirmación y filtra args alucinados",
        r.get("total", 0) >= 1 and "error" not in r,
        f"resultado: {r}",
    )


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{NEGRITA}{'═' * 60}")
    print("  ASCAM-B — Tests de herramientas Obsidian (Fase D)")
    print("  Vault temporal aislado — no toca el vault real")
    print(f"{'═' * 60}{RESET}")

    vault_real = ho.VAULT_PATH

    test_vault_inexistente()

    with tempfile.TemporaryDirectory(prefix="ascam_vault_test_") as tmp:
        vault = Path(tmp)
        ho.VAULT_PATH = vault
        try:
            test_ciclo_completo(vault)
            test_no_sobrescritura(vault)
            test_sanitizacion(vault)
            test_subcarpetas_e_ignoradas(vault)
            test_registro_integrado(vault)
        finally:
            ho.VAULT_PATH = vault_real

    total = len(_resultados)
    passed = sum(1 for _, ok_, _ in _resultados if ok_)
    print(f"\n{'═' * 60}")
    print(f"  {NEGRITA}RESUMEN: {passed}/{total} checks{RESET}")
    if passed == total:
        print(f"  {VERDE}{NEGRITA}✔ TODO OK — herramientas Obsidian listas{RESET}")
    else:
        print(f"  {ROJO}{NEGRITA}✘ HAY FALLOS — revisar arriba{RESET}")
        for nombre, ok_, _ in _resultados:
            if not ok_:
                print(f"    ✘ {nombre}")
    print(f"{'═' * 60}\n")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
