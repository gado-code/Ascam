"""herramientas_web.py — Búsqueda web controlada (Fase H.4).

Una herramienta de categoría EXTERNAL_EXPOSURE:

  - web_buscar : busca en la web y devuelve título + snippet + URL

⚠ EXCEPCIÓN CONSCIENTE A LA REGLA "100% LOCAL" DEL PROYECTO ⚠
Esta es la PRIMERA herramienta de Ascam que sale de esta computadora:
cada búsqueda envía la consulta a un servicio externo (DuckDuckGo).
La decisión se tomó a propósito en Fase H.4, con estas contenciones:
  · toggle de modo offline estricto en config_web.json (apaga TODO esto),
  · límite de búsquedas por hora,
  · log de auditoría local y legible de cada intento (busquedas_web.log),
  · solo sale la consulta de búsqueda — nunca contenido de archivos,
    notas ni portapapeles.

Categoría EXTERNAL_EXPOSURE vs SAFE_READONLY vs DESTRUCTIVE:
  · SAFE_READONLY   : lee datos locales, no modifica nada, nada sale
                      de la máquina. Sin gate.
  · EXTERNAL_EXPOSURE: no modifica nada local (por eso NO pasa por el
                      diálogo de confirmación de C.3), pero EXPONE datos
                      hacia afuera — el gate es otro: toggle offline +
                      límite de uso + log de auditoría, aplicados DENTRO
                      de la herramienta (fail-closed).
  · DESTRUCTIVE     : modifica/borra datos locales → decorador + diálogo
                      modal de C.3 (confirmado=True), intocable.

Elección de motor (decisión H.4, documentada también en el commit):
DuckDuckGo HTML (html.duckduckgo.com/html) SIN API key, por sobre Brave
Search API u otras APIs con key. Razones:
  · Sin key no hay registro, ni tarjeta, ni cuota externa que gestionar:
    la herramienta funciona desde el primer arranque y se pudo verificar
    EN VIVO antes de commitear (regla del proyecto).
  · El riesgo real del scraping (markup que cambia, bloqueo anti-bot) se
    contiene: el parseo vive en _extraer_resultados / _PARSER aislados,
    un cambio de formato produce el error explícito "el motor cambió su
    formato" (jamás falla en silencio), y web_buscar es agnóstica del
    motor — migrar a Brave API el día que haga falta es reescribir UNA
    función (_buscar_en_motor) y agregar la key a config_web.json.
  · Solo stdlib (urllib + html.parser): cero dependencias nuevas.

Límite de uso: ventana DESLIZANTE de 1 hora, calculada desde el propio
log de auditoría (una sola fuente de verdad: lo que cuenta para el límite
es exactamente lo que el usuario puede auditar). Cuenta cada línea
SALIENTE — se escribe ANTES de tocar la red, así toda consulta que salió
tiene sí o sí su registro previo. Las RECHAZADA nunca salieron y no
descuentan cupo.

Formato del log (busquedas_web.log, una o dos líneas por intento, UTF-8):
  2026-07-06 17:00:00 | SALIENTE | - | consulta exacta        ← cuenta cupo
  2026-07-06 17:00:02 | EJECUTADA | 5 resultados | consulta exacta
  2026-07-06 17:01:00 | SALIENTE | - | otra consulta
  2026-07-06 17:01:15 | FALLIDA (timeout) | - | otra consulta
  2026-07-06 17:02:00 | RECHAZADA (modo offline estricto) | - | consulta
El log NO se sube a git: lo cubre el patrón *.log ya existente en
.gitignore. Si el log no se puede escribir, la búsqueda NO se ejecuta
(el registro es obligatorio, fail-closed).

_CONFIG_PATH/_LOG_PATH/_URL_BUSQUEDA son variables de módulo (patrón
VAULT_PATH/DB_PATH): los tests las sobrescriben sin tocar lo real.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

# ── Configuración ──────────────────────────────────────────────────────────────

_RAIZ_PROYECTO = Path(__file__).resolve().parent

_CONFIG_PATH = _RAIZ_PROYECTO / "config_web.json"
_LOG_PATH = _RAIZ_PROYECTO / "busquedas_web.log"

_URL_BUSQUEDA = "https://html.duckduckgo.com/html/"
_TIMEOUT_SEGUNDOS = 15

# Techo duro decidido en H.4: la config puede pedir menos, nunca más.
_MAX_POR_HORA_TECHO = 10
_MAX_RESULTADOS_TECHO = 10

_MAX_CARACTERES_CONSULTA = 400
_MAX_CARACTERES_SNIPPET = 300

# Sin User-Agent de navegador DuckDuckGo devuelve 403 al urllib default.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

_FORMATO_FECHA = "%Y-%m-%d %H:%M:%S"


def _cargar_config() -> tuple[dict | None, str | None]:
    """(config, None) o (None, motivo). Config ausente/rota = fail-closed:
    se trata como si el modo offline estricto estuviera activo."""
    try:
        crudo = json.loads(Path(_CONFIG_PATH).read_text(encoding="utf-8"))
        offline = crudo["modo_offline_estricto"]
        if not isinstance(offline, bool):
            raise ValueError("'modo_offline_estricto' debe ser true o false")
    except FileNotFoundError:
        return None, (
            f"No existe la configuración de búsqueda web ({_CONFIG_PATH.name}). "
            "Sin ella la búsqueda queda desactivada (equivale a modo offline estricto)."
        )
    except Exception as e:
        return None, (
            f"La configuración de búsqueda web ({_CONFIG_PATH.name}) no se pudo "
            f"leer ({e}). Por seguridad la búsqueda queda desactivada hasta corregirla."
        )

    return {
        "modo_offline_estricto": offline,
        "max_busquedas_por_hora": max(1, min(int(crudo.get("max_busquedas_por_hora", 10)), _MAX_POR_HORA_TECHO)),
        "max_resultados": max(1, min(int(crudo.get("max_resultados", 5)), _MAX_RESULTADOS_TECHO)),
    }, None


# ── Log de auditoría ───────────────────────────────────────────────────────────

def _registrar(estado: str, detalle: str, consulta: str) -> bool:
    """Escribe una línea en el log. False si no se pudo (⇒ no buscar)."""
    linea = (
        f"{datetime.now().strftime(_FORMATO_FECHA)} | {estado} | "
        f"{detalle} | {consulta}\n"
    )
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(linea)
        return True
    except OSError:
        return False


def _salidas_ultima_hora() -> list[datetime]:
    """Timestamps de líneas SALIENTE (consultas que salieron a la red) en
    la última hora, según el log. Log ausente = cero. Líneas corruptas se
    ignoran (el límite es sobre lo verificable)."""
    hace_una_hora = datetime.now() - timedelta(hours=1)
    salidas = []
    try:
        with open(_LOG_PATH, encoding="utf-8") as f:
            for linea in f:
                partes = linea.split(" | ", 2)
                if len(partes) < 2:
                    continue
                if partes[1].strip() != "SALIENTE":
                    continue
                try:
                    ts = datetime.strptime(partes[0].strip(), _FORMATO_FECHA)
                except ValueError:
                    continue
                if ts >= hace_una_hora:
                    salidas.append(ts)
    except FileNotFoundError:
        pass
    except OSError:
        pass
    return salidas


# ── Parser del HTML de resultados ──────────────────────────────────────────────

class _ParserDDG(HTMLParser):
    """Extrae (titulo, url, snippet) de la página de html.duckduckgo.com.

    Marcadores: <a class="result__a" href="//duckduckgo.com/l/?uddg=..."> para
    título+URL y <a class="result__snippet"> para el snippet. La URL real va
    percent-encoded en el parámetro uddg. La publicidad también usa
    result__a pero su uddg apunta a duckduckgo.com/y.js → se descarta.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.resultados: list[dict] = []
        self._en_titulo = False
        self._en_snippet = False

    @staticmethod
    def _url_real(href: str) -> str | None:
        """Decodifica el redirect de DDG; None si es publicidad o basura."""
        if not href:
            return None
        if href.startswith("//"):
            href = "https:" + href
        partes = urllib.parse.urlparse(href)
        if partes.netloc.endswith("duckduckgo.com"):
            uddg = urllib.parse.parse_qs(partes.query).get("uddg", [None])[0]
            if not uddg:
                return None
            destino = urllib.parse.urlparse(uddg)
            if destino.netloc.endswith("duckduckgo.com"):
                return None  # y.js = aviso publicitario
            return uddg if destino.scheme in ("http", "https") else None
        return href if partes.scheme in ("http", "https") else None

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        atributos = dict(attrs)
        clases = (atributos.get("class") or "").split()
        if "result__a" in clases:
            url = self._url_real(atributos.get("href", ""))
            if url is not None:
                self.resultados.append({"titulo": "", "url": url, "snippet": ""})
                self._en_titulo = True
        elif "result__snippet" in clases and self.resultados:
            self._en_snippet = True

    def handle_endtag(self, tag):
        if tag == "a":
            self._en_titulo = False
            self._en_snippet = False

    def handle_data(self, data):
        if self._en_titulo:
            self.resultados[-1]["titulo"] += data
        elif self._en_snippet:
            self.resultados[-1]["snippet"] += data


def _buscar_en_motor(consulta: str, max_resultados: int) -> tuple[list[dict] | None, str | None]:
    """Consulta el motor y devuelve (resultados, None) o (None, motivo_fallo).

    ÚNICA función que toca la red y conoce el motor concreto: migrar a otro
    motor (p.ej. Brave Search API) es reescribir solo esto.
    """
    url = _URL_BUSQUEDA + "?" + urllib.parse.urlencode({"q": consulta})
    peticion = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        # nosec B310 — el esquema y el host son una CONSTANTE hardcodeada
        # (_URL_BUSQUEDA = "https://html.duckduckgo.com/html/"): nunca file://
        # ni un esquema custom. La consulta del usuario entra solo como valor
        # del parámetro 'q' vía urlencode (percent-encoded), no puede alterar
        # esquema ni host. Falso positivo del check de urlopen.
        with urllib.request.urlopen(peticion, timeout=_TIMEOUT_SEGUNDOS) as respuesta:  # nosec B310
            html = respuesta.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return None, (
            f"el motor de búsqueda respondió HTTP {e.code}"
            + (" (posible bloqueo anti-bot temporal; probá más tarde)" if e.code in (403, 429) else "")
        )
    except urllib.error.URLError as e:
        razon = str(getattr(e, "reason", e))
        if "getaddrinfo" in razon or "11001" in razon:
            return None, "sin conexión a internet (no se pudo resolver el dominio del motor)"
        if "timed out" in razon.lower():
            return None, f"timeout: el motor no respondió en {_TIMEOUT_SEGUNDOS}s"
        return None, f"error de red: {razon}"
    except TimeoutError:
        return None, f"timeout: el motor no respondió en {_TIMEOUT_SEGUNDOS}s"
    except Exception as e:
        return None, f"fallo inesperado consultando el motor: {e}"

    parser = _ParserDDG()
    try:
        parser.feed(html)
    except Exception as e:
        return None, f"el motor cambió su formato y el parser falló ({e})"

    if not parser.resultados:
        if 'class="result' in html:
            # Había marcadores pero nada extraíble (o solo publicidad).
            return [], None
        if "no-results" in html or "No results" in html:
            return [], None
        return None, (
            "el motor cambió el formato de su página de resultados "
            "(no aparecen los marcadores esperados); hay que actualizar "
            "el parser en herramientas_web.py"
        )

    limpios = []
    for r in parser.resultados[:max_resultados]:
        limpios.append({
            "titulo": " ".join(r["titulo"].split())[:200],
            "url": r["url"],
            "snippet": " ".join(r["snippet"].split())[:_MAX_CARACTERES_SNIPPET],
        })
    return limpios, None


# ── Herramienta ────────────────────────────────────────────────────────────────

def web_buscar(consulta: str) -> dict:
    """Búsqueda web con toggle offline, límite por hora y log de auditoría."""
    consulta = " ".join(str(consulta).split())[:_MAX_CARACTERES_CONSULTA]
    if not consulta:
        _registrar("RECHAZADA (consulta vacía)", "-", "")
        return {"error": "No se indicó qué buscar."}

    config, motivo_config = _cargar_config()
    if config is None:
        _registrar("RECHAZADA (config ausente o rota)", "-", consulta)
        return {"error": motivo_config}

    if config["modo_offline_estricto"]:
        _registrar("RECHAZADA (modo offline estricto)", "-", consulta)
        return {"error": (
            "El modo offline estricto está activo en config_web.json: la "
            "búsqueda web está completamente desactivada. Para habilitarla, "
            "poné \"modo_offline_estricto\": false en ese archivo."
        )}

    maximo = config["max_busquedas_por_hora"]
    salidas = _salidas_ultima_hora()
    if len(salidas) >= maximo:
        libera = min(salidas) + timedelta(hours=1)
        _registrar(f"RECHAZADA (límite {maximo}/hora)", "-", consulta)
        return {"error": (
            f"Se alcanzó el límite de {maximo} búsquedas web por hora "
            f"(ventana deslizante). El cupo se libera a las "
            f"{libera.strftime('%H:%M')}."
        )}

    # El registro es OBLIGATORIO y PREVIO: sin log escribible no hay
    # búsqueda, y toda consulta que sale a la red ya quedó registrada.
    if not _registrar("SALIENTE", "-", consulta):
        return {"error": (
            f"No se pudo escribir el log de auditoría ({_LOG_PATH.name}); "
            "la búsqueda no se ejecutó (el registro es obligatorio)."
        )}

    resultados, motivo_fallo = _buscar_en_motor(consulta, config["max_resultados"])
    if resultados is None:
        _registrar(f"FALLIDA ({motivo_fallo[:60]})", "-", consulta)
        return {"error": f"La búsqueda falló: {motivo_fallo}. No se obtuvo ningún resultado."}

    _registrar("EJECUTADA", f"{len(resultados)} resultados", consulta)

    restantes = max(0, maximo - len(_salidas_ultima_hora()))
    respuesta = {
        "consulta": consulta,
        "fuente": "DuckDuckGo",
        "total": len(resultados),
        "resultados": resultados,
        "busquedas_restantes_esta_hora": restantes,
    }
    if not resultados:
        respuesta["aviso"] = "La búsqueda no devolvió resultados (o solo publicidad)."
    return respuesta


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# categoria="EXTERNAL_EXPOSURE": primera herramienta con esta categoría.
# destructiva=False porque no modifica NADA local (el gate C.3 no aplica);
# su contención es interna: toggle offline + límite/hora + log obligatorio.
# Las entradas sin campo "categoria" siguen siendo SAFE_READONLY o
# DESTRUCTIVE según su flag destructiva (ver comentario en herramientas.py).

WEB_TOOL_REGISTRY: dict = {
    "web_buscar": {
        "fn": web_buscar,
        "destructiva": False,
        "categoria": "EXTERNAL_EXPOSURE",
        "descripcion_humana": lambda _: "",
    },
}

# ── Definición JSON-schema para ollama.chat(tools=[...]) ──────────────────────

WEB_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "web_buscar",
            "description": (
                "Busca en la web (DuckDuckGo) y devuelve los primeros resultados "
                "con título, resumen y URL. Es la ÚNICA herramienta que envía "
                "datos fuera de esta computadora (solo la consulta), queda "
                "registrada en un log local y tiene un límite de búsquedas por "
                "hora. Úsala SOLO cuando la información local no alcance o el "
                "usuario pida buscar en internet. Si está activo el modo offline "
                "estricto será rechazada: explicáselo al usuario."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {
                        "type": "string",
                        "description": (
                            "Qué buscar, en palabras clave concretas "
                            "(p.ej. 'fechas de matrícula universidad 2026')."
                        ),
                    }
                },
                "required": ["consulta"],
            },
        },
    },
]
