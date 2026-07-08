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

Fase G suma además las herramientas DESTRUCTIVAS de Obsidian (pasan por el
gate de confirmación de C.3, decorador incluido):
  - obsidian_editar_nota          : reemplaza el contenido de una nota existente
  - obsidian_actualizar_frontmatter: modifica los metadatos YAML preservando
                                     los campos no mencionados (crea el bloque
                                     si la nota no tiene frontmatter)
  - obsidian_mover_nota           : mueve una nota a otra carpeta DEL VAULT
  - obsidian_renombrar_nota       : renombra una nota (nunca sobrescribe)
  - obsidian_borrar_nota          : borra el archivo de una nota

Las tres últimas verifican la integridad de wikilinks ANTES del diálogo de
confirmación: la descripción dice qué notas quedarían con [[enlaces]] rotos,
y (en mover/renombrar) si se actualizarán automáticamente tras confirmar —
el usuario decide con la información completa, nunca a ciegas.
"""

import functools
import json
import os
import re
from datetime import datetime
from pathlib import Path

# ── Configuración ──────────────────────────────────────────────────────────────

_RAIZ_PROYECTO = Path(__file__).resolve().parent
_CONFIG_VAULT_PATH = _RAIZ_PROYECTO / "config_obsidian.json"


def _cargar_vault_path():
    """Lee la ruta del vault desde config_obsidian.json (NO versionado).

    La ruta del vault es un dato personal — cada persona que clone el repo
    tiene el suyo en otra ubicación — así que NO vive en el código ni se
    versiona (mismo patrón fail-closed que config_pantalla.json/config_web.json,
    pero gitignored porque la ruta sí es identificable). Si el archivo falta,
    está roto, o no define 'vault_path', se devuelve None: Ascam NO adivina
    ninguna ruta por defecto — falla con un mensaje claro cuando se usa una
    herramienta de Obsidian (ver _error_vault). Los tests sobrescriben
    VAULT_PATH directamente, así que este archivo no hace falta para la
    regresión.
    """
    try:
        crudo = json.loads(_CONFIG_VAULT_PATH.read_text(encoding="utf-8"))
        ruta = crudo.get("vault_path")
        if isinstance(ruta, str) and ruta.strip():
            return Path(ruta.strip())
    except (OSError, ValueError):
        pass
    return None


# None hasta que config_obsidian.json defina un vault_path válido. Se resuelve
# al importar; los tests lo reasignan a una carpeta temporal. Nunca defaultea a
# una ruta adivinada (el repo es público: cada quien configura la suya).
VAULT_PATH = _cargar_vault_path()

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
    """Devuelve la ruta del vault si está configurada y es una carpeta; si no, None.

    La validación ocurre en cada llamada (no al importar) para que un vault
    ausente o mal configurado produzca un error claro en el resultado de la
    herramienta en lugar de tumbar la app al arrancar. VAULT_PATH None (sin
    configurar) también cae acá → None, sin adivinar ninguna ruta.
    """
    if VAULT_PATH is None:
        return None
    ruta = Path(VAULT_PATH)
    if ruta.is_dir():
        return ruta
    return None


def _error_vault() -> dict:
    if VAULT_PATH is None:
        return {
            "error": (
                "El vault de Obsidian no está configurado. Creá el archivo "
                f"'{_CONFIG_VAULT_PATH.name}' en la carpeta del proyecto con el "
                'contenido {"vault_path": "RUTA\\\\A\\\\TU\\\\VAULT"} apuntando a '
                "tu carpeta de Obsidian (podés copiar config_obsidian.example.json "
                "como plantilla). Sin eso, las herramientas de Obsidian no funcionan."
            )
        }
    return {
        "error": (
            f"No se encontró el vault de Obsidian en la ruta configurada: {VAULT_PATH}. "
            f"Verificá que la carpeta exista o corregí 'vault_path' en {_CONFIG_VAULT_PATH.name}."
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
    for wikilink in _extraer_wikilinks(contenido):
        if not wikilink["objetivo"]:
            continue  # [[#ancla]] interno: no apunta a otra nota
        destino = next(
            (rel.as_posix() for r, rel in _iterar_notas(vault)
             if _enlace_apunta_a(wikilink["objetivo"], r.stem, rel.as_posix())),
            None,
        )
        entrada = {
            "enlace": wikilink["crudo"],
            "objetivo": wikilink["objetivo"],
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


# ── Fase G — Herramientas destructivas: editar y frontmatter ──────────────────

# ⚠ DUPLICADO A PROPÓSITO: copia byte-a-byte de herramientas.requiere_confirmacion
# (mismo bytecode; solo difieren nombre y docstring). Si cambias LA OTRA,
# sincroniza ESTA a mano — verificación: python test_obsidian_avanzado.py
# (check de identidad).
def _requiere_confirmacion(fn):
    """Bloquea la ejecución de `fn` salvo que se reciba confirmado=True real.

    COPIA VERBATIM de herramientas.requiere_confirmacion (C.3) — mantener en
    sync. No se importa de herramientas.py a propósito: ese módulo importa
    este al final para fusionar el registro, así que un import en la otra
    dirección al cargarse rompería `import herramientas_obsidian` directo
    (tests) con herramientas.py a medio inicializar. Mismas garantías:
    confirmado es keyword-only y functools.wraps oculta el parámetro de la
    firma visible — el modelo no puede inyectarlo en sus args.
    """
    @functools.wraps(fn)
    def wrapper(*args, confirmado: bool = False, **kwargs):
        if not confirmado:
            raise PermissionError(
                f"'{fn.__name__}' es una acción destructiva y requiere "
                "confirmación explícita (confirmado=True). No se ejecutó nada."
            )
        return fn(*args, **kwargs)
    return wrapper


def _escribir_sin_crear(ruta: Path, contenido: str):
    """Sobrescribe una nota EXISTENTE; jamás crea el archivo.

    open('r+') es el espejo del open('x') de obsidian_crear_nota: si la nota
    desapareció entre la resolución y la escritura, falla con
    FileNotFoundError en vez de crear un archivo nuevo por accidente.
    """
    with ruta.open("r+", encoding="utf-8", newline="\n") as f:
        f.seek(0)
        f.write(contenido)
        f.truncate()


@_requiere_confirmacion
def obsidian_editar_nota(nombre_o_ruta: str, contenido_nuevo: str) -> dict:
    """Reemplaza el contenido COMPLETO de una nota existente del vault."""
    vault = _vault()
    if vault is None:
        return _error_vault()

    ruta, relativa, error = _resolver_nota(vault, nombre_o_ruta)
    if error:
        # Nota inexistente/ambigua → rechazo claro; NUNCA se crea por accidente
        # (para crear notas existe obsidian_crear_nota).
        return error

    try:
        anterior = _leer_texto(ruta)
        _escribir_sin_crear(ruta, contenido_nuevo)
    except FileNotFoundError:
        return {"error": (f"La nota '{relativa.as_posix()}' desapareció antes "
                          "de poder editarla. No se creó ni escribió nada.")}
    except OSError as e:
        return {"error": f"No se pudo editar '{relativa.as_posix()}': {e}"}

    return {
        "ok": True,
        "nombre": ruta.stem,
        "ruta": relativa.as_posix(),
        "caracteres_antes": len(anterior),
        "caracteres_despues": len(contenido_nuevo),
    }


# Frontmatter = bloque YAML delimitado por '---' en la PRIMERA línea del
# archivo y una línea '---' de cierre. Tolera BOM, CRLF y el bloque vacío
# ('---' seguido de '---'). DOTALL: el cuerpo YAML abarca varias líneas.
_FRONTMATTER_RE = re.compile(
    r"\A\ufeff?---[ \t]*\r?\n(?:(?P<yaml>.*?)\r?\n)?---[ \t]*(?:\r?\n|\Z)",
    re.DOTALL,
)


def _separar_frontmatter(contenido: str):
    """Divide una nota en (frontmatter_dict | None, cuerpo, error | None).

    None como primer elemento = la nota no tiene frontmatter. Si el bloque
    existe pero su YAML es inválido o no es un mapeo clave→valor, se devuelve
    un error y NO se toca nada — reescribir un bloque que no entendemos
    destruiría datos del usuario.
    """
    m = _FRONTMATTER_RE.match(contenido)
    if not m:
        return None, contenido, None

    import yaml  # perezoso: igual que los imports dentro de herramientas.py

    try:
        datos = yaml.safe_load(m.group("yaml") or "")
    except yaml.YAMLError as e:
        return None, contenido, f"el frontmatter tiene YAML inválido: {e}"
    if datos is None:
        datos = {}
    if not isinstance(datos, dict):
        return None, contenido, (
            "el frontmatter no es un mapeo clave: valor "
            f"(es {type(datos).__name__}); no se modifica."
        )
    return datos, contenido[m.end():], None


@_requiere_confirmacion
def obsidian_actualizar_frontmatter(nombre_o_ruta: str, campos: dict) -> dict:
    """Actualiza los metadatos YAML de una nota preservando el resto.

    Campos no mencionados se conservan (valor y orden); un campo con valor
    null se ELIMINA. Si la nota no tiene frontmatter, se crea el bloque
    (mismo comportamiento que la app de Obsidian al añadir una propiedad).
    Limitación documentada: los comentarios YAML dentro del bloque no
    sobreviven al re-serializado.
    """
    vault = _vault()
    if vault is None:
        return _error_vault()

    try:
        import yaml
    except ImportError:
        return {"error": ("pyyaml no está instalado; es necesario para editar "
                          "frontmatter (pip install pyyaml).")}

    # El modelo a veces manda el objeto como string JSON en vez de dict.
    if isinstance(campos, str):
        try:
            campos = json.loads(campos)
        except json.JSONDecodeError:
            return {"error": "El parámetro 'campos' no es un objeto válido."}
    if not isinstance(campos, dict) or not campos:
        return {"error": ("El parámetro 'campos' debe ser un objeto con al "
                          "menos un campo, p.ej. {\"tags\": [\"uni\"]}.")}

    ruta, relativa, error = _resolver_nota(vault, nombre_o_ruta)
    if error:
        return error

    try:
        contenido = _leer_texto(ruta)
    except OSError as e:
        return {"error": f"No se pudo leer '{relativa.as_posix()}': {e}"}

    datos, cuerpo, error_fm = _separar_frontmatter(contenido)
    if error_fm:
        return {"error": f"No se tocó '{relativa.as_posix()}': {error_fm}"}

    creado = datos is None
    yaml_original = "" if creado else (
        _FRONTMATTER_RE.match(contenido).group("yaml") or "")
    tenia_comentarios = "#" in yaml_original
    datos = {} if creado else datos

    establecidos, eliminados = [], []
    for clave, valor in campos.items():
        clave = str(clave)
        if valor is None:
            if clave in datos:
                del datos[clave]
                eliminados.append(clave)
        else:
            datos[clave] = valor
            establecidos.append(clave)

    if datos:
        try:
            bloque = yaml.safe_dump(
                datos, sort_keys=False, allow_unicode=True,
                default_flow_style=False,
            )
        except yaml.YAMLError as e:
            return {"error": f"Los campos no son serializables a YAML: {e}"}
        nuevo = f"---\n{bloque}---\n{cuerpo}"
    else:
        nuevo = cuerpo  # se eliminaron todos los campos: bloque fuera

    try:
        _escribir_sin_crear(ruta, nuevo)
    except FileNotFoundError:
        return {"error": (f"La nota '{relativa.as_posix()}' desapareció antes "
                          "de poder escribirla. No se creó nada.")}
    except OSError as e:
        return {"error": f"No se pudo escribir '{relativa.as_posix()}': {e}"}

    resultado = {
        "ok": True,
        "nombre": ruta.stem,
        "ruta": relativa.as_posix(),
        "frontmatter_creado": creado,
        "campos_establecidos": establecidos,
        "campos_eliminados": eliminados,
    }
    if tenia_comentarios:
        resultado["aviso"] = ("El bloque YAML tenía comentarios (#) y el "
                              "re-serializado no los preserva.")
    return resultado


# ── Fase G — Mover / renombrar / borrar con integridad de wikilinks ───────────

def _como_bool(valor, defecto: bool = True) -> bool:
    """Normaliza el actualizar_enlaces que manda el modelo (bool, string o nada)."""
    if isinstance(valor, bool):
        return valor
    if valor is None:
        return defecto
    if isinstance(valor, str):
        texto = valor.strip().lower()
        if not texto:
            return defecto
        return texto not in ("false", "no", "0")
    return bool(valor)


def _validar_carpeta_destino(vault: Path, carpeta):
    """Valida que la carpeta destino quede DENTRO del vault.

    Devuelve (dir_absoluto, ruta_relativa_str, None) o (None, None, error).
    '' o '.' significan la raíz del vault. resolve() + is_relative_to cierra
    todo escape: '..', rutas absolutas, unidades — nada puede apuntar fuera
    de VAULT_PATH aunque el modelo mande una ruta manipulada. Las carpetas
    internas de Obsidian (.obsidian, .trash) también se rechazan: una nota
    movida ahí desaparecería de todas las herramientas.
    """
    crudo = str(carpeta or "").strip().replace("\\", "/")
    # Rutas absolutas, UNC (//servidor/...) o con unidad se rechazan ANTES de
    # normalizar: strip('/') las convertiría en relativas en silencio y el
    # usuario que escribió 'C:/x' o '\\\\servidor\\x' claramente apuntaba
    # fuera del vault — mejor un error explícito que una carpeta inesperada.
    if crudo.startswith("/") or re.match(r"^[A-Za-z]:", crudo):
        return None, None, {"error": (
            f"'{carpeta}' es una ruta absoluta o de red; queda FUERA del "
            "vault. Usa una carpeta relativa a la raíz del vault."
        )}
    texto = crudo.strip("/")
    if texto == ".":
        texto = ""

    try:
        vault_res = vault.resolve()
        destino = (vault_res / texto).resolve() if texto else vault_res
        if not destino.is_relative_to(vault_res):
            return None, None, {"error": (
                f"La carpeta destino '{carpeta}' queda FUERA del vault de "
                "Obsidian; la operación se rechaza."
            )}
    except OSError as e:
        return None, None, {"error": f"Carpeta destino inválida: {e}"}

    rel = "" if destino == vault_res else destino.relative_to(vault_res).as_posix()
    for parte in rel.split("/") if rel else []:
        if parte.startswith(".") or parte in _CARPETAS_IGNORADAS:
            return None, None, {"error": (
                f"'{parte}' es una carpeta interna/oculta de Obsidian; una "
                "nota movida ahí dejaría de ser visible. Elige otra carpeta."
            )}
        if set(parte) & _CARACTERES_INVALIDOS:
            return None, None, {"error": (
                f"El nombre de carpeta '{parte}' contiene caracteres no "
                'permitidos en Windows (\\ / : * ? " < > |).'
            )}
        if parte.upper().rstrip(". ") in _NOMBRES_RESERVADOS:
            return None, None, {"error": (
                f"'{parte}' es un nombre reservado por Windows y no puede "
                "usarse como carpeta."
            )}
    return destino, rel, None


def _reescribir_enlaces(vault: Path, rutas_afectadas, coincide, objetivo_nuevo):
    """Reescribe EN DISCO los wikilinks que `coincide` acepte.

    rutas_afectadas: rutas relativas (str) de las notas a tocar.
    objetivo_nuevo: callable(partes_del_enlace) → nuevo objetivo, para que un
    enlace por nombre reciba el nombre nuevo y uno por ruta la ruta nueva.
    Ancla, alias y el '!' de embed se preservan tal cual. Devuelve
    [{ruta, enlaces_reescritos}] (o {ruta, error} si una nota falló — un
    fallo aislado no aborta el resto de la reparación).
    """
    resultado = []
    for rel in rutas_afectadas:
        ruta = vault / rel
        try:
            contenido = _leer_texto(ruta)
            contador = 0

            def sub(m):
                nonlocal contador
                partes = _parsear_wikilink(m.group(2))
                if not coincide(partes["objetivo"]):
                    return m.group(0)
                interior = objetivo_nuevo(partes)
                if partes["ancla"] is not None:
                    interior += "#" + partes["ancla"]
                if partes["alias"] is not None:
                    interior += "|" + partes["alias"]
                contador += 1
                return m.group(1) + "[[" + interior + "]]"

            nuevo = _WIKILINK_RE.sub(sub, contenido)
            if contador:
                _escribir_sin_crear(ruta, nuevo)
                resultado.append({"ruta": rel, "enlaces_reescritos": contador})
        except OSError as e:
            resultado.append({"ruta": rel, "error": str(e)})
    return resultado


@_requiere_confirmacion
def obsidian_mover_nota(nombre_o_ruta: str, carpeta_destino: str,
                        actualizar_enlaces: bool = True) -> dict:
    """Mueve una nota a otra carpeta del vault, reparando enlaces por ruta.

    Solo los wikilinks CON RUTA ([[Carpeta/Nota]]) se rompen al mover; los de
    solo-nombre siguen resolviendo (Obsidian los busca en todo el vault), así
    que no se tocan. Si la carpeta destino no existe, se crea (el diálogo lo
    avisó). Nunca sobrescribe: os.rename falla si el destino existe.
    """
    vault = _vault()
    if vault is None:
        return _error_vault()

    ruta, relativa, error = _resolver_nota(vault, nombre_o_ruta)
    if error:
        return error
    destino_dir, rel_dir, error = _validar_carpeta_destino(vault, carpeta_destino)
    if error:
        return error
    if destino_dir == ruta.parent.resolve():
        return {"error": (f"La nota '{relativa.as_posix()}' ya está en esa "
                          "carpeta; no hay nada que mover.")}

    rel_vieja = relativa.as_posix()
    rel_nueva = f"{rel_dir}/{ruta.name}" if rel_dir else ruta.name
    stem = ruta.stem

    # El escaneo va ANTES de mover (las rutas viejas aún existen); el diálogo
    # ya mostró su propio escaneo, pero la función no confía en ese snapshot.
    afectadas = _notas_que_enlazan(vault, stem, rel_vieja, solo_ruta=True)

    carpeta_creada = False
    try:
        if not destino_dir.exists():
            destino_dir.mkdir(parents=True)
            carpeta_creada = True
        # os.rename en Windows falla si el destino existe: anti-sobrescritura
        # atómica, sin ventana entre un exists() y el rename.
        os.rename(ruta, destino_dir / ruta.name)
    except FileExistsError:
        return {"error": (f"Ya existe una nota en '{rel_nueva}'. No se movió "
                          "nada; renombra o borra la del destino primero.")}
    except OSError as e:
        return {"error": f"No se pudo mover '{rel_vieja}' a '{rel_nueva}': {e}"}

    resultado = {
        "ok": True,
        "nombre": stem,
        "ruta_anterior": rel_vieja,
        "ruta_nueva": rel_nueva,
        "carpeta_creada": carpeta_creada,
        "notas_con_enlaces_por_ruta": [a["ruta"] for a in afectadas],
    }
    if _como_bool(actualizar_enlaces) and afectadas:
        objetivo = rel_nueva[:-3] if rel_nueva.lower().endswith(".md") else rel_nueva
        resultado["enlaces_actualizados"] = _reescribir_enlaces(
            vault,
            [a["ruta"] for a in afectadas],
            coincide=lambda obj: _enlace_apunta_a(obj, stem, rel_vieja, solo_ruta=True),
            objetivo_nuevo=lambda _partes: objetivo,
        )
    elif afectadas:
        resultado["aviso"] = (f"{len(afectadas)} nota(s) quedaron con enlaces "
                              "por ruta rotos (actualizar_enlaces=false).")
    return resultado


@_requiere_confirmacion
def obsidian_renombrar_nota(nombre_actual: str, nombre_nuevo: str,
                            actualizar_enlaces: bool = True) -> dict:
    """Renombra una nota, reparando los wikilinks que la apuntaban.

    Nunca sobrescribe (mismo criterio que obsidian_crear_nota): si ya existe
    una nota con el nombre nuevo, error. Los enlaces por nombre reciben el
    nombre nuevo y los enlaces por ruta la ruta nueva; los self-links de la
    propia nota también se reescriben (tras renombrar apuntarían a un nombre
    que ya no existe).
    """
    vault = _vault()
    if vault is None:
        return _error_vault()

    ruta, relativa, error = _resolver_nota(vault, nombre_actual)
    if error:
        return error

    nombre, error_titulo = _sanitizar_titulo(str(nombre_nuevo or ""))
    if error_titulo:
        return {"error": error_titulo}
    if nombre == ruta.stem:
        return {"error": (f"La nota ya se llama '{nombre}'; no hay nada que "
                          "renombrar.")}

    rel_vieja = relativa.as_posix()
    stem_viejo = ruta.stem
    rel_dir = relativa.parent.as_posix() if relativa.parent != Path(".") else ""
    rel_nueva = f"{rel_dir}/{nombre}.md" if rel_dir else f"{nombre}.md"

    afectadas = _notas_que_enlazan(vault, stem_viejo, rel_vieja, solo_ruta=False)

    try:
        os.rename(ruta, ruta.with_name(f"{nombre}.md"))
    except FileExistsError:
        return {"error": (f"Ya existe una nota llamada '{nombre}.md'. No se "
                          "renombró nada.")}
    except OSError as e:
        return {"error": f"No se pudo renombrar '{rel_vieja}': {e}"}

    resultado = {
        "ok": True,
        "nombre_anterior": stem_viejo,
        "nombre_nuevo": nombre,
        "ruta_nueva": rel_nueva,
        "notas_con_enlaces": [a["ruta"] for a in afectadas],
    }
    if str(nombre_nuevo).strip() != nombre:
        resultado["aviso_nombre"] = (
            "El nombre contenía caracteres no válidos para Windows; "
            f"la nota quedó como '{nombre}.md'."
        )
    if _como_bool(actualizar_enlaces):
        objetivo_ruta = rel_nueva[:-3]
        # La propia nota renombrada también se repara: sus self-links
        # ([[NombreViejo#Sección]]) apuntarían a un nombre inexistente.
        rutas = [a["ruta"] for a in afectadas] + [rel_nueva]
        actualizadas = _reescribir_enlaces(
            vault, rutas,
            coincide=lambda obj: _enlace_apunta_a(obj, stem_viejo, rel_vieja),
            objetivo_nuevo=lambda partes: (objetivo_ruta if "/" in partes["objetivo"]
                                           else nombre),
        )
        if actualizadas:
            resultado["enlaces_actualizados"] = actualizadas
    elif afectadas:
        resultado["aviso"] = (f"{len(afectadas)} nota(s) quedaron con enlaces "
                              f"[[{stem_viejo}]] rotos (actualizar_enlaces=false).")
    return resultado


@_requiere_confirmacion
def obsidian_borrar_nota(nombre_o_ruta: str) -> dict:
    """Borra el archivo de una nota. Los backlinks NO se pueden reparar
    (apuntarían a algo que ya no existe): solo se informan, y el diálogo de
    confirmación ya los mostró antes de llegar aquí."""
    vault = _vault()
    if vault is None:
        return _error_vault()

    ruta, relativa, error = _resolver_nota(vault, nombre_o_ruta)
    if error:
        return error

    rel = relativa.as_posix()
    afectadas = _notas_que_enlazan(vault, ruta.stem, rel, solo_ruta=False)

    try:
        ruta.unlink()
    except FileNotFoundError:
        return {"error": f"La nota '{rel}' ya no existe; nada que borrar."}
    except OSError as e:
        return {"error": f"No se pudo borrar '{rel}': {e}"}

    return {
        "ok": True,
        "nombre": ruta.stem,
        "ruta": rel,
        "notas_con_enlaces_rotos": [
            {"ruta": a["ruta"], "enlaces": a["enlaces"]} for a in afectadas
        ],
        "total_enlaces_rotos": len(afectadas),
    }


# ── Fase G — Descripciones humanas para el diálogo de confirmación (C.3) ──────
#
# A diferencia de las lambdas de herramientas.py, estas descripciones LEEN el
# vault en el momento del diálogo (solo lectura, milisegundos) para que el
# usuario decida con la información real. Son defensivas: si algo falla, se
# degrada a una descripción genérica — el diálogo debe abrirse sí o sí.

def _formatear_afectadas(afectadas, maximo: int = 6) -> str:
    nombres = [a["nombre"] for a in afectadas]
    listado = ", ".join(nombres[:maximo])
    if len(nombres) > maximo:
        listado += f" y {len(nombres) - maximo} más"
    return listado


def _desc_mover_nota(args: dict) -> str:
    nombre = str(args.get("nombre_o_ruta", "?"))
    carpeta = str(args.get("carpeta_destino", "?")).strip()
    actualizar = _como_bool(args.get("actualizar_enlaces"))
    desc = (f"Mover la nota '{nombre}' de Obsidian a la carpeta "
            f"'{carpeta or 'raíz del vault'}'.")
    try:
        vault = _vault()
        if vault is not None:
            ruta, relativa, error = _resolver_nota(vault, nombre)
            if error is None:
                destino_dir, _rel, err = _validar_carpeta_destino(vault, carpeta)
                if err is None and not destino_dir.exists():
                    desc += " La carpeta no existe: se creará."
                afectadas = _notas_que_enlazan(
                    vault, ruta.stem, relativa.as_posix(), solo_ruta=True)
                if afectadas:
                    n = len(afectadas)
                    desc += (f"\n{n} nota{'s' if n != 1 else ''} enlaza"
                             f"{'n' if n != 1 else ''} a esta nota POR RUTA "
                             f"({_formatear_afectadas(afectadas)}): ")
                    desc += ("los enlaces se actualizarán automáticamente."
                             if actualizar else
                             "esos enlaces QUEDARÁN ROTOS (pediste no actualizarlos).")
                else:
                    desc += (" Ningún enlace se rompe: los [[enlaces]] por "
                             "nombre siguen funcionando tras mover.")
    except Exception:
        pass
    return desc


def _desc_renombrar_nota(args: dict) -> str:
    actual = str(args.get("nombre_actual", "?"))
    nuevo = str(args.get("nombre_nuevo", "?"))
    actualizar = _como_bool(args.get("actualizar_enlaces"))
    desc = f"Renombrar la nota '{actual}' de Obsidian a '{nuevo}'."
    try:
        vault = _vault()
        if vault is not None:
            ruta, relativa, error = _resolver_nota(vault, actual)
            if error is None:
                afectadas = _notas_que_enlazan(
                    vault, ruta.stem, relativa.as_posix())
                if afectadas:
                    n = len(afectadas)
                    desc += (f"\n{n} nota{'s' if n != 1 else ''} "
                             f"{'tienen' if n != 1 else 'tiene'} enlaces "
                             f"[[{ruta.stem}]] ({_formatear_afectadas(afectadas)}): ")
                    desc += ("se actualizarán automáticamente al nombre nuevo."
                             if actualizar else
                             "QUEDARÁN ROTOS (pediste no actualizarlos).")
                else:
                    desc += " Ninguna otra nota la enlaza."
    except Exception:
        pass
    return desc


def _desc_borrar_nota(args: dict) -> str:
    nombre = str(args.get("nombre_o_ruta", "?"))
    desc = f"Borrar PERMANENTEMENTE la nota '{nombre}' de Obsidian."
    try:
        vault = _vault()
        if vault is not None:
            ruta, relativa, error = _resolver_nota(vault, nombre)
            if error is None:
                afectadas = _notas_que_enlazan(
                    vault, ruta.stem, relativa.as_posix())
                if afectadas:
                    n = len(afectadas)
                    desc += (f"\n{n} nota{'s' if n != 1 else ''} quedará"
                             f"{'n' if n != 1 else ''} con enlaces rotos hacia "
                             f"ella: {_formatear_afectadas(afectadas)}. "
                             "Un enlace hacia una nota borrada no se puede reparar.")
                else:
                    desc += " Ninguna otra nota la enlaza."
    except Exception:
        pass
    return desc


def _desc_editar_nota(args: dict) -> str:
    nombre = str(args.get("nombre_o_ruta", "?"))
    nuevo = str(args.get("contenido_nuevo") or "")
    desc = (f"Reemplazar TODO el contenido de la nota '{nombre}' de Obsidian "
            f"con un texto nuevo de {len(nuevo)} caracteres.")
    try:
        vault = _vault()
        if vault is not None:
            ruta, _relativa, error = _resolver_nota(vault, nombre)
            if error is None:
                desc += (f" El contenido actual "
                         f"({len(_leer_texto(ruta))} caracteres) se perderá.")
    except Exception:
        pass
    return desc


def _desc_actualizar_frontmatter(args: dict) -> str:
    nombre = str(args.get("nombre_o_ruta", "?"))
    campos = args.get("campos")
    if isinstance(campos, str):
        try:
            campos = json.loads(campos)
        except json.JSONDecodeError:
            campos = None
    partes = []
    if isinstance(campos, dict):
        for clave, valor in campos.items():
            partes.append(f"eliminar '{clave}'" if valor is None
                          else f"{clave} = {valor!r}")
    detalle = "; ".join(partes) if partes else "(campos no legibles)"
    desc = (f"Actualizar el frontmatter (metadatos YAML) de la nota "
            f"'{nombre}': {detalle}.")
    try:
        vault = _vault()
        if vault is not None:
            ruta, _relativa, error = _resolver_nota(vault, nombre)
            if error is None:
                datos, _cuerpo, _err = _separar_frontmatter(_leer_texto(ruta))
                if datos is None:
                    desc += " La nota no tiene frontmatter: se creará el bloque."
    except Exception:
        pass
    return desc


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
    # Fase G — destructivas: modifican contenido real del vault. Doble capa:
    # destructiva=True dispara el diálogo de C.3 y el decorador
    # _requiere_confirmacion bloquea cualquier llamada sin confirmado=True.
    "obsidian_editar_nota": {
        "fn": obsidian_editar_nota,
        "destructiva": True,
        "descripcion_humana": _desc_editar_nota,
    },
    "obsidian_actualizar_frontmatter": {
        "fn": obsidian_actualizar_frontmatter,
        "destructiva": True,
        "descripcion_humana": _desc_actualizar_frontmatter,
    },
    "obsidian_mover_nota": {
        "fn": obsidian_mover_nota,
        "destructiva": True,
        "descripcion_humana": _desc_mover_nota,
    },
    "obsidian_renombrar_nota": {
        "fn": obsidian_renombrar_nota,
        "destructiva": True,
        "descripcion_humana": _desc_renombrar_nota,
    },
    "obsidian_borrar_nota": {
        "fn": obsidian_borrar_nota,
        "destructiva": True,
        "descripcion_humana": _desc_borrar_nota,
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
    {
        "type": "function",
        "function": {
            "name": "obsidian_editar_nota",
            "description": (
                "Reemplaza el contenido COMPLETO de una nota EXISTENTE del "
                "vault de Obsidian. El usuario debe confirmar antes de que se "
                "ejecute. Falla con error si la nota no existe (para crear "
                "notas nuevas usa obsidian_crear_nota). Úsala cuando el "
                "usuario pida reescribir, corregir o reemplazar el contenido "
                "de una nota; lee antes la nota con obsidian_leer_nota si "
                "necesitas conservar partes del contenido actual."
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
                    },
                    "contenido_nuevo": {
                        "type": "string",
                        "description": (
                            "Contenido Markdown que reemplazará TODO el "
                            "contenido actual de la nota."
                        ),
                    },
                },
                "required": ["nombre_o_ruta", "contenido_nuevo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_actualizar_frontmatter",
            "description": (
                "Modifica los metadatos YAML (frontmatter) de una nota de "
                "Obsidian sin tocar el resto del contenido. Los campos no "
                "mencionados se preservan; un campo con valor null se "
                "elimina; si la nota no tiene frontmatter, se crea el bloque. "
                "El usuario debe confirmar antes de que se ejecute. Úsala "
                "cuando el usuario pida cambiar tags, estado, fechas u otros "
                "metadatos de una nota."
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
                    },
                    "campos": {
                        "type": "object",
                        "description": (
                            "Objeto con los campos a establecer, p.ej. "
                            '{"tags": ["uni"], "estado": "cerrado"}. '
                            "Un valor null elimina ese campo."
                        ),
                    },
                },
                "required": ["nombre_o_ruta", "campos"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_mover_nota",
            "description": (
                "Mueve una nota de Obsidian a otra carpeta DENTRO del vault. "
                "El usuario debe confirmar antes de que se ejecute; el diálogo "
                "le mostrará qué notas enlazan a esta por ruta y si esos "
                "enlaces se actualizarán. Nunca sobrescribe una nota del "
                "destino. Úsala cuando el usuario pida mover, archivar o "
                "reorganizar una nota entre carpetas."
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
                    },
                    "carpeta_destino": {
                        "type": "string",
                        "description": (
                            "Carpeta destino relativa a la raíz del vault, "
                            "p.ej. 'Semestre 2' o 'Archivo/2026'. Cadena "
                            "vacía = raíz del vault. Si no existe, se crea."
                        ),
                    },
                    "actualizar_enlaces": {
                        "type": "boolean",
                        "description": (
                            "Si es true (valor por defecto), los [[enlaces]] "
                            "por ruta de otras notas se reescriben para "
                            "apuntar a la nueva ubicación. Pon false SOLO si "
                            "el usuario pidió explícitamente no tocar las "
                            "demás notas."
                        ),
                    },
                },
                "required": ["nombre_o_ruta", "carpeta_destino"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_renombrar_nota",
            "description": (
                "Cambia el nombre de una nota de Obsidian. El usuario debe "
                "confirmar antes de que se ejecute; el diálogo le mostrará "
                "qué notas tienen [[enlaces]] hacia ella y si se actualizarán "
                "automáticamente. Falla si ya existe una nota con el nombre "
                "nuevo (nunca sobrescribe). Úsala cuando el usuario pida "
                "renombrar o cambiar el título de una nota."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "nombre_actual": {
                        "type": "string",
                        "description": (
                            "Nombre actual de la nota (con o sin .md) o su "
                            "ruta relativa dentro del vault."
                        ),
                    },
                    "nombre_nuevo": {
                        "type": "string",
                        "description": (
                            "Nombre nuevo de la nota, sin extensión ni "
                            "carpeta (para cambiar de carpeta usa "
                            "obsidian_mover_nota)."
                        ),
                    },
                    "actualizar_enlaces": {
                        "type": "boolean",
                        "description": (
                            "Si es true (valor por defecto), los [[enlaces]] "
                            "de otras notas se reescriben al nombre nuevo. "
                            "Pon false SOLO si el usuario pidió explícitamente "
                            "no tocar las demás notas."
                        ),
                    },
                },
                "required": ["nombre_actual", "nombre_nuevo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "obsidian_borrar_nota",
            "description": (
                "Borra PERMANENTEMENTE el archivo de una nota de Obsidian. "
                "El usuario debe confirmar antes de que se ejecute; el "
                "diálogo le mostrará cuántas notas quedarán con [[enlaces]] "
                "rotos hacia ella (un enlace a una nota borrada no se puede "
                "reparar). Úsala SOLO cuando el usuario pida borrar o "
                "eliminar una nota de forma inequívoca."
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
