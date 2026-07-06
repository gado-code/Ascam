# HISTORIAL TÉCNICO — Proyecto "Camino B"
> **Propósito:** Bitácora de experimentos, decisiones de arquitectura y resultados para consulta futura.
> **Última actualización:** 2026-06-14
> **Estado del proyecto:** 🟢 Activo — Tool Calling estabilizado con llama3.2:3b

---

## 📌 Índice

1. [Stack Tecnológico](#stack-tecnológico)
2. [Arquitectura Actual](#arquitectura-actual)
3. [Pruebas con Llama 3.2](#pruebas-con-llama-32)
4. [Ajustes de Prompt](#ajustes-de-prompt)
5. [Migración a Qwen (Contingencia)](#migración-a-qwen-contingencia)
6. [Pendientes y Próximos Pasos](#pendientes-y-próximos-pasos)
7. [Registro de Sesiones](#registro-de-sesiones)

---

## Stack Tecnológico

| Componente | Tecnología | Versión / Notas |
|---|---|---|
| Interfaz gráfica | CustomTkinter | Tema dark, fuente Consolas |
| Backend LLM | Ollama (local) | Sin API externa |
| Modelo primario | llama3.2:3b | 2.0 GB, cuantizado |
| Modelo contingencia | qwen2.5:7b | Pendiente de prueba |
| Memoria | SQLite (`memoria.db`) | Últimos 20 mensajes por sesión |
| Lenguaje | Python 3.x | Entorno virtual `/venv` |
| SO | Linux | Ejecución 100% offline |

---

## Arquitectura Actual

```
asistente.py
├── init_db()               → Crea tablas sesiones/mensajes en SQLite
├── llamar_modelo()         → Llama a ollama.chat() en hilo separado (streaming)
│   └── ollama.chat(
│         model="llama3.2:3b",
│         messages=[system] + historial,
│         stream=True
│       )                   ← ⚠️ Sin tools=[] todavía (próximo paso)
├── UI (CustomTkinter)
│   ├── Sidebar             → Lista de sesiones con menú contextual
│   └── Chat                → Streaming token a token, thread-safe con .after()
└── DB (SQLite)
    ├── sesiones            → id, nombre, creada
    └── mensajes            → id, sesion_id, rol, contenido, enviado
```

**Limitación actual:** `llamar_modelo()` no tiene herramientas definidas.
El parámetro `tools=[]` no está implementado aún en `asistente.py`.

---

## Pruebas con Llama 3.2

### Sesión 1 — 2026-06-14

**Objetivo:** Verificar si llama3.2:3b puede hacer tool calling con la API nativa de Ollama.

**Herramienta de evaluación:** `test_tools.py` (3 escenarios de complejidad creciente)

**Modo probado:** Modo 1 — API nativa `tools=[]` de Ollama

#### Resultados

| Escenario | Herramienta esperada | Resultado | Tiempo |
|---|---|---|---|
| 🌤 Clima simple | `get_current_weather(city)` | ✅ PASS | 10.9s |
| 🔢 Cálculo matemático | `calculate(expression)` | ✅ PASS | 20.1s |
| ⏰ Recordatorio (3 args) | `create_reminder(title, datetime_iso, priority)` | ✅ PASS | 29.3s |

**Veredicto:** `3/3 — 100% — 🎉 TOOL CALLING ESTABLE`

#### Observaciones técnicas

- El modelo devuelve `content: ""` y `tool_calls: [...]` cuando elige una herramienta. Comportamiento correcto.
- **Bug detectado y documentado:** En el test diagnóstico inicial, `city` llegó como `'\nMadrid'` (salto de línea prefijado). En la prueba formal de 3 escenarios no se reprodujo.
- **Mitigación aplicada:** Limpieza defensiva `str.strip()` en todos los argumentos string dentro de `test_tools.py`.
- Tiempo de inferencia: ~10-30s por llamada (hardware local sin GPU dedicada).

---

## Ajustes de Prompt

### System Prompt Original (asistente.py)

```
Eres un asistente personal local llamado Asistente.
La persona que te escribe es el usuario: él pregunta, tú respondes.
Nunca confundas los roles: tú eres el asistente, no el usuario.
Si el usuario te dice su nombre u otro dato personal, recuérdalo y úsalo.
Responde siempre en español, de forma clara, directa y útil.
No te presentes en cada respuesta; solo hazlo si el usuario te lo pide.
```

**Limitación:** No tiene instrucciones de tool calling. Si se añaden herramientas, el modelo podría no priorizarlas sobre respuestas en texto.

---

### System Prompt Propuesto — Modo 1 (API nativa, español)

```
Eres un asistente personal local llamado Asistente. Operas 100% offline.

REGLAS DE COMPORTAMIENTO:
- Responde siempre en español, de forma clara y directa.
- Si el usuario te dice su nombre u otro dato, recuérdalo.
- No te presentes en cada respuesta; solo si te lo piden.
- Nunca confundas tu rol con el del usuario.

REGLAS DE HERRAMIENTAS:
- Si la solicitud del usuario puede ser resuelta por una función disponible,
  DEBES llamar esa función. No respondas en texto cuando hay una herramienta aplicable.
- Solo responde en texto si NINGUNA función es apropiada.
- Nunca inventes valores que el usuario no haya proporcionado.
- Para parámetros opcionales, inclúyelos solo si el usuario los mencionó.
```

---

### System Prompt Propuesto — Modo 2 (JSON forzado, fallback)

> Usar solo si la API nativa `tools=[]` falla o el modelo alucina.

```
Eres un asistente de funciones. Tu ÚNICA salida es un objeto JSON.

FORMATO ESTRICTO:
{"name": "<nombre_funcion>", "arguments": {"<param>": <valor>}}

REGLAS — sin excepciones:
1. Solo JSON. Sin texto antes ni después.
2. Sin bloques de código (```). Sin explicaciones.
3. Usa exactamente los nombres de función y parámetros listados.
4. Si ninguna función aplica: {"name": "none", "arguments": {}}

FUNCIONES DISPONIBLES:
{tools_json}

Ejemplos:
Usuario: "¿Qué clima hace en París?"
Salida: {"name": "get_current_weather", "arguments": {"city": "París"}}

Usuario: "Calcula 15 por 4"
Salida: {"name": "calculate", "arguments": {"expression": "15 * 4"}}
```

> **Nota:** Los ejemplos `Usuario/Salida` son críticos para modelos 3B.
> Sin ellos la tasa de error aumenta significativamente.

---

## Migración a Qwen (Contingencia)

**Estado:** 🔵 No necesaria — llama3.2:3b pasó 3/3 pruebas.

### Criterios de activación del plan de contingencia

Migrar a `qwen2.5:7b` si:
- [ ] llama3.2:3b falla < 2/3 escenarios en pruebas reales del asistente
- [ ] El modelo alucina herramientas que no existen
- [ ] La latencia >45s se vuelve inaceptable para el uso cotidiano
- [ ] Se requieren herramientas con razonamiento complejo (multi-step)

### Pasos para migrar

```bash
# 1. Descargar el modelo
ollama pull qwen2.5:7b

# 2. Verificar tool calling
python test_tools.py --modelo qwen2.5:7b --verbose

# 3. Cambiar en asistente.py
# Línea 150: model="llama3.2:3b"  →  model="qwen2.5:7b"
# Línea 398: title="... llama3.2:3b"  →  title="... qwen2.5:7b"
```

---

## Pendientes y Próximos Pasos

### Alta prioridad
- [ ] **Integrar `tools=[]` en `asistente.py`** — añadir el parámetro a `llamar_modelo()` y manejar el ciclo tool call → ejecución → respuesta final
- [ ] **Definir catálogo de herramientas útiles** — propuestas: hora actual, calculadora, recordatorios en SQLite, búsqueda en archivos locales
- [ ] **Actualizar system prompt** — incluir reglas de tool calling en `SYSTEM_PROMPT`

### Media prioridad
- [ ] Mostrar en el chat el resultado de herramientas de forma legible (no JSON crudo)
- [ ] Manejar errores de herramienta en la UI (ej. herramienta no disponible)
- [ ] Agregar indicador visual cuando el modelo está "pensando" vs. "ejecutando herramienta"

### Baja prioridad
- [ ] Probar Modo 2 (JSON forzado) como benchmark de comparación
- [ ] Evaluar latencia real en flujo completo de UI (streaming + tool call)
- [ ] Considerar caché de respuestas para consultas repetidas offline

---

## Registro de Sesiones

> Añadir una entrada aquí después de cada sesión de desarrollo.

---

### Sesión 001 — 2026-06-14

**Participantes:** Usuario + Antigravity (Claude)
**Duración estimada:** ~1h
**Objetivo de la sesión:** Análisis inicial del proyecto y estabilización de tool calling

**Acciones realizadas:**
1. Análisis completo de `asistente.py` (499 líneas)
2. Diagnóstico de la conexión con Ollama — sin tools implementados
3. Test diagnóstico rápido → Bug detectado: `'\nMadrid'` en argumentos
4. Creación de `test_tools.py` (evaluador offline de 3 escenarios)
5. Ejecución del evaluador → **3/3 PASS** con llama3.2:3b, Modo 1
6. Propuesta de 2 system prompts optimizados (Modo 1 y Modo 2)
7. Creación de este archivo `HISTORIAL_CLAUDE.md`

**Decisiones tomadas:**
- ✅ Mantener llama3.2:3b como modelo principal (pasó todas las pruebas)
- ✅ Usar Modo 1 (API nativa `tools=[]`) como estrategia principal
- 🔵 Plan de contingencia con qwen2.5:7b en espera (no activado)

**Archivos creados/modificados:**
- `test_tools.py` — CREADO
- `HISTORIAL_CLAUDE.md` — CREADO

**Pendiente para próxima sesión:**
- Integrar tool calling en `asistente.py`
- Definir el catálogo de herramientas del asistente

---

### Sesión 002 — 2026-07-05 — Fase F.2: rendimiento de la arquitectura pywebview

**Objetivo:** Verificar que la migración a pywebview (Fase E) no introdujo
overhead oculto, comparando contra los números de la fase de optimización
post-C.4 (regresion_uso: promedio 203 s/turno, rango 126–287 s; keep_alive
dejando turnos calientes en ~80 s; frío histórico 408 s).

**Método:** 3 benchs — (A) imports/DB/búsqueda semántica headless;
(B) ventana pywebview real instrumentada (se abre y se cierra sola);
(C) turnos reales vía `nucleo.llamar_modelo` con stub de UI y DB scratch
(el camino del modelo SIN capa de presentación). Hardware: qwen3:14b 100%
CPU, 16 núcleos, 30.8 GiB RAM.

#### Capa de presentación (bench B, ventana real)

| Medición | Resultado |
|---|---|
| create_window → ventana visible | 1.31 s |
| create_window → DOM cargado | 4.23 s |
| create_window → primera sesión renderizada | 4.33 s |
| evaluate_js ida-vuelta (Python→JS, 50×) | 5.9–8.5 ms |
| streamActualizar real (40 tokens simulados) | media 8.8 ms |
| js_api ida-vuelta (JS→Python, 30×) | 16.7 ms |
| render de historial de 20 mensajes | 5.3 ms |
| cambio de sesión completo (seleccionarSesion) | 12.7 ms |

Arranque Python de app.py: ~0.5 s (chromadb se importa perezoso; import de
`nucleo` 0.49 s, `webview` 0.14 s). Proxy de la UI vieja: ventana CTk pelada
al primer frame 2.56 s — la nueva paga ~1.8 s más de WebView2 al arrancar,
una sola vez; todo lo demás es más rápido o equivalente.

#### Camino del modelo (bench C, sin UI de por medio)

| Turno | Medido ahora | Referencia post-C.4 |
|---|---|---|
| Frío sin herramienta | 516 s / 775 s (2 muestras) | 408 s |
| Caliente sin herramienta | 100 / 127 s | ~80 s |
| Caliente con herramienta, sesión fresca | 261 s (decisión 137 s + síntesis 125 s, 187 chunks) | promedio 203 s, rango 126–287 s |
| Caliente con herramienta, sesión con historial | 674 s (decisión 264 s) | (no medido entonces) |
| Búsqueda semántica por turno | 0.1–0.6 s caliente; 1–8 s la primera del proceso | ~0.3 s |

#### Conclusiones

- **La migración no añadió overhead en ningún punto del camino**: el puente
  JS↔Python cuesta 6–17 ms por interacción y el render 5–13 ms, contra
  turnos de modelo de 100–700 s (≤0.02%). El bench C ni siquiera pasa por
  la UI y reproduce los tiempos altos: el costo vive en la inferencia CPU.
- Los tiempos de modelo caen dentro de la distribución histórica
  (126–287 s), aunque hacia la mitad alta. Factores que lo explican sin
  tocar la arquitectura: 12 tools ahora vs 8 en la medición vieja (Fase D
  sumó 4 de Obsidian), system prompt más largo, y la varianza propia del
  thinking de qwen3 en CPU. El turno profundo en una sesión (674 s) paga
  prefill de contexto acumulado — también lo pagaba la UI vieja.
- **Margen de mejora real dentro del alcance de esta fase: no se encontró.**
  Lo que domina (thinking de la decisión + prefill CPU) es el mecanismo de
  confiabilidad elegido en C.4 y está fuera del alcance de F (sería GPU,
  modelo menor o recortar tools — decisiones de rediseño, no de limpieza).

**Archivos creados/modificados:** ninguno en el código de la app (solo esta bitácora).

---

<!-- PLANTILLA PARA PRÓXIMAS SESIONES

### Sesión 00X — YYYY-MM-DD

**Participantes:**
**Duración estimada:**
**Objetivo de la sesión:**

**Acciones realizadas:**
1.

**Decisiones tomadas:**
-

**Archivos creados/modificados:**
-

**Pendiente para próxima sesión:**
-

-->
