/* ══════════════════════════════════════════════════════════════════
   panel.js – Paneles de Aprendiz, Instructor y Administrador (PanelRol + Vistas de C#)
   ══════════════════════════════════════════════════════════════════ */
'use strict';

const $ = id => document.getElementById(id);
let U = null;                 // usuario actual
let temporizador = null;      // refresco automático de la vista activa

// ── Configuración de cada panel (Paneles.cs) ──
const PANELES = {
  Aprendiz: {
    colores: ['#1A5208', '#2E8A00', '#39A900'],
    saludo: u => `Hola, ${u.primer_nombre}`, subtitulo: 'Reserva tu almuerzo e ingresa con tu rostro',
    insignia: u => u.ficha ? `Ficha: ${u.ficha}` : 'Aprendiz',
    pestanas: [['Menú del día', 'calendario', vistaMenu], ['Reservar', 'cubiertos', vistaReservar], ['Historial', 'historial', vistaHistorial],
               ['Mi rostro', 'rostro', vistaMiRostro], ['Observaciones', 'mensaje', vistaObservaciones]],
  },
  Instructor: {
    colores: ['#B35A00', '#DB6E00', '#F27C00'],
    saludo: u => `Hola, ${u.primer_nombre}`, subtitulo: 'Registra tus consumos y revisa tu cuenta institucional',
    insignia: () => 'Instructor',
    pestanas: [['Menú del día', 'calendario', vistaMenu], ['Historial', 'historial', vistaHistorial], ['Mi deuda', 'cartera', vistaDeuda],
               ['Mi rostro', 'rostro', vistaMiRostro], ['Observaciones', 'mensaje', vistaObservaciones]],
  },
  Administrador: {
    colores: ['#123D05', '#1A5208', '#2E8A00'],
    saludo: () => 'Panel del administrador', subtitulo: 'Reportes y gestión del servicio de gastronomía',
    insignia: () => 'Administrador',
    grupos: [
      ['Reportes y estadísticas', 'grafica', [['General', 'tendencia', vistaGeneral], ['Ingresos', 'rostro', vistaIngresos],
        ['Deudas instructores', 'recibo', vistaDeudas], ['Observaciones', 'mensaje', vistaObsAdmin], ['Transacciones', 'lista', vistaTransacciones]]],
      ['Gestión', 'ajustes', [['Cuentas', 'usuario', vistaCuentas], ['Menú', 'calendario', vistaGestionMenu], ['Aforo', 'personas', vistaAforo],
        ['Precios y reglas', 'dinero', vistaPrecios], ['Raspberry Pi', 'raspberry', vistaRaspberry]]],
    ],
  },
};

async function iniciar() {
  const r = await api('/api/yo');
  U = r.usuario;
  if (!U) { location.href = '/login.html'; return; }
  if (!U.rol) { aviso('error', 'Tu cuenta no tiene un rol asignado', 'Comunícate con el administrador.'); await api('/api/salir', {}); setTimeout(() => location.href = '/', 2500); return; }
  const p = PANELES[U.rol];
  const b = $('banner');
  b.style.setProperty('--c1', p.colores[0]); b.style.setProperty('--c2', p.colores[1]); b.style.setProperty('--c3', p.colores[2]);
  document.body.style.setProperty('--c3', p.colores[2]);
  $('marca').innerHTML = marca(true, U.rol);
  $('saludo').textContent = p.saludo(U);
  $('subtitulo').textContent = p.subtitulo;
  $('insignia').textContent = p.insignia(U);
  $('pModo').hidden = !r.modo_presentacion;
  $('alertaBiometria').hidden = !U.biometria_pendiente;
  $('btnSalir').onclick = async () => { await api('/api/salir', {}); location.href = '/'; };

  const pestanas = p.grupos ? p.grupos.map(g => [g[0], g[1], null]) : p.pestanas;
  $('pestanas').innerHTML = pestanas.map((t, i) => `<button data-i="${i}">${icono(t[1])}${esc(t[0])}</button>`).join('');
  $('pestanas').onclick = e => { const x = e.target.closest('button'); if (x) elegirPestana(+x.dataset.i); };
  const guardada = JSON.parse(sessionStorage.getItem('sara_pestana') || '[0,0]');
  elegirPestana(guardada[0] < pestanas.length ? guardada[0] : 0, guardada[1]);

  // "Registra tus datos biométricos": se pregunta una vez por sesión.
  if (U.biometria_pendiente && !sessionStorage.getItem('sara_bio_preguntada')) {
    sessionStorage.setItem('sara_bio_preguntada', '1');
    pedirBiometria();
  }
}

function elegirPestana(i, sub = 0) {
  const p = PANELES[U.rol];
  document.querySelectorAll('#pestanas button').forEach(b => b.classList.toggle('activa', +b.dataset.i === i));
  if (p.grupos) {
    const items = p.grupos[i][2];
    $('subpestanas').hidden = false;
    $('subpestanas').innerHTML = items.map((t, k) => `<button data-k="${k}">${icono(t[1])}${esc(t[0])}</button>`).join('');
    $('subpestanas').onclick = e => { const x = e.target.closest('button'); if (x) elegirSub(i, +x.dataset.k); };
    elegirSub(i, sub < items.length ? sub : 0);
  } else {
    sessionStorage.setItem('sara_pestana', JSON.stringify([i, 0]));
    mostrar(p.pestanas[i][2]);
  }
}

function elegirSub(i, k) {
  document.querySelectorAll('#subpestanas button').forEach(b => b.classList.toggle('activa', +b.dataset.k === k));
  sessionStorage.setItem('sara_pestana', JSON.stringify([i, k]));
  mostrar(PANELES[U.rol].grupos[i][2][k][2]);
}

async function mostrar(vista) {
  clearInterval(temporizador); temporizador = null;
  const v = $('vista');
  v.innerHTML = `<div class="vacio">${icono('reloj')}Cargando…</div>`;
  try { await vista(v); } catch (e) { v.innerHTML = `<div class="alerta roja">${icono('alerta')}<div><b>No se pudo cargar</b>${esc(e.message)}</div></div>`; }
  window.scrollTo({ top: 0 });
}
function refrescarCada(ms, fn) { clearInterval(temporizador); temporizador = setInterval(() => fn().catch(() => {}), ms); }

function pedirBiometria() {
  const m = document.createElement('div');
  m.className = 'modal';
  m.innerHTML = `<div class="tarjeta centro">
    <div class="icono-caja suave" style="margin:0 auto 14px;width:64px;height:64px;border-radius:50%">${icono('rostro')}</div>
    <h2>Registra tus datos biométricos</h2>
    <p class="sub" style="margin:8px 0 16px">Hola, ${esc(U.primer_nombre)}. Para ingresar al comedor con reconocimiento facial necesitas registrar tu rostro. Solo toma unos segundos.</p>
    <div class="alerta naranja" style="text-align:left">${icono('alerta')}<div><b>Sin este registro no puedes acceder al comedor</b>Tampoco podrás reservar tu almuerzo hasta completarlo.</div></div>
    <div class="rejilla" style="margin-top:18px;grid-template-columns:1fr 1fr"><button class="btn contorno" id="mDespues">Hacerlo después</button>
    <a class="btn" href="/registro">${icono('camara')}Registrar ahora</a></div></div>`;
  document.body.appendChild(m);
  m.querySelector('#mDespues').onclick = () => m.remove();
}

/* ══════════════ VISTAS DE APRENDIZ E INSTRUCTOR ══════════════ */
async function vistaMenu(v) {
  const { menu } = await api('/api/menu');
  if (!menu) { v.innerHTML = `<div class="tarjeta">${vacio('calendario', 'El administrador aún no ha publicado el menú del día.')}</div>`; return; }
  v.innerHTML = `<div class="tarjeta">
    <div class="encabezado-vista"><div><h2>Menú del día</h2><p class="sub">Publicado el ${esc(fechaLarga(menu.fecha))}</p></div><span class="pildora verde">${icono('cubiertos')}Almuerzo 12:00 m. – 1:30 p. m.</span></div>
    <div class="rejilla" style="margin-top:18px">${menu.platos.filter(p => p.nombre).map(p => `
      <div class="plato-tarjeta"><div class="tipo">${esc(p.tipo)}</div><h3>${esc(p.nombre)}</h3>
      <div class="sub">${p.ingredientes.length ? esc(p.ingredientes.join(', ')) : 'Sin ingredientes registrados'}</div></div>`).join('')}</div></div>`;
}

async function vistaReservar(v) {
  const r = await api('/api/reserva');
  if (r.reserva) { reservaConfirmada(v, r.reserva, false); return; }
  const platos = r.menu ? r.menu.platos.filter(p => p.nombre) : [];
  const estado = r.modo_presentacion ? 'Modo presentación activo: sin límite de horario' : r.abierto ? 'Horario de reservas activo' : 'Fuera del horario de reservas (7:00 a 9:00 a. m.)';
  v.innerHTML = `
    ${U.biometria_pendiente ? `<div class="alerta naranja">${icono('rostro')}<div style="flex:1"><b>Primero registra tu rostro</b>Para reservar necesitas el registro biométrico: es lo que te permite entrar al comedor.</div><a class="btn naranja chico" href="/registro">${icono('camara')}Registrar mi rostro</a></div>` : ''}
    <div class="alerta ${r.abierto ? 'verde' : 'roja'}">${icono('reloj')}<div style="flex:1"><b>${esc(estado)}</b>Hora actual: ${esc(hora(new Date()))}</div>
      ${!r.abierto ? `<button class="btn naranja chico" id="btnModo">${icono('estrella')}Activar modo presentación</button>` : ''}</div>
    <div class="tarjeta">
      <div class="encabezado-vista"><div><h2>Reservar almuerzo</h2><p class="sub">${esc(fechaLarga(new Date()))}</p></div><span class="pildora verde" style="font-size:1em">${pesos(r.precio)}</span></div>
      ${r.menu_publicado ? `<div class="rejilla" style="margin:18px 0">${platos.map(p => `<div class="plato-tarjeta"><div class="tipo">${esc(p.tipo)}</div><b>${esc(p.nombre)}</b></div>`).join('')}</div>`
        : `<div class="alerta azul" style="margin:16px 0">${icono('info')}<div>El administrador aún no ha publicado el menú del día.</div></div>`}
      <button class="btn ancho" id="btnReservar" ${!r.abierto || !r.menu_publicado || U.biometria_pendiente ? 'disabled' : ''}>${icono(U.biometria_pendiente ? 'rostro' : 'cubiertos')}
        ${U.biometria_pendiente ? 'Registra tu rostro para reservar' : r.abierto ? 'Reservar almuerzo' : 'Fuera de horario'}</button>
      ${!r.abierto ? '<p class="sub centro" style="margin-top:10px">Vuelve mañana entre las 7:00 y las 9:00 a. m.</p>' : ''}
    </div>`;
  const bm = v.querySelector('#btnModo');
  if (bm) bm.onclick = async () => { await api('/api/modo', { activo: true }); $('pModo').hidden = false; aviso('info', 'Modo presentación activado'); vistaReservar(v); };
  v.querySelector('#btnReservar').onclick = () => pagoNequi(v, r);
}

function dibujarQr(canvas, texto) {
  // Código de pago simulado (se dibuja a partir de la referencia; no se conecta con Nequi).
  const n = 25, c = canvas.getContext('2d'), t = canvas.width / n;
  let h = 0; for (const ch of texto) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const azar = () => ((h = (h * 1103515245 + 12345) >>> 0) >>> 16) & 1;
  c.fillStyle = '#fff'; c.fillRect(0, 0, canvas.width, canvas.width); c.fillStyle = '#2D0A3E';
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (azar()) c.fillRect(x * t, y * t, t, t);
  for (const [ox, oy] of [[0, 0], [n - 7, 0], [0, n - 7]]) {
    c.fillStyle = '#fff'; c.fillRect(ox * t, oy * t, 7 * t, 7 * t);
    c.fillStyle = '#2D0A3E'; c.fillRect(ox * t, oy * t, 7 * t, 7 * t);
    c.fillStyle = '#fff'; c.fillRect((ox + 1) * t, (oy + 1) * t, 5 * t, 5 * t);
    c.fillStyle = '#2D0A3E'; c.fillRect((ox + 2) * t, (oy + 2) * t, 3 * t, 3 * t);
  }
}

function pagoNequi(v, r) {
  const gratis = r.precio === 0;
  const instructor = U.rol === 'Instructor';
  v.innerHTML = `<div class="tarjeta" style="max-width:560px;margin:0 auto">
    <div class="cabecera-pago ${gratis || instructor ? 'gratis' : ''}">
      <div>${gratis ? 'Almuerzo de beneficiario' : instructor ? 'Consumo a crédito' : 'Paga tu almuerzo'}</div>
      <h2 style="color:#fff">${gratis ? 'Sin costo' : instructor ? 'Cuenta institucional' : 'Pago con Nequi'}</h2>
      <div class="total">${pesos(r.precio)}</div>
      <div style="opacity:.85">${esc((r.menu?.platos || []).filter(p => p.nombre).map(p => p.nombre).join(' · '))}</div>
    </div>
    ${gratis || instructor ? `<div class="alerta verde" style="margin-top:16px">${icono('checkCirculo')}<div>${gratis ? 'Eres beneficiario: tu almuerzo no tiene costo.' : 'El valor se carga a tu cuenta y lo pagas después.'}</div></div>` : `
      <canvas class="qr" width="250" height="250" id="qr"></canvas>
      <p class="centro sub">Referencia: <b>${esc(r.referencia)}</b></p>
      <div class="pila" style="margin:16px 0">${['Abre Nequi y toca «Pagar con QR».', 'Escanea el código de la pantalla.', `Confirma el pago de ${pesos(r.precio)} en Nequi.`, 'Vuelve aquí y confirma tu reserva.']
        .map((t, i) => `<div class="paso"><div class="numero" style="background:var(--nequi);width:28px;height:28px;font-size:.85em">${i + 1}</div><p style="margin-top:4px">${esc(t)}</p></div>`).join('')}</div>
      <div class="alerta amarilla">${icono('info')}<div>Pago simulado (prototipo): no se conecta con Nequi.</div></div>`}
    <button class="btn ancho ${gratis || instructor ? '' : 'nequi'}" style="margin-top:16px" id="btnConfirmar">${icono('check')}${gratis || instructor ? 'Confirmar reserva' : 'Ya pagué · confirmar reserva'}</button>
    <button class="btn contorno ancho" style="margin-top:8px" id="btnVolver">${icono('atras')}Volver</button></div>`;
  const q = v.querySelector('#qr'); if (q) dibujarQr(q, r.referencia);
  v.querySelector('#btnVolver').onclick = () => vistaReservar(v);
  v.querySelector('#btnConfirmar').onclick = async () => {
    try {
      const x = await api('/api/reservar', {});
      aviso('exito', 'Reserva confirmada', 'Al mediodía ingresa al comedor con reconocimiento facial.');
      if (U.rol === 'Instructor') vistaDeuda(v); else reservaConfirmada(v, x.reserva, true);
    } catch (e) { aviso('error', 'No se pudo reservar', e.message); }
  };
}

function reservaConfirmada(v, res, recien) {
  v.innerHTML = `<div class="tarjeta confirmada">
    <div class="icono-grande">${icono('check')}</div>
    <h2 style="font-size:1.5em">${recien ? 'Reserva confirmada' : 'Ya realizaste tu reserva de hoy'}</h2>
    <p class="sub" style="margin-top:6px">${recien ? 'Al mediodía ingresa al comedor con reconocimiento facial.' : 'Te esperamos en el comedor de 12:00 m. a 1:30 p. m.'}</p>
    <div class="pares">
      <div><span>${U.rol}</span><b>${esc(U.nombre)}</b></div>
      <div><span>Fecha</span><b>${esc(fechaLarga(res.fecha))}</b></div>
      <div><span>Menú</span><b style="text-align:right">${esc(res.menu)}</b></div>
      <div><span>Valor</span><b>${res.monto === 0 ? 'Sin costo (beneficiario)' : pesos(res.monto)}</b></div>
      <div><span>Ingreso facial</span><b>${res.ingreso_facial ? '✓ Ya ingresó' : 'Pendiente'}</b></div>
    </div></div>`;
}

async function vistaHistorial(v) {
  const { reservas, accesos } = await api('/api/historial');
  v.innerHTML = `<div class="tarjeta"><div class="encabezado-vista"><div><h2>Mis ingresos al comedor</h2><p class="sub">Cada vez que la cámara te reconoce queda registrado aquí.</p></div></div>
    <div style="margin-top:16px">${accesos.length ? tablaAccesos(accesos, false) : vacio('rostro', 'Aún no hay ingresos registrados.')}</div></div>
    <div class="tarjeta"><h2>Mis reservas</h2>
    <div style="margin-top:16px">${reservas.length ? `<div class="tabla-envoltura"><table class="tabla"><tr><th>Fecha</th><th>Menú</th><th>Valor</th><th>Estado</th><th>Ingreso facial</th></tr>
      ${reservas.map(r => `<tr><td>${fecha(r.fecha)}</td><td>${esc(r.menu)}</td><td>${pesos(r.monto)}</td>
        <td><span class="pildora ${r.estado === 'confirmado' ? 'verde' : 'naranja'}">${esc(r.estado)}</span></td><td>${r.ingreso_facial ? '✓' : '—'}</td></tr>`).join('')}</table></div>`
      : vacio('cubiertos', 'Aún no tienes reservas.')}</div></div>`;
}

async function vistaMiRostro(v) {
  const r = await api('/api/yo'); U = r.usuario;
  const ok = !U.biometria_pendiente;
  v.innerHTML = `<div class="tarjeta"><div class="fila" style="gap:18px;align-items:flex-start">
    <div class="icono-caja ${ok ? '' : 'naranja'}" style="width:64px;height:64px;border-radius:18px">${icono('rostro')}</div>
    <div style="flex:1"><h2>${ok ? 'Rostro registrado' : 'Rostro sin registrar'}</h2>
      <p class="sub" style="margin-top:4px">${ok ? `Registrado el ${esc(fechaLarga(U.fecha_biometria))} a las ${esc(hora(U.fecha_biometria))}. Tus vectores faciales están guardados en la base de datos y la cámara de la Raspberry Pi ya te puede reconocer.`
        : 'Registra tu rostro con 4 a 6 fotos para que la cámara del comedor te reconozca.'}</p>
      <a class="btn ${ok ? 'contorno' : 'naranja'}" style="margin-top:16px" href="/registro">${icono('camara')}${ok ? 'Volver a registrar mi rostro' : 'Registrar mi rostro'}</a></div></div></div>`;
}

async function vistaDeuda(v) {
  const [d, r] = await Promise.all([api('/api/deuda'), api('/api/reserva')]);
  v.innerHTML = `<div class="rejilla-2">
    <div class="tarjeta"><h2>Almuerzo de hoy</h2>
      ${r.reserva ? `<div class="alerta verde" style="margin-top:14px">${icono('checkCirculo')}<div><b>Ya registraste tu almuerzo de hoy</b>${esc(r.reserva.menu)}</div></div>`
        : U.biometria_pendiente ? `<div class="alerta naranja" style="margin-top:14px">${icono('rostro')}<div style="flex:1"><b>Primero registra tu rostro</b>Es lo que te permite entrar al comedor.</div><a class="btn naranja chico" href="/registro">Registrar</a></div>`
        : !r.menu_publicado ? `<div class="alerta azul" style="margin-top:14px">${icono('info')}<div>El administrador aún no ha publicado el menú del día.</div></div>`
        : !r.abierto ? `<div class="alerta roja" style="margin-top:14px">${icono('reloj')}<div style="flex:1"><b>Fuera del horario de reservas</b>De 7:00 a 9:00 a. m.</div><button class="btn naranja chico" id="btnModo">Modo presentación</button></div>`
        : `<p class="sub" style="margin:8px 0 16px">El valor se carga a tu cuenta institucional y lo pagas después.</p><button class="btn naranja ancho" id="btnCredito">${icono('cubiertos')}Registrar almuerzo a crédito</button>`}
    </div>
    <div class="tarjeta"><div class="kpi"><div class="icono-caja naranja">${icono('cartera')}</div><div><div class="etiqueta">Saldo pendiente</div><div class="valor" style="color:var(--naranja700)">${pesos(d.pendiente)}</div></div></div></div>
  </div>
  <div class="tarjeta"><h2>Mis consumos</h2><div style="margin-top:16px">${d.deudas.length ? `<div class="tabla-envoltura"><table class="tabla"><tr><th>Fecha</th><th>Menú</th><th>Valor</th><th>Estado</th></tr>
    ${d.deudas.map(x => `<tr><td>${fecha(x.fecha)}</td><td>${esc(x.menu)}</td><td>${pesos(x.monto)}</td><td><span class="pildora ${x.pagado ? 'verde' : 'naranja'}">${x.pagado ? 'Pagado' : 'Pendiente'}</span></td></tr>`).join('')}</table></div>`
    : vacio('recibo', 'No tienes consumos registrados.')}</div></div>`;
  const bc = v.querySelector('#btnCredito'); if (bc) bc.onclick = () => pagoNequi(v, r);
  const bm = v.querySelector('#btnModo'); if (bm) bm.onclick = async () => { await api('/api/modo', { activo: true }); $('pModo').hidden = false; vistaDeuda(v); };
}

async function vistaObservaciones(v) {
  const { observaciones, categorias } = await api('/api/observaciones');
  v.innerHTML = `<div class="rejilla-2">
    <form class="tarjeta" id="fObs"><h2>Nueva observación</h2><p class="sub">Tus ideas ayudan a mejorar el servicio.</p>
      <div class="campo"><label>Categoría</label><select name="categoria">${categorias.map(c => `<option value="${c[0]}">${esc(c[1])}</option>`).join('')}</select></div>
      <div class="campo"><label>Título</label><input name="titulo" maxlength="80"></div>
      <div class="campo"><label>Descripción</label><textarea name="descripcion"></textarea></div>
      <button class="btn" style="margin-top:16px">${icono('mensaje')}Enviar</button></form>
    <div class="tarjeta"><h2>Mis observaciones</h2><div style="margin-top:12px">${observaciones.length ? observaciones.map(o => `
      <div style="padding:12px 0;border-bottom:1px solid var(--g100)"><div class="fila entre"><b>${esc(o.titulo)}</b>${pildoraEstadoObs(o.estado)}</div>
      <div class="sub">${fecha(o.fecha)} · ${esc(o.descripcion)}</div>
      ${o.respuesta ? `<div class="alerta verde" style="margin-top:8px">${icono('mensaje')}<div><b>Respuesta del administrador</b>${esc(o.respuesta)}</div></div>` : ''}</div>`).join('')
      : vacio('mensaje', 'Aún no has enviado observaciones.')}</div></div></div>`;
  v.querySelector('#fObs').onsubmit = async e => {
    e.preventDefault();
    try { await api('/api/observaciones', Object.fromEntries(new FormData(e.target))); aviso('exito', 'Observación enviada', '¡Gracias!'); vistaObservaciones(v); }
    catch (err) { aviso('error', 'No se pudo enviar', err.message); }
  };
}
function pildoraEstadoObs(e) { return `<span class="pildora ${{ nueva: 'azul', revisada: 'naranja', implementada: 'verde' }[e] || ''}">${esc(e)}</span>`; }

/* ══════════════ VISTAS DEL ADMINISTRADOR ══════════════ */
function estadoCamara(c) {
  return c.conectada ? `<span class="pildora verde en-vivo">Raspberry Pi conectada</span>`
    : `<span class="pildora roja en-vivo apagado">Raspberry Pi desconectada${c.ultima ? ' · última señal ' + esc(hora(c.ultima)) : ''}</span>`;
}

async function vistaGeneral(v) {
  const r = await api('/api/admin/resumen');
  const kpi = (ico, color, valor, etiqueta, extra = '') => `<div class="tarjeta"><div class="kpi"><div class="icono-caja ${color}">${icono(ico)}</div>
    <div><div class="valor">${valor}</div><div class="etiqueta">${etiqueta}</div>${extra ? `<div class="sub" style="font-size:.8em">${extra}</div>` : ''}</div></div></div>`;
  v.innerHTML = `<div class="encabezado-vista"><h2>Resumen de hoy</h2>${estadoCamara(r.camara)}</div>
    <div class="rejilla">
      ${kpi('personas', '', r.n_usuarios, 'Cuentas', `${r.n_aprendices} aprendices · ${r.n_instructores} instructores`)}
      ${kpi('rostro', 'azul', r.n_biometria, 'Rostros registrados', `${r.n_pendientes} pendientes`)}
      ${kpi('checkCirculo', '', r.ingresos_hoy, 'Ingresos permitidos hoy')}
      ${kpi('xCirculo', 'naranja', r.rechazos_hoy, 'Ingresos denegados hoy')}
      ${kpi('cubiertos', 'naranja', r.reservas_hoy, 'Reservas de hoy')}
      ${kpi('dinero', 'nequi', pesos(r.recaudo_hoy), 'Recaudo de hoy')}
    </div>
    <div class="tarjeta"><h2>Prueba de identificación facial</h2><div class="pasos" style="margin-top:14px">
      ${['Cada persona crea su cuenta en SARA y registra su rostro con 4 a 6 fotos (o usa el botón de cámara en Gestión → Cuentas).',
         'En Gestión → Raspberry Pi copia el comando y ejecútalo en la Raspberry (por VNC).',
         'La persona se para frente a la cámara de la Raspberry: en su pantalla sale VERDE o ROJO.',
         'Mira el resultado y la similitud de cada intento en Reportes → Ingresos (se actualiza solo).']
        .map((t, i) => `<div class="paso"><div class="numero">${i + 1}</div><p style="margin-top:6px;color:var(--g700)">${esc(t)}</p></div>`).join('')}</div></div>`;
}

function tablaAccesos(l, conPersona = true) {
  return `<div class="tabla-envoltura"><table class="tabla"><tr><th>Fecha</th><th>Hora</th>${conPersona ? '<th>Persona</th>' : ''}<th>Resultado</th><th>Detalle</th></tr>
    ${l.map(a => `<tr><td>${fecha(a.hora)}</td><td>${hora(a.hora)}</td>${conPersona ? `<td><b>${esc(a.nombre)}</b></td>` : ''}
      <td><span class="pildora ${a.permitido ? 'verde' : 'roja'}">${icono(a.permitido ? 'check' : 'x')}${a.permitido ? 'Permitido' : 'Denegado'}</span></td>
      <td class="sub">${esc(a.detalle)}</td></tr>`).join('')}</table></div>`;
}

async function vistaIngresos(v) {
  let filtro = 'hoy', ultimo = null;
  v.innerHTML = `<div class="tarjeta"><div class="encabezado-vista"><div><h2>Historial de ingresos al comedor</h2>
      <p class="sub">Lo que reconoce la cámara de la Raspberry Pi aparece aquí al instante.</p></div>
      <div class="fila"><span id="camEstado"></span><div class="segmentos" id="segFiltro"><button class="activo" data-f="hoy">Hoy</button><button data-f="todos">Todos</button></div></div></div>
    <div class="rejilla" style="margin:18px 0">
      <div class="kpi"><div class="icono-caja">${icono('checkCirculo')}</div><div><div class="valor" id="nPerm">0</div><div class="etiqueta">Permitidos</div></div></div>
      <div class="kpi"><div class="icono-caja" style="background:var(--rojo)">${icono('xCirculo')}</div><div><div class="valor" id="nDen">0</div><div class="etiqueta">Denegados</div></div></div>
    </div><div id="lista"></div></div>`;
  const cargar = async () => {
    const r = await api('/api/accesos?filtro=' + filtro);
    $('camEstado').innerHTML = estadoCamara(r.camara);
    $('nPerm').textContent = r.permitidos; $('nDen').textContent = r.denegados;
    const clave = JSON.stringify(r.accesos[0] || null) + r.accesos.length;
    if (ultimo !== null && clave !== ultimo && r.accesos[0]) {
      const a = r.accesos[0];
      aviso(a.permitido ? 'exito' : 'error', `${a.nombre}: ${a.permitido ? 'acceso permitido' : 'acceso denegado'}`, a.detalle.split(' · ').slice(0, 2).join(' · '));
    }
    if (clave !== ultimo) $('lista').innerHTML = r.accesos.length ? tablaAccesos(r.accesos) : vacio('rostro', 'Aún no hay ingresos. Párate frente a la cámara de la Raspberry Pi.');
    ultimo = clave;
  };
  v.querySelector('#segFiltro').onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    filtro = b.dataset.f; ultimo = null;
    v.querySelectorAll('#segFiltro button').forEach(x => x.classList.toggle('activo', x === b)); cargar();
  };
  await cargar();
  refrescarCada(2000, cargar);
}

async function vistaCuentas(v) {
  const { cuentas, yo } = await api('/api/admin/cuentas');
  const sinRol = cuentas.filter(c => !c.rol).length;
  v.innerHTML = `${sinRol ? `<div class="alerta naranja">${icono('alerta')}<div>Hay ${sinRol} usuario(s) sin rol asignado. Asígnales un rol para que puedan iniciar sesión.</div></div>` : ''}
    <div class="rejilla">
      <div class="tarjeta"><div class="kpi"><div class="icono-caja">${icono('personas')}</div><div><div class="valor">${cuentas.length}</div><div class="etiqueta">Cuentas</div></div></div></div>
      <div class="tarjeta"><div class="kpi"><div class="icono-caja naranja">${icono('maletin')}</div><div><div class="valor">${cuentas.filter(c => c.rol === 'Instructor').length}</div><div class="etiqueta">Instructores</div></div></div></div>
      <div class="tarjeta"><div class="kpi"><div class="icono-caja azul">${icono('libro')}</div><div><div class="valor">${cuentas.filter(c => c.rol === 'Aprendiz').length}</div><div class="etiqueta">Aprendices</div></div></div></div>
    </div>
    <div class="tarjeta"><div class="encabezado-vista"><h2>Cuentas y roles</h2>
      <div class="caja-texto" style="width:280px">${icono('usuario')}<input id="buscar" placeholder="Buscar nombre o correo"></div></div>
      <div class="tabla-envoltura" style="margin-top:16px"><table class="tabla" id="tabla"></table></div><p class="sub" id="pie" style="margin-top:10px"></p></div>`;
  const llenar = () => {
    const q = $('buscar').value.trim().toLowerCase();
    const l = cuentas.filter(c => !q || (c.nombre + ' ' + c.email).toLowerCase().includes(q));
    $('tabla').innerHTML = `<tr><th>Nombre</th><th>Email</th><th>Registro</th><th>Rol</th><th>Biometría</th><th>Beneficiario</th><th></th></tr>` + l.map(c => `<tr>
      <td><b>${esc(c.nombre)}</b><div class="sub">${esc(c.documento || c.login)}${c.ficha ? ' · Ficha ' + esc(c.ficha) : ''}${c.activa ? '' : ' · sin activar'}</div></td>
      <td>${esc(c.email || '—')}</td><td>${fecha(c.fecha_registro)}</td>
      <td><select data-rol="${c.id}" ${c.id === yo ? 'disabled' : ''} style="padding:7px 10px;width:150px">${['', 'Aprendiz', 'Instructor', 'Administrador'].map(r => `<option value="${r}" ${c.rol === r || (!c.rol && !r) ? 'selected' : ''}>${r || 'Sin rol'}</option>`).join('')}</select></td>
      <td><span class="pildora ${{ Registrada: 'verde', Pendiente: 'naranja' }[c.biometria] || ''}">${esc(c.biometria)}</span></td>
      <td><label class="interruptor"><input type="checkbox" data-benef="${c.id}" ${c.beneficiario ? 'checked' : ''}><span></span></label></td>
      <td><div class="fila" style="flex-wrap:nowrap"><a class="btn chico" title="Registrar o volver a registrar el rostro" href="/registro?usuario=${c.id}">${icono('camara')}</a>
        ${c.biometria === 'Registrada' ? `<button class="btn chico rojo" title="Borrar registro facial" data-borrar="${c.id}">${icono('basura')}</button>` : ''}</div></td></tr>`).join('');
    $('pie').textContent = `Mostrando ${l.length} de ${cuentas.length} usuarios`;
  };
  $('buscar').oninput = llenar;
  $('tabla').onchange = async e => {
    const t = e.target;
    try {
      if (t.dataset.rol) { await api('/api/admin/rol', { id: t.dataset.rol, rol: t.value }); aviso('exito', 'Rol actualizado exitosamente', t.value || 'Sin rol'); }
      if (t.dataset.benef) { await api('/api/admin/beneficiario', { id: t.dataset.benef }); aviso('exito', 'Beneficiario actualizado'); }
      vistaCuentas(v);
    } catch (err) { aviso('error', 'No se pudo actualizar', err.message); }
  };
  $('tabla').onclick = async e => {
    const b = e.target.closest('[data-borrar]'); if (!b) return;
    const c = cuentas.find(x => x.id === b.dataset.borrar);
    if (!await confirmar('Borrar registro facial', `Se borrarán los vectores faciales de ${c.nombre}. La cámara dejará de reconocerlo.`, 'Borrar', true)) return;
    await api('/api/admin/borrar-rostro', { id: c.id }); aviso('exito', 'Registro facial borrado'); vistaCuentas(v);
  };
  llenar();
}

async function vistaGestionMenu(v) {
  const { actual, historial, tipos } = await api('/api/admin/menus');
  v.innerHTML = `<form class="tarjeta" id="fMenu"><div class="encabezado-vista"><div><h2>Publicar menú del día</h2><p class="sub">Sin menú publicado no se puede reservar.</p></div></div>
    ${tipos.map((t, i) => { const p = actual?.platos?.[i]; return `<div class="fila-campos">
      <div class="campo"><label>${esc(t)}</label><input name="n${i}" value="${esc(p?.nombre || '')}" placeholder="Nombre del plato"></div>
      <div class="campo"><label>Ingredientes (separados por coma)</label><input name="i${i}" value="${esc((p?.ingredientes || []).join(', '))}"></div></div>`; }).join('')}
    <button class="btn" style="margin-top:18px">${icono('calendario')}Publicar menú</button></form>
    <div class="tarjeta"><h2>Menús anteriores</h2><div style="margin-top:10px">${historial.length ? historial.map(m => `<div style="padding:10px 0;border-bottom:1px solid var(--g100)"><b>${fecha(m.fecha)}</b> · <span class="sub">${esc(m.platos.filter(p => p.nombre).map(p => p.nombre).join(' · '))}</span></div>`).join('') : vacio('calendario', 'Sin menús anteriores.')}</div></div>`;
  v.querySelector('#fMenu').onsubmit = async e => {
    e.preventDefault();
    const f = new FormData(e.target);
    const platos = tipos.map((t, i) => ({ tipo: t, nombre: f.get('n' + i), ingredientes: String(f.get('i' + i)).split(',') }));
    try { await api('/api/admin/menu', { platos }); aviso('exito', 'Menú publicado', 'Ya se puede reservar.'); vistaGestionMenu(v); }
    catch (err) { aviso('error', 'No se pudo publicar', err.message); }
  };
}

async function vistaAforo(v) {
  const r = await api('/api/admin/aforo');
  const total = r.intervalos.length ? r.intervalos[r.intervalos.length - 1].actual : 0;
  const max = Math.max(1, ...r.intervalos.map(i => i.entradas));
  v.innerHTML = `<div class="rejilla">
    <div class="tarjeta"><div class="kpi"><div class="icono-caja">${icono('personas')}</div><div><div class="valor">${total} / ${r.maximo}</div><div class="etiqueta">Ingresos en horario de almuerzo</div></div></div>
      <div class="barra" style="margin-top:14px"><div style="width:${Math.min(100, 100 * total / r.maximo)}%"></div></div></div>
    <div class="tarjeta"><div class="kpi"><div class="icono-caja naranja">${icono('cubiertos')}</div><div><div class="valor">${r.almuerzos}</div><div class="etiqueta">Almuerzos a preparar (reservas de hoy)</div></div></div></div></div>
    <div class="tarjeta"><h2>Ingresos por intervalo</h2><p class="sub">De 12:00 m. a 1:30 p. m., cada 15 minutos.</p><div style="margin-top:14px">
    ${r.intervalos.map(i => `<div class="intervalo"><span>${i.hora}</span><div class="barra" style="height:14px"><div style="width:${100 * i.entradas / max}%"></div></div><b>${i.entradas}</b></div>`).join('')}</div></div>`;
}

async function vistaPrecios(v) {
  const c = await api('/api/admin/config');
  v.innerHTML = `<div class="rejilla-2">
    <form class="tarjeta" id="fPrecios"><h2>Precios</h2>
      <div class="campo"><label>Almuerzo (aprendiz / instructor)</label><input name="precio_almuerzo" type="number" min="0" step="100" value="${Math.round(c.precio_almuerzo)}"></div>
      <div class="campo"><label>Visitante</label><input name="precio_visitante" type="number" min="0" step="100" value="${Math.round(c.precio_visitante)}"></div>
      <button class="btn" style="margin-top:16px">${icono('check')}Guardar precios</button></form>
    <div class="tarjeta"><h2>Reglas de acceso de la cámara</h2>
      <p class="sub">Para las pruebas de identificación vienen apagadas: basta con tener el rostro registrado para que la cámara dé acceso.</p>
      <div style="margin-top:8px">${c.reglas.map(r => `<div class="opcion"><span>${esc(r.texto)}</span><label class="interruptor"><input type="checkbox" data-regla="${r.clave}" ${r.activa ? 'checked' : ''}><span></span></label></div>`).join('')}
      <div class="opcion"><span><b>Modo presentación</b><br><span class="sub">Reservar y entrar a cualquier hora.</span></span><label class="interruptor"><input type="checkbox" id="swModo" ${c.modo_presentacion ? 'checked' : ''}><span></span></label></div></div></div></div>`;
  v.querySelector('#fPrecios').onsubmit = async e => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    try { await api('/api/admin/config', { precio_almuerzo: +f.precio_almuerzo, precio_visitante: +f.precio_visitante }); aviso('exito', 'Precios actualizados'); }
    catch (err) { aviso('error', 'No se pudo guardar', err.message); }
  };
  v.querySelectorAll('[data-regla]').forEach(sw => sw.onchange = async () => {
    await api('/api/admin/config', { [sw.dataset.regla]: sw.checked }); aviso('exito', 'Regla actualizada', sw.closest('.opcion').textContent.trim());
  });
  v.querySelector('#swModo').onchange = async e => { await api('/api/modo', { activo: e.target.checked }); $('pModo').hidden = !e.target.checked; aviso('info', e.target.checked ? 'Modo presentación activado' : 'Modo presentación desactivado'); };
}

async function vistaRaspberry(v) {
  const r = await api('/api/admin/camara');
  const servidor = `http://${r.ips[0] || 'IP-DE-ESTE-PC'}:${r.puerto}`;
  v.innerHTML = `<div class="tarjeta"><div class="encabezado-vista"><div><h2>Cámara de la Raspberry Pi</h2>
      <p class="sub">La Raspberry descarga los vectores faciales de SARA, reconoce a la persona y registra cada ingreso aquí.</p></div>${estadoCamara(r.estado)}</div>
    <div class="rejilla" style="margin-top:18px">
      <div class="kpi"><div class="icono-caja azul">${icono('rostro')}</div><div><div class="valor">${r.personas}</div><div class="etiqueta">Personas con rostro registrado</div></div></div>
      <div class="kpi"><div class="icono-caja">${icono('raspberry')}</div><div><div class="valor" style="font-size:1.1em">${esc(r.estado.info || '—')}</div><div class="etiqueta">Última señal: ${r.estado.ultima ? esc(hora(r.estado.ultima)) : 'nunca'}</div></div></div>
    </div></div>
    <div class="tarjeta"><h2>Conectar la Raspberry Pi</h2>
      <p class="sub" style="margin-top:4px">En la Raspberry (por VNC), abre una terminal y ejecuta:</p>
      <div class="codigo" style="margin-top:12px">cd Modelo-SARA/sara_web
<b>../venv/bin/python sara_camara.py --servidor ${esc(servidor)} --clave ${esc(r.clave)}</b></div>
      <div class="fila" style="margin-top:12px"><button class="btn contorno chico" id="copiar">${icono('lista')}Copiar comando</button></div>
      <div class="alerta azul" style="margin-top:16px">${icono('info')}<div>La Raspberry y este PC deben estar en la misma red. Si Windows pregunta por el firewall al abrir SARA, permite el acceso en redes privadas.</div></div></div>`;
  v.querySelector('#copiar').onclick = () => {
    navigator.clipboard.writeText(`cd Modelo-SARA/sara_web\n../venv/bin/python sara_camara.py --servidor ${servidor} --clave ${r.clave}`);
    aviso('exito', 'Comando copiado');
  };
  refrescarCada(4000, async () => { const x = await api('/api/admin/camara'); v.querySelector('.encabezado-vista > span').outerHTML = estadoCamara(x.estado); });
}

async function vistaDeudas(v) {
  const r = await api('/api/admin/deudas');
  v.innerHTML = `<div class="tarjeta"><div class="encabezado-vista"><div><h2>Deudas de instructores</h2><p class="sub">Pendiente: <b>${pesos(r.pendiente)}</b></p></div>
    <button class="btn" id="btnPagar">${icono('check')}Marcar seleccionadas como pagadas</button></div>
    <div style="margin-top:16px">${r.deudas.length ? `<div class="tabla-envoltura"><table class="tabla"><tr><th></th><th>Instructor</th><th>Fecha</th><th>Menú</th><th>Valor</th><th>Estado</th></tr>
    ${r.deudas.map(d => `<tr><td>${d.pagado ? '' : `<input type="checkbox" value="${d.id}" style="width:auto">`}</td><td><b>${esc(d.instructor)}</b><div class="sub">${esc(d.programa)}</div></td>
      <td>${fecha(d.fecha)}</td><td>${esc(d.menu)}</td><td>${pesos(d.monto)}</td><td><span class="pildora ${d.pagado ? 'verde' : 'naranja'}">${d.pagado ? 'Pagado' : 'Pendiente'}</span></td></tr>`).join('')}</table></div>`
    : vacio('recibo', 'No hay deudas registradas.')}</div></div>`;
  v.querySelector('#btnPagar').onclick = async () => {
    const ids = [...v.querySelectorAll('input[type=checkbox]:checked')].map(x => x.value);
    if (!ids.length) { aviso('advertencia', 'Selecciona al menos una deuda'); return; }
    await api('/api/admin/deudas', { ids }); aviso('exito', `${ids.length} deuda(s) marcadas como pagadas`); vistaDeudas(v);
  };
}

async function vistaObsAdmin(v) {
  const { observaciones, categorias } = await api('/api/observaciones');
  const cat = Object.fromEntries(categorias);
  v.innerHTML = `<div class="tarjeta"><h2>Observaciones</h2><div style="margin-top:12px">${observaciones.length ? observaciones.map(o => `
    <form data-id="${o.id}" style="padding:14px 0;border-bottom:1px solid var(--g100)">
      <div class="fila entre"><b>${esc(o.titulo)}</b><span class="sub">${esc(o.autor)} (${esc(o.rol)}) · ${esc(cat[o.categoria] || o.categoria)} · ${fecha(o.fecha)}</span></div>
      <p style="margin:6px 0 10px">${esc(o.descripcion)}</p>
      <div class="fila"><select name="estado" style="width:170px">${['nueva', 'revisada', 'implementada'].map(e => `<option ${o.estado === e ? 'selected' : ''}>${e}</option>`).join('')}</select>
        <input name="respuesta" value="${esc(o.respuesta || '')}" placeholder="Respuesta para el usuario" style="flex:1;min-width:200px"><button class="btn chico">Guardar</button></div></form>`).join('')
    : vacio('mensaje', 'No hay observaciones.')}</div></div>`;
  v.querySelectorAll('form').forEach(f => f.onsubmit = async e => {
    e.preventDefault();
    await api('/api/admin/observacion', { id: f.dataset.id, ...Object.fromEntries(new FormData(f)) }); aviso('exito', 'Observación actualizada');
  });
}

async function vistaTransacciones(v) {
  const r = await api('/api/admin/transacciones');
  v.innerHTML = `<div class="tarjeta"><div class="encabezado-vista"><h2>Transacciones</h2><span>Total completado: <b>${pesos(r.total)}</b></span></div>
    <div style="margin-top:16px">${r.transacciones.length ? `<div class="tabla-envoltura"><table class="tabla"><tr><th>Fecha</th><th>Usuario</th><th>Rol</th><th>Detalle</th><th>Valor</th><th>Estado</th></tr>
    ${r.transacciones.map(t => `<tr><td>${fecha(t.fecha)} ${hora(t.fecha)}</td><td>${esc(t.usuario_nombre)}</td><td>${esc(t.rol)}</td><td class="sub">${esc(t.detalles)}</td><td>${pesos(t.monto)}</td>
      <td><span class="pildora ${t.estado === 'completado' ? 'verde' : 'naranja'}">${esc(t.estado)}</span></td></tr>`).join('')}</table></div>`
    : vacio('lista', 'Sin transacciones.')}</div></div>`;
}

iniciar().catch(e => aviso('error', 'No se pudo abrir el panel', e.message));
