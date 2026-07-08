#!/usr/bin/env python3
"""
test_obsidian_avanzado.py — Tests de Obsidian nivel 3-4 (Fase G)
====================================================================
Commit 1: helpers de wikilinks (_parsear_wikilink, _extraer_wikilinks,
_enlace_apunta_a, _notas_que_enlazan, _resolver_nota) y la herramienta
de solo lectura obsidian_listar_enlaces.
Commit 2: obsidian_editar_nota y obsidian_actualizar_frontmatter
(destructivas: gate de C.3 verificado — sin confirmado=True no ejecutan).
Commit 3: obsidian_mover_nota / renombrar / borrar con integridad de
wikilinks: el diálogo informa qué notas quedarían con enlaces rotos y la
reescritura tras confirmar se verifica sobre el contenido real.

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
    _desc_actualizar_frontmatter,
    _desc_borrar_nota,
    _desc_editar_nota,
    _desc_mover_nota,
    _desc_renombrar_nota,
    _enlace_apunta_a,
    _extraer_wikilinks,
    _notas_que_enlazan,
    _parsear_wikilink,
    _resolver_nota,
    _separar_frontmatter,
    _validar_carpeta_destino,
    obsidian_actualizar_frontmatter,
    obsidian_borrar_nota,
    obsidian_editar_nota,
    obsidian_listar_enlaces,
    obsidian_mover_nota,
    obsidian_renombrar_nota,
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


def test_editar_nota(vault: Path):
    seccion("obsidian_editar_nota: gate C.3 + reemplazo + anti-creación")

    from herramientas import ejecutar_herramienta

    (vault / "Editable.md").write_text("contenido original", encoding="utf-8")

    # capa 2 de seguridad: llamada directa sin confirmado → PermissionError
    bloqueada = False
    try:
        obsidian_editar_nota("Editable", "pisado")
    except PermissionError:
        bloqueada = True
    check("llamada directa sin confirmado → PermissionError", bloqueada)

    r = ejecutar_herramienta("obsidian_editar_nota",
                             {"nombre_o_ruta": "Editable", "contenido_nuevo": "pisado"})
    check("ejecutar_herramienta sin confirmar → bloqueado_por_seguridad",
          r.get("bloqueado_por_seguridad") is True, f"resultado: {r}")
    check("el contenido original sigue intacto tras el bloqueo",
          (vault / "Editable.md").read_text(encoding="utf-8") == "contenido original")

    r = ejecutar_herramienta(
        "obsidian_editar_nota",
        {"nombre_o_ruta": "Editable", "contenido_nuevo": "contenido nuevo"},
        confirmado=True,
    )
    check("con confirmado=True: ok con caracteres antes/después",
          r.get("ok") is True and r.get("caracteres_antes") == 18
          and r.get("caracteres_despues") == 15, f"resultado: {r}")
    check("el archivo quedó con el contenido nuevo",
          (vault / "Editable.md").read_text(encoding="utf-8") == "contenido nuevo")

    r = obsidian_editar_nota("Fantasma", "lo que sea", confirmado=True)
    check("nota inexistente → error claro", "error" in r and "No existe" in r["error"],
          f"resultado: {r}")
    check("y NO se creó el archivo por accidente",
          not (vault / "Fantasma.md").exists())

    desc = _desc_editar_nota({"nombre_o_ruta": "Editable", "contenido_nuevo": "abc"})
    check("descripción del diálogo: menciona la nota y los caracteres actuales",
          "Editable" in desc and "3 caracteres" in desc and "15 caracteres" in desc,
          f"desc: {desc}")


def test_frontmatter(vault: Path):
    seccion("obsidian_actualizar_frontmatter: preservación, null, creación")

    import yaml
    from herramientas import ejecutar_herramienta

    (vault / "Con FM.md").write_text(
        "---\ntitulo: Redes\ntags:\n- uni\nestado: activo\n---\n# Cuerpo\n\nTexto.",
        encoding="utf-8",
    )

    r = ejecutar_herramienta(
        "obsidian_actualizar_frontmatter",
        {"nombre_o_ruta": "Con FM", "campos": {"estado": "cerrado", "prioridad": 2}},
    )
    check("sin confirmar → bloqueado_por_seguridad",
          r.get("bloqueado_por_seguridad") is True, f"resultado: {r}")

    r = obsidian_actualizar_frontmatter(
        "Con FM", {"estado": "cerrado", "prioridad": 2}, confirmado=True)
    check("actualiza: ok, frontmatter_creado=False, campos establecidos",
          r.get("ok") is True and r.get("frontmatter_creado") is False
          and set(r.get("campos_establecidos", [])) == {"estado", "prioridad"},
          f"resultado: {r}")

    texto = (vault / "Con FM.md").read_text(encoding="utf-8")
    datos, cuerpo, err = _separar_frontmatter(texto)
    check("campos no mencionados preservados (titulo, tags)",
          datos.get("titulo") == "Redes" and datos.get("tags") == ["uni"],
          f"datos: {datos}")
    check("campo actualizado y campo nuevo presentes",
          datos.get("estado") == "cerrado" and datos.get("prioridad") == 2)
    check("orden preservado: titulo antes que estado; prioridad al final",
          texto.index("titulo:") < texto.index("estado:") < texto.index("prioridad:"))
    check("el cuerpo quedó intacto", cuerpo == "# Cuerpo\n\nTexto.")

    r = obsidian_actualizar_frontmatter("Con FM", {"prioridad": None}, confirmado=True)
    check("valor null elimina el campo",
          r.get("campos_eliminados") == ["prioridad"], f"resultado: {r}")
    datos, _, _ = _separar_frontmatter((vault / "Con FM.md").read_text(encoding="utf-8"))
    check("prioridad ya no está; el resto sigue",
          "prioridad" not in datos and datos.get("estado") == "cerrado")

    # nota SIN frontmatter → se crea el bloque (decisión confirmada)
    (vault / "Sin FM.md").write_text("Solo cuerpo.", encoding="utf-8")
    desc = _desc_actualizar_frontmatter(
        {"nombre_o_ruta": "Sin FM", "campos": {"tags": ["uni"]}})
    check("descripción del diálogo avisa que se creará el bloque",
          "se creará" in desc, f"desc: {desc}")
    r = obsidian_actualizar_frontmatter("Sin FM", {"tags": ["uni"]}, confirmado=True)
    texto = (vault / "Sin FM.md").read_text(encoding="utf-8")
    check("frontmatter_creado=True y el bloque quedó al inicio",
          r.get("frontmatter_creado") is True and texto.startswith("---\n"),
          f"resultado: {r}; texto: {texto!r}")
    datos, cuerpo, _ = _separar_frontmatter(texto)
    check("bloque nuevo legible y cuerpo original intacto",
          datos == {"tags": ["uni"]} and cuerpo == "Solo cuerpo.", f"texto: {texto!r}")

    # YAML inválido → no tocar nada
    original = "---\n: :\n  - roto: [\n---\ncuerpo"
    (vault / "FM Roto.md").write_text(original, encoding="utf-8")
    r = obsidian_actualizar_frontmatter("FM Roto", {"a": 1}, confirmado=True)
    check("frontmatter inválido → error sin tocar el archivo",
          "error" in r
          and (vault / "FM Roto.md").read_text(encoding="utf-8") == original,
          f"resultado: {r}")

    # campos como string JSON (el modelo a veces manda el objeto serializado)
    r = obsidian_actualizar_frontmatter(
        "Con FM", '{"revisado": true}', confirmado=True)
    check("campos como string JSON → se acepta",
          r.get("ok") is True and r.get("campos_establecidos") == ["revisado"],
          f"resultado: {r}")

    r = obsidian_actualizar_frontmatter("Con FM", {}, confirmado=True)
    check("campos vacío → error claro, sin escribir", "error" in r, f"resultado: {r}")

    # comentarios YAML → aviso de que no se preservan
    (vault / "FM Comentado.md").write_text(
        "---\n# comentario\nclave: valor\n---\ncuerpo", encoding="utf-8")
    r = obsidian_actualizar_frontmatter("FM Comentado", {"otra": 1}, confirmado=True)
    check("frontmatter con comentarios → resultado incluye aviso",
          r.get("ok") is True and "coment" in r.get("aviso", "").lower(),
          f"resultado: {r}")


def test_decorador_en_sync():
    seccion("Decorador duplicado: identidad byte-a-byte con herramientas.py")

    import herramientas

    def dummy(x):
        return x

    wa = herramientas.requiere_confirmacion(dummy)
    wb = ho._requiere_confirmacion(dummy)
    check("bytecode del wrapper idéntico (co_code)",
          wa.__code__.co_code == wb.__code__.co_code)
    check("constantes idénticas (incluye el mensaje de error exacto)",
          wa.__code__.co_consts == wb.__code__.co_consts)
    import inspect
    check("firma visible idéntica (confirmado oculto en ambas)",
          inspect.signature(wa) == inspect.signature(wb)
          and "confirmado" not in inspect.signature(wa).parameters)


def test_registro_destructivas(vault: Path):
    seccion("Registro: las 2 nuevas son destructiva=True con schema")

    from herramientas import TOOL_REGISTRY, TOOLS

    for nombre in ("obsidian_editar_nota", "obsidian_actualizar_frontmatter"):
        check(f"{nombre}: en TOOL_REGISTRY con destructiva=True",
              TOOL_REGISTRY.get(nombre, {}).get("destructiva") is True)
        check(f"{nombre}: tiene schema en TOOLS",
              nombre in {t["function"]["name"] for t in TOOLS})
        desc = TOOL_REGISTRY[nombre]["descripcion_humana"]({})
        check(f"{nombre}: descripcion_humana no crashea con args vacíos",
              isinstance(desc, str) and len(desc) > 0, f"desc: {desc!r}")


def test_validar_carpeta_destino(vault: Path):
    seccion("_validar_carpeta_destino: nada escribe fuera del vault")

    for carpeta in ("..", "../fuera", "C:/Windows", "\\\\servidor\\share",
                    "Sub/../../fuera"):
        _d, _r, err = _validar_carpeta_destino(vault, carpeta)
        check(f"'{carpeta}' → rechazada (fuera del vault)",
              err is not None and "error" in err, f"err: {err}")

    for carpeta in (".obsidian", ".trash", "Sub/.oculta"):
        _d, _r, err = _validar_carpeta_destino(vault, carpeta)
        check(f"'{carpeta}' → rechazada (carpeta interna/oculta)",
              err is not None, f"err: {err}")

    _d, _r, err = _validar_carpeta_destino(vault, "Notas: TCP?")
    check("caracteres inválidos de Windows → rechazada", err is not None)

    d, rel, err = _validar_carpeta_destino(vault, "")
    check("'' → raíz del vault", err is None and rel == "")
    d, rel, err = _validar_carpeta_destino(vault, "Archivo/2026")
    check("'Archivo/2026' → válida dentro del vault",
          err is None and rel == "Archivo/2026", f"err: {err}")


def test_mover_nota(vault: Path):
    seccion("obsidian_mover_nota: sin backlinks, con backlinks, reescritura")

    from herramientas import ejecutar_herramienta

    # CASO EXIGIDO: mover una nota SIN backlinks → el diálogo lo dice
    desc = _desc_mover_nota({"nombre_o_ruta": "Suelta", "carpeta_destino": "Archivo"})
    check("desc sin backlinks: 'Ningún enlace se rompe'",
          "Ningún enlace se rompe" in desc, f"desc: {desc}")
    check("desc avisa que la carpeta destino se creará",
          "se creará" in desc, f"desc: {desc}")

    r = ejecutar_herramienta("obsidian_mover_nota",
                             {"nombre_o_ruta": "Suelta", "carpeta_destino": "Archivo"})
    check("sin confirmar → bloqueado_por_seguridad",
          r.get("bloqueado_por_seguridad") is True, f"resultado: {r}")
    check("la nota no se movió tras el bloqueo", (vault / "Suelta.md").is_file())

    r = obsidian_mover_nota("Suelta", "Archivo", confirmado=True)
    check("con confirmado: movida y carpeta creada",
          r.get("ok") is True and r.get("carpeta_creada") is True
          and r.get("ruta_nueva") == "Archivo/Suelta.md", f"resultado: {r}")
    check("el archivo está en la nueva ubicación y no en la vieja",
          (vault / "Archivo" / "Suelta.md").is_file()
          and not (vault / "Suelta.md").exists())

    # CASO EXIGIDO: mover una nota que SÍ tiene backlinks (por ruta) → la
    # descripción del diálogo los menciona
    desc = _desc_mover_nota({"nombre_o_ruta": "Carpeta/Objetivo",
                             "carpeta_destino": "Archivo"})
    check("desc con backlinks por ruta: menciona 'Con Ruta' y la actualización",
          "Con Ruta" in desc and "POR RUTA" in desc
          and "se actualizarán automáticamente" in desc, f"desc: {desc}")
    desc = _desc_mover_nota({"nombre_o_ruta": "Carpeta/Objetivo",
                             "carpeta_destino": "Archivo",
                             "actualizar_enlaces": False})
    check("desc con actualizar_enlaces=false: avisa QUEDARÁN ROTOS",
          "QUEDARÁN ROTOS" in desc, f"desc: {desc}")

    # CASO EXIGIDO: actualización automática de wikilinks tras confirmar
    r = obsidian_mover_nota("Carpeta/Objetivo", "Archivo", confirmado=True)
    check("movida con backlinks: reporta la nota afectada",
          r.get("ok") is True
          and r.get("notas_con_enlaces_por_ruta") == ["Carpeta/Con Ruta.md"],
          f"resultado: {r}")
    check("reescritura reportada: 1 enlace en Con Ruta.md",
          r.get("enlaces_actualizados") == [
              {"ruta": "Carpeta/Con Ruta.md", "enlaces_reescritos": 1}],
          f"resultado: {r}")
    texto = (vault / "Carpeta" / "Con Ruta.md").read_text(encoding="utf-8")
    check("el enlace por ruta ahora apunta a la nueva ubicación",
          "[[Archivo/Objetivo]]" in texto, f"texto: {texto!r}")
    check("el enlace por nombre [[Objetivo]] quedó INTACTO (no se rompía)",
          "[[Objetivo]]" in texto, f"texto: {texto!r}")

    r = obsidian_mover_nota("Archivo/Objetivo", "Archivo", confirmado=True)
    check("mover a la carpeta donde ya está → error claro",
          "error" in r and "ya está" in r["error"], f"resultado: {r}")

    r = obsidian_mover_nota("Archivo/Objetivo", "..", confirmado=True)
    check("carpeta destino fuera del vault → rechazada",
          "error" in r and "FUERA" in r["error"], f"resultado: {r}")
    check("y la nota sigue donde estaba",
          (vault / "Archivo" / "Objetivo.md").is_file())

    # anti-sobrescritura: ya hay una 'Duplicada.md' en raíz y otra en Carpeta
    r = obsidian_mover_nota("Carpeta/Duplicada", "", confirmado=True)
    check("destino ocupado (Duplicada en raíz) → error sin sobrescribir",
          "error" in r and "Ya existe" in r["error"]
          and (vault / "Duplicada.md").read_text(encoding="utf-8") == "raíz",
          f"resultado: {r}")


def test_renombrar_nota(vault: Path):
    seccion("obsidian_renombrar_nota: backlinks, alias/anclas/embeds, self-links")

    from herramientas import ejecutar_herramienta

    # 'Proyecto X' recibe enlaces desde Nota A (plano), B (alias + ancla),
    # C (embed) — la descripción debe nombrarlas, como pide el brief
    desc = _desc_renombrar_nota({"nombre_actual": "Proyecto X",
                                 "nombre_nuevo": "Proyecto Z"})
    check("desc: menciona las 3 notas con enlaces [[Proyecto X]]",
          all(n in desc for n in ("Nota A", "Nota B", "Nota C"))
          and "[[Proyecto X]]" in desc
          and "se actualizarán automáticamente" in desc, f"desc: {desc}")

    r = ejecutar_herramienta("obsidian_renombrar_nota",
                             {"nombre_actual": "Proyecto X",
                              "nombre_nuevo": "Proyecto Z"})
    check("sin confirmar → bloqueado_por_seguridad",
          r.get("bloqueado_por_seguridad") is True, f"resultado: {r}")

    r = obsidian_renombrar_nota("Proyecto X", "Proyecto Z", confirmado=True)
    check("renombrada: ok con las 3 notas afectadas",
          r.get("ok") is True and len(r.get("notas_con_enlaces", [])) == 3,
          f"resultado: {r}")
    check("archivo renombrado en disco",
          (vault / "Proyecto Z.md").is_file()
          and not (vault / "Proyecto X.md").exists())

    check("Nota A: enlace plano actualizado",
          "[[Proyecto Z]]" in (vault / "Nota A.md").read_text(encoding="utf-8"))
    texto_b = (vault / "Nota B.md").read_text(encoding="utf-8")
    check("Nota B: alias y ancla PRESERVADOS con el nombre nuevo",
          "[[Proyecto Z|el proyecto]]" in texto_b
          and "[[Proyecto Z#Plan]]" in texto_b, f"texto: {texto_b!r}")
    check("Nota C: el embed conserva el '!'",
          "![[Proyecto Z]]" in (vault / "Nota C.md").read_text(encoding="utf-8"))
    check("self-link de la propia nota también reescrito",
          "[[Proyecto Z#Plan]]"
          in (vault / "Proyecto Z.md").read_text(encoding="utf-8"))

    # actualizar_enlaces=False → informar y NO tocar las otras notas
    (vault / "Solo Aviso.md").write_text("nota", encoding="utf-8")
    (vault / "Que Enlaza.md").write_text("ver [[Solo Aviso]]", encoding="utf-8")
    desc = _desc_renombrar_nota({"nombre_actual": "Solo Aviso",
                                 "nombre_nuevo": "Avisada",
                                 "actualizar_enlaces": False})
    check("desc con false: QUEDARÁN ROTOS", "QUEDARÁN ROTOS" in desc, f"desc: {desc}")
    r = obsidian_renombrar_nota("Solo Aviso", "Avisada",
                                actualizar_enlaces=False, confirmado=True)
    check("con false: renombra pero deja el enlace ajeno intacto (y avisa)",
          r.get("ok") is True and "aviso" in r
          and "[[Solo Aviso]]"
          in (vault / "Que Enlaza.md").read_text(encoding="utf-8"),
          f"resultado: {r}")

    r = obsidian_renombrar_nota("Avisada", "Nota A", confirmado=True)
    check("nombre nuevo ya existente → error sin sobrescribir",
          "error" in r and "Ya existe" in r["error"]
          and (vault / "Avisada.md").is_file(), f"resultado: {r}")

    r = obsidian_renombrar_nota("Avisada", "Avisada", confirmado=True)
    check("mismo nombre → error claro", "error" in r, f"resultado: {r}")


def test_borrar_nota(vault: Path):
    seccion("obsidian_borrar_nota: informa enlaces rotos, borra, no repara")

    from herramientas import ejecutar_herramienta

    desc = _desc_borrar_nota({"nombre_o_ruta": "Proyecto Z"})
    check("desc: menciona las 3 notas que quedarán con enlaces rotos",
          all(n in desc for n in ("Nota A", "Nota B", "Nota C"))
          and "no se puede reparar" in desc, f"desc: {desc}")

    r = ejecutar_herramienta("obsidian_borrar_nota",
                             {"nombre_o_ruta": "Proyecto Z"})
    check("sin confirmar → bloqueado_por_seguridad",
          r.get("bloqueado_por_seguridad") is True, f"resultado: {r}")
    check("la nota sigue existiendo tras el bloqueo",
          (vault / "Proyecto Z.md").is_file())

    r = obsidian_borrar_nota("Proyecto Z", confirmado=True)
    check("borrada: ok + 3 notas con enlaces rotos reportadas",
          r.get("ok") is True and r.get("total_enlaces_rotos") == 3,
          f"resultado: {r}")
    check("el archivo ya no existe", not (vault / "Proyecto Z.md").exists())

    desc = _desc_borrar_nota({"nombre_o_ruta": "Avisada"})
    check("desc de nota sin backlinks: 'Ninguna otra nota la enlaza'",
          "Ninguna otra nota la enlaza" in desc, f"desc: {desc}")
    r = obsidian_borrar_nota("Avisada", confirmado=True)
    check("borrar sin backlinks: ok con 0 rotas",
          r.get("ok") is True and r.get("total_enlaces_rotos") == 0,
          f"resultado: {r}")

    r = obsidian_borrar_nota("No Existe", confirmado=True)
    check("nota inexistente → error claro", "error" in r, f"resultado: {r}")


def test_registro_completo():
    seccion("Registro: las 5 destructivas de Fase G con schema y descripción")

    from herramientas import TOOL_REGISTRY, TOOLS

    destructivas_g = {"obsidian_editar_nota", "obsidian_actualizar_frontmatter",
                      "obsidian_mover_nota", "obsidian_renombrar_nota",
                      "obsidian_borrar_nota"}
    check("las 5 en TOOL_REGISTRY con destructiva=True",
          all(TOOL_REGISTRY.get(n, {}).get("destructiva") is True
              for n in destructivas_g))
    check("las 5 con schema en TOOLS",
          destructivas_g <= {t["function"]["name"] for t in TOOLS})
    check("las 4 de D.1 + listar_enlaces siguen destructiva=False",
          all(TOOL_REGISTRY[n]["destructiva"] is False
              for n in ("obsidian_listar_notas", "obsidian_leer_nota",
                        "obsidian_buscar", "obsidian_crear_nota",
                        "obsidian_listar_enlaces")))
    for n in sorted(destructivas_g):
        desc = TOOL_REGISTRY[n]["descripcion_humana"]({})
        check(f"{n}: descripcion_humana no crashea con args vacíos",
              isinstance(desc, str) and len(desc) > 0, f"desc: {desc!r}")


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
    test_decorador_en_sync()

    with tempfile.TemporaryDirectory(prefix="ascam_vault_test_g_") as tmp:
        vault = Path(tmp)
        ho.VAULT_PATH = vault
        try:
            _crear_vault_enlazado(vault)
            test_notas_que_enlazan(vault)
            test_resolver_nota(vault)
            test_listar_enlaces(vault)
            test_registro_integrado(vault)
            test_editar_nota(vault)
            test_frontmatter(vault)
            test_registro_destructivas(vault)
            test_validar_carpeta_destino(vault)
            test_mover_nota(vault)
            test_renombrar_nota(vault)
            test_borrar_nota(vault)
            test_registro_completo()
        finally:
            ho.VAULT_PATH = vault_real

    test_vault_inexistente()
    ho.VAULT_PATH = vault_real

    total = len(_resultados)
    passed = sum(1 for _, ok_, _ in _resultados if ok_)
    print(f"\n{'═' * 60}")
    print(f"  {NEGRITA}RESUMEN: {passed}/{total} checks{RESET}")
    if passed == total:
        print(f"  {VERDE}{NEGRITA}✔ TODO OK — Obsidian nivel 3-4 al día{RESET}")
    else:
        print(f"  {ROJO}{NEGRITA}✘ HAY FALLOS — revisar arriba{RESET}")
        for nombre, ok_, _ in _resultados:
            if not ok_:
                print(f"    ✘ {nombre}")
    print(f"{'═' * 60}\n")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
