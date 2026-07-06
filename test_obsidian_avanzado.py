#!/usr/bin/env python3
"""
test_obsidian_avanzado.py — Tests de Obsidian nivel 3-4 (Fase G)
====================================================================
Commit 1: helpers de wikilinks (_parsear_wikilink, _extraer_wikilinks,
_enlace_apunta_a, _notas_que_enlazan, _resolver_nota) y la herramienta
de solo lectura obsidian_listar_enlaces.

Mismo patrón que test_obsidian.py (D.1): vault TEMPORAL con tempfile,
VAULT_PATH sobrescrito por escenario, 100 % offline. El vault real del
usuario no se toca nunca.

Ejecución:
  python test_obsidian_avanzado.py
"""

import sys
import tempfile
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import herramientas_obsidian as ho
from herramientas_obsidian import (
    _enlace_apunta_a,
    _extraer_wikilinks,
    _notas_que_enlazan,
    _parsear_wikilink,
    _resolver_nota,
    obsidian_listar_enlaces,
)

# ── Reporte en consola (mismo estilo que test_obsidian.py) ─────────────────────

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


# ── Escenarios ─────────────────────────────────────────────────────────────────

def test_parsear_wikilink():
    seccion("_parsear_wikilink: alias, anclas, subrutas, .md")

    casos = [
        ("Nota", {"objetivo": "Nota", "ancla": None, "alias": None}),
        ("Nota|texto visible", {"objetivo": "Nota", "ancla": None, "alias": "texto visible"}),
        ("Nota#Sección", {"objetivo": "Nota", "ancla": "Sección", "alias": None}),
        ("Nota#^bloque", {"objetivo": "Nota", "ancla": "^bloque", "alias": None}),
        ("Nota#Sección|alias", {"objetivo": "Nota", "ancla": "Sección", "alias": "alias"}),
        ("Carpeta/Sub/Nota", {"objetivo": "Carpeta/Sub/Nota", "ancla": None, "alias": None}),
        ("Nota.md", {"objetivo": "Nota", "ancla": None, "alias": None}),
        ("Carpeta\\Nota", {"objetivo": "Carpeta/Nota", "ancla": None, "alias": None}),
        ("#Sección interna", {"objetivo": "", "ancla": "Sección interna", "alias": None}),
        # el alias puede contener '#' y '|': solo cortan el PRIMERO de cada uno
        ("Nota|alias | con barra", {"objetivo": "Nota", "ancla": None, "alias": "alias | con barra"}),
    ]
    for interior, esperado in casos:
        r = _parsear_wikilink(interior)
        check(
            f"[[{interior}]] → {esperado['objetivo']!r}"
            + (f" #{esperado['ancla']}" if esperado["ancla"] else "")
            + (f" |{esperado['alias']}" if esperado["alias"] else ""),
            r == esperado,
            f"resultado: {r}",
        )


def test_extraer_wikilinks():
    seccion("_extraer_wikilinks: múltiples enlaces, embeds, forma cruda")

    texto = (
        "Ver [[Proyecto X]] y también [[Proyecto X#Plan|el plan]].\n"
        "Imagen embebida: ![[Diagrama]]\n"
        "Esto no es enlace: [corchete suelto] ni [[]]\n"
        "Subruta: [[Semestre 2/Redes]]"
    )
    enlaces = _extraer_wikilinks(texto)
    check("detecta exactamente 4 wikilinks", len(enlaces) == 4,
          f"detectados: {[e['crudo'] for e in enlaces]}")
    check("el embed ![[Diagrama]] viene marcado embed=True",
          any(e["embed"] and e["objetivo"] == "Diagrama" for e in enlaces))
    check("los no-embed vienen embed=False",
          all(not e["embed"] for e in enlaces if e["objetivo"] != "Diagrama"))
    check("la forma cruda conserva el enlace completo",
          any(e["crudo"] == "[[Proyecto X#Plan|el plan]]" for e in enlaces))
    check("[[]] vacío no cuenta como enlace",
          all(e["crudo"] != "[[]]" for e in enlaces))


def test_enlace_apunta_a():
    seccion("_enlace_apunta_a: nombre base vs ruta, criterio de mover")

    # nota afectada: stem='Redes', ruta='Semestre 2/Redes.md'
    args = ("Redes", "Semestre 2/Redes.md")
    check("[[Redes]] (solo nombre) resuelve a la nota aunque esté en carpeta",
          _enlace_apunta_a("Redes", *args))
    check("insensible a mayúsculas: [[redes]] también",
          _enlace_apunta_a("redes", *args))
    check("[[Semestre 2/Redes]] (ruta completa) resuelve",
          _enlace_apunta_a("Semestre 2/Redes", *args))
    check("[[Otra/Redes]] (ruta equivocada) NO resuelve",
          not _enlace_apunta_a("Otra/Redes", *args))
    check("[[Redes Avanzadas]] (otro nombre) NO resuelve",
          not _enlace_apunta_a("Redes Avanzadas", *args))
    check("objetivo vacío ([[#ancla]] interno) NO resuelve",
          not _enlace_apunta_a("", *args))

    # criterio de MOVER (solo_ruta=True): los de solo-nombre no se rompen
    check("solo_ruta: [[Redes]] de solo-nombre NO cuenta (no se rompe al mover)",
          not _enlace_apunta_a("Redes", *args, solo_ruta=True))
    check("solo_ruta: [[Semestre 2/Redes]] con ruta SÍ cuenta (se rompe al mover)",
          _enlace_apunta_a("Semestre 2/Redes", *args, solo_ruta=True))


def _crear_vault_enlazado(vault: Path):
    """Vault de prueba: 'Proyecto X' recibe enlaces desde A, B y C."""
    (vault / "Proyecto X.md").write_text(
        "# Proyecto X\n\nVer [[Nota A]] y [[Inexistente]].\n"
        "Auto-referencia: [[Proyecto X#Plan]]\n",
        encoding="utf-8",
    )
    (vault / "Nota A.md").write_text(
        "Depende de [[Proyecto X]].", encoding="utf-8")
    (vault / "Nota B.md").write_text(
        "Ver [[Proyecto X|el proyecto]] y su plan [[Proyecto X#Plan]].",
        encoding="utf-8",
    )
    (vault / "Nota C.md").write_text(
        "Embebido: ![[Proyecto X]]", encoding="utf-8")
    (vault / "Suelta.md").write_text(
        "No enlaza a nadie.", encoding="utf-8")
    carpeta = vault / "Carpeta"
    carpeta.mkdir()
    (carpeta / "Con Ruta.md").write_text(
        "Enlace con ruta: [[Carpeta/Objetivo]] y sin ruta: [[Objetivo]].",
        encoding="utf-8",
    )
    (carpeta / "Objetivo.md").write_text("Nota objetivo.", encoding="utf-8")


def test_notas_que_enlazan(vault: Path):
    seccion("_notas_que_enlazan: backlinks reales, self-links excluidos")

    afectadas = _notas_que_enlazan(vault, "Proyecto X", "Proyecto X.md")
    nombres = {a["nombre"] for a in afectadas}
    check("encuentra las 3 notas que enlazan a 'Proyecto X' (A, B, C)",
          nombres == {"Nota A", "Nota B", "Nota C"},
          f"encontradas: {nombres}")
    check("la propia nota (self-link [[Proyecto X#Plan]]) queda excluida",
          "Proyecto X" not in nombres)
    b = next((a for a in afectadas if a["nombre"] == "Nota B"), {})
    check("Nota B reporta sus 2 formas de enlace (alias y ancla)",
          len(b.get("enlaces", [])) == 2, f"enlaces: {b.get('enlaces')}")
    check("el embed de Nota C cuenta como enlace",
          any(a["nombre"] == "Nota C" for a in afectadas))

    afectadas = _notas_que_enlazan(vault, "Suelta", "Suelta.md")
    check("nota sin backlinks → lista vacía", afectadas == [])

    # criterio de mover: 'Objetivo' está en Carpeta/; solo el enlace con
    # ruta explícita de 'Con Ruta.md' se rompería al moverla
    afectadas = _notas_que_enlazan(vault, "Objetivo", "Carpeta/Objetivo.md",
                                   solo_ruta=True)
    check("solo_ruta: detecta únicamente el enlace [[Carpeta/Objetivo]]",
          len(afectadas) == 1
          and afectadas[0]["enlaces"] == ["[[Carpeta/Objetivo]]"],
          f"afectadas: {afectadas}")


def test_resolver_nota(vault: Path):
    seccion("_resolver_nota: resolución, sugerencias y ambigüedad")

    ruta, rel, err = _resolver_nota(vault, "proyecto x.MD")
    check("resuelve por nombre, insensible a mayúsculas y .md",
          err is None and rel.as_posix() == "Proyecto X.md", f"err: {err}")

    ruta, rel, err = _resolver_nota(vault, "Carpeta/Objetivo")
    check("resuelve por ruta relativa", err is None and ruta.is_file(), f"err: {err}")

    ruta, rel, err = _resolver_nota(vault, "No Existe")
    check("inexistente → error claro", ruta is None and "No existe" in err["error"])

    ruta, rel, err = _resolver_nota(vault, "")
    check("nombre vacío → error, no crash", err is not None and "error" in err)

    (vault / "Duplicada.md").write_text("raíz", encoding="utf-8")
    (vault / "Carpeta" / "Duplicada.md").write_text("carpeta", encoding="utf-8")
    ruta, rel, err = _resolver_nota(vault, "Duplicada")
    check("nombre ambiguo → error con las 2 opciones",
          err is not None and len(err.get("opciones", [])) == 2, f"err: {err}")


def test_listar_enlaces(vault: Path):
    seccion("obsidian_listar_enlaces: salientes, entrantes, enlaces rotos")

    r = obsidian_listar_enlaces("Proyecto X")
    check("devuelve nombre y ruta de la nota",
          r.get("nombre") == "Proyecto X" and r.get("ruta") == "Proyecto X.md",
          f"resultado: {r}")
    salientes = {s["objetivo"]: s for s in r.get("salientes", [])}
    check("salientes: [[Nota A]] existe=True",
          salientes.get("Nota A", {}).get("existe") is True, f"salientes: {salientes}")
    check("salientes: [[Inexistente]] existe=False (enlace ya roto)",
          salientes.get("Inexistente", {}).get("existe") is False)
    check("salientes: el self-link [[Proyecto X#Plan]] aparece con destino",
          salientes.get("Proyecto X", {}).get("existe") is True)
    entrantes = {e["nombre"] for e in r.get("entrantes", [])}
    check("entrantes: exactamente Nota A, Nota B y Nota C",
          entrantes == {"Nota A", "Nota B", "Nota C"}, f"entrantes: {entrantes}")
    check("totales coherentes con las listas",
          r.get("total_salientes") == len(r.get("salientes", []))
          and r.get("total_entrantes") == 3)

    r = obsidian_listar_enlaces("Suelta")
    check("nota aislada: 0 salientes y 0 entrantes, sin error",
          r.get("total_salientes") == 0 and r.get("total_entrantes") == 0
          and "error" not in r, f"resultado: {r}")

    r = obsidian_listar_enlaces("No Existe")
    check("nota inexistente → error claro", "error" in r, f"resultado: {r}")


def test_vault_inexistente():
    seccion("Vault inexistente → error claro, sin crash")
    ho.VAULT_PATH = Path(r"C:\ruta\que\no\existe\vault-fantasma")
    r = obsidian_listar_enlaces("Nota")
    check("listar_enlaces: dict con 'error' que menciona el vault",
          isinstance(r, dict) and "vault" in r.get("error", "").lower(),
          f"resultado: {r}")


def test_registro_integrado(vault: Path):
    seccion("Integración con TOOL_REGISTRY / TOOLS")

    from herramientas import TOOL_REGISTRY, TOOLS, ejecutar_herramienta

    check("obsidian_listar_enlaces está en TOOL_REGISTRY",
          "obsidian_listar_enlaces" in TOOL_REGISTRY)
    check("es destructiva=False (solo lectura)",
          TOOL_REGISTRY["obsidian_listar_enlaces"]["destructiva"] is False)
    check("tiene schema en TOOLS",
          "obsidian_listar_enlaces" in {t["function"]["name"] for t in TOOLS})

    r = ejecutar_herramienta(
        "obsidian_listar_enlaces",
        {"nombre_o_ruta": "Proyecto X", "arg_alucinado": 1},
    )
    check("ejecutar_herramienta: corre sin confirmación y filtra args alucinados",
          r.get("total_entrantes") == 3 and "error" not in r, f"resultado: {r}")


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{NEGRITA}{'═' * 60}")
    print("  ASCAM-B — Tests Obsidian nivel 3-4, commit 1 (Fase G)")
    print("  Vault temporal aislado — no toca el vault real")
    print(f"{'═' * 60}{RESET}")

    vault_real = ho.VAULT_PATH

    test_parsear_wikilink()
    test_extraer_wikilinks()
    test_enlace_apunta_a()

    with tempfile.TemporaryDirectory(prefix="ascam_vault_test_g_") as tmp:
        vault = Path(tmp)
        ho.VAULT_PATH = vault
        try:
            _crear_vault_enlazado(vault)
            test_notas_que_enlazan(vault)
            test_resolver_nota(vault)
            test_listar_enlaces(vault)
            test_registro_integrado(vault)
        finally:
            ho.VAULT_PATH = vault_real

    test_vault_inexistente()
    ho.VAULT_PATH = vault_real

    total = len(_resultados)
    passed = sum(1 for _, ok_, _ in _resultados if ok_)
    print(f"\n{'═' * 60}")
    print(f"  {NEGRITA}RESUMEN: {passed}/{total} checks{RESET}")
    if passed == total:
        print(f"  {VERDE}{NEGRITA}✔ TODO OK — wikilinks y listar_enlaces listos{RESET}")
    else:
        print(f"  {ROJO}{NEGRITA}✘ HAY FALLOS — revisar arriba{RESET}")
        for nombre, ok_, _ in _resultados:
            if not ok_:
                print(f"    ✘ {nombre}")
    print(f"{'═' * 60}\n")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
