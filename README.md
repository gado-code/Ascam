# Ascam

Ascam es un asistente personal que corre enteramente en tu computadora: modelo de lenguaje local vía [Ollama](https://ollama.com/), memoria que persiste entre conversaciones, y un conjunto de herramientas que le dan acceso controlado a tu sistema — archivos, portapapeles, tus notas de Obsidian, la pantalla, el cursor, el navegador. Cada acción que modifica o toca algo real pasa por una confirmación explícita antes de ejecutarse; nada se asume.

Empezó como un chat simple con memoria en SQLite y fue creciendo herramienta por herramienta hasta lo que es ahora: 39 herramientas registradas, de las cuales el modelo puede invocar 32 directamente. Es 100% offline salvo una excepción consciente — la búsqueda web, que sale a DuckDuckGo solo cuando se la pedís explícitamente, queda registrada en un log local, y tiene un límite de usos por hora.

## Qué puede hacer

Lee y busca en tus notas de Obsidian, las edita, mueve o borra (reparando los wikilinks rotos que eso deja). Lee archivos y carpetas dentro de una allowlist que vos definís. Guarda y busca en tu historial de portapapeles. Lee la pantalla con OCR nativo de Windows y ubica texto por coordenadas. Controla qué se reproduce en Spotify/VLC/lo que sea vía los controles multimedia de Windows. Navega la web con Brave en una ventana aislada (perfil invitado) dentro de una allowlist de dominios, y puede ejecutar tareas de varios pasos (navegar, hacer click, escribir, scrollear) describiendo qué buscar en la pantalla en vez de coordenadas fijas.

Las acciones que modifican o borran algo (una nota, un archivo, una tarea programada) muestran un diálogo con la descripción exacta de lo que va a pasar y esperan tu confirmación real — nunca se ejecutan porque el modelo "decidió" que correspondía. Un clic en un botón de confirmación es la única forma válida de aprobar algo destructivo.

## Instalar

Necesitás Windows — varias herramientas dependen de APIs nativas (OCR, control de cursor, medios) que no tienen equivalente portable — y Python 3.10 o más nuevo.

```bash
git clone https://github.com/gado-code/ASCAM-B.git
cd ASCAM-B
pip install -r requirements.txt
```

Instalá [Ollama](https://ollama.com/) y bajá el modelo que usa por defecto:

```bash
ollama pull qwen3:14b
```

Es un modelo de 14B parámetros — con CPU sin GPU dedicada vas a notar la espera, sobre todo en turnos donde el modelo decide usar una herramienta (ver más abajo). Si tu hardware es limitado, cualquier modelo más chico que Ollama soporte con tool calling nativo funciona: cambiá la constante `MODELO` en `nucleo.py`.

```bash
python app.py
```

## Configuración

Dos archivos de configuración no vienen versionados a propósito, porque su contenido es personal (rutas de tu computadora, un email si lo usás para el escaneo de privacidad). Cada uno viene con una plantilla `.example.json` — copiala, sacale el `.example` y completá el valor real:

- `config_obsidian.example.json` → `config_obsidian.json`: la ruta a tu vault de Obsidian. Sin este archivo las herramientas de Obsidian fallan con un mensaje explicando qué falta — nunca asumen una ruta por defecto.
- `config_privacidad.example.json` → `config_privacidad.json`: solo hace falta si vas a correr `escaneo_privacidad.py` sobre tu propio historial de git buscando un email específico.

El resto de la configuración ya viene con valores razonables, pero podés ajustarla:

- `archivos_permitidos.json` — qué carpetas pueden leer las herramientas de archivos (por defecto: Documentos, Escritorio, Descargas y la carpeta del proyecto).
- `dominios_permitidos.json` — qué dominios puede visitar la herramienta de navegación.
- `config_cursor.json`, `config_pantalla.json`, `config_web.json` — cada uno tiene un toggle para apagar del todo esa categoría de herramienta (control de cursor, lectura de pantalla, búsqueda web) si preferís no usarla.

## Algunas cosas para tener en cuenta

El control de cursor y navegador (lo que el proyecto llama internamente Fase I) es la parte más experimental. Mueve el mouse y escribe de verdad, en cualquier aplicación que tenga el foco en ese momento — tiene un freno de emergencia que aborta apenas detecta que tocaste el mouse o el teclado físicamente, pero es, por naturaleza, la funcionalidad de mayor riesgo del proyecto.

La verificación por OCR de la barra de direcciones del navegador (para confirmar que la navegación llegó al dominio esperado) es intermitente — a veces el motor de OCR no lee bien esa franja de la pantalla al primer intento. Hay reintentos automáticos, pero no es 100% infalible.

Y si corrés esto en una máquina sin GPU, las respuestas del modelo pueden tardar varios minutos cuando hay muchas herramientas disponibles para elegir — es el costo de tener 32 herramientas compitiendo por la decisión del modelo en cada turno, en CPU.

## Licencia

Este proyecto está bajo la licencia MIT — libre para usar, modificar y distribuir. Ver [LICENSE](LICENSE) para el texto completo.
