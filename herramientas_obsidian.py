"""herramientas_obsidian.py — Integración con Obsidian para ASCAM-B (Fase D).

Un vault de Obsidian es una carpeta con archivos .md en texto plano: no hace
falta que Obsidian esté abierto para leerla o escribirla. Este módulo aporta
cuatro herramientas NO destructivas (solo leen o crean contenido nuevo, nunca
sobrescriben ni borran):

  - obsidian_listar_notas : lista todas las notas del vault
  - obsidian_leer_nota    : contenido completo de una nota
  - obsidian_buscar       : busca texto dentro de todas las notas
  - obsidian_crear_nota   : crea una nota nueva (falla si ya existe)

Sigue el mismo patrón que herramientas.py (C.1): cada herramienta tiene una
función que RETORNA un dict, una definición JSON-schema en OBSIDIAN_TOOLS y
una entrada en OBSIDIAN_TOOL_REGISTRY. herramientas.py fusiona ambas
estructuras en TOOLS / TOOL_REGISTRY, de modo que asistente.py y
ejecutar_herramienta() funcionan sin cambios.

VAULT_PATH es una variable de módulo (no un argumento de las funciones) a
propósito: si fuera parámetro, el modelo podría alucinar una ruta y redirigir
la escritura fuera del vault. Los tests la sobrescriben apuntando a una
carpeta temporal (ver test_obsidian.py) sin tocar el vault real.

Fase G (nivel 3-4) añade consciencia de wikilinks: helpers que detectan
[[enlaces]] entre notas (con alias `|`, anclas `#`, subrutas y embeds
`![[...]]`) y la herramienta de solo lectura obsidian_listar_enlaces.
Los helpers también alimentan la verificación de integridad de enlaces
de las operaciones destructivas (mover/renombrar/borrar).
"""

import re
from datetime import datetime
from pathlib import Path

# ── Configuración ──────────────────────────────────────────────────────────────

VAULT_PATH = Path(r"C:\Users\<usuario>\Documents\Obsidian Vault\Universidad")

# Carpetas internas de Obsidian que no son notas del usuario.
_CARPETAS_IGNORADAS = {".obsidian", ".trash"}

# Caracteres que Windows no permite en nombres de archivo.
_CARACTERES_INVALIDOS = set('\\/:*?"<>|')

# Nombres reservados por Windows aunque lleven extensión (CON.md falla igual).
_NOMBRES_RESERVADOS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


# ── Helpers internos ───────────────────────────────────────────────────────────

def _vault() -> Path | None:
    """Devuelve la ruta del vault si existe y es una carpeta; si no, None.

    La validación ocurre en cada llamada (no al importar) para que un vault
    ausente o mal configurado produzca un error claro en el resultado de la
    herramienta en lugar de tumbar la app al arrancar.
    """
    ruta = Path(VAULT_PATH)
    if ruta.is_dir():
        return ruta
    return None


def _error_vault() -> dict:
    return {
        "error": (
            f"No se encontró el vault de Obsidian en: {VAULT_PATH}. "
            "Verifica que la carpeta exista o corrige VAULT_PATH en "
            "herramientas_obsidian.py."
        )
    }


def _iterar_notas(vault: Path):
    """Itera los .md del vault saltando carpetas internas de Obsidian."""
    for ruta in sorted(vault.rglob("*.md")):
        relativa = ruta.relative_to(vault)
        if any(parte in _CARPETAS_IGNORADAS or parte.startswith(".")
               for parte in relativa.parts[:-1]):
            continue
        yield ruta, relativa


def _leer_texto(ruta: Path) -> str:
    """Lee una nota como UTF-8; errors='replace' evita crash por encoding raro."""
    return ruta.read_text(encoding="utf-8", errors="replace")


def _sanitizar_titulo(titulo: str) -> tuple[str | None, str | None]:
    """Convierte un título en nombre de archivo válido para Windows.

    Devuelve (nombre_sanitizado, None) o (None, mensaje_de_error).
    Los caracteres inválidos se reemplazan por '-' en vez de rechazarse,
    para que un título como '¿C++ o Python?' no bloquee la creación.
    """
    limpio = "".join(
        "-" if (c in _CARACTERES_INVALIDOS or ord(c) < 32) else c
        for c in titulo
    )
    # Windows tampoco acepta puntos ni espacios al final del nombre.
    limpio = limpio.strip().rstrip(". ")

    if not limpio or set(limpio) == {"-"}:
        return None, (
            f"El título {titulo!r} no produce un nombre de archivo válido "
            "(queda vacío tras quitar caracteres no permitidos en Windows: "
            '\\ / : * ? " < > |). Usa un título con letras o números.'
        )
    if limpio.upper() in _NOMBRES_RESERVADOS:
        return None, (
            f"'{limpio}' es un nombre reservado por Windows y no puede usarse "
            "como archivo. Elige otro título."
        )
    return limpio, None


# ── Herramientas ───────────────────────────────────────────────────────────────

# Tope de notas listadas/buscadas en un resultado: el vault puede crecer sin
# límite y la síntesis corre con num_ctx=8192; un dict gigante truncaría el
# contexto igual que una sesión larga.
_MAX_NOTAS = 200
_MAX_COINCIDENCIAS = 30


def obsidian_listar_notas() -> dict:
    """Lista todas las notas .md del vault (nombre, ruta relativa, modificación)."""
    vault = _vault()
    if vault is None:
        return _error_vault()

    notas = []
    for ruta, relativa in _iterar_notas(vault):
        notas.append({
            "nombre": ruta.stem,
            "ruta": relativa.as_posix(),
            "modificada": datetime.fromtimestamp(
                ruta.stat().st_mtime
            ).strftime("%Y-%m-%d %H:%M"),
        })

    notas.sort(key=lambda n: n["modificada"], reverse=True)
    total = len(notas)
    recorte = total > _MAX_NOTAS
    return {
        "total": total,
        "notas": notas[:_MAX_NOTAS],
        "truncado": recorte,
    }


def obsidian_leer_nota(nombre_o_ruta: str) -> dict:
    """Devuelve el contenido completo de una nota por nombre o ruta relativa."""
    vault = _vault()
    if vault is None:
        return _error_vault()

    buscado = nombre_o_ruta.strip().replace("\\", "/")
    if buscado.lower().endswith(".md"):
        buscado = buscado[:-3]

    candidatas = [
        (ruta, relativa)
        for ruta, relativa in _iterar_notas(vault)
        if relativa.as_posix()[:-3].lower() == buscado.lower()
        or ruta.stem.lower() == buscado.lower()
    ]

    if not candidatas:
        parecidas = [
            relativa.as_posix()
            for _, relativa in _iterar_notas(vault)
            if buscado.lower() in relativa.as_posix().lower()
        ][:5]
        resultado = {"error": f"No existe ninguna nota llamada '{nombre_o_ruta}' en el vault."}
        if parecidas:
            resultado["sugerencias"] = parecidas
        return resultado

    if len(candidatas) > 1:
        return {
            "error": (
                f"Hay {len(candidatas)} notas llamadas '{nombre_o_ruta}' en "
                "distintas carpetas; indica la ruta relativa exacta."
            ),
            "opciones": [relativa.as_posix() for _, relativa in candidatas],
        }

    ruta, relativa = candidatas[0]
    try:
        contenido = _leer_texto(ruta)
    except OSError as e:
        return {"error": f"No se pudo leer '{relativa.as_posix()}': {e}"}

    return {
        "nombre": ruta.stem,
        "ruta": relativa.as_posix(),
        "contenido": contenido,
    }


def obsidian_buscar(texto: str) -> dict:
    """Busca `texto` dentro de todas las notas; devuelve notas y fragmento."""
    vault = _vault()
    if vault is None:
        return _error_vault()

    consulta = texto.strip()
    if not consulta:
        return {"error": "El texto de búsqueda está vacío."}

    consulta_lower = consulta.lower()
    coincidencias = []
    for ruta, relativa in _iterar_notas(vault):
        try:
            contenido = _leer_texto(ruta)
        except OSError:
            continue  # una nota ilegible no debe abortar la búsqueda completa

        pos = contenido.lower().find(consulta_lower)
        if pos == -1:
            continue

        inicio = max(0, pos - 80)
        fin = min(len(contenido), pos + len(consulta) + 80)
        fragmento = contenido[inicio:fin].replace("\n", " ").strip()
        if inicio > 0:
            fragmento = "…" + fragmento
        if fin < len(contenido):
            fragmento = fragmento + "…"

        coincidencias.append({
            "nombre": ruta.stem,
            "ruta": relativa.as_posix(),
            "fragmento": fragmento,
            "apariciones": contenido.lower().count(consulta_lower),
        })
        if len(coincidencias) >= _MAX_COINCIDENCIAS:
            break

    return {
        "texto_buscado": consulta,
        "total": len(coincidencias),
        "coincidencias": coincidencias,
        "truncado": len(coincidencias) >= _MAX_COINCIDENCIAS,
    }


def obsidian_crear_nota(titulo: str, contenido: str) -> dict:
    """Crea una nota nueva en la raíz del vault. NUNCA sobrescribe una existente."""
    vault = _vault()
    if vault is None:
        return _error_vault()

    nombre, error = _sanitizar_titulo(titulo)
    if error:
        return {"error": error}

    destino = vault / f"{nombre}.md"
    if destino.exists():
        return {
            "error": (
                f"Ya existe una nota llamada '{nombre}.md' en el vault. "
                "No se sobrescribió nada; elige otro título o lee la nota "
                "existente con obsidian_leer_nota."
            )
        }

    try:
        # 'x' = creación exclusiva: si otra cosa creó el archivo entre el
        # exists() y aquí, falla en vez de sobrescribir.
        with destino.open("x", encoding="utf-8", newline="\n") as f:
            f.write(contenido)
    except FileExistsError:
        return {"error": f"Ya existe una nota llamada '{nombre}.md' en el vault."}
    except OSError as e:
        return {"error": f"No se pudo crear la nota '{nombre}.md': {e}"}

    resultado = {
        "ok": True,
        "nombre": nombre,
        "ruta": f"{nombre}.md",
        "caracteres": len(contenido),
    }
    if nombre != titulo.strip():
        resultado["aviso"] = (
            f"El título contenía caracteres no válidos para Windows; "
            f"la nota se guardó como '{nombre}.md'."
        )
    return resultado


# ── Fase G — Wikilinks: detección, resolución y backlinks ─────────────────────
#
# Obsidian solo actualiza [[enlaces]] cuando el cambio se hace desde su propia
# interfaz; un script externo que mueva/renombre/borre un .md deja enlaces
# rotos EN SILENCIO en otras notas. Estos helpers detectan quién apunta a
# quién para que el diálogo de confirmación (C.3) informe el impacto real.
#
# Alcance v1 (acordado con el usuario): alias `|`, anclas `#encabezado` y
# `#^bloque`, subrutas y embeds `![[...]]` SÍ; enlaces markdown `[](x.md)` NO;
# los wikilinks dentro de bloques de código se cuentan como reales (falso
# positivo aceptable: mejor avisar de más que de menos).

# Sin saltos de línea dentro del enlace (Obsidian tampoco los permite) y sin
# corchetes anidados. group(1) = '!' si es embed; group(2) = el interior.
_WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")


def _parsear_wikilink(interior: str) -> dict:
    """Separa el interior de un [[wikilink]] en objetivo, ancla y alias.

    El alias se corta en el PRIMER '|' y el ancla en el PRIMER '#' del lado
    del objetivo (`[[Nota#Sección|texto]]` → objetivo 'Nota', ancla 'Sección',
    alias 'texto'). El objetivo se normaliza (backslashes → '/', sin '.md'
    final) pero CONSERVA mayúsculas: hace falta la forma original para poder
    reescribir el enlace fielmente al renombrar/mover.
    """
    resto, alias = interior, None
    if "|" in resto:
        resto, alias = resto.split("|", 1)
    ancla = None
    if "#" in resto:
        resto, ancla = resto.split("#", 1)
    objetivo = resto.strip().replace("\\", "/")
    if objetivo.lower().endswith(".md"):
        objetivo = objetivo[:-3]
    return {"objetivo": objetivo, "ancla": ancla, "alias": alias}


def _extraer_wikilinks(contenido: str) -> list[dict]:
    """Todos los wikilinks de un texto: partes parseadas + forma cruda + embed."""
    enlaces = []
    for m in _WIKILINK_RE.finditer(contenido):
        datos = _parsear_wikilink(m.group(2))
        datos["embed"] = m.group(1) == "!"
        datos["crudo"] = m.group(0)
        enlaces.append(datos)
    return enlaces


def _enlace_apunta_a(objetivo: str, stem: str, ruta_relativa: str,
                     solo_ruta: bool = False) -> bool:
    """True si el objetivo de un wikilink resuelve a la nota dada.

    Obsidian resuelve [[Nota]] por nombre base en TODO el vault (la nota
    puede estar en cualquier carpeta) y [[Carpeta/Nota]] por ruta relativa
    completa. Todo case-insensitive (Windows).

    solo_ruta=True es el criterio de MOVER: al mover una nota, los enlaces
    de solo-nombre siguen resolviendo (Obsidian los busca por nombre en todo
    el vault) — solo se rompen los que llevan ruta explícita.
    """
    obj = objetivo.strip().lower()
    if not obj:
        return False  # [[#ancla]]: enlace interno a la propia nota
    ruta_sin_md = ruta_relativa.lower()
    if ruta_sin_md.endswith(".md"):
        ruta_sin_md = ruta_sin_md[:-3]
    if obj == ruta_sin_md:
        return True
    if solo_ruta:
        return False
    return "/" not in obj and obj == stem.lower()


def _notas_que_enlazan(vault: Path, stem: str, ruta_relativa: str,
                       solo_ruta: bool = False) -> list[dict]:
    """Escanea todo el vault: notas con wikilinks que apuntan a la nota dada.

    Devuelve [{nombre, ruta, enlaces:[crudos únicos]}]. La propia nota se
    excluye (sus self-links no son backlinks que puedan romperse desde fuera).
    Una nota ilegible no aborta el escaneo — se salta, igual que en buscar.
    """
    afectadas = []
    for ruta, relativa in _iterar_notas(vault):
        rel = relativa.as_posix()
        if rel == ruta_relativa:
            continue
        try:
            contenido = _leer_texto(ruta)
        except OSError:
            continue
        crudos = [e["crudo"] for e in _extraer_wikilinks(contenido)
                  if _enlace_apunta_a(e["objetivo"], stem, ruta_relativa, solo_ruta)]
        if crudos:
            afectadas.append({
                "nombre": ruta.stem,
                "ruta": rel,
                "enlaces": list(dict.fromkeys(crudos)),
            })
    return afectadas


def _resolver_nota(vault: Path, nombre_o_ruta: str):
    """Resuelve un nombre o ruta relativa a UNA nota existente del vault.

    Devuelve (ruta_absoluta, ruta_relativa, None) o (None, None, dict_error)
    con sugerencias/opciones. Mismo criterio de resolución que
    obsidian_leer_nota (D.1), duplicado a propósito: las herramientas de D.1
    no se tocan en esta fase — este helper es la base de las NUEVAS.
    """
    buscado = (nombre_o_ruta or "").strip().replace("\\", "/")
    if buscado.lower().endswith(".md"):
        buscado = buscado[:-3]
    if not buscado:
        return None, None, {"error": "El nombre de la nota está vacío."}

    candidatas = [
        (ruta, relativa)
        for ruta, relativa in _iterar_notas(vault)
        if relativa.as_posix()[:-3].lower() == buscado.lower()
        or ruta.stem.lower() == buscado.lower()
    ]
    if not candidatas:
        parecidas = [
            relativa.as_posix()
            for _, relativa in _iterar_notas(vault)
            if buscado.lower() in relativa.as_posix().lower()
        ][:5]
        error = {"error": f"No existe ninguna nota llamada '{nombre_o_ruta}' en el vault."}
        if parecidas:
            error["sugerencias"] = parecidas
        return None, None, error
    if len(candidatas) > 1:
        return None, None, {
            "error": (
                f"Hay {len(candidatas)} notas llamadas '{nombre_o_ruta}' en "
                "distintas carpetas; indica la ruta relativa exacta."
            ),
            "opciones": [relativa.as_posix() for _, relativa in candidatas],
        }
    ruta, relativa = candidatas[0]
    return ruta, relativa, None


def obsidian_listar_enlaces(nombre_o_ruta: str) -> dict:
    """Enlaces salientes de una nota y backlinks (qué otras notas la apuntan)."""
    vault = _vault()
    if vault is None:
        return _error_vault()

    ruta, relativa, error = _resolver_nota(vault, nombre_o_ruta)
    if error:
        return error

    try:
        contenido = _leer_texto(ruta)
    except OSError as e:
        return {"error": f"No se pudo leer '{relativa.as_posix()}': {e}"}

    # Salientes: cada wikilink de la nota, con si su destino existe hoy —
    # un enlace hacia una nota inexistente ya está roto (útil para auditar).
    salientes = []
    for e in _extraer_wikilinks(contenido):
        if not e["objetivo"]:
            continue  # [[#ancla]] interno: no apunta a otra nota
        destino = next(
            (rel.as_posix() for r, rel in _iterar_notas(vault)
             if _enlace_apunta_a(e["objetivo"], r.stem, rel.as_posix())),
            None,
        )
        entrada = {
            "enlace": e["crudo"],
            "objetivo": e["objetivo"],
            "existe": destino is not None,
        }
        if destino:
            entrada["ruta_destino"] = destino
        salientes.append(entrada)

    entrantes = _notas_que_enlazan(vault, ruta.stem, relativa.as_posix())
    return {
        "nombre": ruta.stem,
        "ruta": relativa.as_posix(),
        "total_salientes": len(salientes),
        "salientes": salientes,
        "total_entrantes": len(entrantes),
        "entrantes": entrantes,
    }


# ── Registro (se fusiona en TOOL_REGISTRY desde herramientas.py) ───────────────
#
# Todas son destructiva=False: solo leen o crean contenido nuevo; la creación
# nunca sobrescribe (open 'x') y no hay borrado ni edición en Fase D.

OBSIDIAN_TOOL_REGISTRY: dict = {
    "obsidian_listar_notas": {
        "fn": obsidian_listar_notas,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "obsidian_leer_nota": {
        "fn": obsidian_leer_nota,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "obsidian_buscar": {
        "fn": obsidian_buscar,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "obsidian_crear_nota": {
        "fn": obsidian_crear_nota,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    # Fase G — solo lectura: analiza enlaces, no modifica nada.
    "obsidian_listar_enlaces": {
        "fn": obsidian_listar_enlaces,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
}

# ── Definiciones JSON-schema para ollama.chat(tools=[...]) ────────────────────

OBSIDIAN_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "obsidian_listar_notas",
            "description": (
                "Lista todas las notas del vault de Obsidian del usuario "
                "(apuntes de la universidad): nombre, ruta y fecha de última "
                "modificación, ordenadas de más reciente a más antigua. "
                "Úsala cuando el usuario pregunte qué notas o apuntes tiene "
                "en Obsidian, o antes de leer una nota si no sabes su nombre exacto."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_leer_nota",
            "description": (
                "Devuelve el contenido completo de una nota de Obsidian dado su "
                "nombre o su ruta relativa dentro del vault. "
                "Úsala cuando el usuario pida leer, ver, resumir o explicar el "
                "contenido de una nota o apunte concreto. Si no conoces el nombre "
                "exacto, usa antes obsidian_listar_notas u obsidian_buscar."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "nombre_o_ruta": {
                        "type": "string",
                        "description": (
                            "Nombre de la nota (con o sin .md) o su ruta relativa "
                            "dentro del vault, p.ej. 'Redes' o 'Semestre 2/Redes.md'."
                        ),
                    }
                },
                "required": ["nombre_o_ruta"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_buscar",
            "description": (
                "Busca un texto o palabra dentro del contenido de todas las notas "
                "del vault de Obsidian y devuelve las notas donde aparece con un "
                "fragmento de contexto. Úsala cuando el usuario pregunte en qué "
                "nota mencionó algo, o busque un tema sin saber en qué apunte está."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "texto": {
                        "type": "string",
                        "description": "Texto o palabra a buscar (no distingue mayúsculas).",
                    }
                },
                "required": ["texto"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_crear_nota",
            "description": (
                "Crea una nota NUEVA en la raíz del vault de Obsidian con el "
                "título y contenido dados, en formato Markdown. Nunca modifica "
                "ni sobrescribe notas existentes: si ya hay una con ese nombre, "
                "devuelve un error. Úsala cuando el usuario pida guardar, anotar "
                "o crear un apunte nuevo en Obsidian."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "titulo": {
                        "type": "string",
                        "description": (
                            "Título de la nota; será el nombre del archivo .md "
                            "(sin la extensión)."
                        ),
                    },
                    "contenido": {
                        "type": "string",
                        "description": "Contenido de la nota en Markdown.",
                    },
                },
                "required": ["titulo", "contenido"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_listar_enlaces",
            "description": (
                "Analiza los enlaces [[wikilink]] de una nota de Obsidian: "
                "qué otras notas enlaza (salientes, indicando si el destino "
                "existe) y qué notas la enlazan a ella (backlinks/entrantes). "
                "Solo lectura. Úsala cuando el usuario pregunte qué notas "
                "están conectadas con una nota, qué enlaces rotos tiene, o "
                "antes de proponer mover/renombrar/borrar una nota para "
                "conocer el impacto en el resto del vault."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "nombre_o_ruta": {
                        "type": "string",
                        "description": (
                            "Nombre de la nota (con o sin .md) o su ruta "
                            "relativa dentro del vault."
                        ),
                    }
                },
                "required": ["nombre_o_ruta"],
            },
        },
    },
]
