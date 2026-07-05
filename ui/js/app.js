/* app.js — Fase E, Paso 3: chat con streaming real.
 *
 * Todo el contenido de mensajes y nombres de sesión entra al DOM vía
 * textContent (nunca innerHTML): un mensaje puede contener <, > o JSON
 * crudo y debe verse tal cual, sin interpretarse como HTML.
 *
 * Streaming: Python (hilo del modelo) invoca las funciones globales
 * streamIniciar / streamActualizar / streamFinalizar vía evaluate_js.
 * streamActualizar recibe SIEMPRE el texto acumulado completo y hace
 * textContent = texto — reemplazo total, idempotente. Sin splicing de
 * tokens: la clase de bugs de conteo de caracteres del tk.Text viejo
 * no puede existir aquí.
 */

const listaSesiones   = document.getElementById("lista-sesiones");
const columnaMensajes = document.getElementById("columna-mensajes");
const zonaMensajes    = document.getElementById("zona-mensajes");
const sesionNombre    = document.getElementById("sesion-nombre");
const sesionFecha     = document.getElementById("sesion-fecha");
const sidebar         = document.querySelector(".sidebar");
const entrada         = document.getElementById("entrada");
const btnEnviar       = document.getElementById("btn-enviar");
const iconoAccion     = document.getElementById("icono-accion");

let sesionActivaId = null;
let generando      = false;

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

/* ── Sidebar / sesiones ──────────────────────────────────────────────────── */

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
  if (generando) return; // paridad con bloquear_sidebar()

  const datos = await pywebview.api.cargar_sesion(sesionId);
  if (!datos || datos.ocupado) return; // sesión borrada o generación en curso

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

  // Paridad con seleccionar_sesion(): con sesión activa, la entrada se habilita.
  entrada.disabled = false;
  btnEnviar.disabled = false;
  entrada.focus();
}

async function nuevaSesion() {
  if (generando) return;
  const s = await pywebview.api.crear_sesion();
  if (!s || s.ocupado) return;
  sesionActivaId = s.id;
  renderSesiones(await pywebview.api.listar_sesiones());
  await seleccionarSesion(s.id);
}

document.getElementById("btn-nueva").addEventListener("click", nuevaSesion);

/* ── Modo generando (paridad con iniciar/finalizar_modo_generando) ──────── */

function ponerModoGenerando(activo) {
  generando = activo;
  entrada.disabled = activo;
  sidebar.classList.toggle("bloqueada", activo);
  iconoAccion.setAttribute("href", activo ? "#i-square" : "#i-arrow-up");
  btnEnviar.title = activo ? "Detener" : "Enviar";
  btnEnviar.classList.toggle("deteniendo", activo);
  if (!activo && sesionActivaId !== null) {
    entrada.disabled = false;
    btnEnviar.disabled = false;
    entrada.focus();
  }
}

async function enviarMensaje() {
  const mensaje = entrada.value.trim();
  if (!mensaje || generando || sesionActivaId === null) return;

  entrada.value = "";
  agregarMensaje("user", mensaje);
  scrollAlFondo();
  ponerModoGenerando(true);

  const r = await pywebview.api.enviar_mensaje(mensaje);
  if (!r || !r.ok) ponerModoGenerando(false); // rechazado: volver a modo normal
}

btnEnviar.addEventListener("click", () => {
  if (generando) {
    pywebview.api.detener_generacion();
  } else {
    enviarMensaje();
  }
});

entrada.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    enviarMensaje();
  }
});

/* ── Streaming: funciones globales invocadas desde Python ────────────────── */

let divStream    = null; // .texto del mensaje en streaming actual
let animPensando = null; // interval de los puntos suspensivos

// La primera llamada al modelo es bloqueante y puede tardar minutos (más aún
// en frío). Un placeholder estático parece una app colgada: estos puntos
// suspensivos animados son la señal de vida hasta que llega el primer estado
// o token real (paridad con _animar_pensando de la UI vieja).
function streamIniciar() {
  const div = agregarMensaje("assistant", "Ascam está pensando…");
  divStream = div.querySelector(".texto");
  divStream.classList.add("pensando");

  let n = 1;
  animPensando = setInterval(() => {
    if (!divStream) return;
    n = (n % 3) + 1;
    divStream.textContent = "Ascam está pensando" + ".".repeat(n);
  }, 500);

  scrollAlFondo();
}

function streamActualizar(texto) {
  if (animPensando) { clearInterval(animPensando); animPensando = null; }
  if (!divStream) return;
  divStream.classList.remove("pensando");
  divStream.textContent = texto;
  scrollAlFondo();
}

function streamFinalizar() {
  if (animPensando) { clearInterval(animPensando); animPensando = null; }
  divStream = null;
  ponerModoGenerando(false);
}

/* ── Mensajes sueltos de Ascam (heartbeat) — invocado desde Python ───────── */

function mensajeAsistente(texto) {
  agregarMensaje("assistant", texto);
  scrollAlFondo();
}

/* ── Diálogo de confirmación (C.3) — invocado desde Python ───────────────── */

const veloConfirmacion  = document.getElementById("velo-confirmacion");
const textoConfirmacion = document.getElementById("texto-confirmacion");
const btnCancelar       = document.getElementById("btn-cancelar");
const btnConfirmar      = document.getElementById("btn-confirmar");

function confirmacionMostrar(descripcion) {
  textoConfirmacion.textContent = descripcion;
  veloConfirmacion.classList.remove("oculto");
  btnCancelar.focus(); // foco en la opción segura, nunca en Confirmar
}

function responderConfirmacion(valor) {
  // Guarda contra respuestas dobles (clic + Escape): solo responde si el
  // diálogo está visible; Python espera exactamente una respuesta por diálogo.
  if (veloConfirmacion.classList.contains("oculto")) return;
  veloConfirmacion.classList.add("oculto");
  pywebview.api.responder_confirmacion(valor);
}

btnCancelar.addEventListener("click", () => responderConfirmacion(false));
btnConfirmar.addEventListener("click", () => responderConfirmacion(true));

// Escape = cancelar (paridad con cerrar el CTkToplevel viejo, cuyo
// WM_DELETE_WINDOW iba al path de cancelar).
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") responderConfirmacion(false);
});

/* ── Arranque ────────────────────────────────────────────────────────────── */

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
