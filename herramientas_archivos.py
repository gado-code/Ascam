"""herramientas_archivos.py — Lectura de archivos con allowlist (Fase H.2).

Dos herramientas NO destructivas (solo lectura, jamás escriben ni borran):

  - archivos_leer   : contenido de un archivo de texto dentro de la allowlist
  - archivos_listar : contenido de una carpeta dentro de la allowlist

Sigue el mismo patrón que herramientas_obsidian.py / clipboard_history.py:
funciones que RETORNAN un dict, schemas en ARCHIVOS_TOOLS, registro en
ARCHIVOS_TOOL_REGISTRY, y herramientas.py fusiona ambos en TOOLS/TOOL_REGISTRY.

Modelo de seguridad (decisiones de H.2, cerradas — no relajar):

  · ALLOWLIST, no denylist: por defecto TODO el disco está bloqueado.
    Solo se puede leer dentro de las carpetas de archivos_permitidos.json
    (subcarpetas incluidas). La config vive en un archivo aparte para
    agregar/quitar carpetas sin tocar lógica, y se relee en cada llamada:
    editarla no requiere reiniciar. Config ausente o rota → NADA permitido
    (fail-closed) con error claro, nunca silencio.

  · Canonicalización antes de comparar: cada ruta se pasa por
    Path.resolve(), que colapsa '..', sigue symlinks/junctions y (en rutas
    existentes) expande nombres cortos 8.3 (JOSETO~1) vía la API real de
    Windows. Un symlink dentro de Documents que apunte a C:\\Windows queda
    fuera de la allowlist DESPUÉS de resolver → rechazado. La comparación
    usa Path.is_relative_to, que en Windows ya es case-insensitive.

  · Denylist de respaldo (defensa en profundidad, prevalece sobre la
    allowlist): aunque hoy la allowlist es estrecha, si algún día se
    permite algo amplio (todo el perfil del usuario), los almacenes de
    credenciales siguen bloqueados. Vive en CÓDIGO a propósito — que
    editar el json de config no pueda desactivarla por accidente.

  · Límite de tamaño: archivos de más de LIMITE_BYTES se rechazan sin
    leerlos (stat primero). Además, la RESPUESTA se recorta a
    _MAX_CARACTERES_RESPUESTA con desde_caracter para paginar: el
    contexto del modelo es num_ctx=8192 tokens y volcar un archivo grande
    lo truncaría por el principio en silencio (system prompt incluido).

  · Encoding: UTF-8 primero (con o sin BOM); si falla, cp1252 (el legacy
    típico de Windows, logs y apps viejas) avisando cuál se usó. Bytes NUL
    → se trata como binario y se rechaza con mensaje claro, nunca crash.

_CONFIG_PATH es variable de módulo (no argumento), igual que VAULT_PATH y
DB_PATH en los módulos hermanos: los tests la apuntan a una config temporal
y el modelo no puede redirigirla.
"""

import json
import os
from pathlib import Path

# ── Configuración ──────────────────────────────────────────────────────────────

_RAIZ_PROYECTO = Path(__file__).resolve().parent

_CONFIG_PATH = _RAIZ_PROYECTO / "archivos_permitidos.json"

# Rechazo duro por tamaño (stat antes de abrir): 1 MiB. No es el límite de lo
# que ve el modelo (eso es _MAX_CARACTERES_RESPUESTA), es el tope de lo que
# este módulo está dispuesto a cargar en RAM de una sola vez.
LIMITE_BYTES = 1_048_576

# Máximo de caracteres de contenido por respuesta (~3k tokens de los 8192 de
# num_ctx). El resto se pagina con desde_caracter.
_MAX_CARACTERES_RESPUESTA = 10_000

# Tope de entradas al listar una carpeta (Descargas puede tener miles).
_MAX_ENTRADAS_LISTADO = 200

# ── Denylist de respaldo (defensa en profundidad) ──────────────────────────────
#
# Prevalece SIEMPRE sobre la allowlist. Cubre gestores de contraseñas y
# almacenes de credenciales aunque no estén instalados hoy (la lista es
# barata y protege el futuro). Relativas al perfil del usuario actual.

_DENY_CARPETAS_PERFIL = (
    # Gestores de contraseñas
    r"AppData\Roaming\Bitwarden",
    r"AppData\Local\1Password",
    r"AppData\Roaming\1Password",
    r"AppData\Roaming\KeePass",
    # Windows Credential Manager / DPAPI
    r"AppData\Roaming\Microsoft\Credentials",
    r"AppData\Local\Microsoft\Credentials",
    r"AppData\Roaming\Microsoft\Protect",
    r"AppData\Local\Microsoft\Vault",
    # Perfiles de navegador (almacenes de contraseñas y cookies)
    r"AppData\Local\Google\Chrome\User Data",
    r"AppData\Local\Microsoft\Edge\User Data",
    r"AppData\Local\BraveSoftware\Brave-Browser\User Data",
    r"AppData\Roaming\Mozilla\Firefox\Profiles",
    r"AppData\Roaming\Opera Software",
    # Claves SSH
    r".ssh",
)

# Bases de datos de KeePass: viven donde el usuario quiera (Documents es lo
# típico — DENTRO de la allowlist), por eso se bloquean por extensión.
_DENY_EXTENSIONES = {".kdbx", ".kdb"}

# Archivos concretos de almacenes de navegador, por si alguien copia un
# perfil a una carpeta permitida (comparación en minúsculas).
_DENY_NOMBRES = {"logins.json", "key4.db", "key3.db", "login data", "login data-journal"}


def _carpetas_denegadas() -> list[Path]:
    """Denylist expandida al perfil real (calculada por llamada: barata)."""
    perfil = Path.home()
    return [perfil / rel for rel in _DENY_CARPETAS_PERFIL]


# ── Allowlist ──────────────────────────────────────────────────────────────────

def _cargar_allowlist() -> tuple[list[Path] | None, str | None]:
    """Lee archivos_permitidos.json y devuelve (raices_resueltas, None).

    Cualquier problema (archivo ausente, JSON roto, estructura inesperada)
    devuelve (None, mensaje): fail-closed — sin allowlist legible no se
    permite NADA, y el motivo llega claro al modelo/usuario.
    """
    try:
        crudo = json.loads(Path(_CONFIG_PATH).read_text(encoding="utf-8"))
        entradas = crudo["carpetas_permitidas"]
        if not isinstance(entradas, list) or not all(isinstance(e, str) for e in entradas):
            raise ValueError("'carpetas_permitidas' debe ser una lista de strings")
    except FileNotFoundError:
        return None, (
            f"No existe el archivo de configuración de la allowlist "
            f"({_CONFIG_PATH}). Sin él no se permite leer NINGÚN archivo."
        )
    except Exception as e:
        return None, (
            f"La configuración de la allowlist ({_CONFIG_PATH}) no se pudo "
            f"leer ({e}). Por seguridad no se permite leer ningún archivo "
            "hasta corregirla."
        )

    raices = []
    for entrada in entradas:
        if entrada.strip() == "<proyecto>":
            raices.append(_RAIZ_PROYECTO)
            continue
        expandida = os.path.expandvars(os.path.expanduser(entrada))
        try:
            raices.append(Path(expandida).resolve())
        except OSError:
            continue  # una entrada inválida no debe tumbar las demás
    return raices, None


def _validar_ruta(ruta_pedida: str) -> tuple[Path | None, str | None]:
    """Gate de seguridad completo: devuelve (ruta_canónica, None) o (None, motivo).

    Orden: canonicalizar → denylist (prevalece) → allowlist. La existencia
    NO se comprueba aquí: una ruta fuera de la allowlist se rechaza sin
    revelar siquiera si existe.
    """
    if not str(ruta_pedida).strip():
        return None, "No se indicó ninguna ruta."

    raices, error = _cargar_allowlist()
    if raices is None:
        return None, error

    try:
        # expanduser/expandvars: el modelo puede mandar '~\Desktop\x.txt' o
        # '%USERPROFILE%...'. resolve() canonicaliza: '..', symlinks,
        # junctions y nombres cortos 8.3 de rutas existentes.
        ruta = Path(os.path.expandvars(os.path.expanduser(str(ruta_pedida)))).resolve()
    except OSError as e:
        return None, f"La ruta '{ruta_pedida}' no es válida: {e}"

    # 1. Denylist de respaldo — antes que la allowlist, sin excepciones.
    for denegada in _carpetas_denegadas():
        if ruta == denegada or ruta.is_relative_to(denegada):
            return None, (
                f"La ruta '{ruta}' está dentro de una zona de credenciales "
                "protegida (gestores de contraseñas, almacenes del sistema o "
                "perfiles de navegador). Bloqueada por seguridad, sin excepciones."
            )
    if ruta.suffix.lower() in _DENY_EXTENSIONES or ruta.name.lower() in _DENY_NOMBRES:
        return None, (
            f"El archivo '{ruta.name}' es un almacén de contraseñas o "
            "credenciales. Bloqueado por seguridad, sin excepciones."
        )

    # 2. Allowlist: la ruta CANÓNICA debe caer dentro de alguna raíz.
    if not any(ruta == raiz or ruta.is_relative_to(raiz) for raiz in raices):
        permitidas = "\n".join(f"  - {r}" for r in raices) or "  (ninguna)"
        return None, (
            f"La ruta '{ruta}' está fuera de las carpetas permitidas. "
            f"Solo puedo leer dentro de:\n{permitidas}\n"
            f"La lista se edita en {_CONFIG_PATH.name}."
        )

    return ruta, None


# ── Decodificación ─────────────────────────────────────────────────────────────

def _decodificar(datos: bytes) -> tuple[str | None, str | None, str | None]:
    """(texto, codificacion, None) o (None, None, motivo). Nunca lanza."""
    if b"\x00" in datos[:8192]:
        return None, None, (
            "El archivo parece binario (contiene bytes NUL), no texto. "
            "Solo puedo leer archivos de texto."
        )
    try:
        return datos.decode("utf-8-sig"), "utf-8", None
    except UnicodeDecodeError:
        pass
    try:
        # Legacy típico de Windows (logs viejos, exports de otras apps).
        return datos.decode("cp1252"), "cp1252", None
    except UnicodeDecodeError:
        return None, None, (
            "No se pudo decodificar el archivo como texto (no es UTF-8 ni "
            "cp1252). Puede ser binario o usar una codificación exótica."
        )


# ── Carga validada (gate completo + lectura + decodificación) ─────────────────

def cargar_texto_validado(ruta_pedida: str) -> tuple[str | None, dict | None, str | None]:
    """Gate de H.2 completo + carga: (texto, info, None) o (None, None, motivo).

    info = {"ruta": Path canónica, "tamano_bytes": int, "codificacion": str}.

    Este es el ÚNICO punto de entrada para que otros módulos (p.ej. el
    comparador de H.3) lean texto del disco: pasar por acá garantiza
    allowlist + denylist + límite de tamaño + manejo de encoding idénticos
    a archivos_leer, sin duplicar el control de acceso en ningún lado.
    """
    ruta_ok, motivo = _validar_ruta(ruta_pedida)
    if ruta_ok is None:
        return None, None, motivo

    try:
        if not ruta_ok.exists():
            return None, None, f"El archivo no existe: {ruta_ok}"
        if ruta_ok.is_dir():
            return None, None, (
                f"'{ruta_ok}' es una carpeta, no un archivo. "
                "Usá archivos_listar para ver su contenido."
            )
        if not ruta_ok.is_file():
            return None, None, f"'{ruta_ok}' no es un archivo regular; no se puede leer."

        tamano = ruta_ok.stat().st_size
        if tamano > LIMITE_BYTES:
            return None, None, (
                f"El archivo '{ruta_ok.name}' pesa {tamano:,} bytes y el límite "
                f"es {LIMITE_BYTES:,} (1 MiB). No se leyó para no desbordar la "
                "memoria ni el contexto del modelo."
            )

        datos = ruta_ok.read_bytes()
    except PermissionError:
        return None, None, f"Windows denegó el acceso a '{ruta_ok}' (sin permisos de lectura)."
    except OSError as e:
        return None, None, f"No se pudo leer '{ruta_ok}': {e}"

    texto, codificacion, motivo = _decodificar(datos)
    if texto is None:
        return None, None, f"'{ruta_ok.name}': {motivo}"

    return texto, {"ruta": ruta_ok, "tamano_bytes": tamano, "codificacion": codificacion}, None


# ── Herramientas ───────────────────────────────────────────────────────────────

def archivos_leer(ruta: str, desde_caracter: int = 0) -> dict:
    """Lee un archivo de texto dentro de las carpetas permitidas."""
    texto, info, motivo = cargar_texto_validado(ruta)
    if texto is None:
        return {"error": motivo}
    ruta_ok, tamano, codificacion = info["ruta"], info["tamano_bytes"], info["codificacion"]

    try:
        desde = max(0, int(desde_caracter))
    except (TypeError, ValueError):
        desde = 0
    fragmento = texto[desde:desde + _MAX_CARACTERES_RESPUESTA]

    resultado = {
        "ruta": str(ruta_ok),
        "tamano_bytes": tamano,
        "codificacion": codificacion,
        "longitud_total": len(texto),
        "desde_caracter": desde,
        "caracteres_devueltos": len(fragmento),
        "truncado": desde + len(fragmento) < len(texto),
        "contenido": fragmento,
    }
    if resultado["truncado"]:
        resultado["aviso"] = (
            f"Contenido parcial: seguí leyendo con desde_caracter={desde + len(fragmento)}."
        )
    return resultado


def archivos_listar(ruta: str) -> dict:
    """Lista los archivos y subcarpetas de una carpeta permitida."""
    ruta_ok, motivo = _validar_ruta(ruta)
    if ruta_ok is None:
        return {"error": motivo}

    try:
        if not ruta_ok.exists():
            return {"error": f"La carpeta no existe: {ruta_ok}"}
        if not ruta_ok.is_dir():
            return {"error": f"'{ruta_ok}' es un archivo, no una carpeta. Usá archivos_leer."}

        entradas = []
        for hijo in sorted(ruta_ok.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            item = {"nombre": hijo.name, "tipo": "carpeta" if hijo.is_dir() else "archivo"}
            if item["tipo"] == "archivo":
                try:
                    item["tamano_bytes"] = hijo.stat().st_size
                except OSError:
                    pass
            entradas.append(item)
    except PermissionError:
        return {"error": f"Windows denegó el acceso a '{ruta_ok}' (sin permisos)."}
    except OSError as e:
        return {"error": f"No se pudo listar '{ruta_ok}': {e}"}

    total = len(entradas)
    recortado = total > _MAX_ENTRADAS_LISTADO
    return {
        "ruta": str(ruta_ok),
        "total": total,
        "mostradas": min(total, _MAX_ENTRADAS_LISTADO),
        "recortado": recortado,
        "entradas": entradas[:_MAX_ENTRADAS_LISTADO],
    }


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# Ambas son SAFE_READONLY de cara al gate de C.3 (destructiva=False): solo
# leen. La contención de QUÉ pueden leer no es el diálogo de confirmación,
# es el gate de allowlist/denylist de _validar_ruta.

ARCHIVOS_TOOL_REGISTRY: dict = {
    "archivos_leer": {
        "fn": archivos_leer,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "archivos_listar": {
        "fn": archivos_listar,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
}

# ── Definiciones JSON-schema para ollama.chat(tools=[...]) ────────────────────

ARCHIVOS_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "archivos_leer",
            "description": (
                "Lee el contenido de un archivo de TEXTO del equipo dado su ruta. "
                "Solo funciona dentro de las carpetas permitidas del usuario "
                "(Documentos, Escritorio, Descargas y el proyecto Ascam); "
                "cualquier otra ruta se rechaza por seguridad. "
                "Si el resultado dice truncado=true, volvé a llamar con el "
                "desde_caracter que indica el aviso para seguir leyendo."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ruta": {
                        "type": "string",
                        "description": (
                            "Ruta del archivo, p.ej. "
                            "'C:\\Users\\nombre\\Desktop\\notas.txt' o '~\\Documents\\lista.md'."
                        ),
                    },
                    "desde_caracter": {
                        "type": "integer",
                        "description": (
                            "Posición desde la que continuar la lectura de un "
                            "archivo largo. Por defecto 0 (el principio)."
                        ),
                    },
                },
                "required": ["ruta"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "archivos_listar",
            "description": (
                "Lista los archivos y subcarpetas de una carpeta del equipo. "
                "Solo funciona dentro de las carpetas permitidas (Documentos, "
                "Escritorio, Descargas y el proyecto Ascam). Úsala antes de "
                "archivos_leer si no sabés el nombre exacto del archivo."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ruta": {
                        "type": "string",
                        "description": "Ruta de la carpeta, p.ej. '~\\Downloads'.",
                    }
                },
                "required": ["ruta"],
            },
        },
    },
]
