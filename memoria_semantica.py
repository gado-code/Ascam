"""memoria_semantica.py — Memoria de largo plazo con ChromaDB (Fase D).

Ascam solo recuerda los últimos 20 mensajes de la sesión activa. Esta capa
añade memoria semántica: indexa resúmenes de sesiones pasadas y el contenido
del vault de Obsidian, y recupera lo relevante antes de cada respuesta.

Arquitectura:
  - SQLite (memoria.db) sigue siendo la fuente de verdad del historial.
    ChromaDB es solo un ÍNDICE de búsqueda adicional en ./chroma_db.
  - Dos colecciones separadas para poder etiquetar el origen de cada
    resultado: "sesiones_chat" y "vault_obsidian".
  - Embeddings 100% locales vía Ollama (nomic-embed-text, 274 MB, corre
    en CPU en <1s por consulta). Nada sale de la máquina: la telemetría
    de ChromaDB se desactiva explícitamente al crear el cliente.

Este módulo NO importa asistente.py (evita import circular): asistente le
pasa los datos (mensajes de la sesión) y este módulo no toca la GUI ni
memoria.db. Tampoco modifica las herramientas de D.1: reutiliza el iterador
interno de herramientas_obsidian para leer el vault.

Todo es tolerante a fallos: si ChromaDB u Ollama fallan, las funciones
devuelven None/dict con "error" — la app sigue funcionando sin memoria
semántica, nunca se cae por esta capa.
"""

import time
from datetime import datetime
from pathlib import Path

import ollama

import herramientas_obsidian as _ho

# ── Configuración ──────────────────────────────────────────────────────────────

# Carpeta del índice persistente. Variable de módulo (no argumento de las
# funciones) por la misma razón que VAULT_PATH en D.1: los tests la
# sobrescriben con una carpeta temporal; el modelo nunca puede redirigirla.
CHROMA_PATH = Path(__file__).resolve().parent / "chroma_db"

MODELO_EMBEDDINGS = "nomic-embed-text"

# El embedder es diminuto (274 MB); mantenerlo cargado junto a qwen3:14b no
# compite por RAM de forma relevante y evita pagar su carga en cada turno.
KEEP_ALIVE_EMBEDDINGS = "30m"

COLECCION_SESIONES = "sesiones_chat"
COLECCION_OBSIDIAN = "vault_obsidian"

# Umbral de DISTANCIA coseno (1 - similitud): solo se inyectan resultados con
# distancia <= umbral. Calibrado contra el vault real con nomic-embed-text,
# prefijos de tarea y el título dentro del texto embebido: los aciertos
# directos quedaron en 0.20-0.30 y las consultas sin relación ("receta de
# carbonara", "cuánta RAM uso") en 0.41+. 0.38 excluye todo el ruido
# observado con margen; ante la duda es preferible no inyectar nada (el
# turno funciona igual) que arrastrar contexto irrelevante.
UMBRAL_DISTANCIA = 0.38

# Resultados máximos por colección en cada búsqueda (3+3 → como mucho 6
# fragmentos cortos inyectados; el presupuesto de contexto es num_ctx=8192).
N_RESULTADOS = 3

# nomic-embed-text está entrenado con prefijos de tarea: documentos y
# consultas se embeben distinto. Sin ellos la calidad de recuperación cae.
_PREFIJO_DOC = "search_document: "
_PREFIJO_QUERY = "search_query: "

# Fragmentación de notas largas: nomic-embed trunca entradas largas (su
# contexto por defecto en Ollama es 2048 tokens) y un embedding de una nota
# enorme diluye los temas. ~1200 caracteres ≈ 300 tokens por fragmento.
_MAX_CHARS_FRAGMENTO = 1200

# Criterio para NO indexar sesiones triviales (vacías o de 1-2 mensajes):
# resumir "hola / ¡hola!" solo mete ruido en las búsquedas.
_MIN_MENSAJES = 3
_MIN_CHARS_USUARIO = 30

MODELO_RESUMEN = "qwen3:14b"

_PROMPT_RESUMEN = (
    "Resume la siguiente conversación entre un usuario y su asistente "
    "personal en 3-5 líneas de texto plano en español. Incluye: qué "
    "preguntó o pidió el usuario, qué se respondió o decidió, y cualquier "
    "dato personal o preferencia que el usuario haya mencionado. Si se "
    "ejecutaron acciones (borrar, organizar, programar), menciona SOLO qué "
    "se decidió hacer, sin detalles técnicos. No agregues opiniones ni "
    "encabezados; solo el resumen.\n\nConversación:\n{transcripcion}"
)

# Inyección para tests: si se asigna una función aquí, _embed la usa en vez
# de llamar a Ollama (permite tests 100% offline del resto de la tubería).
_embed_override = None


# ── Embeddings ─────────────────────────────────────────────────────────────────

def _embed(textos: list[str], *, es_consulta: bool = False) -> list[list[float]]:
    """Embeddings locales vía Ollama, con el prefijo de tarea correcto."""
    prefijo = _PREFIJO_QUERY if es_consulta else _PREFIJO_DOC
    con_prefijo = [prefijo + t for t in textos]
    if _embed_override is not None:
        return _embed_override(con_prefijo)
    respuesta = ollama.embed(
        model=MODELO_EMBEDDINGS,
        input=con_prefijo,
        keep_alive=KEEP_ALIVE_EMBEDDINGS,
    )
    return list(respuesta.embeddings)


# ── Cliente ChromaDB (perezoso, un singleton por ruta) ─────────────────────────

_cliente = None
_cliente_ruta = None


def _obtener_cliente():
    """Cliente persistente de ChromaDB con telemetría DESACTIVADA (100% local).

    Se recrea si CHROMA_PATH cambió (los tests la apuntan a una carpeta
    temporal); import perezoso para que la app arranque aunque chromadb no
    esté instalado — el error aparece como resultado, no como crash.
    """
    global _cliente, _cliente_ruta
    ruta = Path(CHROMA_PATH)
    if _cliente is not None and _cliente_ruta == ruta:
        return _cliente

    import chromadb
    from chromadb.config import Settings

    _cliente = chromadb.PersistentClient(
        path=str(ruta),
        settings=Settings(anonymized_telemetry=False),
    )
    _cliente_ruta = ruta
    return _cliente


def _coleccion(nombre: str):
    return _obtener_cliente().get_or_create_collection(
        name=nombre,
        metadata={"hnsw:space": "cosine"},
    )


# ── Pieza 1: indexación de sesiones de chat ────────────────────────────────────

def sesion_indexable(mensajes: list[tuple[str, str]]) -> bool:
    """True si la sesión tiene sustancia suficiente para indexarse.

    `mensajes` es [(rol, contenido), ...] como sale de memoria.db.
    Una sesión vacía o de 1-2 mensajes triviales no aporta nada y mete
    ruido en las búsquedas posteriores.
    """
    if len(mensajes) < _MIN_MENSAJES:
        return False
    texto_usuario = " ".join(c for r, c in mensajes if r == "user")
    return len(texto_usuario.strip()) >= _MIN_CHARS_USUARIO


def generar_resumen_sesion(
    mensajes: list[tuple[str, str]],
    *,
    modelo: str = MODELO_RESUMEN,
    llamar_modelo=None,
) -> str | None:
    """Resumen corto de la conversación vía el LLM local.

    think=False: resumir no es una decisión con herramientas, es síntesis —
    mismo criterio que la llamada de síntesis del turno (medido en la fase
    de optimización). `llamar_modelo` es inyectable para tests.
    """
    lineas = [
        f"{'Usuario' if rol == 'user' else 'Asistente'}: {contenido}"
        for rol, contenido in mensajes
        if rol in ("user", "assistant") and contenido.strip()
    ]
    if not lineas:
        return None
    transcripcion = "\n".join(lineas)
    # Una sesión larguísima no cabe ni hace falta completa: el resumen se
    # queda con el inicio y el final, que es donde viven petición y cierre.
    if len(transcripcion) > 12000:
        transcripcion = transcripcion[:6000] + "\n[...]\n" + transcripcion[-6000:]

    prompt = _PROMPT_RESUMEN.format(transcripcion=transcripcion)

    if llamar_modelo is not None:
        return llamar_modelo(prompt)

    respuesta = ollama.chat(
        model=modelo,
        messages=[{"role": "user", "content": prompt}],
        think=False,
        keep_alive="30m",
        options={"num_ctx": 8192},
    )
    texto = (respuesta.message.content or "").strip()
    return texto or None


def necesita_indexar(sesion_id: int, n_mensajes_actual: int) -> bool:
    """True si la sesión no está indexada o creció desde la última vez."""
    try:
        res = _coleccion(COLECCION_SESIONES).get(ids=[f"sesion_{sesion_id}"])
        if not res["ids"]:
            return True
        meta = res["metadatas"][0] or {}
        return int(meta.get("n_mensajes", -1)) != n_mensajes_actual
    except Exception:
        # Ante la duda (índice corrupto, chroma caído) mejor reintentar
        # la indexación que perder la sesión del índice.
        return True


def indexar_resumen_sesion(
    sesion_id: int,
    resumen: str,
    *,
    nombre: str = "",
    fecha: str = "",
    n_mensajes: int = 0,
) -> dict:
    """Guarda (upsert) el resumen de una sesión en su colección."""
    try:
        vector = _embed([resumen])[0]
        _coleccion(COLECCION_SESIONES).upsert(
            ids=[f"sesion_{sesion_id}"],
            embeddings=[vector],
            documents=[resumen],
            metadatas=[{
                "sesion_id": sesion_id,
                "nombre": nombre,
                "fecha": fecha,
                "n_mensajes": n_mensajes,
                "indexada": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }],
        )
        return {"ok": True, "sesion_id": sesion_id}
    except Exception as e:
        return {"error": f"No se pudo indexar la sesión {sesion_id}: {e}"}


def resumir_e_indexar_sesion(
    sesion_id: int,
    mensajes: list[tuple[str, str]],
    *,
    nombre: str = "",
    fecha: str = "",
    modelo: str = MODELO_RESUMEN,
    llamar_modelo=None,
) -> dict:
    """Flujo completo: criterio de ruido → resumen LLM → upsert en Chroma."""
    if not sesion_indexable(mensajes):
        return {"indexada": False, "motivo": "sesión vacía o trivial"}
    if not necesita_indexar(sesion_id, len(mensajes)):
        return {"indexada": False, "motivo": "ya está al día en el índice"}

    try:
        resumen = generar_resumen_sesion(
            mensajes, modelo=modelo, llamar_modelo=llamar_modelo
        )
    except Exception as e:
        return {"error": f"No se pudo resumir la sesión {sesion_id}: {e}"}
    if not resumen:
        return {"indexada": False, "motivo": "el modelo no devolvió resumen"}

    resultado = indexar_resumen_sesion(
        sesion_id, resumen,
        nombre=nombre, fecha=fecha, n_mensajes=len(mensajes),
    )
    if "error" in resultado:
        return resultado
    return {"indexada": True, "sesion_id": sesion_id, "resumen": resumen}


def eliminar_sesion_indexada(sesion_id: int) -> None:
    """Saca una sesión del índice (cuando se borra en la app). Best-effort."""
    try:
        _coleccion(COLECCION_SESIONES).delete(ids=[f"sesion_{sesion_id}"])
    except Exception:
        pass


# ── Pieza 2: indexación del vault de Obsidian ──────────────────────────────────

def _fragmentar(contenido: str) -> list[str]:
    """Parte una nota en fragmentos de ~_MAX_CHARS_FRAGMENTO por párrafos.

    Un embedding por nota entera diluye los temas y nomic-embed trunca
    entradas largas; fragmentar por párrafos mantiene cada vector enfocado.
    """
    parrafos = [p.strip() for p in contenido.split("\n\n") if p.strip()]
    fragmentos, actual = [], ""
    for p in parrafos:
        if actual and len(actual) + len(p) + 2 > _MAX_CHARS_FRAGMENTO:
            fragmentos.append(actual)
            actual = p
        else:
            actual = f"{actual}\n\n{p}" if actual else p
        # Un párrafo solo ya puede exceder el máximo: se parte en seco.
        while len(actual) > _MAX_CHARS_FRAGMENTO:
            fragmentos.append(actual[:_MAX_CHARS_FRAGMENTO])
            actual = actual[_MAX_CHARS_FRAGMENTO:]
    if actual.strip():
        fragmentos.append(actual)
    return fragmentos


def _estado_vault() -> dict[str, float]:
    """{ruta relativa: mtime} de todas las notas del vault actual."""
    vault = _ho._vault()
    if vault is None:
        return {}
    # Se usa el iterador interno de D.1 (no obsidian_listar_notas) porque el
    # tool público recorta a 200 notas para proteger el contexto del LLM —
    # un límite correcto para el chat pero no para reconstruir el índice.
    # mtime como ENTERO (segundos): los floats pierden precisión al viajar
    # por la metadata de Chroma; los enteros llegan exactos.
    return {
        relativa.as_posix(): int(ruta.stat().st_mtime)
        for ruta, relativa in _ho._iterar_notas(vault)
    }


def reindexar_obsidian() -> dict:
    """Reconstruye DESDE CERO la colección del vault de Obsidian.

    Pensada para llamarse manualmente cuando el usuario editó notas fuera
    de Ascam (directamente en la app de Obsidian) y el índice quedó viejo:
        python memoria_semantica.py --reindexar-obsidian
    También la usa el arranque de la app cuando detecta cambios (mtimes).
    """
    inicio = time.perf_counter()
    vault = _ho._vault()
    if vault is None:
        return {"error": f"No se encontró el vault de Obsidian en: {_ho.VAULT_PATH}"}

    try:
        cliente = _obtener_cliente()
        # Rebuild total: borrar la colección elimina también las notas que ya
        # no existen en el vault (renombradas/borradas fuera de Ascam).
        try:
            cliente.delete_collection(COLECCION_OBSIDIAN)
        except Exception:
            pass  # no existía aún
        coleccion = _coleccion(COLECCION_OBSIDIAN)

        ids, docs, metas = [], [], []
        n_notas = 0
        for ruta, relativa in _ho._iterar_notas(vault):
            try:
                contenido = _ho._leer_texto(ruta)
            except OSError:
                continue
            if not contenido.strip():
                continue
            n_notas += 1
            fragmentos = _fragmentar(contenido)
            mtime = int(ruta.stat().st_mtime)  # entero: ver _estado_vault
            for i, frag in enumerate(fragmentos):
                ids.append(f"{relativa.as_posix()}::{i}")
                # El título va DENTRO del texto embebido: en notas cortas el
                # cuerpo casi no tiene señal (un wikilink, una fecha) y el
                # título es lo que lleva el tema. Medido con el vault real:
                # sin título las distancias de consultas relevantes e
                # irrelevantes se solapaban (0.435 vs 0.418); con él se separan.
                docs.append(f"{ruta.stem}\n{frag}")
                metas.append({
                    "nombre": ruta.stem,
                    "ruta": relativa.as_posix(),
                    "fragmento": i,
                    "total_fragmentos": len(fragmentos),
                    "mtime": mtime,
                })

        if docs:
            # Un solo ollama.embed por lote: mucho más rápido que uno por doc.
            coleccion.add(ids=ids, embeddings=_embed(docs), documents=docs, metadatas=metas)

        return {
            "ok": True,
            "notas": n_notas,
            "fragmentos": len(docs),
            "segundos": round(time.perf_counter() - inicio, 2),
        }
    except Exception as e:
        return {"error": f"No se pudo reindexar el vault: {e}"}


def obsidian_desactualizado() -> bool:
    """True si el vault cambió respecto a lo indexado (mtimes o notas).

    Comparación barata (solo stat de archivos + metadatos de Chroma) para
    que el arranque de la app decida si vale la pena reindexar.
    """
    try:
        actual = _estado_vault()
        res = _coleccion(COLECCION_OBSIDIAN).get(include=["metadatas"])
        indexado: dict[str, float] = {}
        for meta in res["metadatas"] or []:
            if meta:
                indexado[meta["ruta"]] = max(
                    indexado.get(meta["ruta"], 0), float(meta.get("mtime", 0))
                )
        # Notas nuevas, borradas o renombradas → el conjunto de rutas difiere.
        if set(actual) != set(indexado):
            return True
        # Notas editadas → mtime distinto. Con TOLERANCIA (no igualdad exacta
        # de floats): el mtime pierde precisión sub-segundo en el viaje por
        # la metadata de Chroma y una edición real lo mueve minutos u horas.
        return any(abs(actual[r] - indexado[r]) > 2.0 for r in actual)
    except Exception:
        return True


# ── Pieza 3: búsqueda antes de cada respuesta ──────────────────────────────────

def _consultar(coleccion_nombre: str, vector: list[float], umbral: float) -> list[dict]:
    coleccion = _coleccion(coleccion_nombre)
    if coleccion.count() == 0:
        return []
    res = coleccion.query(
        query_embeddings=[vector],
        n_results=min(N_RESULTADOS, coleccion.count()),
        include=["documents", "metadatas", "distances"],
    )
    resultados = []
    for doc, meta, dist in zip(
        res["documents"][0], res["metadatas"][0], res["distances"][0]
    ):
        if dist <= umbral:
            resultados.append({"documento": doc, "meta": meta or {}, "distancia": dist})
    return resultados


def buscar_contexto(texto: str, *, umbral: float = None) -> tuple[str | None, dict]:
    """Busca en ambas colecciones y arma el bloque de contexto para el modelo.

    Devuelve (contexto, detalles):
      - contexto: string etiquetado por fuente listo para inyectar como
        mensaje de sistema, o None si nada supera el umbral de relevancia
        (no se fuerza contexto irrelevante).
      - detalles: tiempos y conteos para medir el costo por turno, o
        {"error": ...} si la capa falló (la app sigue sin memoria).
    """
    if umbral is None:
        umbral = UMBRAL_DISTANCIA
    detalles = {}
    try:
        t0 = time.perf_counter()
        vector = _embed([texto], es_consulta=True)[0]
        detalles["t_embedding"] = round(time.perf_counter() - t0, 3)

        t1 = time.perf_counter()
        try:
            sesiones = _consultar(COLECCION_SESIONES, vector, umbral)
            notas = _consultar(COLECCION_OBSIDIAN, vector, umbral)
        except Exception:
            # ChromaDB en Windows puede fallar de forma TRANSITORIA justo
            # después de un delete_collection + recreate (reindexar) con
            # "Error creating hnsw segment reader: Nothing found on disk"
            # — observado una única vez bajo contención de disco (regresión
            # corriendo en background tras un git commit). Un reintento con
            # delay corto lo absorbe; si falla de nuevo, es un error real y
            # se degrada con gracia como siempre (el turno sigue sin memoria).
            time.sleep(0.3)
            sesiones = _consultar(COLECCION_SESIONES, vector, umbral)
            notas = _consultar(COLECCION_OBSIDIAN, vector, umbral)
        detalles["t_chroma"] = round(time.perf_counter() - t1, 3)
        detalles["t_total"] = round(time.perf_counter() - t0, 3)
        detalles["n_sesiones"] = len(sesiones)
        detalles["n_obsidian"] = len(notas)
    except Exception as e:
        return None, {"error": str(e)}

    if not sesiones and not notas:
        return None, detalles

    partes = [
        "Información recuperada de tu memoria de largo plazo. Puede ser "
        "relevante o no para el mensaje actual: úsala solo si viene al caso "
        "y no la menciones si no aplica."
    ]
    if sesiones:
        lineas = [
            f"- [{r['meta'].get('fecha', 'sin fecha')} — "
            f"{r['meta'].get('nombre', 'sesión')}] {r['documento']}"
            for r in sesiones
        ]
        partes.append("Contexto de conversaciones pasadas:\n" + "\n".join(lineas))
    if notas:
        lineas = [
            f"- [Nota de Obsidian: {r['meta'].get('ruta', '?')}] {r['documento']}"
            for r in notas
        ]
        partes.append("Contexto de tu vault de Obsidian:\n" + "\n".join(lineas))

    return "\n\n".join(partes), detalles


# ── Entrada manual por consola ─────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    import json as _json
    import sys as _sys

    if _sys.stdout.encoding and _sys.stdout.encoding.lower().replace("-", "") != "utf8":
        _sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Memoria semántica de Ascam")
    parser.add_argument("--reindexar-obsidian", action="store_true",
                        help="Reconstruye el índice del vault de Obsidian")
    parser.add_argument("--buscar", metavar="TEXTO",
                        help="Prueba una búsqueda contra ambas colecciones")
    args = parser.parse_args()

    if args.reindexar_obsidian:
        print(_json.dumps(reindexar_obsidian(), ensure_ascii=False, indent=2))
    elif args.buscar:
        contexto, detalles = buscar_contexto(args.buscar)
        print(_json.dumps(detalles, ensure_ascii=False, indent=2))
        print("\n" + (contexto or "(sin resultados por encima del umbral)"))
    else:
        parser.print_help()
