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
"""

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
]
