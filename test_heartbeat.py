#!/usr/bin/env python3
"""
test_heartbeat.py — Tests del heartbeat proactivo (Fase D)
====================================================================
Prueba las tres piezas sin tocar nada real y sin esperar horas:

  - Cola de propuestas → DB temporal (heartbeat.DB_PATH sobrescrita),
    nunca memoria.db real.
  - Gate de seguridad → registro/ejecutor fake que REGISTRA qué se
    ejecutó (así se demuestra que lo destructivo jamás corre), más un
    check contra el TOOL_REGISTRY real verificando que el decorador de
    C.3 sigue bloqueando por debajo.
  - Checks → ejecutores fake con datos enlatados (CPU alta, notas
    viejas); el de Obsidian usa chroma temporal + embeddings stub.
  - Scheduler → intervalo_segundos=1 y ciclo inyectado: en ~3s se
    verifica que dispara varias veces y que detener() lo para. Nada
    de esperar las 2 horas del intervalo real.

Ejecución:
  python test_heartbeat.py
"""

import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import heartbeat as hb
import herramientas
import herramientas_obsidian as ho
import memoria_semantica as ms
from test_memoria import stub_embed

# ── Reporte (mismo estilo que test_obsidian.py / test_memoria.py) ──────────────

VERDE   = "\033[92m"
ROJO    = "\033[91m"
NEGRITA = "\033[1m"
RESET   = "\033[0m"

_resultados: list[tuple[str, bool, str]] = []


def check(nombre: str, condicion: bool, detalle: str = ""):
    _resultados.append((nombre, condicion, detalle))
    marca = f"{VERDE}✔{RESET}" if condicion else f"{ROJO}✘{RESET}"
    print(f"  {marca} {nombre}")
    if not condicion and detalle:
        print(f"      → {detalle}")


def seccion(titulo: str):
    print(f"\n{NEGRITA}{'═' * 60}\n  {titulo}\n{'═' * 60}{RESET}")


# ── Fakes ──────────────────────────────────────────────────────────────────────

REGISTRO_FAKE = {
    "lectura_fake":     {"destructiva": False},
    "destruccion_fake": {"destructiva": True},
}


class EjecutorEspia:
    """Registra qué herramientas se ejecutaron de verdad."""
    def __init__(self, respuestas=None):
        self.ejecutadas = []
        self.respuestas = respuestas or {}

    def __call__(self, nombre, args):
        self.ejecutadas.append((nombre, args))
        return self.respuestas.get(nombre, {"ok": True})


# ── Escenarios ─────────────────────────────────────────────────────────────────

def test_gate_seguridad():
    seccion("Gate de seguridad: destructivas NUNCA se ejecutan en heartbeat")

    espia = EjecutorEspia()
    r = hb.ejecutar_en_heartbeat("lectura_fake", {}, "test",
                                 registro=REGISTRO_FAKE, ejecutor=espia)
    check("no destructiva → se ejecuta", r == {"ok": True} and len(espia.ejecutadas) == 1, f"{r}")

    r = hb.ejecutar_en_heartbeat("destruccion_fake", {"id": 5}, "razón de prueba",
                                 registro=REGISTRO_FAKE, ejecutor=espia)
    check(
        "destructiva → encolada, NO ejecutada",
        r.get("propuesta_encolada") is True and len(espia.ejecutadas) == 1,
        f"resultado: {r}, ejecutadas: {espia.ejecutadas}",
    )
    pendientes = hb.propuestas_pendientes()
    check(
        "la propuesta quedó en cola con herramienta+args+razón",
        len(pendientes) == 1
        and pendientes[0]["herramienta"] == "destruccion_fake"
        and pendientes[0]["args"] == {"id": 5}
        and pendientes[0]["razon"] == "razón de prueba",
        f"{pendientes}",
    )

    r2 = hb.ejecutar_en_heartbeat("destruccion_fake", {"id": 5}, "otra vez",
                                  registro=REGISTRO_FAKE, ejecutor=espia)
    check(
        "propuesta idéntica → deduplicada (misma fila, cola sigue en 1)",
        r2.get("id_propuesta") == pendientes[0]["id"] and len(hb.propuestas_pendientes()) == 1,
    )
    hb.ejecutar_en_heartbeat("destruccion_fake", {"id": 6}, "args distintos",
                             registro=REGISTRO_FAKE, ejecutor=espia)
    check("args distintos → propuesta nueva", len(hb.propuestas_pendientes()) == 2)

    r = hb.ejecutar_en_heartbeat("inexistente", {}, "x", registro=REGISTRO_FAKE, ejecutor=espia)
    check("herramienta desconocida → error, nada ejecutado",
          "error" in r and len(espia.ejecutadas) == 1, f"{r}")


def test_gate_contra_registro_real():
    seccion("Gate contra TOOL_REGISTRY real + decorador de C.3 debajo")

    espia = EjecutorEspia()  # si el gate dejara pasar, el espía lo delataría
    for nombre in ("notas_borrar", "notas_completar", "organizar",
                   "programar_crear", "programar_eliminar"):
        r = hb.ejecutar_en_heartbeat(nombre, {"id_nota": 99}, "test",
                                     ejecutor=espia)  # registro REAL
        check(
            f"{nombre} (real) → encolada, no ejecutada",
            r.get("propuesta_encolada") is True and not espia.ejecutadas,
            f"{r}",
        )

    # Capa C.3 intacta: aunque algo llamara la vía normal sin confirmado,
    # el decorador bloquea ANTES de tocar datos (id 99999 no existe, pero
    # ni siquiera se llega a comprobar eso).
    r = herramientas.ejecutar_herramienta("notas_borrar", {"id_nota": 99999})
    check(
        "ejecutar_herramienta sin confirmado → bloqueada por C.3",
        r.get("bloqueado_por_seguridad") is True,
        f"{r}",
    )

    espia2 = EjecutorEspia(respuestas={"monitor_sistema": {"cpu_porcentaje": 1}})
    hb.ejecutar_en_heartbeat("monitor_sistema", {}, "test", ejecutor=espia2)
    check("monitor_sistema (real, no destructiva) → sí se ejecuta",
          espia2.ejecutadas == [("monitor_sistema", {})])


def test_resolucion_y_persistencia():
    seccion("Resolución de propuestas y persistencia entre 'aperturas'")

    pendientes = hb.propuestas_pendientes()
    primera = pendientes[0]

    hb.resolver_propuesta(primera["id"], "confirmada")
    ids_restantes = {p["id"] for p in hb.propuestas_pendientes()}
    check("confirmada → sale de la cola", primera["id"] not in ids_restantes)

    segunda = hb.propuestas_pendientes()[0]
    hb.resolver_propuesta(segunda["id"], "cancelada")
    check("cancelada → sale de la cola",
          segunda["id"] not in {p["id"] for p in hb.propuestas_pendientes()})

    try:
        hb.resolver_propuesta(1, "ejecutada-ya")
        check("estado inválido → ValueError", False, "no lanzó excepción")
    except ValueError:
        check("estado inválido → ValueError", True)

    # "Reapertura de la app": las funciones reconectan a la DB en cada
    # llamada; lo pendiente que quedó sin responder sigue ahí.
    hb.agregar_propuesta("notas_borrar", {"id_nota": 7}, "quedó sin responder")
    n_antes = len(hb.propuestas_pendientes())
    check("lo no respondido persiste para la próxima apertura",
          n_antes >= 1 and any(p["args"] == {"id_nota": 7} for p in hb.propuestas_pendientes()))


def test_check_sistema():
    seccion("Check de sistema: umbrales de CPU / RAM / disco")

    alto = EjecutorEspia(respuestas={"monitor_sistema": {
        "cpu_porcentaje": 97.0, "ram_porcentaje": 95.0,
        "ram_usada_gb": 15.2, "ram_total_gb": 16.0,
        "discos": [{"dispositivo": "C:\\", "porcentaje": 96.0, "libre_gb": 9.8}],
    }})
    alertas = hb.check_sistema(lambda n, a, r="", **kw: alto(n, a))
    check("CPU+RAM+disco altos → 3 alertas", len(alertas) == 3, f"{alertas}")

    normal = EjecutorEspia(respuestas={"monitor_sistema": {
        "cpu_porcentaje": 12.0, "ram_porcentaje": 55.0,
        "discos": [{"dispositivo": "C:\\", "porcentaje": 60.0, "libre_gb": 200}],
    }})
    check("sistema normal → sin alertas",
          hb.check_sistema(lambda n, a, r="", **kw: normal(n, a)) == [])

    roto = EjecutorEspia(respuestas={"monitor_sistema": {"error": "psutil caído"}})
    check("monitor con error → sin alertas, sin crash",
          hb.check_sistema(lambda n, a, r="", **kw: roto(n, a)) == [])


def test_check_notas_viejas():
    seccion("Check de notas viejas (> N días pendientes)")

    ahora = datetime(2026, 7, 3, 12, 0)
    notas = EjecutorEspia(respuestas={"notas_listar": {"notas": [
        {"id": 1, "texto": "vieja de junio", "creada": "2026-06-01 10:00", "completada": False},
        {"id": 2, "texto": "reciente", "creada": "2026-07-02 09:00", "completada": False},
        {"id": 3, "texto": "fecha rota", "creada": "ayer", "completada": False},
    ]}})
    alertas = hb.check_notas_viejas(lambda n, a, r="", **kw: notas(n, a), ahora=ahora)
    check(
        "solo la nota vieja dispara el aviso (la reciente y la de fecha rota no)",
        len(alertas) == 1 and "vieja de junio" in alertas[0] and "reciente" not in alertas[0],
        f"{alertas}",
    )
    check("el aviso propone REVISAR, no completar/borrar",
          "revisarlas" in alertas[0] and "borrar" not in alertas[0], f"{alertas}")

    vacio = EjecutorEspia(respuestas={"notas_listar": {"notas": []}})
    check("sin notas → sin avisos",
          hb.check_notas_viejas(lambda n, a, r="", **kw: vacio(n, a), ahora=ahora) == [])


def test_check_obsidian(vault: Path):
    seccion("Check de relación notas pendientes ↔ vault (memoria D.2, solo lectura)")

    (vault / "Redes.md").write_text(
        "# Redes\n\nApuntes del modelo osi y las capas de redes.", encoding="utf-8"
    )
    ms.reindexar_obsidian()

    notas = EjecutorEspia(respuestas={"notas_listar": {"notas": [
        {"id": 1, "texto": "estudiar redes y el modelo osi", "creada": "2026-07-01 10:00"},
        {"id": 2, "texto": "comprar recetas de cocina", "creada": "2026-07-01 10:00"},
    ]}})
    hallazgos = hb.check_obsidian_relacionado(lambda n, a, r="", **kw: notas(n, a))
    check(
        "nota pendiente relacionada → hallazgo que cita la nota y el apunte",
        len(hallazgos) == 1 and "estudiar redes" in hallazgos[0] and "Redes.md" in hallazgos[0],
        f"{hallazgos}",
    )
    check("nota sin relación (cocina) → no genera hallazgo",
          not any("cocina" in h for h in hallazgos), f"{hallazgos}")


def test_ciclo_y_formato():
    seccion("Ciclo completo y formato del mensaje")

    datos = EjecutorEspia(respuestas={
        "monitor_sistema": {"cpu_porcentaje": 99.0, "ram_porcentaje": 40.0, "discos": []},
        "notas_listar": {"notas": []},
    })
    resultado = hb.ejecutar_ciclo(lambda n, a, r="", **kw: datos(n, a))
    check(
        "ciclo: junta hallazgos de todos los checks y cuenta propuestas",
        len(resultado["hallazgos"]) >= 1 and "propuestas_pendientes" in resultado,
        f"{resultado}",
    )

    texto = hb.formatear_resultado(resultado)
    check(
        "formato: mensaje con hallazgos y aviso de propuestas pendientes",
        texto is not None and "Revisión automática" in texto and "confirmación" in texto,
        f"{texto!r}",
    )

    check(
        "sin hallazgos ni propuestas → None (silencio, no ruido)",
        hb.formatear_resultado({"hallazgos": [], "propuestas_pendientes": 0}) is None,
    )


def test_scheduler_acelerado():
    seccion("Scheduler acelerado: segundos en vez de horas, y detener()")

    conteo = []
    hilo = hb.iniciar(
        lambda resultado: conteo.append(resultado),
        intervalo_segundos=1,
        ciclo=lambda: {"hallazgos": [], "propuestas_pendientes": 0},
    )
    time.sleep(3.2)
    n_al_detener = len(conteo)
    hb.detener()
    time.sleep(1.5)

    check("con intervalo de 1s dispara varias veces en ~3s",
          n_al_detener >= 2, f"disparos: {n_al_detener}")
    check("detener() frena el hilo (no hay disparos nuevos)",
          len(conteo) <= n_al_detener + 1 and not hilo.is_alive(),
          f"antes {n_al_detener}, después {len(conteo)}, vivo={hilo.is_alive()}")

    hb.ACTIVAR_HEARTBEAT = False
    try:
        check("ACTIVAR_HEARTBEAT=False → iniciar() no arranca nada",
              hb.iniciar(lambda r: None, intervalo_segundos=1) is None)
    finally:
        hb.ACTIVAR_HEARTBEAT = True


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{NEGRITA}{'═' * 60}")
    print("  ASCAM-B — Tests del heartbeat proactivo (Fase D)")
    print("  DB temporal + fakes + scheduler en segundos — nada real")
    print(f"{'═' * 60}{RESET}")

    db_real = hb.DB_PATH
    vault_real = ho.VAULT_PATH
    chroma_real = ms.CHROMA_PATH
    ms._embed_override = stub_embed

    with tempfile.TemporaryDirectory(prefix="ascam_hb_test_", ignore_cleanup_errors=True) as tmp:
        base = Path(tmp)
        (base / "vault").mkdir()
        hb.DB_PATH = base / "memoria_test.db"
        ho.VAULT_PATH = base / "vault"
        ms.CHROMA_PATH = base / "chroma"
        try:
            test_gate_seguridad()
            test_gate_contra_registro_real()
            test_resolucion_y_persistencia()
            test_check_sistema()
            test_check_notas_viejas()
            test_check_obsidian(base / "vault")
            test_ciclo_y_formato()
            test_scheduler_acelerado()
        finally:
            hb.DB_PATH = db_real
            ho.VAULT_PATH = vault_real
            ms.CHROMA_PATH = chroma_real
            ms._embed_override = None
            hb.detener()

    total = len(_resultados)
    passed = sum(1 for _, ok_, _ in _resultados if ok_)
    print(f"\n{'═' * 60}")
    print(f"  {NEGRITA}RESUMEN: {passed}/{total} checks{RESET}")
    if passed == total:
        print(f"  {VERDE}{NEGRITA}✔ TODO OK — heartbeat listo{RESET}")
    else:
        print(f"  {ROJO}{NEGRITA}✘ HAY FALLOS — revisar arriba{RESET}")
        for nombre, ok_, _ in _resultados:
            if not ok_:
                print(f"    ✘ {nombre}")
    print(f"{'═' * 60}\n")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
