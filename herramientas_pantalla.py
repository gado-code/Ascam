"""herramientas_pantalla.py — Lectura de pantalla con OCR local (Fase H.5)
y localización de elementos por coordenadas (Fase I.2).

Dos herramientas de categoría EXTERNAL_EXPOSURE (variante local):

  - pantalla_leer          : captura la pantalla (completa o una región) y
                             extrae el texto visible con OCR 100% local
  - pantalla_localizar_texto : (I.2) además de leer el texto, devuelve DÓNDE
                             está cada línea y cada palabra reconocida, en
                             coordenadas ABSOLUTAS de pantalla — el mismo
                             sistema de coordenadas que usan las primitivas
                             de cursor de I.1 (cursor_mover, cursor_click).

⚠ POR QUÉ EXISTE pantalla_localizar_texto (I.2) ⚠
qwen3:14b es un modelo de SOLO TEXTO, sin capacidad de visión: no puede
interpretar una imagen ni razonar sobre píxeles. pantalla_leer (H.5) ya
resuelve "qué dice la pantalla", pero descarta la posición de cada línea
(el motor OCR la conoce pero H.5 solo se queda con el texto concatenado).
pantalla_localizar_texto reexpone esa posición: en vez de una imagen,
entrega una lista de texto estructurado (líneas y palabras, cada una con
su rectángulo y su centro) para que el modelo pueda decir "el botón que
dice Aceptar está en (x,y)" sin nunca haber "visto" nada — solo leyó
coordenadas, igual que leería cualquier otro resultado de herramienta.

Reuso deliberado (no reimplementación): ambas herramientas comparten la
captura DPI-aware (`_capturar`), los límites de pantalla virtual
(`_limites_pantalla_virtual`) y el motor OCR nativo (`_ejecutar_ocr_sobre_
imagen`, extraído en I.2 de lo que antes era código interno de H.5 sin
tocar su comportamiento externo — pantalla_leer sigue devolviendo
exactamente el mismo texto que antes). También comparten el toggle fail-
closed de `config_pantalla.json` (`captura_habilitada` gobierna las DOS
herramientas: ambas ven todo lo visible en pantalla, misma sensibilidad)
y el log de auditoría `capturas_pantalla.log` (evento `LOCALIZADA` para
esta herramienta, junto a `CAPTURADA`/`RECHAZADA`/`FALLIDA` de H.5).

Diferencia clave de persistencia: pantalla_localizar_texto es EFÍMERA a
propósito — a diferencia de pantalla_leer, NO guarda la imagen en
capturas/ ni una fila en memoria.db (las coordenadas solo tienen sentido
para el estado de pantalla del instante en que se pidieron; persistirlas
no aporta nada y solo ensuciaría la retención pensada para capturas con
texto). Sí queda registrado cada intento en el log, igual que H.5.

Granularidad: AMBAS listas siempre, simultáneamente — `lineas` (agrupación
natural que ya hace el motor OCR: ideal para botones o textos cortos de
varias palabras) y `palabras` (precisión cuando una línea mezcla varios
elementos distintos, p.ej. una barra de menú). Cada palabra lleva
`linea_id` para poder ubicarla dentro de su línea. Límite `max_elementos`
(control de tamaño de respuesta para num_ctx=8192, mismo criterio que el
límite de 200 de `archivos_listar` en H.2): se aplica a cada lista por
separado; techo duro en código aunque se pida más.

Transformación de coordenadas (el detalle que hay que tener presente si
se toca este código): `OcrWord.bounding_rect` viene en píxeles RELATIVOS
a la imagen que efectivamente vio el motor OCR — que puede ser una copia
REDUCIDA si la captura excede `OcrEngine.max_image_dimension` (mismo
límite ya manejado en H.5). `_ejecutar_ocr_sobre_imagen` devuelve el
`factor_escala` aplicado (1.0 si no hubo reducción) y `_absolutos()`
deshace ese factor y suma el origen de la captura (esquina superior
izquierda de la pantalla virtual en modo "completa", o la esquina de la
región pedida en modo "region") para obtener coordenadas absolutas reales
de pantalla — las que después mueven el cursor de verdad.

⚠ INVOCACIÓN EXCLUSIVAMENTE MANUAL ⚠
Esta herramienta se ejecuta SOLO cuando el usuario lo pide explícitamente
en la conversación. Nunca se dispara sola: no está cableada a heartbeat.py
(sus checks son deterministas y no la llaman), no corre en background y el
system prompt le prohíbe al modelo usarla por iniciativa propia.

Categoría: EXTERNAL_EXPOSURE, variante de SENSIBILIDAD LOCAL. A diferencia
de web_buscar (H.4) acá NADA sale de la máquina — el OCR corre en el propio
Windows, sin red. Pero la pantalla puede mostrar CUALQUIER cosa (contraseñas
a medio escribir, banca, chats privados), así que recibe la misma gobernanza
que una herramienta expuesta y no la de una SAFE_READONLY:
  · toggle en config_pantalla.json (fail-closed: config rota = desactivada),
  · log de auditoría legible (capturas_pantalla.log) de cada intento,
  · retención corta con purga automática (MAX_CAPTURAS_DEFECTO),
  · invocación manual únicamente.
No es DESTRUCTIVE (no modifica ni borra nada del usuario) → el gate C.3
no aplica.

Elección de motor de OCR (decisión H.5, también en el commit):
Windows.Media.Ocr — el motor NATIVO del sistema operativo — vía los
bindings pywinrt (proyecto de Microsoft), por sobre Tesseract/pytesseract:
  · 100% local sin matices: el motor es parte de Windows, jamás toca red
    (requisito no negociable de H.5).
  · Está diseñado para texto RENDERIZADO EN PANTALLA (es el motor de la
    Snipping Tool): el caso de uso exacto. Tesseract es el estándar para
    documentos escaneados, pero a 96 dpi de pantalla rinde peor sin
    preprocesado.
  · Instalación pip-only (wheels winrt-* para esta versión de Python,
    agregados a requirements.txt). Tesseract exige un instalador de
    sistema aparte (UB Mannheim) + gestionar los tessdata de idiomas.
  · Idiomas del perfil del usuario ya disponibles: es-ES, es-MX, en-US
    (verificado en vivo en esta máquina).
  · Contras asumidos: API asíncrona de WinRT (se puentea con asyncio.run,
    seguro en el hilo del modelo) y un detalle de pywinrt 3.2 que NO hay
    que re-descubrir: los métodos estáticos (try_create_from_user_profile_
    languages, max_image_dimension, …) NO aparecen en dir(OcrEngine) — se
    resuelven por acceso perezoso; el acceso directo funciona.

Captura: PIL.ImageGrab (Pillow, que pasa de dependencia opcional a
requerida). Modo "completa" = TODOS los monitores (all_screens=True):
"leer la pantalla" no debe saltarse en silencio un segundo monitor; para
acotar existe el modo "region". La región se pide por COORDENADAS
(x, y, ancho, alto, en píxeles físicos de la pantalla virtual): se
descartó la selección interactiva porque exigiría un overlay en el hilo
de GUI coordinado con pywebview (la maquinaria de C.3) — desproporcionado
para v1. La captura se hace con el hilo en modo DPI-aware (
SetThreadDpiAwarenessContext) para que el escalado de Windows no
recorte ni desplace nada; se restaura al salir.

Persistencia: la imagen PNG va a capturas/ (carpeta NUEVA en .gitignore)
y el texto+metadatos a memoria.db (tabla capturas_ocr, ya gitignored).
Retención: MAX_CAPTURAS_DEFECTO=25 (rango 20-30 decidido en H.5; techo
duro 30 en código aunque la config pida más) — al superar el límite se
purgan las más viejas: fila de DB Y archivo de imagen.

Formato del log (capturas_pantalla.log, cubierto por *.log de .gitignore):
  2026-07-06 20:00:00 | CAPTURADA | completa | captura_..._7.png | 843 caracteres | texto…
  2026-07-06 20:01:00 | FALLIDA (motivo) | region 10,10 200x100 | - | - | -
  2026-07-06 20:02:00 | RECHAZADA (captura deshabilitada) | completa | - | - | -
El texto va en una sola línea (saltos → "⏎", recortado a 2000 chars);
el texto COMPLETO queda en memoria.db y la imagen en capturas/.

_CONFIG_PATH/_LOG_PATH/_CARPETA_CAPTURAS/DB_PATH son variables de módulo
(patrón VAULT_PATH/DB_PATH): los tests las sobrescriben sin tocar lo real.
"""

import asyncio
import ctypes
import json
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

# ── Configuración ──────────────────────────────────────────────────────────────

_RAIZ_PROYECTO = Path(__file__).resolve().parent

_CONFIG_PATH = _RAIZ_PROYECTO / "config_pantalla.json"
_LOG_PATH = _RAIZ_PROYECTO / "capturas_pantalla.log"
_CARPETA_CAPTURAS = _RAIZ_PROYECTO / "capturas"
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memoria.db")

# Retención decidida en H.5 (rango 20-30): 25 por defecto, techo duro 30.
MAX_CAPTURAS_DEFECTO = 25
_MAX_CAPTURAS_TECHO = 30

# Tope de texto devuelto al modelo (num_ctx=8192); el completo va a la DB.
_MAX_CARACTERES_RESPUESTA = 10_000
# Tope de texto por línea de log (auditable sin volverse un volcado).
_MAX_CARACTERES_LOG = 2_000

# Región mínima con sentido para OCR.
_LADO_MINIMO_REGION = 8

# Límite de elementos devueltos por pantalla_localizar_texto (I.2), por
# lista (líneas y palabras cada una por separado) — control de tamaño de
# respuesta para num_ctx=8192, mismo criterio que archivos_listar de H.2.
_MAX_ELEMENTOS_DEFECTO = 150
_MAX_ELEMENTOS_TECHO = 300

_FORMATO_FECHA = "%Y-%m-%d %H:%M:%S"


def _cargar_config() -> tuple[dict | None, str | None]:
    """(config, None) o (None, motivo). Ausente/rota = fail-closed (deshabilitada)."""
    try:
        crudo = json.loads(Path(_CONFIG_PATH).read_text(encoding="utf-8"))
        habilitada = crudo["captura_habilitada"]
        if not isinstance(habilitada, bool):
            raise ValueError("'captura_habilitada' debe ser true o false")
    except FileNotFoundError:
        return None, (
            f"No existe la configuración de captura de pantalla "
            f"({_CONFIG_PATH.name}); la lectura de pantalla queda desactivada."
        )
    except Exception as e:
        return None, (
            f"La configuración de captura ({_CONFIG_PATH.name}) no se pudo "
            f"leer ({e}). Por seguridad la lectura de pantalla queda "
            "desactivada hasta corregirla."
        )
    return {
        "captura_habilitada": habilitada,
        "max_capturas_guardadas": max(1, min(
            int(crudo.get("max_capturas_guardadas", MAX_CAPTURAS_DEFECTO)),
            _MAX_CAPTURAS_TECHO,
        )),
    }, None


# ── Log de auditoría ───────────────────────────────────────────────────────────

def _registrar(estado: str, modo: str, archivo: str, caracteres: str, texto: str) -> None:
    """Una línea por intento; el texto va aplanado y recortado. Nunca lanza."""
    plano = " ".join(texto.split("\n")) if texto else "-"
    plano = plano.replace("\n", "⏎")
    if len(plano) > _MAX_CARACTERES_LOG:
        plano = plano[:_MAX_CARACTERES_LOG] + " (recortado)"
    linea = (
        f"{datetime.now().strftime(_FORMATO_FECHA)} | {estado} | {modo} | "
        f"{archivo} | {caracteres} | {plano}\n"
    )
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(linea)
    except OSError:
        pass


# ── Base de datos (mismo patrón que clipboard_history) ────────────────────────

def _conexion() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS capturas_ocr (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            modo        TEXT    NOT NULL,
            region      TEXT,
            ruta_imagen TEXT    NOT NULL,
            texto       TEXT    NOT NULL,
            capturado   TEXT    NOT NULL
        )
    """)
    return con


def _purgar(con: sqlite3.Connection, maximo: int) -> int:
    """Borra las capturas más viejas por encima de `maximo`: fila E imagen."""
    viejas = con.execute(
        "SELECT id, ruta_imagen FROM capturas_ocr WHERE id NOT IN ("
        "  SELECT id FROM capturas_ocr ORDER BY id DESC LIMIT ?)",
        (maximo,),
    ).fetchall()
    for id_vieja, ruta_imagen in viejas:
        try:
            Path(ruta_imagen).unlink(missing_ok=True)
        except OSError:
            pass  # la fila se borra igual: la DB manda sobre huérfanos
        con.execute("DELETE FROM capturas_ocr WHERE id = ?", (id_vieja,))
    return len(viejas)


# ── Captura (DPI-aware por hilo) ───────────────────────────────────────────────

def _limites_pantalla_virtual() -> tuple[int, int, int, int]:
    """(x, y, ancho, alto) de la pantalla virtual en píxeles físicos."""
    user32 = ctypes.windll.user32
    return (
        user32.GetSystemMetrics(76),  # SM_XVIRTUALSCREEN
        user32.GetSystemMetrics(77),  # SM_YVIRTUALSCREEN
        user32.GetSystemMetrics(78),  # SM_CXVIRTUALSCREEN
        user32.GetSystemMetrics(79),  # SM_CYVIRTUALSCREEN
    )


def _capturar(bbox: tuple[int, int, int, int] | None):
    """ImageGrab con el HILO en modo DPI-aware (no todo el proceso: cambiar
    la awareness global podría alterar el render de la ventana pywebview).
    Se restaura el contexto anterior pase lo que pase."""
    from PIL import ImageGrab

    user32 = ctypes.windll.user32
    contexto_anterior = None
    try:
        # -4 = DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (Win10 1703+)
        contexto_anterior = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass  # Windows viejo: se captura igual, con la awareness del proceso
    try:
        return ImageGrab.grab(bbox=bbox, all_screens=True)
    finally:
        if contexto_anterior:
            try:
                user32.SetThreadDpiAwarenessContext(contexto_anterior)
            except (AttributeError, OSError):
                pass


# ── OCR (Windows.Media.Ocr, 100% local) ────────────────────────────────────────

async def _ocr_archivo_async(ruta_png: str):
    # Imports perezosos: si faltan los paquetes winrt-*, el error aparece
    # como resultado de la herramienta, no al arrancar Ascam.
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage import StorageFile

    motor = OcrEngine.try_create_from_user_profile_languages()
    if motor is None:
        raise RuntimeError(
            "Windows no tiene ningún paquete de idioma con OCR instalado "
            "(Configuración → Hora e idioma → Idioma)."
        )
    archivo = await StorageFile.get_file_from_path_async(ruta_png)
    stream = await archivo.open_read_async()
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    # Devuelve el OcrResult CRUDO (líneas + palabras + bounding boxes), no
    # solo el texto: pantalla_leer (H.5) se queda con el texto unido;
    # pantalla_localizar_texto (I.2) usa también la posición de cada palabra.
    return await motor.recognize_async(bitmap)


def _ejecutar_ocr_sobre_imagen(imagen) -> tuple:
    """Corre el motor OCR nativo sobre una imagen PIL EN MEMORIA, vía un
    archivo temporal descartable (la API de WinRT exige un StorageFile en
    disco; nunca se persiste el archivo temporal más allá de esta función).

    Devuelve (resultado_ocr, factor_escala). factor_escala es 1.0 si la
    imagen no superó el límite de dimensión del motor (10000 px en esta
    máquina, consultado dinámicamente); si lo superó, es el factor de
    REDUCCIÓN aplicado antes del OCR — hace falta para deshacerlo al
    convertir los bounding boxes de vuelta a píxeles reales de pantalla.
    """
    from winrt.windows.media.ocr import OcrEngine

    maximo = int(OcrEngine.max_image_dimension)
    factor_escala = 1.0
    imagen_para_ocr = imagen
    if max(imagen.size) > maximo:
        factor_escala = maximo / max(imagen.size)
        imagen_para_ocr = imagen.resize((
            max(1, int(imagen.width * factor_escala)),
            max(1, int(imagen.height * factor_escala)),
        ))

    descriptor, ruta_tmp_str = tempfile.mkstemp(suffix=".png")
    os.close(descriptor)
    ruta_tmp = Path(ruta_tmp_str)
    try:
        imagen_para_ocr.save(ruta_tmp, format="PNG")
        resultado = asyncio.run(_ocr_archivo_async(str(ruta_tmp)))
    finally:
        ruta_tmp.unlink(missing_ok=True)
    return resultado, factor_escala


def _extraer_texto(imagen, ruta_png: Path) -> str:
    """Guarda la imagen (persistente, para pantalla_leer) y corre el OCR
    nativo — la imagen ORIGINAL guardada no se toca, aunque internamente
    se haya usado una copia reducida para el motor (ver
    _ejecutar_ocr_sobre_imagen)."""
    imagen.save(ruta_png, format="PNG")
    resultado, _ = _ejecutar_ocr_sobre_imagen(imagen)
    return "\n".join(linea.text for linea in resultado.lines)


def _absolutos(x: float, y: float, ancho: float, alto: float,
                origen_x: int, origen_y: int, factor_escala: float) -> dict:
    """Bounding box relativo a la imagen que vio el motor OCR (posiblemente
    reducida) -> coordenadas ABSOLUTAS de pantalla: el mismo sistema que
    usan cursor_mover/cursor_click (I.1)."""
    ax = origen_x + x / factor_escala
    ay = origen_y + y / factor_escala
    aancho = ancho / factor_escala
    aalto = alto / factor_escala
    return {
        "x": int(round(ax)), "y": int(round(ay)),
        "ancho": int(round(aancho)), "alto": int(round(aalto)),
        "centro_x": int(round(ax + aancho / 2)), "centro_y": int(round(ay + aalto / 2)),
    }


# ── Herramienta ────────────────────────────────────────────────────────────────

def pantalla_leer(modo: str = "completa", x: int = 0, y: int = 0,
                  ancho: int = 0, alto: int = 0) -> dict:
    """Captura la pantalla (o una región) y extrae el texto con OCR local.

    INVOCACIÓN MANUAL ÚNICAMENTE: solo cuando el usuario lo pide explícito.
    """
    modo = str(modo).strip().lower() or "completa"
    descripcion_modo = modo

    if modo not in ("completa", "region"):
        _registrar(f"RECHAZADA (modo inválido '{modo[:20]}')", modo[:20], "-", "-", "")
        return {"error": f"Modo desconocido: '{modo}'. Usá 'completa' o 'region'."}

    config, motivo = _cargar_config()
    if config is None:
        _registrar("RECHAZADA (config ausente o rota)", descripcion_modo, "-", "-", "")
        return {"error": motivo}
    if not config["captura_habilitada"]:
        _registrar("RECHAZADA (captura deshabilitada)", descripcion_modo, "-", "-", "")
        return {"error": (
            "La captura de pantalla está deshabilitada en config_pantalla.json. "
            "Para habilitarla, poné \"captura_habilitada\": true en ese archivo."
        )}

    # Validación de la región contra la pantalla virtual real.
    bbox = None
    if modo == "region":
        try:
            x, y, ancho, alto = int(x), int(y), int(ancho), int(alto)
        except (TypeError, ValueError):
            _registrar("RECHAZADA (región no numérica)", "region", "-", "-", "")
            return {"error": "x, y, ancho y alto deben ser números enteros (píxeles)."}
        descripcion_modo = f"region {x},{y} {ancho}x{alto}"
        if ancho < _LADO_MINIMO_REGION or alto < _LADO_MINIMO_REGION:
            _registrar("RECHAZADA (región demasiado chica)", descripcion_modo, "-", "-", "")
            return {"error": (
                f"La región debe medir al menos {_LADO_MINIMO_REGION}x"
                f"{_LADO_MINIMO_REGION} px (pediste {ancho}x{alto})."
            )}
        vx, vy, vancho, valto = _limites_pantalla_virtual()
        if x + ancho <= vx or y + alto <= vy or x >= vx + vancho or y >= vy + valto:
            _registrar("RECHAZADA (región fuera de pantalla)", descripcion_modo, "-", "-", "")
            return {"error": (
                f"La región {x},{y} {ancho}x{alto} cae fuera de la pantalla "
                f"({vancho}x{valto} desde {vx},{vy})."
            )}
        bbox = (x, y, x + ancho, y + alto)

    try:
        imagen = _capturar(bbox)
    except Exception as e:
        _registrar(f"FALLIDA (captura: {str(e)[:60]})", descripcion_modo, "-", "-", "")
        return {"error": f"No se pudo capturar la pantalla: {e}"}

    _CARPETA_CAPTURAS.mkdir(exist_ok=True)
    marca = datetime.now()
    nombre_png = f"captura_{marca.strftime('%Y%m%d_%H%M%S_%f')}.png"
    ruta_png = _CARPETA_CAPTURAS / nombre_png

    try:
        texto = _extraer_texto(imagen, ruta_png)
    except Exception as e:
        ruta_png.unlink(missing_ok=True)  # sin OCR no se persiste nada a medias
        _registrar(f"FALLIDA (OCR: {str(e)[:80]})", descripcion_modo, "-", "-", "")
        return {"error": f"La captura se hizo pero el OCR local falló: {e}"}

    try:
        with _conexion() as con:
            con.execute(
                "INSERT INTO capturas_ocr (modo, region, ruta_imagen, texto, capturado) "
                "VALUES (?, ?, ?, ?, ?)",
                (modo, descripcion_modo if modo == "region" else None,
                 str(ruta_png), texto, marca.strftime(_FORMATO_FECHA)),
            )
            purgadas = _purgar(con, config["max_capturas_guardadas"])
            total = con.execute("SELECT COUNT(*) FROM capturas_ocr").fetchone()[0]
    except Exception as e:
        _registrar(f"FALLIDA (DB: {str(e)[:60]})", descripcion_modo, nombre_png, "-", "")
        return {"error": f"La captura y el OCR funcionaron pero no se pudo guardar: {e}"}

    _registrar("CAPTURADA", descripcion_modo, nombre_png, f"{len(texto)} caracteres", texto)

    resultado = {
        "modo": modo,
        "ancho": imagen.width,
        "alto": imagen.height,
        "ruta_imagen": str(ruta_png),
        "caracteres": len(texto),
        "texto": texto[:_MAX_CARACTERES_RESPUESTA],
        "truncado": len(texto) > _MAX_CARACTERES_RESPUESTA,
        "capturas_guardadas": total,
    }
    if modo == "region":
        resultado["region"] = {"x": x, "y": y, "ancho": ancho, "alto": alto}
    if purgadas:
        resultado["purgadas"] = purgadas
    if not texto.strip():
        resultado["aviso"] = "No se detectó texto en la captura."
    return resultado


def pantalla_localizar_texto(modo: str = "completa", x: int = 0, y: int = 0,
                              ancho: int = 0, alto: int = 0,
                              max_elementos: int = _MAX_ELEMENTOS_DEFECTO) -> dict:
    """Ubica el texto visible en pantalla (o una región) con sus
    coordenadas ABSOLUTAS de pantalla: líneas y palabras por separado.

    SIEMPRE hace una captura FRESCA (nunca reusa nada de pantalla_leer) y
    no persiste imagen ni fila en memoria.db — solo queda el intento en
    el log de auditoría (capturas_pantalla.log), igual que pantalla_leer.
    """
    modo = str(modo).strip().lower() or "completa"
    descripcion_modo = modo

    if modo not in ("completa", "region"):
        _registrar(f"RECHAZADA (modo inválido '{modo[:20]}')", modo[:20], "-", "-", "")
        return {"error": f"Modo desconocido: '{modo}'. Usá 'completa' o 'region'."}

    config, motivo = _cargar_config()
    if config is None:
        _registrar("RECHAZADA (config ausente o rota)", descripcion_modo, "-", "-", "")
        return {"error": motivo}
    if not config["captura_habilitada"]:
        _registrar("RECHAZADA (captura deshabilitada)", descripcion_modo, "-", "-", "")
        return {"error": (
            "La captura de pantalla está deshabilitada en config_pantalla.json. "
            "Para habilitarla, poné \"captura_habilitada\": true en ese archivo."
        )}

    bbox = None
    if modo == "completa":
        origen_x, origen_y, _, _ = _limites_pantalla_virtual()
    else:
        try:
            x, y, ancho, alto = int(x), int(y), int(ancho), int(alto)
        except (TypeError, ValueError):
            _registrar("RECHAZADA (región no numérica)", "region", "-", "-", "")
            return {"error": "x, y, ancho y alto deben ser números enteros (píxeles)."}
        descripcion_modo = f"region {x},{y} {ancho}x{alto}"
        if ancho < _LADO_MINIMO_REGION or alto < _LADO_MINIMO_REGION:
            _registrar("RECHAZADA (región demasiado chica)", descripcion_modo, "-", "-", "")
            return {"error": (
                f"La región debe medir al menos {_LADO_MINIMO_REGION}x"
                f"{_LADO_MINIMO_REGION} px (pediste {ancho}x{alto})."
            )}
        vx, vy, vancho, valto = _limites_pantalla_virtual()
        if x + ancho <= vx or y + alto <= vy or x >= vx + vancho or y >= vy + valto:
            _registrar("RECHAZADA (región fuera de pantalla)", descripcion_modo, "-", "-", "")
            return {"error": (
                f"La región {x},{y} {ancho}x{alto} cae fuera de la pantalla "
                f"({vancho}x{valto} desde {vx},{vy})."
            )}
        bbox = (x, y, x + ancho, y + alto)
        origen_x, origen_y = x, y

    try:
        max_elementos = max(1, min(int(max_elementos), _MAX_ELEMENTOS_TECHO))
    except (TypeError, ValueError):
        max_elementos = _MAX_ELEMENTOS_DEFECTO

    try:
        imagen = _capturar(bbox)
    except Exception as e:
        _registrar(f"FALLIDA (captura: {str(e)[:60]})", descripcion_modo, "-", "-", "")
        return {"error": f"No se pudo capturar la pantalla: {e}"}

    try:
        resultado, factor_escala = _ejecutar_ocr_sobre_imagen(imagen)
    except Exception as e:
        _registrar(f"FALLIDA (OCR: {str(e)[:80]})", descripcion_modo, "-", "-", "")
        return {"error": f"La captura se hizo pero el OCR local falló: {e}"}

    lineas: list = []
    palabras: list = []
    for i, linea in enumerate(resultado.lines):
        palabras_linea = list(linea.words)
        if not palabras_linea:
            continue
        min_x = min(w.bounding_rect.x for w in palabras_linea)
        min_y = min(w.bounding_rect.y for w in palabras_linea)
        max_x = max(w.bounding_rect.x + w.bounding_rect.width for w in palabras_linea)
        max_y = max(w.bounding_rect.y + w.bounding_rect.height for w in palabras_linea)
        lineas.append({
            "id": i, "texto": linea.text,
            **_absolutos(min_x, min_y, max_x - min_x, max_y - min_y, origen_x, origen_y, factor_escala),
        })
        for palabra in palabras_linea:
            r = palabra.bounding_rect
            palabras.append({
                "id": len(palabras), "linea_id": i, "texto": palabra.text,
                **_absolutos(r.x, r.y, r.width, r.height, origen_x, origen_y, factor_escala),
            })

    total_lineas, total_palabras = len(lineas), len(palabras)
    lineas_truncadas = lineas[:max_elementos]
    palabras_truncadas = palabras[:max_elementos]

    _registrar(
        "LOCALIZADA", descripcion_modo, "-",
        f"{total_lineas} líneas / {total_palabras} palabras",
        "\n".join(l["texto"] for l in lineas),
    )

    resultado_final = {
        "modo": modo,
        "ancho_captura": imagen.width, "alto_captura": imagen.height,
        "total_lineas": total_lineas, "total_palabras": total_palabras,
        "lineas": lineas_truncadas, "palabras": palabras_truncadas,
    }
    if modo == "region":
        resultado_final["region"] = {"x": x, "y": y, "ancho": ancho, "alto": alto}
    if len(lineas_truncadas) < total_lineas or len(palabras_truncadas) < total_palabras:
        resultado_final["truncado"] = True
    if total_lineas == 0:
        resultado_final["aviso"] = "No se detectó texto en la captura."
    return resultado_final


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# categoria="EXTERNAL_EXPOSURE", variante LOCAL: no toca la red (OCR nativo
# de Windows), pero ve TODO lo que haya en pantalla — gobernanza de
# exposición (toggle + log + retención corta + invocación manual), no gate
# C.3 (destructiva=False: no modifica nada del usuario). A diferencia de
# CURSOR_CONTROL (I.1), pantalla_localizar_texto SÍ se expone al modelo
# (entra en PANTALLA_TOOLS): es de solo lectura, no ejecuta ninguna acción
# sobre el sistema — mueve/clickea queda exclusivo de CURSOR_CONTROL.

PANTALLA_TOOL_REGISTRY: dict = {
    "pantalla_leer": {
        "fn": pantalla_leer,
        "destructiva": False,
        "categoria": "EXTERNAL_EXPOSURE",
        "descripcion_humana": lambda _: "",
    },
    "pantalla_localizar_texto": {
        "fn": pantalla_localizar_texto,
        "destructiva": False,
        "categoria": "EXTERNAL_EXPOSURE",
        "descripcion_humana": lambda _: "",
    },
}

# ── Definición JSON-schema para ollama.chat(tools=[...]) ──────────────────────

PANTALLA_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "pantalla_leer",
            "description": (
                "Captura la pantalla y extrae el texto visible con OCR 100% "
                "local (nada sale de la computadora). Guarda la imagen y el "
                "texto, y todo queda en un log auditable. "
                "USO EXCLUSIVAMENTE MANUAL: llamala SOLO si el usuario pide "
                "explícitamente leer, capturar o extraer texto de su pantalla "
                "en su mensaje actual — nunca por iniciativa propia ni como "
                "paso intermedio de otra tarea. "
                "modo='completa' captura todos los monitores; modo='region' "
                "captura el rectángulo x,y,ancho,alto en píxeles."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "modo": {
                        "type": "string",
                        "enum": ["completa", "region"],
                        "description": "Qué capturar: 'completa' (por defecto) o 'region'.",
                    },
                    "x": {"type": "integer", "description": "Borde izquierdo de la región (px)."},
                    "y": {"type": "integer", "description": "Borde superior de la región (px)."},
                    "ancho": {"type": "integer", "description": "Ancho de la región (px). Obligatorio si modo='region'."},
                    "alto": {"type": "integer", "description": "Alto de la región (px). Obligatorio si modo='region'."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pantalla_localizar_texto",
            "description": (
                "Ubica el texto visible en pantalla (o una región) y devuelve "
                "DÓNDE está cada línea y cada palabra reconocida, en "
                "coordenadas absolutas de pantalla (x, y, ancho, alto, "
                "centro_x, centro_y). Vos no podés ver imágenes: esta es la "
                "forma de saber la posición de algo (un botón, un título, un "
                "campo) sin necesitar procesar una captura — leé el campo "
                "'texto' de cada línea/palabra para identificar el elemento "
                "correcto y usá su centro_x/centro_y como coordenadas. "
                "100% local (nada sale de la computadora); no ejecuta ninguna "
                "acción, solo lee. Hace una captura nueva en cada llamada. "
                "USO EXCLUSIVAMENTE MANUAL: llamala SOLO si el usuario pide "
                "explícitamente ubicar/localizar algo en su pantalla en su "
                "mensaje actual — nunca por iniciativa propia. "
                "modo='completa' captura todos los monitores; modo='region' "
                "captura el rectángulo x,y,ancho,alto en píxeles."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "modo": {
                        "type": "string",
                        "enum": ["completa", "region"],
                        "description": "Qué capturar: 'completa' (por defecto) o 'region'.",
                    },
                    "x": {"type": "integer", "description": "Borde izquierdo de la región (px)."},
                    "y": {"type": "integer", "description": "Borde superior de la región (px)."},
                    "ancho": {"type": "integer", "description": "Ancho de la región (px). Obligatorio si modo='region'."},
                    "alto": {"type": "integer", "description": "Alto de la región (px). Obligatorio si modo='region'."},
                    "max_elementos": {
                        "type": "integer",
                        "description": f"Máximo de líneas y de palabras a devolver (por defecto {_MAX_ELEMENTOS_DEFECTO}).",
                    },
                },
                "required": [],
            },
        },
    },
]
