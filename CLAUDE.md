# CLAUDE.md — Ascam

Asistente personal local: Python + Ollama (qwen3:14b) + pywebview/customtkinter,
100% offline salvo excepciones conscientes y documentadas. Corre en un ThinkPad
con Windows. Este documento es el ancla de invariantes del proyecto — léelo
antes de tocar cualquier pieza de seguridad o de hacer git push.

## Invariantes que NO se rompen bajo ninguna circunstancia

- **El sistema de seguridad C.3** (decorador `requiere_confirmacion` en
  `herramientas.py`, diálogo modal real) **y el gate de irreversibilidad de
  I.4** (`herramientas_tarea.py`, ver su docstring para el diseño completo)
  son las piezas más sensibles del proyecto. Cualquier bug encontrado ahí se
  **reporta pero NO se arregla** sin aprobación explícita del usuario primero.
  Lo mismo aplica al freno de emergencia de I.1 (`herramientas_cursor.py`,
  hooks `WH_MOUSE_LL`/`WH_KEYBOARD_LL`).
- **Fail-closed siempre**: si un archivo de config falta o está roto, si un
  canal de confirmación no está registrado, o si algo no se puede verificar,
  el efecto es "no ejecutar" — nunca "asumir que sí". Ver `config_cursor.json`,
  `config_pantalla.json`, `config_web.json`, `dominios_permitidos.json`,
  `archivos_permitidos.json` y `_pedir_confirmacion_real` en
  `herramientas_tarea.py` como referencia de este patrón.
- **Nunca push a origin sin auditoría de privacidad aprobada.** El repo es
  público; main sigue solo local. Nunca hubo push. No hacer push bajo ninguna
  circunstancia sin que el usuario revise el reporte de auditoría completo
  primero. El hook `pre-push` (`githooks/pre-push`, activado vía
  `git config core.hooksPath githooks`) bloquea automáticamente si
  `escaneo_privacidad.py` encuentra hallazgos — hoy los encuentra a propósito
  (ver "Identidad de git" abajo), así que el bloqueo actual es esperado, no un
  bug.
- **Identidad de git**: corregida a `gado-code` / `daritmorgado@gmail.com`
  desde el commit `81f82b3` (`feat(H.2)`) en adelante. Los commits anteriores,
  hasta `93c063f` (`feat(H.1)`) inclusive, siguen con un email corporativo
  distinto — 41 commits en total (el detalle exacto vive en `.mailmap`, no
  aquí, para no repetir el dato identificable en un archivo de texto plano).
  Esto se resuelve con `git-filter-repo` + `.mailmap` en una sesión aparte, con
  el usuario presente, después de que apruebe el reporte de auditoría. **No
  reescribir el historial sin esa aprobación explícita.**
- **Cada fix, su propio commit revertible.** Nunca un commit gigante con
  varios arreglos mezclados. Verificar en vivo antes de cerrar cualquier
  tarea — correr la suite, no solo asumir que el diff es correcto.

## Categorías de herramientas (campo `categoria` en `TOOL_REGISTRY`)

Definidas incrementalmente desde H.4 en `herramientas.py`, en orden creciente
de sensibilidad:

| Categoría | Significado | Gate |
|---|---|---|
| `SAFE_READONLY` (default, `destructiva=False`) | Local, solo lectura | Ninguno |
| `DESTRUCTIVE` (default, `destructiva=True`) | Modifica datos locales | C.3: diálogo + `confirmado=True` |
| `EXTERNAL_EXPOSURE` | Envía datos fuera de la máquina (o ve todo lo visible en pantalla, variante local) | Contención propia: toggle offline en config, límite de uso, log auditable — NO pasa por C.3 |
| `SYSTEM_ACTION` | Actúa sobre el SO (foco de ventana, reproductor) pero es reversible | Ninguno (fuera de alcance: cerrar ventanas/matar procesos sería `DESTRUCTIVE` si se agrega) |
| `CURSOR_CONTROL` | Mueve el mouse y teclea en CUALQUIER punto de la pantalla, dentro de CUALQUIER app con foco — la más sensible | Freno de emergencia continuo (I.1) siempre activo; pasos individuales irreversibles dentro de `navegador_ejecutar_tarea` (I.4) pasan por el mismo gate de C.3 |

`navegador_ejecutar_tarea` (I.4) es la ÚNICA herramienta de toda la Fase I
expuesta al modelo — orquesta I.1+I.2+I.3 por debajo, ocultas.

## Lecciones acumuladas (por qué el código es como es)

- **Notepad restaura la sesión real** al abrirlo — cualquier automatización
  que interactúe con Notepad puede encontrarse con pestañas/contenido de una
  sesión anterior del usuario, no una ventana en blanco. No asumir estado
  limpio.
- **Los procesos pueden compartir ventanas entre sí** (p. ej. varias pestañas
  o instancias de una app resuelven al mismo proceso/PID) — el control de
  ventanas y foco (H.6) tiene que verificar identidad real, no solo asumir
  1 proceso = 1 ventana.
- **Respetar los bloqueos del clasificador de auto-mode sin insistir.** Si
  algo queda bloqueado por una capa de seguridad del entorno, no se intenta
  bypasear ni reintentar variaciones para sortearlo — se reporta.
- **Nunca simular input físico propio** al probar las piezas de C.3/I.1/I.4 —
  los tests de esas piezas usan stubs/mocks que registran qué SE HABRÍA
  ejecutado (ver `test_c3.py` Parte 1.5, `test_heartbeat.py`), nunca inyectan
  clicks o teclas reales para "confirmar" nada. El único click real válido es
  el del usuario. La prueba de GUI que sí requiere un click humano real vive
  aparte en `test_c3_gui_manual.py`, fuera de la regresión automática.
- **Instrumentación de diagnóstico**: usar `flush=True` en los `print` o
  logging a archivo con buffer de línea. Si un proceso se corta a mitad
  (observado en la sesión de C.4, ver `regresion_uso.py`), sin esto se pierde
  el rastro de qué pasó justo antes del corte.

## Estado actual de fases

- **Fase H (H.1–H.7): completa.** Portapapeles, archivos con allowlist, diff,
  búsqueda web (EXTERNAL_EXPOSURE), OCR de pantalla, ventanas, música.
- **Fase I (I.1–I.4): completa.** Cursor + freno de emergencia, localización
  OCR con coordenadas, navegación de Brave con allowlist de dominios +
  verificación OCR, orquestador `navegador_ejecutar_tarea` con gate de
  irreversibilidad integrado a C.3. Verificado con qwen3:14b real (batería de
  12 mensajes, 11/12 sin hallazgos, 1 con limitación OCR conocida en la barra
  de direcciones; el gate de I.4 confirmado dos veces con click físico real).
- **Fase J: descartada** por decisión consciente (no por falta de tiempo).
- **Pendiente**: auditoría de privacidad + limpieza de bugs (este proceso,
  ver `run_all_tests.py` y `escaneo_privacidad.py`), luego merge a `main`,
  luego publicación — recién después de que el usuario apruebe el reporte
  completo de auditoría.

## Regresión y hooks

- `python run_all_tests.py` corre toda la regresión headless en un comando
  (descubre `test_*.py` automáticamente, excluye lo que no es regresión
  determinista — ver docstring del script para el porqué de cada exclusión).
- `python escaneo_privacidad.py` audita TODO el historial de git sin
  modificar nada; exit code distinto de cero si encuentra hallazgos.
- `githooks/pre-push` bloquea el push si el escaneo encuentra hallazgos.
- `githooks/post-commit` corre la regresión en background tras cada commit y
  registra el resultado en `regresion_post_commit.log` (gitignored) sin
  bloquear el commit.
- Instalados vía `git config core.hooksPath githooks` (ya configurado en este
  repo local).
