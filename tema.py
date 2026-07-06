"""tema.py — Identidad visual de Ascam (estética macOS/iOS).

Filosofía:
  · Un único acento coral (#FF6B57), reservado para lo INTERACTIVO:
    burbuja del usuario, botón de acción, sesión activa, toggle encendido.
  · La jerarquía entre superficies (fondo, tarjetas, burbujas) se logra con
    capas de opacidad de blanco/negro, NO con colores distintos.

Detalle técnico — por qué `mezclar()`:
  Tkinter NO soporta transparencia real: todo widget es opaco. Así que las
  capas tipo rgba(255,255,255,0.07) no se pueden usar tal cual. Como el fondo
  detrás de cada capa es conocido y fijo, las "aplanamos" a un hex sólido
  equivalente con `mezclar()`. El resultado se ve idéntico a la capa con alpha.

Cada color semántico se expone como tupla (claro, oscuro). CustomTkinter elige
el lado correcto según el modo de apariencia y conmuta en vivo al cambiarlo.
"""

FUENTE = "Segoe UI Variable"   # lo más cercano a SF Pro disponible en Windows


def _hex_a_rgb(h: str) -> tuple:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def mezclar(capa: str, alpha: float, fondo: str) -> str:
    """Aplana una capa (blanco o negro) con opacidad `alpha` sobre `fondo`.

    Devuelve el hex sólido equivalente. Ej: mezclar('#FFFFFF', 0.07, '#1E1E1E')
    es el gris que se vería al poner blanco al 7 % sobre el fondo oscuro.
    """
    cr, cg, cb = _hex_a_rgb(capa)
    fr, fg, fb = _hex_a_rgb(fondo)
    r = round(cr * alpha + fr * (1 - alpha))
    g = round(cg * alpha + fg * (1 - alpha))
    b = round(cb * alpha + fb * (1 - alpha))
    return f"#{r:02X}{g:02X}{b:02X}"


_BLANCO = "#FFFFFF"
_NEGRO  = "#000000"

# Fondos base de cada modo (referencia para aplanar las capas rgba)
_FONDO_CLARO  = "#F5F5F7"
_FONDO_OSCURO = "#1E1E1E"

# ── Acento e identidad (iguales en ambos modos) ─────────────────────────────────
ACENTO       = "#FF6B57"   # coral: único color interactivo
ACENTO_HOVER = "#E85F4D"   # coral algo más oscuro para hover

# Semáforos macOS (fijos, sin importar el modo)
SEMAFORO_ROJO     = "#FF5F57"
SEMAFORO_AMARILLO = "#FEBC2E"
SEMAFORO_VERDE    = "#28C840"

# ── Superficies y texto — tuplas (claro, oscuro) ────────────────────────────────
FONDO = (_FONDO_CLARO, _FONDO_OSCURO)

HEADER_BG = (
    mezclar(_NEGRO, 0.02, _FONDO_CLARO),
    mezclar(_BLANCO, 0.04, _FONDO_OSCURO),
)
HEADER_BORDE = (
    mezclar(_NEGRO, 0.06, _FONDO_CLARO),
    mezclar(_BLANCO, 0.08, _FONDO_OSCURO),
)

# Burbuja del asistente: superficie neutra que sube un escalón sobre el fondo
BURBUJA_ASIST_BG = (
    "#FFFFFF",
    mezclar(_BLANCO, 0.07, _FONDO_OSCURO),
)
BURBUJA_ASIST_BORDE = (
    mezclar(_NEGRO, 0.06, _FONDO_CLARO),
    mezclar(_BLANCO, 0.07, _FONDO_OSCURO),   # casi imperceptible en oscuro
)
BURBUJA_ASIST_TEXTO = (
    "#1D1D1F",
    mezclar(_BLANCO, 0.90, _FONDO_OSCURO),
)

# Burbuja del usuario: el acento coral
BURBUJA_USER_BG    = (ACENTO, ACENTO)
BURBUJA_USER_TEXTO = ("#FFFFFF", "#FFFFFF")

# Campo de entrada
CAMPO_BG = (
    "#FFFFFF",
    mezclar(_BLANCO, 0.06, _FONDO_OSCURO),
)
CAMPO_BORDE = (
    mezclar(_NEGRO, 0.08, _FONDO_CLARO),
    mezclar(_BLANCO, 0.08, _FONDO_OSCURO),
)
PLACEHOLDER = (
    mezclar(_NEGRO, 0.35, "#FFFFFF"),                               # sobre campo claro
    mezclar(_BLANCO, 0.40, mezclar(_BLANCO, 0.06, _FONDO_OSCURO)),  # sobre campo oscuro
)

# Texto secundario / labels / metadatos
TEXTO_SECUNDARIO = (
    mezclar(_NEGRO, 0.45, _FONDO_CLARO),
    mezclar(_BLANCO, 0.55, _FONDO_OSCURO),
)

# Hover neutro para botones de sidebar (capa muy sutil sobre el panel)
HOVER_NEUTRO = (
    mezclar(_NEGRO, 0.05, _FONDO_CLARO),
    mezclar(_BLANCO, 0.08, _FONDO_OSCURO),
)

# Rojo apagado para el botón Detener (coherente con el acento, sin robar foco)
DETENER_BG    = "#D85C4A"
DETENER_HOVER = "#C24E3D"
