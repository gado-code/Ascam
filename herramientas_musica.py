"""herramientas_musica.py — Control de reproductor de música (Fase H.7).

Dos herramientas:

  - musica_estado    : qué sesión(es) de medios hay activas, con metadatos
                       y estado de reproducción (SAFE_READONLY)
  - musica_controlar : play / pause / siguiente / anterior sobre una sesión
                       (SYSTEM_ACTION, igual que ventana_enfocar de H.6)

Mecanismo: System Media Transport Controls (SMTC) de Windows, vía
Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager
(misma familia de bindings pywinrt que el OCR nativo de H.5).

⚠ POR QUÉ SMTC Y NO LA API DE SPOTIFY (NI NINGUNA OTRA API DE APP) ⚠
Decisión H.7, no negociable para un proyecto pensado para publicarse
open source: SMTC es el mecanismo con el que YA integran Spotify
desktop, YouTube Music en el navegador, VLC, el Reproductor multimedia
de Windows, y cualquier app que quiera aparecer en Configuración → Volumen
→ controles multimedia, o responder a las teclas de medios del teclado.
Controlar por acá significa:
  · CERO API keys, cuentas de desarrollador o registro de apps de
    terceros — un usuario que clone este repo lo usa tal cual, sin
    fricción de configuración (la razón concreta por la que se eligió).
  · CERO código específico por aplicación: Ascam no sabe ni le importa
    si lo que suena es Spotify, VLC o una pestaña de Chrome — todo pasa
    por la misma API del sistema operativo.
  · CERO llamadas de red: es 100% local, como el resto del proyecto.
El costo asumido: solo controla apps que se integran con SMTC (la
inmensa mayoría de reproductores modernos en Windows 10/11 lo hacen).

Categorías:
  · musica_estado    → SAFE_READONLY (solo lee, no cambia nada).
  · musica_controlar → SYSTEM_ACTION (mismo espíritu que ventana_enfocar
    de H.6: actúa sobre el sistema pero es reversible — pausar/reanudar/
    saltar no descarta nada del usuario — así que NO pasa por el gate
    de confirmación de C.3).

Ambigüedad (múltiples sesiones activas a la vez, p.ej. Spotify Y una
pestaña de YouTube): igual que con las ventanas de H.6, NUNCA se adivina.
Si hay más de una sesión y no se especifica app_id, musica_controlar
devuelve la lista completa para que el modelo pida precisión.

Fiabilidad de la API (hallazgo verificado en vivo, documentado para no
re-descubrirlo): el booleano que devuelven los try_*_async de WinRT
(try_skip_next_async, etc.) NO es confiable para saber si el comando
tiene sentido — se observó que devuelve True incluso cuando la sesión
NO soporta ese control (is_next_enabled=False). Por eso este módulo usa
las banderas is_play_enabled / is_pause_enabled / is_next_enabled /
is_previous_enabled de GlobalSystemMediaTransportControlsSessionPlayback
Controls como el gate REAL: si la bandera dice que no, no se intenta el
comando y se informa con un mensaje honesto — nunca se confía a ciegas
en el retorno de la llamada. Esto además cubre gratis el caso "pause
pedido cuando ya está pausado/detenido" (is_pause_enabled da False ahí).

Alcance de H.7: exactamente play/pause/siguiente/anterior + lectura de
estado. Fuera de alcance (podría sumarse después con la misma categoría
SYSTEM_ACTION, no son destructivos): detener, shuffle, repetir, buscar
posición dentro de la pista.
"""

import asyncio

# ── Mapeo de estado a texto legible ────────────────────────────────────────────

_ESTADO_TEXTO = {
    0: "cerrada",
    1: "abierta",
    2: "cambiando",
    3: "detenida",
    4: "reproduciendo",
    5: "pausada",
}

_COMANDOS_VALIDOS = ("play", "pause", "siguiente", "anterior")

# Tras enviar un comando, el cambio de playback_status/metadatos de la
# sesión no es instantáneo. En vez de un sleep fijo —que a veces reportaba
# el estado VIEJO por apenas unos cientos de ms de margen— se hace polling
# corto: se relee cada _PASO_POLL_PROPAGACION hasta ver un cambio real
# (estado, título o artista distintos de antes) o hasta _MAX_POLL_PROPAGACION
# intentos; si no hubo cambio detectable se informa igual el último estado
# leído (nunca es un error: el comando sí fue aceptado). Medido en vivo:
# play/pause local propaga en ~1s, pero "siguiente/anterior" en apps de
# streaming (Spotify cargando el próximo tema por red) tardó hasta ~2s en
# una corrida real — de ahí el margen de hasta 8 intentos (2.4s).
_PASO_POLL_PROPAGACION = 0.3
_MAX_POLL_PROPAGACION = 8


def _nombre_amigable(app_id: str) -> str:
    """'SpotifyAB.SpotifyMusic_...!Spotify' → 'Spotify'. Genérico (no hay
    tabla de apps conocidas a propósito: cero código específico por app)."""
    return app_id.rsplit("!", 1)[-1] if "!" in app_id else app_id


async def _obtener_manager():
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
    )
    return await Manager.request_async()


async def _describir_sesion(sesion, id_actual) -> dict:
    info = sesion.get_playback_info()
    controles = info.controls
    try:
        props = await sesion.try_get_media_properties_async()
        titulo, artista, album = props.title, props.artist, props.album_title
    except Exception:
        titulo, artista, album = "", "", ""

    app_id = sesion.source_app_user_model_id
    descripcion = {
        "app": _nombre_amigable(app_id),
        "app_id": app_id,
        "titulo": titulo or None,
        "artista": artista or None,
        "album": album or None,
        "estado": _ESTADO_TEXTO.get(int(info.playback_status), "desconocido"),
        "es_sesion_sugerida_por_windows": app_id == id_actual,
        "puede": {
            "play": bool(controles.is_play_enabled),
            "pause": bool(controles.is_pause_enabled),
            "siguiente": bool(controles.is_next_enabled),
            "anterior": bool(controles.is_previous_enabled),
        },
    }
    return descripcion


async def _listar_sesiones_async() -> list[dict]:
    manager = await _obtener_manager()
    actual = manager.get_current_session()
    id_actual = actual.source_app_user_model_id if actual else None
    return [await _describir_sesion(s, id_actual) for s in manager.get_sessions()]


async def _controlar_async(comando: str, app_id: str):
    manager = await _obtener_manager()
    sesiones = manager.get_sessions()

    if not sesiones:
        return {"error": "No hay ninguna sesión de medios activa en este momento."}

    if app_id:
        objetivo_norm = app_id.strip().casefold()
        candidatas = [
            s for s in sesiones
            if objetivo_norm in s.source_app_user_model_id.casefold()
            or objetivo_norm in _nombre_amigable(s.source_app_user_model_id).casefold()
        ]
        if not candidatas:
            disponibles = [_nombre_amigable(s.source_app_user_model_id) for s in sesiones]
            return {"error": (
                f"No hay ninguna sesión de medios que coincida con '{app_id}'. "
                f"Sesiones activas ahora: {', '.join(disponibles)}."
            )}
    else:
        candidatas = sesiones

    if len(candidatas) > 1:
        actual = manager.get_current_session()
        id_actual = actual.source_app_user_model_id if actual else None
        return {
            "error": (
                f"Hay {len(candidatas)} sesiones de medios activas — no voy a "
                "adivinar cuál controlar. Precisá con app_id (el nombre de la "
                "app, p.ej. 'Spotify')."
            ),
            "sesiones": [await _describir_sesion(s, id_actual) for s in candidatas],
        }

    sesion = candidatas[0]
    actual = manager.get_current_session()
    id_actual = actual.source_app_user_model_id if actual else None
    info_antes = await _describir_sesion(sesion, id_actual)

    if not info_antes["puede"][comando]:
        return {"error": (
            f"La sesión de '{info_antes['app']}' no admite el comando "
            f"'{comando}' en su estado actual ({info_antes['estado']})."
        ), "estado_actual": info_antes}

    metodo = {
        "play": sesion.try_play_async,
        "pause": sesion.try_pause_async,
        "siguiente": sesion.try_skip_next_async,
        "anterior": sesion.try_skip_previous_async,
    }[comando]

    try:
        aceptado = await metodo()
    except Exception as e:
        return {"error": f"Windows rechazó el comando '{comando}': {e}"}

    if not aceptado:
        return {
            "error": f"'{info_antes['app']}' rechazó el comando '{comando}'.",
            "estado_actual": info_antes,
        }

    info_despues = info_antes
    for _ in range(_MAX_POLL_PROPAGACION):
        await asyncio.sleep(_PASO_POLL_PROPAGACION)
        info_despues = await _describir_sesion(sesion, id_actual)
        cambio = (
            info_despues["estado"] != info_antes["estado"]
            or info_despues["titulo"] != info_antes["titulo"]
            or info_despues["artista"] != info_antes["artista"]
        )
        if cambio:
            break
    return {"ok": True, "comando": comando, "estado": info_despues}


# ── Herramientas ───────────────────────────────────────────────────────────────

def musica_estado() -> dict:
    """Sesiones de medios activas (título, artista, app, estado)."""
    try:
        sesiones = asyncio.run(_listar_sesiones_async())
    except Exception as e:
        return {"error": f"No se pudo consultar el estado de reproducción: {e}"}

    if not sesiones:
        return {
            "hay_reproduccion": False,
            "total_sesiones": 0,
            "sesiones": [],
            "aviso": "No hay ninguna sesión de medios activa en este momento.",
        }
    return {
        "hay_reproduccion": any(s["estado"] == "reproduciendo" for s in sesiones),
        "total_sesiones": len(sesiones),
        "sesiones": sesiones,
    }


def musica_controlar(comando: str, app_id: str = "") -> dict:
    """Envía play/pause/siguiente/anterior a una sesión de medios."""
    comando = str(comando).strip().lower()
    if comando not in _COMANDOS_VALIDOS:
        return {"error": (
            f"Comando desconocido: '{comando}'. Usá uno de: "
            f"{', '.join(_COMANDOS_VALIDOS)}."
        )}
    try:
        return asyncio.run(_controlar_async(comando, str(app_id).strip()))
    except Exception as e:
        return {"error": f"No se pudo enviar el comando '{comando}': {e}"}


# ── Registro (se fusiona en herramientas.TOOL_REGISTRY) ───────────────────────
#
# musica_estado: SAFE_READONLY (sin campo categoria, como ventanas_listar).
# musica_controlar: categoria="SYSTEM_ACTION" — acción reversible sobre el
# sistema, no destructiva → sin gate C.3 (mismo criterio que ventana_enfocar).

MUSICA_TOOL_REGISTRY: dict = {
    "musica_estado": {
        "fn": musica_estado,
        "destructiva": False,
        "descripcion_humana": lambda _: "",
    },
    "musica_controlar": {
        "fn": musica_controlar,
        "destructiva": False,
        "categoria": "SYSTEM_ACTION",
        "descripcion_humana": lambda _: "",
    },
}

# ── Definiciones JSON-schema para ollama.chat(tools=[...]) ────────────────────

MUSICA_TOOLS: list = [
    {
        "type": "function",
        "function": {
            "name": "musica_estado",
            "description": (
                "Consulta qué se está reproduciendo ahora mismo (título, "
                "artista, app, si está reproduciendo o pausado), usando los "
                "controles multimedia de Windows — funciona con Spotify, "
                "YouTube Music en el navegador, VLC o cualquier reproductor, "
                "sin importar cuál. Úsala cuando el usuario pregunte qué está "
                "sonando o antes de musica_controlar si hay dudas de qué app."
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
            "name": "musica_controlar",
            "description": (
                "Envía un comando de reproducción (play, pause, siguiente o "
                "anterior) a una sesión de medios activa, vía los controles "
                "multimedia de Windows. Si hay más de una sesión activa a la "
                "vez (p.ej. Spotify y una pestaña de YouTube), esta "
                "herramienta NO adivina: devuelve la lista de sesiones para "
                "que precises con app_id cuál controlar."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "comando": {
                        "type": "string",
                        "enum": list(_COMANDOS_VALIDOS),
                        "description": "Qué hacer: 'play', 'pause', 'siguiente' o 'anterior'.",
                    },
                    "app_id": {
                        "type": "string",
                        "description": (
                            "Nombre de la app a controlar cuando hay varias "
                            "sesiones activas (p.ej. 'Spotify'), tal como "
                            "aparece en el campo 'app' de musica_estado."
                        ),
                    },
                },
                "required": ["comando"],
            },
        },
    },
]
