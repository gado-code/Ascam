/* app.js — Fase E, Paso 2: chat estático desde SQLite.
 *
 * Todo el contenido de mensajes y nombres de sesión entra al DOM vía
 * textContent (nunca innerHTML): un mensaje puede contener <, > o JSON
 * crudo y debe verse tal cual, sin interpretarse como HTML.
 *
 * El envío de mensajes y el streaming llegan en el Paso 3.
 */

const listaSesiones   = document.getElementById("lista-sesiones");
const columnaMensajes = document.getElementById("columna-mensajes");
const zonaMensajes    = document.getElementById("zona-mensajes");
const sesionNombre    = document.getElementById("sesion-nombre");
const sesionFecha     = document.getElementById("sesion-fecha");

let sesionActivaId = null;

// Paridad con seleccionar_sesion() de asistente.py: una sesión vacía
// muestra el saludo como mensaje de Ascam (solo visual, nunca va a la DB).
const SALUDO = "¡Hola! Soy Ascam, tu asistente personal local. ¿En qué puedo ayudarte hoy?";

function crearIcono(idSimbolo) {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "icono");
  const use = document.createElementNS(NS, "use");
  use.setAttribute("href", "#" + idSimbolo);
  svg.appendChild(use);
  return svg;
}

function agregarMensaje(rol, contenido) {
  const div = document.createElement("div");
  div.className = "mensaje";

  const etiqueta = document.createElement("div");
  etiqueta.className = "etiqueta";
  etiqueta.textContent = rol === "user" ? "Tú" : "Ascam";

  const texto = document.createElement("div");
  texto.className = "texto";
  texto.textContent = contenido;

  div.appendChild(etiqueta);
  div.appendChild(texto);
  columnaMensajes.appendChild(div);
  return div;
}

function scrollAlFondo() {
  zonaMensajes.scrollTop = zonaMensajes.scrollHeight;
}

function renderSesiones(sesiones) {
  listaSesiones.textContent = "";
  for (const s of sesiones) {
    const item = document.createElement("div");
    item.className = "item";
    item.dataset.id = s.id;
    if (s.id === sesionActivaId) item.classList.add("seleccionado");
    item.appendChild(crearIcono("i-message"));

    const span = document.createElement("span");
    span.textContent = s.nombre;
    span.title = s.nombre;
    item.appendChild(span);

    item.addEventListener("click", () => seleccionarSesion(s.id));
    listaSesiones.appendChild(item);
  }
}

function marcarSeleccionada() {
  for (const item of listaSesiones.children) {
    item.classList.toggle("seleccionado", Number(item.dataset.id) === sesionActivaId);
  }
}

async function seleccionarSesion(sesionId) {
  const datos = await pywebview.api.cargar_sesion(sesionId);
  if (!datos) return; // la sesión ya no existe

  sesionActivaId = datos.id;
  sesionNombre.textContent = datos.nombre;
  sesionFecha.textContent = datos.creada;

  columnaMensajes.textContent = "";
  if (datos.mensajes.length === 0) {
    agregarMensaje("assistant", SALUDO);
  } else {
    for (const m of datos.mensajes) agregarMensaje(m.rol, m.contenido);
  }

  marcarSeleccionada();
  scrollAlFondo();
}

async function nuevaSesion() {
  const s = await pywebview.api.crear_sesion();
  sesionActivaId = s.id;
  renderSesiones(await pywebview.api.listar_sesiones());
  await seleccionarSesion(s.id);
}

document.getElementById("btn-nueva").addEventListener("click", nuevaSesion);

// Paridad con _iniciar() de asistente.py: al arrancar se carga la sesión
// más reciente, o se crea una si no hay ninguna.
window.addEventListener("pywebviewready", async () => {
  const sesiones = await pywebview.api.listar_sesiones();
  if (sesiones.length > 0) {
    renderSesiones(sesiones);
    await seleccionarSesion(sesiones[0].id);
  } else {
    await nuevaSesion();
  }
});
