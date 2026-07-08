"""herramientas_diff.py — Comparador de archivos y notas (Fase H.3).

Una herramienta NO destructiva (solo lee y compara, jamás escribe):

  - archivos_comparar : unified diff entre dos archivos de texto

Sigue el mismo patrón que los módulos hermanos: función que RETORNA un
dict, schema en DIFF_TOOLS, registro en DIFF_TOOL_REGISTRY, fusionados
por herramientas.py en TOOLS/TOOL_REGISTRY.

Decisiones de diseño (Fase H.3, cerradas):

  · Control de acceso 100% delegado en H.2: ambas rutas pasan por
    herramientas_archivos.cargar_texto_validado(), que aplica allowlist
    (archivos_permitidos.json) + denylist de credenciales + límite de
    1 MiB + encoding utf-8/cp1252, todo fail-closed. Este módulo NO
    reimplementa nada de eso — si el gate de H.2 cambia, el comparador
    lo hereda solo.

  · Dos modos, elegidos automáticamente:
      - "nota_obsidian": si AMBOS archivos tienen frontmatter YAML
        (detectado con el mismo _FRONTMATTER_RE de herramientas_obsidian,
        que ya tolera BOM, CRLF y bloque vacío), el frontmatter y el
        cuerpo se diffean POR SEPARADO — un cambio de metadatos no se
        mezcla visualmente con cambios del contenido narrativo.
      - "texto_plano": en cualquier otro caso (ninguno tiene frontmatter,
        o solo uno lo tiene) se cae automáticamente al diff línea a línea
        del archivo completo. Si una nota ganó o perdió su frontmatter
        entre versiones, ese cambio aparece igualmente en el diff plano.

  · El diff se hace sobre el TEXTO CRUDO del bloque YAML, no sobre el
    dict parseado: no hace falta que el YAML sea válido para compararlo,
    y el diff textual conserva orden y formato original.

  · Salida = unified diff clásico (difflib.unified_diff, contexto 3),
    crudo. El resumen en lenguaje natural lo redacta el modelo a partir
    del diff — la herramienta no interpreta nada. Se incluyen contadores
    de líneas +/− para que el modelo pueda resumir sin releer todo.

  · Presupuesto de respuesta (num_ctx=8192): el diff de texto plano se
    recorta a 10k caracteres; en modo nota, 2k para frontmatter + 8k
    para cuerpo. Siempre con flag truncado y los contadores completos.
"""

import difflib

from herramientas_archivos import cargar_texto_validado
from herramientas_obsidian import _FRONTMATTER_RE

# Presupuesto de caracteres por sección de diff (ver docstring).
_MAX_DIFF_PLANO = 10_000
_MAX_DIFF_FRONTMATTER = 2_000
_MAX_DIFF_CUERPO = 8_000


# ── Helpers ────────────────────────────────────────────────────────────────────

def _dividir_nota(texto: str) -> tuple[str | None, str]:
    """(frontmatter_crudo, cuerpo) si hay bloque YAML; (None, texto) si no."""
    m = _FRONTMATTER_RE.match(texto)
    if not m:
        return None, texto
    return (m.group("yaml") or ""), texto[m.end():]


def _diff_seccion(texto_a: str, texto_b: str, etiqueta_a: str, etiqueta_b: str,
                  max_caracteres: int) -> dict:
    """Unified diff de una sección, con contadores y recorte presupuestado.

    Los contadores de líneas se calculan sobre el diff COMPLETO antes de
    recortar: aunque el texto llegue truncado, el modelo sabe la magnitud
    real del cambio.
    """
    lineas_a, lineas_b = texto_a.splitlines(), texto_b.splitlines()
    lineas = list(difflib.unified_diff(
        lineas_a, lineas_b,
        fromfile=etiqueta_a, tofile=etiqueta_b, lineterm="",
    ))
    # Los contadores NO se sacan escaneando el texto del diff por prefijo
    # +/-: una línea de CONTENIDO que empieza con "++"/"--" (p.ej. el
    # delimitador "---" del frontmatter de Obsidian, o una regla horizontal
    # de Markdown) queda con prefijo "+++"/"---" en el diff y se confundiría
    # con una cabecera, descontándose del total. Los opcodes de
    # SequenceMatcher dan el conteo exacto independiente del contenido.
    matcher = difflib.SequenceMatcher(a=lineas_a, b=lineas_b, autojunk=False)
    agregadas = eliminadas = 0
    for etiqueta, i1, i2, j1, j2 in matcher.get_opcodes():
        if etiqueta in ("replace", "delete"):
            eliminadas += i2 - i1
        if etiqueta in ("replace", "insert"):
            agregadas += j2 - j1
    diff = "\n".join(lineas)

    resultado = {
        "iguales": not lineas,
        "lineas_agregadas": agregadas,
        "lineas_eliminadas": eliminadas,
        "truncado": len(diff) > max_caracteres,
        "diff": diff[:max_caracteres],
    }
    if resultado["truncado"]:
        resultado["aviso"] = (
            "Diff recortado; los contadores de líneas sí reflejan el cambio completo."
        )
    return resultado


# ── Herramienta ────────────────────────────────────────────────────────────────

def archivos_comparar(ruta_a: str, ruta_b: str) -> dict:
    """Compara dos archivos de texto de las carpetas permitidas."""
    texto_a, info_a, motivo = cargar_texto_validado(ruta_a)
    if texto_a is None:
        return {"error": f"Archivo A: {motivo}"}
    texto_b, info_b, motivo = cargar_texto_validado(ruta_b)
    if texto_b is None:
        return {"error": f"Archivo B: {motivo}"}

    etiqueta_a, etiqueta_b = str(info_a["ruta"]), str(info_b["ruta"])
    avisos = []
    for nombre, info in (("A", info_a), ("B", info_b)):
        if info["codificacion"] != "utf-8":
            avisos.append(f"El archivo {nombre} se leyó como {info['codificacion']} (no es UTF-8).")

    fm_a, cuerpo_a = _dividir_nota(texto_a)
    fm_b, cuerpo_b = _dividir_nota(texto_b)

    if fm_a is not None and fm_b is not None:
        # Modo nota de Obsidian: frontmatter y cuerpo por separado.
        seccion_fm = _diff_seccion(fm_a, fm_b,
                                   f"{etiqueta_a} [frontmatter]", f"{etiqueta_b} [frontmatter]",
                                   _MAX_DIFF_FRONTMATTER)
        seccion_cuerpo = _diff_seccion(cuerpo_a, cuerpo_b,
                                       f"{etiqueta_a} [cuerpo]", f"{etiqueta_b} [cuerpo]",
                                       _MAX_DIFF_CUERPO)
        return {
            "modo": "nota_obsidian",
            "ruta_a": etiqueta_a,
            "ruta_b": etiqueta_b,
            "iguales": seccion_fm["iguales"] and seccion_cuerpo["iguales"],
            "frontmatter": seccion_fm,
            "cuerpo": seccion_cuerpo,
            **({"avisos": avisos} if avisos else {}),
        }

    # Modo texto plano (ninguno tiene frontmatter, o solo uno: el cambio de
    # frontmatter completo se ve igual en el diff plano).
    resultado = {
        "modo": "texto_plano",
        "ruta_a": etiqueta_a,
        "ruta_b": etiqueta_b,
        **_diff_seccion(texto_a, texto_b, etiqueta_a, etiqueta_b, _MAX_DIFF_PLANO),
    }
    if (fm_a is None) != (fm_b is None):
        resultado["nota"] = (
            "Solo uno de los archivos tiene frontmatter YAML; se comparó "
            "como texto plano completo."
        )
    if avisos:
        resultado["avisos"] = avisos
    return resultado


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# SAFE_READONLY (destructiva=False): solo lee y compara. La contención de
# QUÉ puede leer es el gate de allowlist/denylist de H.2, no el gate C.3.

DIFF_TOOL_REGISTRY: dict = {
    "archivos_comparar": {
        "fn": archivos_comparar,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
}

# ── Definición JSON-schema para ollama.chat(tools=[...]) ──────────────────────

DIFF_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "archivos_comparar",
            "description": (
                "Compara dos archivos de texto y devuelve las diferencias en "
                "formato unified diff (líneas con - son del archivo A, con + "
                "del archivo B). Solo funciona dentro de las carpetas permitidas "
                "(Documentos, Escritorio, Descargas y el proyecto Ascam). "
                "Si ambos archivos son notas de Obsidian con frontmatter YAML, "
                "los metadatos y el cuerpo se comparan por separado. "
                "Úsala cuando el usuario quiera saber qué cambió entre dos "
                "versiones de un archivo o nota; resumí el diff en lenguaje "
                "natural, no lo pegues crudo salvo que te lo pidan."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ruta_a": {
                        "type": "string",
                        "description": "Ruta del primer archivo (la versión 'vieja' del cambio).",
                    },
                    "ruta_b": {
                        "type": "string",
                        "description": "Ruta del segundo archivo (la versión 'nueva' del cambio).",
                    },
                },
                "required": ["ruta_a", "ruta_b"],
            },
        },
    },
]
