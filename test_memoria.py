#!/usr/bin/env python3
"""
test_memoria.py — Tests de la memoria semántica (Fase D, ChromaDB)
====================================================================
Ejercita memoria_semantica.py SIN tocar nada real:
  - ChromaDB en carpeta temporal (CHROMA_PATH sobrescrita) — nunca ./chroma_db
  - Vault de Obsidian temporal (VAULT_PATH sobrescrita) — nunca el vault real
  - Embeddings stubbeados (_embed_override) — no requiere Ollama corriendo
  - Resúmenes stubbeados (llamar_modelo inyectable) — no requiere qwen3:14b

El stub de embeddings usa vectores por palabras clave: textos que comparten
palabras clave quedan cerca (distancia coseno baja) y textos sin relación
quedan lejos — suficiente para probar toda la tubería (colecciones, umbral,
metadata, formato del contexto) de forma determinista y offline.

Ejecución:
  python test_memoria.py
"""

import sys
import tempfile
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import herramientas_obsidian as ho
import memoria_semantica as ms

# ── Stub de embeddings (determinista, offline) ─────────────────────────────────

_PALABRAS_CLAVE = [
    "redes", "osi", "capas", "matricula", "turnos",
    "cocina", "recetas", "python", "chromadb",
]


def stub_embed(textos):
    """Vector = conteo de palabras clave (+ dim constante para evitar vector nulo)."""
    vectores = []
    for texto in textos:
        t = texto.lower()
        vectores.append([float(t.count(p)) for p in _PALABRAS_CLAVE] + [0.05])
    return vectores


# ── Reporte (mismo estilo que test_obsidian.py) ────────────────────────────────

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

def test_criterio_indexable():
    seccion("Criterio anti-ruido: qué sesiones vale la pena indexar")

    check("sesión vacía → NO indexable", not ms.sesion_indexable([]))
    check(
        "2 mensajes → NO indexable",
        not ms.sesion_indexable([("user", "hola"), ("assistant", "¡Hola!")]),
    )
    check(
        "3 mensajes pero usuario trivial → NO indexable",
        not ms.sesion_indexable(
            [("user", "hola"), ("assistant", "¡Hola!"), ("user", "ok")]
        ),
    )
    check(
        "conversación con sustancia → SÍ indexable",
        ms.sesion_indexable([
            ("user", "¿Cómo configuro la red del laboratorio de la universidad?"),
            ("assistant", "Primero revisa la máscara de subred..."),
            ("user", "Perfecto, ¿y el gateway?"),
            ("assistant", "El gateway va en 192.168.1.1"),
        ]),
    )


def test_fragmentar():
    seccion("Fragmentación de notas largas")

    corta = "Una nota corta de una sola línea."
    check("nota corta → 1 fragmento", ms._fragmentar(corta) == [corta])

    parrafos = "\n\n".join(f"Párrafo {i}: " + "x" * 400 for i in range(6))
    frags = ms._fragmentar(parrafos)
    check(
        "nota larga → varios fragmentos ≤ máximo",
        len(frags) > 1 and all(len(f) <= ms._MAX_CHARS_FRAGMENTO for f in frags),
        f"{len(frags)} fragmentos, tamaños {[len(f) for f in frags]}",
    )
    check(
        "no se pierde contenido al fragmentar",
        "".join(frags).replace("\n\n", "") == parrafos.replace("\n\n", ""),
    )

    gigante = "y" * 3000  # un solo párrafo mayor que el máximo → corte en seco
    frags = ms._fragmentar(gigante)
    check(
        "párrafo gigante sin saltos → se parte igual",
        len(frags) == 3 and sum(len(f) for f in frags) == 3000,
        f"{[len(f) for f in frags]}",
    )


def test_sesiones():
    seccion("Pieza 1: indexación de resúmenes de sesión")

    mensajes = [
        ("user", "Explícame el modelo OSI de redes para el examen"),
        ("assistant", "El modelo OSI tiene 7 capas..."),
        ("user", "¿Y cuál es la capa de transporte?"),
        ("assistant", "La capa 4, donde viven TCP y UDP."),
    ]
    resumen_stub = (
        "El usuario pidió una explicación del modelo OSI de redes para un "
        "examen; se explicaron las 7 capas y la capa de transporte."
    )

    r = ms.resumir_e_indexar_sesion(
        101, mensajes, nombre="Sesión redes", fecha="2026-07-01",
        llamar_modelo=lambda prompt: resumen_stub,
    )
    check("sesión con sustancia → indexada", r.get("indexada") is True, f"{r}")

    check(
        "necesita_indexar: False si no cambió",
        not ms.necesita_indexar(101, len(mensajes)),
    )
    check(
        "necesita_indexar: True si la sesión creció",
        ms.necesita_indexar(101, len(mensajes) + 2),
    )
    check("necesita_indexar: True si nunca se indexó", ms.necesita_indexar(999, 10))

    r2 = ms.resumir_e_indexar_sesion(
        101, mensajes, llamar_modelo=lambda p: "no debería llamarse",
    )
    check(
        "reindexar sin cambios → se salta (no llama al modelo)",
        r2.get("indexada") is False and "al día" in r2.get("motivo", ""),
        f"{r2}",
    )

    r3 = ms.resumir_e_indexar_sesion(
        102, [("user", "hola")], llamar_modelo=lambda p: "x",
    )
    check("sesión trivial → no se indexa", r3.get("indexada") is False, f"{r3}")

    ms.eliminar_sesion_indexada(101)
    check("eliminar_sesion_indexada: desaparece del índice", ms.necesita_indexar(101, len(mensajes)))

    # Se reindexa para los tests de búsqueda de más abajo.
    ms.resumir_e_indexar_sesion(
        101, mensajes, nombre="Sesión redes", fecha="2026-07-01",
        llamar_modelo=lambda prompt: resumen_stub,
    )


def test_obsidian_index(vault: Path):
    seccion("Pieza 2: indexación del vault de Obsidian")

    (vault / "Matricula.md").write_text(
        "# Matricula\n\nEl proceso de matricula de materias abre en agosto.",
        encoding="utf-8",
    )
    (vault / "Turnos.md").write_text(
        "# Turnos\n\nLa consulta de turnos se hace en el portal estudiantil.",
        encoding="utf-8",
    )
    (vault / "Larga.md").write_text(
        "\n\n".join("Sección sobre python. " + "z" * 500 for _ in range(4)),
        encoding="utf-8",
    )

    r = ms.reindexar_obsidian()
    check(
        "reindexar: 3 notas, más fragmentos que notas (la larga se parte)",
        r.get("ok") and r["notas"] == 3 and r["fragmentos"] > 3,
        f"{r}",
    )
    desact = ms.obsidian_desactualizado()
    detalle = ""
    if desact:  # volcado de estado para diagnosticar el desajuste exacto
        try:
            res = ms._coleccion(ms.COLECCION_OBSIDIAN).get(include=["metadatas"])
            detalle = (f"actual={ms._estado_vault()} "
                       f"indexado={[(m['ruta'], m['mtime']) for m in res['metadatas']]}")
        except Exception as e:
            detalle = f"excepción leyendo el índice: {e!r}"
    check("recién indexado → NO desactualizado", not desact, detalle)

    (vault / "Nueva.md").write_text("Apunte nuevo sobre chromadb.", encoding="utf-8")
    check("nota nueva en el vault → desactualizado", ms.obsidian_desactualizado())

    r = ms.reindexar_obsidian()
    check("reindexar de nuevo: recoge la nota nueva", r.get("ok") and r["notas"] == 4, f"{r}")

    (vault / "Nueva.md").unlink()
    r = ms.reindexar_obsidian()
    check(
        "nota borrada fuera de Ascam → desaparece del índice al reindexar",
        r.get("ok") and r["notas"] == 3,
        f"{r}",
    )


def test_busqueda():
    seccion("Pieza 3: búsqueda con umbral y etiquetado por fuente")

    contexto, detalles = ms.buscar_contexto("redes y el modelo osi")
    check(
        "consulta relevante → devuelve contexto",
        contexto is not None and "error" not in detalles,
        f"detalles: {detalles}",
    )
    check(
        "resultados de sesiones etiquetados como conversaciones pasadas",
        contexto is not None and "conversaciones pasadas" in contexto,
        f"contexto: {contexto!r}",
    )
    check(
        "incluye tiempos medidos (t_total)",
        "t_total" in detalles,
        f"{detalles}",
    )

    contexto, detalles = ms.buscar_contexto("matricula de materias")
    check(
        "consulta sobre notas → contexto etiquetado como vault de Obsidian",
        contexto is not None and "vault de Obsidian" in contexto and "Matricula.md" in contexto,
        f"contexto: {contexto!r}",
    )

    contexto, detalles = ms.buscar_contexto("recetas de cocina italiana")
    check(
        "consulta sin relación → None (no se fuerza contexto irrelevante)",
        contexto is None and detalles.get("n_sesiones") == 0 and detalles.get("n_obsidian") == 0,
        f"contexto: {contexto!r}, detalles: {detalles}",
    )


def test_degradacion(vault: Path):
    seccion("Degradación con gracia")

    ho.VAULT_PATH = Path(r"C:\no\existe\vault-fantasma")
    r = ms.reindexar_obsidian()
    check("vault ausente → error claro, sin excepción", "error" in r and "vault" in r["error"].lower(), f"{r}")
    ho.VAULT_PATH = vault

    def embed_roto(textos):
        raise RuntimeError("Ollama caído (simulado)")

    ms._embed_override = embed_roto
    contexto, detalles = ms.buscar_contexto("cualquier cosa")
    check(
        "embeddings caídos → (None, error) sin excepción; el turno sigue",
        contexto is None and "error" in detalles,
        f"{detalles}",
    )
    r = ms.indexar_resumen_sesion(500, "un resumen")
    check("indexar con embeddings caídos → dict con error", "error" in r, f"{r}")
    ms._embed_override = stub_embed


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{NEGRITA}{'═' * 60}")
    print("  ASCAM-B — Tests de memoria semántica (Fase D)")
    print("  ChromaDB temporal + vault temporal + embeddings stub")
    print(f"{'═' * 60}{RESET}")

    vault_real = ho.VAULT_PATH
    chroma_real = ms.CHROMA_PATH
    ms._embed_override = stub_embed

    with tempfile.TemporaryDirectory(prefix="ascam_memoria_test_", ignore_cleanup_errors=True) as tmp:
        base = Path(tmp)
        (base / "vault").mkdir()
        ho.VAULT_PATH = base / "vault"
        ms.CHROMA_PATH = base / "chroma"
        try:
            test_criterio_indexable()
            test_fragmentar()
            test_sesiones()
            test_obsidian_index(base / "vault")
            test_busqueda()
            test_degradacion(base / "vault")
        finally:
            ho.VAULT_PATH = vault_real
            ms.CHROMA_PATH = chroma_real
            ms._embed_override = None

    total = len(_resultados)
    passed = sum(1 for _, ok_, _ in _resultados if ok_)
    print(f"\n{'═' * 60}")
    print(f"  {NEGRITA}RESUMEN: {passed}/{total} checks{RESET}")
    if passed == total:
        print(f"  {VERDE}{NEGRITA}✔ TODO OK — memoria semántica lista{RESET}")
    else:
        print(f"  {ROJO}{NEGRITA}✘ HAY FALLOS — revisar arriba{RESET}")
        for nombre, ok_, _ in _resultados:
            if not ok_:
                print(f"    ✘ {nombre}")
    print(f"{'═' * 60}\n")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
