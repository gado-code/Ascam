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
    item.addEventListener("contextmenu", (e) => abrirMenuSesion(e, s.id, s.nombre));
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

/* ── Diálogo de confirmación (C.3) ────────────────────────────────────────
 * Dos orígenes comparten el mismo recuadro coral:
 *  - Python (pedir_confirmacion): la respuesta viaja por
 *    pywebview.api.responder_confirmacion → Event bloqueado en el hilo.
 *  - Local (eliminar sesión): la respuesta resuelve una Promise JS.
 * confirmacionResolver !== null distingue el origen. Si Python pide un
 * diálogo mientras hay uno local abierto, el local se cancela (pierde):
 * la confirmación del modelo/heartbeat nunca debe quedar esperando. */

const veloConfirmacion  = document.getElementById("velo-confirmacion");
const textoConfirmacion = document.getElementById("texto-confirmacion");
const btnCancelar       = document.getElementById("btn-cancelar");
const btnConfirmar      = document.getElementById("btn-confirmar");

let confirmacionResolver = null; // Promise pendiente del origen local

function confirmacionMostrar(descripcion) {
  if (confirmacionResolver) {
    const resolver = confirmacionResolver;
    confirmacionResolver = null;
    resolver(false);
  }
  textoConfirmacion.textContent = descripcion;
  veloConfirmacion.classList.remove("oculto");
  btnCancelar.focus(); // foco en la opción segura, nunca en Confirmar
}

function confirmarLocal(descripcion) {
  return new Promise((resolve) => {
    confirmacionResolver = resolve;
    textoConfirmacion.textContent = descripcion;
    veloConfirmacion.classList.remove("oculto");
    btnCancelar.focus();
  });
}

function responderConfirmacion(valor) {
  // Guarda contra respuestas dobles (clic + Escape): solo responde si el
  // diálogo está visible; cada diálogo espera exactamente una respuesta.
  if (veloConfirmacion.classList.contains("oculto")) return;
  veloConfirmacion.classList.add("oculto");
  if (confirmacionResolver) {
    const resolver = confirmacionResolver;
    confirmacionResolver = null;
    resolver(valor);
  } else {
    pywebview.api.responder_confirmacion(valor);
  }
}

btnCancelar.addEventListener("click", () => responderConfirmacion(false));
btnConfirmar.addEventListener("click", () => responderConfirmacion(true));

// Escape = cancelar (paridad con cerrar el CTkToplevel viejo, cuyo
// WM_DELETE_WINDOW iba al path de cancelar). Cubre los tres diálogos.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  responderConfirmacion(false);
  responderRenombrar(null);
  cerrarMenuSesion();
});

/* ── Menú contextual de sesión + renombrar / eliminar ────────────────────── */

const menuSesion        = document.getElementById("menu-sesion");
const veloRenombrar     = document.getElementById("velo-renombrar");
const textoRenombrar    = document.getElementById("texto-renombrar");
const entradaRenombrar  = document.getElementById("entrada-renombrar");

let menuSesionId = null;
let menuSesionNombre = null;
let renombrarResolver = null;

function abrirMenuSesion(e, id, nombre) {
  e.preventDefault();
  if (generando) return; // paridad con bloquear_sidebar()
  menuSesionId = id;
  menuSesionNombre = nombre;
  menuSesion.classList.remove("oculto");
  // Pegado al cursor, sin salirse de la ventana
  const r = menuSesion.getBoundingClientRect();
  menuSesion.style.left = Math.min(e.clientX, window.innerWidth - r.width - 8) + "px";
  menuSesion.style.top  = Math.min(e.clientY, window.innerHeight - r.height - 8) + "px";
}

function cerrarMenuSesion() {
  menuSesion.classList.add("oculto");
}

document.addEventListener("click", cerrarMenuSesion);
window.addEventListener("blur", cerrarMenuSesion);

function pedirNombre(actual) {
  return new Promise((resolve) => {
    renombrarResolver = resolve;
    textoRenombrar.textContent = `Nuevo nombre para '${actual}':`;
    entradaRenombrar.value = actual;
    veloRenombrar.classList.remove("oculto");
    entradaRenombrar.focus();
    entradaRenombrar.select();
  });
}

function responderRenombrar(valor) {
  if (veloRenombrar.classList.contains("oculto")) return;
  veloRenombrar.classList.add("oculto");
  if (renombrarResolver) {
    const resolver = renombrarResolver;
    renombrarResolver = null;
    resolver(valor);
  }
}

document.getElementById("btn-renombrar-cancelar")
  .addEventListener("click", () => responderRenombrar(null));
document.getElementById("btn-renombrar-aceptar")
  .addEventListener("click", () => responderRenombrar(entradaRenombrar.value));
entradaRenombrar.addEventListener("keydown", (e) => {
  if (e.key === "Enter") responderRenombrar(entradaRenombrar.value);
});

document.getElementById("menu-renombrar").addEventListener("click", async () => {
  const id = menuSesionId, actual = menuSesionNombre;
  cerrarMenuSesion();
  const nuevo = await pedirNombre(actual);
  if (!nuevo || !nuevo.trim()) return; // paridad: vacío no renombra
  const r = await pywebview.api.renombrar_sesion(id, nuevo.trim());
  if (!r || !r.ok) return;
  renderSesiones(await pywebview.api.listar_sesiones());
  if (id === sesionActivaId) sesionNombre.textContent = r.nombre;
});

document.getElementById("menu-eliminar").addEventListener("click", async () => {
  const id = menuSesionId, nombre = menuSesionNombre;
  cerrarMenuSesion();
  // Mismo texto que el messagebox de la UI vieja; recuadro coral porque
  // eliminar una sesión es destructivo.
  const ok = await confirmarLocal(
    `¿Seguro que quieres eliminar '${nombre}'?\n\nEsta acción no se puede deshacer.`);
  if (!ok) return;
  const r = await pywebview.api.eliminar_sesion(id);
  if (!r || r.ocupado) return;
  const sesiones = await pywebview.api.listar_sesiones();
  if (id === sesionActivaId) {
    // Paridad con eliminar_sesion(): pasar a la más reciente o crear una.
    if (sesiones.length > 0) {
      renderSesiones(sesiones);
      await seleccionarSesion(sesiones[0].id);
    } else {
      await nuevaSesion();
    }
  } else {
    renderSesiones(sesiones);
  }
});

// Sin menú contextual del navegador (Recargar, Inspeccionar…): esto es una
// app, no una página. Los inputs lo conservan (copiar/pegar).
document.addEventListener("contextmenu", (e) => {
  if (!e.target.closest("input")) e.preventDefault();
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
