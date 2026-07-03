"""heartbeat.py — Scheduler proactivo de Ascam (Fase D).

Ascam se despierta solo cada INTERVALO_MINUTOS mientras la app está abierta
(hilo interno, NO un servicio de Windows) y revisa: estado del sistema,
notas pendientes viejas, y relaciones entre notas pendientes y el vault de
Obsidian (vía la memoria semántica de D.2, solo lectura).

REGLA DE SEGURIDAD NO NEGOCIABLE
================================
El heartbeat corre sin que el usuario esté mirando, así que:

  - Herramientas NO destructivas → pueden ejecutarse libremente (solo leen).
  - Herramientas destructivas → NUNCA se ejecutan aquí. Si un check decide
    que hace falta una, la propuesta (herramienta + args + razón) se guarda
    en la cola `propuestas_heartbeat` de memoria.db y se le pregunta al
    usuario en la PRÓXIMA apertura de Ascam, con el mismo diálogo modal de
    C.3 (_pedir_confirmacion en asistente.py). Las no respondidas quedan
    en cola para la siguiente apertura.

  La garantía es de TRES capas independientes:
    1. ejecutar_en_heartbeat() desvía toda herramienta destructiva a la
       cola — es la ÚNICA vía de ejecución que usan los checks.
    2. Aunque un check nuevo llamara mal, ejecutar_herramienta() se invoca
       aquí SIN confirmado=True, así que...
    3. ...el decorador requiere_confirmacion de C.3 bloquea la función real
       con PermissionError. El heartbeat pasa por el mismo gate que
       cualquier otro camino; no lo esquiva ni lo reimplementa.

  Además, los checks son DETERMINISTAS (umbrales y fechas, sin LLM): el
  ciclo no llama a qwen3:14b — un modelo decidiendo acciones sin usuario
  delante es justo lo que esta fase evita, y de paso el ciclo cuesta
  milisegundos, no minutos de CPU.

Diseño de módulo: no importa asistente.py (sin import circular). asistente
le pasa un callback que recibe el resultado de cada ciclo y decide cómo
mostrarlo (burbuja en el chat + notificación nativa de Windows si la
ventana está en segundo plano).
"""

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import herramientas

# La memoria semántica es opcional para el heartbeat (si D.2 no está
# disponible, el check de Obsidian simplemente se salta).
try:
    import memoria_semantica as _ms
except Exception:
    _ms = None

# ── Configuración (ajustable sin tocar el resto del código) ────────────────────

# Apagar el heartbeat completo (p.ej. para aislar algo durante debugging).
ACTIVAR_HEARTBEAT = True

# Cada cuánto se despierta. 120 min = cada 2 horas.
INTERVALO_MINUTOS = 120

# Umbrales de alerta del sistema (porcentajes).
UMBRAL_CPU = 90
UMBRAL_RAM = 90
UMBRAL_DISCO = 90

# Una nota pendiente creada hace más de N días se propone REVISAR (nunca
# completarla ni borrarla automáticamente — eso lo decide el usuario).
DIAS_NOTA_VIEJA = 7

# Máximo de relaciones nota↔Obsidian reportadas por ciclo (anti-ruido).
MAX_RELACIONES_OBSIDIAN = 3

# Base de datos de la cola de propuestas (la misma memoria.db de la app;
# variable de módulo para que los tests apunten a una DB temporal).
DB_PATH = Path(__file__).resolve().parent / "memoria.db"


# ── Cola de propuestas destructivas (SQLite, sobrevive reinicios) ──────────────

def _conectar():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS propuestas_heartbeat (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            herramienta TEXT NOT NULL,
            args        TEXT NOT NULL,
            razon       TEXT NOT NULL,
            creada      DATETIME DEFAULT CURRENT_TIMESTAMP,
            estado      TEXT NOT NULL DEFAULT 'pendiente',
            resuelta    DATETIME
        )
    """)
    return con


def agregar_propuesta(herramienta: str, args: dict, razon: str) -> int:
    """Encola una propuesta destructiva. Devuelve su id.

    Deduplica: si ya hay una propuesta PENDIENTE idéntica (misma herramienta
    y mismos args), no se encola otra — el heartbeat corre cada 2 horas y
    sin esto la cola se llenaría de copias del mismo aviso.
    """
    args_json = json.dumps(args, ensure_ascii=False, sort_keys=True)
    with _conectar() as con:
        fila = con.execute(
            "SELECT id FROM propuestas_heartbeat "
            "WHERE herramienta = ? AND args = ? AND estado = 'pendiente'",
            (herramienta, args_json),
        ).fetchone()
        if fila:
            return fila[0]
        cur = con.execute(
            "INSERT INTO propuestas_heartbeat (herramienta, args, razon) VALUES (?, ?, ?)",
            (herramienta, args_json, razon),
        )
        return cur.lastrowid


def propuestas_pendientes() -> list[dict]:
    """Propuestas aún no confirmadas ni canceladas, en orden de creación."""
    with _conectar() as con:
        filas = con.execute(
            "SELECT id, herramienta, args, razon, creada FROM propuestas_heartbeat "
            "WHERE estado = 'pendiente' ORDER BY creada ASC, id ASC"
        ).fetchall()
    return [
        {"id": f[0], "herramienta": f[1], "args": json.loads(f[2]),
         "razon": f[3], "creada": f[4]}
        for f in filas
    ]


def resolver_propuesta(id_propuesta: int, estado: str) -> None:
    """Marca una propuesta como 'confirmada' o 'cancelada'."""
    if estado not in ("confirmada", "cancelada"):
        raise ValueError(f"Estado inválido: {estado!r}")
    with _conectar() as con:
        con.execute(
            "UPDATE propuestas_heartbeat SET estado = ?, resuelta = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (estado, id_propuesta),
        )


# ── Gate de ejecución del heartbeat (capa 1 de la regla de seguridad) ──────────

def ejecutar_en_heartbeat(nombre: str, args: dict, razon: str = "",
                          *, registro=None, ejecutor=None) -> dict:
    """ÚNICA vía por la que los checks ejecutan herramientas.

    No destructiva → se ejecuta (sin confirmado: si la clasificación
    estuviera mal, el decorador de C.3 la bloquearía igual — capas 2 y 3).
    Destructiva → NUNCA se ejecuta: va a la cola de propuestas.

    `registro` y `ejecutor` son inyectables solo para tests.
    """
    registro = registro if registro is not None else herramientas.TOOL_REGISTRY
    ejecutor = ejecutor if ejecutor is not None else herramientas.ejecutar_herramienta

    entrada = registro.get(nombre)
    if entrada is None:
        return {"error": f"Herramienta desconocida: '{nombre}'"}

    if entrada.get("destructiva", False):
        id_propuesta = agregar_propuesta(nombre, args, razon)
        return {
            "propuesta_encolada": True,
            "id_propuesta": id_propuesta,
            "detalle": (
                f"'{nombre}' es destructiva: no se ejecutó durante el "
                "heartbeat; quedó en cola para confirmación del usuario."
            ),
        }

    return ejecutor(nombre, args)


# ── Checks (deterministas, solo lectura) ───────────────────────────────────────

def check_sistema(ejecutar=ejecutar_en_heartbeat) -> list[str]:
    """CPU / RAM / discos por encima de umbral → alertas."""
    r = ejecutar("monitor_sistema", {}, "check de sistema del heartbeat")
    if not isinstance(r, dict) or "error" in r:
        return []

    alertas = []
    if r.get("cpu_porcentaje", 0) > UMBRAL_CPU:
        alertas.append(f"CPU al {r['cpu_porcentaje']}% (umbral: {UMBRAL_CPU}%).")
    if r.get("ram_porcentaje", 0) > UMBRAL_RAM:
        alertas.append(
            f"RAM al {r['ram_porcentaje']}% "
            f"({r.get('ram_usada_gb', '?')}/{r.get('ram_total_gb', '?')} GB)."
        )
    for disco in r.get("discos", []):
        if disco.get("porcentaje", 0) > UMBRAL_DISCO:
            alertas.append(
                f"Disco {disco.get('dispositivo', '?')} al {disco['porcentaje']}% "
                f"(quedan {disco.get('libre_gb', '?')} GB)."
            )
    return alertas


def _dias_desde(fecha_texto: str, ahora: datetime) -> float | None:
    try:
        creada = datetime.strptime(fecha_texto.strip(), "%Y-%m-%d %H:%M")
    except (ValueError, AttributeError):
        return None
    return (ahora - creada).total_seconds() / 86400


def check_notas_viejas(ejecutar=ejecutar_en_heartbeat, ahora=None) -> list[str]:
    """Notas pendientes con más de DIAS_NOTA_VIEJA días → proponer revisarlas.

    Solo AVISA (hallazgo de lectura): completar o borrar queda a criterio
    del usuario cuando las vea — el heartbeat no propone acciones
    destructivas sobre notas viejas.
    """
    ahora = ahora or datetime.now()
    r = ejecutar("notas_listar", {}, "check de notas viejas del heartbeat")
    if not isinstance(r, dict) or "error" in r:
        return []

    viejas = []
    for nota in r.get("notas", []):
        dias = _dias_desde(nota.get("creada", ""), ahora)
        if dias is not None and dias > DIAS_NOTA_VIEJA:
            viejas.append(f"#{nota.get('id', '?')} «{nota.get('texto', '')}» ({int(dias)} días)")

    if not viejas:
        return []
    return [
        f"Tienes {len(viejas)} nota(s) pendiente(s) con más de "
        f"{DIAS_NOTA_VIEJA} días — quizá valga la pena revisarlas: "
        + "; ".join(viejas)
    ]


def check_obsidian_relacionado(ejecutar=ejecutar_en_heartbeat) -> list[str]:
    """Notas pendientes que se relacionan con apuntes del vault (vía D.2).

    Usa la memoria semántica en SOLO LECTURA: embebe el texto de cada nota
    pendiente como consulta y busca en la colección del vault con el mismo
    umbral calibrado de D.2. No reindexa ni escribe nada.
    """
    if _ms is None:
        return []
    r = ejecutar("notas_listar", {}, "check de relaciones con Obsidian")
    if not isinstance(r, dict) or "error" in r:
        return []

    hallazgos = []
    for nota in r.get("notas", []):
        if len(hallazgos) >= MAX_RELACIONES_OBSIDIAN:
            break
        texto = (nota.get("texto") or "").strip()
        if not texto:
            continue
        try:
            vector = _ms._embed([texto], es_consulta=True)[0]
            resultados = _ms._consultar(
                _ms.COLECCION_OBSIDIAN, vector, _ms.UMBRAL_DISTANCIA
            )
        except Exception:
            return hallazgos  # sin embeddings/chroma no hay check, no crash
        if resultados:
            mejor = resultados[0]
            hallazgos.append(
                f"Tu nota pendiente «{texto}» se relaciona con tu apunte de "
                f"Obsidian '{mejor['meta'].get('ruta', '?')}'."
            )
    return hallazgos


# ── Ciclo completo ─────────────────────────────────────────────────────────────

def ejecutar_ciclo(ejecutar=ejecutar_en_heartbeat) -> dict:
    """Corre todos los checks una vez. Llamable directamente (así lo prueban
    los tests, sin esperar al scheduler)."""
    inicio = time.perf_counter()
    hallazgos = []
    for check in (check_sistema, check_notas_viejas, check_obsidian_relacionado):
        try:
            hallazgos.extend(check(ejecutar))
        except Exception as e:
            # Un check roto no tumba el ciclo ni el hilo del scheduler.
            print(f"[heartbeat] check {check.__name__} falló: {e}")

    return {
        "hallazgos": hallazgos,
        "propuestas_pendientes": len(propuestas_pendientes()),
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "segundos": round(time.perf_counter() - inicio, 2),
    }


def formatear_resultado(resultado: dict) -> str | None:
    """Mensaje para el chat, o None si no hay nada que valga la pena decir."""
    hallazgos = resultado.get("hallazgos", [])
    n_propuestas = resultado.get("propuestas_pendientes", 0)
    if not hallazgos and not n_propuestas:
        return None

    lineas = [f"⏰ Revisión automática ({resultado.get('timestamp', '')}):"]
    lineas += [f"  • {h}" for h in hallazgos]
    if n_propuestas:
        lineas.append(
            f"  • Hay {n_propuestas} propuesta(s) de acción pendiente(s) de tu "
            "confirmación — se te preguntarán al abrir Ascam."
        )
    return "\n".join(lineas)


# ── Notificación nativa de Windows ─────────────────────────────────────────────

def notificar_windows(titulo: str, mensaje: str) -> bool:
    """Toast nativo de Windows 10/11 vía winotify. Nunca lanza excepción."""
    try:
        from winotify import Notification

        Notification(
            app_id="Ascam",
            title=titulo,
            msg=mensaje[:200],
        ).show()
        return True
    except Exception as e:
        print(f"[heartbeat] notificación de Windows falló: {e}")
        return False


# ── Scheduler (hilo interno; solo corre mientras la app está abierta) ──────────

_detener = threading.Event()


def iniciar(al_terminar_ciclo, *, intervalo_segundos: int | None = None,
            ciclo=ejecutar_ciclo) -> threading.Thread | None:
    """Arranca el heartbeat en un hilo daemon y devuelve el hilo.

    - `al_terminar_ciclo(resultado)` se llama tras CADA ciclo (con hallazgos
      o sin ellos; quien muestra decide si hay algo que decir vía
      formatear_resultado). Corre en el hilo del scheduler: para tocar la
      GUI hay que reenviar con ventana.after(0, ...).
    - `intervalo_segundos` permite a los tests usar segundos en vez de las
      horas de INTERVALO_MINUTOS. `ciclo` también es inyectable en tests.
    - Daemon: cerrar la app mata el hilo — el heartbeat NO corre con la
      app cerrada (decisión explícita de esta fase).
    """
    if not ACTIVAR_HEARTBEAT:
        print("[heartbeat] desactivado (ACTIVAR_HEARTBEAT=False)")
        return None

    import schedule

    segundos = intervalo_segundos or INTERVALO_MINUTOS * 60
    _detener.clear()

    # Scheduler propio (no el global del módulo schedule): así cada iniciar()
    # — p.ej. en tests consecutivos — parte de cero, sin jobs heredados.
    planificador = schedule.Scheduler()

    def _job():
        try:
            al_terminar_ciclo(ciclo())
        except Exception as e:
            print(f"[heartbeat] ciclo falló: {e}")

    planificador.every(segundos).seconds.do(_job)

    def _loop():
        while not _detener.is_set():
            planificador.run_pending()
            # Tick corto para reaccionar rápido a detener(); el costo es nulo.
            time.sleep(0.5 if segundos < 60 else 5)

    hilo = threading.Thread(target=_loop, daemon=True, name="ascam-heartbeat")
    hilo.start()
    print(f"[heartbeat] activo: cada {segundos // 60 or segundos} "
          f"{'min' if segundos >= 60 else 's'}")
    return hilo


def detener() -> None:
    _detener.set()
