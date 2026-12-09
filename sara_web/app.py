"""
app.py - Servidor de SARA (Sistema de Gestión Gastronómica SENA).

Sirve la página web (HTML + CSS + JavaScript en la carpeta static/) y una API en JSON que usan:
  • la página web: cuentas, paneles, registro biométrico, historial de ingresos;
  • la Raspberry Pi (sara_camara.py): descarga los vectores faciales y registra cada ingreso.

Ejecutar en el PC:   python app.py      ->  http://localhost:5000
"""

import base64
import logging
import secrets
import socket
import sys
import threading
import webbrowser
from datetime import date, datetime
from functools import wraps

import cv2
import numpy as np
from flask import Flask, jsonify, redirect, request, send_from_directory, session

import ajustes
import db
from reconocimiento import ANCHO, Reconocedor, reducir, similitud

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logging.getLogger("werkzeug").setLevel(logging.WARNING)
log = logging.getLogger("sara")

app = Flask(__name__, static_folder="static", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024   # 6 fotos


def _clave_sesion():
    ajustes.CARPETA_DATOS.mkdir(parents=True, exist_ok=True)
    f = ajustes.CLAVE_SESION_ARCHIVO
    if not f.exists():
        f.write_text(secrets.token_hex(32), encoding="utf-8")
    return f.read_text(encoding="utf-8").strip()


app.secret_key = _clave_sesion()
db.iniciar()
_reconocedor = None
_reconocedor_lock = threading.Lock()


def reconocedor():
    global _reconocedor
    with _reconocedor_lock:
        if _reconocedor is None:
            _reconocedor = Reconocedor()
        return _reconocedor


# ── Utilidades ───────────────────────────────────────────────────────
def error(msg, codigo=400):
    return jsonify(ok=False, error=msg), codigo


def usuario_json(u):
    if u is None:
        return None
    return {"id": u["id"], "nombre": u["nombre"], "primer_nombre": u.primer_nombre, "rol": u["rol"], "ficha": u["ficha"] or "",
            "documento": u["numero_documento"] or "", "login": u["login"] or "", "email": u["email"] or "",
            "programa": u["programa"] or "", "beneficiario": bool(u["beneficiario"]), "activa": u.activa,
            "fecha_registro": u["fecha_registro"], "biometria": u.estado_biometria, "fecha_biometria": u["fecha_biometria"],
            "biometria_pendiente": u.biometria_pendiente}


def usuario_actual():
    uid = session.get("uid")
    return db.usuario(uid) if uid else None


def requiere(*roles):
    def deco(f):
        @wraps(f)
        def envoltura(*a, **k):
            u = usuario_actual()
            if u is None:
                return error("Inicia sesión para continuar.", 401)
            if roles and u["rol"] not in roles:
                return error("No tienes permiso para esta acción.", 403)
            return f(u, *a, **k)
        return envoltura
    return deco


def requiere_camara(f):
    """Solo la Raspberry (con la clave de cámara) puede leer vectores y registrar ingresos."""
    @wraps(f)
    def envoltura(*a, **k):
        clave = request.headers.get("X-Clave-Camara", "")
        if not secrets.compare_digest(clave, db.clave_camara()):
            return error("Clave de cámara incorrecta.", 403)
        return f(*a, **k)
    return envoltura


def datos():
    return request.get_json(silent=True) or request.form.to_dict()


def verdadero(v):
    return v in (True, 1, "1", "true", "on")


# ══ Páginas ══════════════════════════════════════════════════════════
@app.get("/")
def inicio():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/panel")
def pagina_panel():
    return send_from_directory(app.static_folder, "panel.html") if usuario_actual() else redirect("/login.html")


@app.get("/registro")
def pagina_registro():
    return send_from_directory(app.static_folder, "registro.html") if usuario_actual() else redirect("/login.html")


# ══ Datos públicos (portada) ═════════════════════════════════════════
@app.get("/api/publico")
def api_publico():
    return jsonify(menu=db.menu_actual() if db.menu_publicado() else None, precio=db.precio_almuerzo(),
                   aforo_maximo=db.AFORO_MAXIMO, aforo_actual=sum(1 for a in db.accesos(True) if a["permitido"]),
                   abierto=db.horario_reservas(), modo_presentacion=db.modo_presentacion(), hay_admin=db.hay_administrador())


# ══ Cuentas ══════════════════════════════════════════════════════════
@app.get("/api/yo")
def api_yo():
    return jsonify(usuario=usuario_json(usuario_actual()), modo_presentacion=db.modo_presentacion())


@app.post("/api/login")
def api_login():
    d = datos()
    rol = d.get("rol") if d.get("rol") in db.ROLES else "Aprendiz"
    u, e = db.iniciar_sesion(rol, d.get("identificador", ""), d.get("ficha", ""), d.get("clave", ""))
    if not u:
        return error(e)
    session.clear()
    session["uid"] = u["id"]
    return jsonify(ok=True, usuario=usuario_json(u))


@app.post("/api/crear")
def api_crear():
    d = datos()
    rol = d.get("rol") if d.get("rol") in db.ROLES else "Aprendiz"
    uid, e = db.crear_cuenta(rol, d.get("nombre", ""), d.get("correo", ""), d.get("clave", ""), d.get("confirmacion", ""),
                             d.get("ficha", ""), d.get("tipo_doc", "CC"), d.get("documento", ""), d.get("login", ""))
    if not uid:
        return error(e)
    session.clear()
    session["uid"] = uid
    return jsonify(ok=True, usuario=usuario_json(db.usuario(uid)))


@app.post("/api/recuperar")
def api_recuperar():
    d = datos()
    e = db.restablecer_clave(d.get("correo", ""), d.get("identificador", ""), d.get("clave", ""), d.get("confirmacion", ""))
    return error(e) if e else jsonify(ok=True)


@app.post("/api/salir")
def api_salir():
    session.clear()
    return jsonify(ok=True)


@app.post("/api/modo")
@requiere()
def api_modo(u):
    db.set_modo_presentacion(verdadero(datos().get("activo")))
    return jsonify(ok=True, modo_presentacion=db.modo_presentacion())


# ══ Aprendiz e instructor ════════════════════════════════════════════
@app.get("/api/menu")
@requiere()
def api_menu(u):
    return jsonify(menu=db.menu_actual() if db.menu_publicado() else None)


@app.get("/api/reserva")
@requiere()
def api_reserva(u):
    return jsonify(reserva=db.reserva_de_hoy(u["id"]), abierto=db.horario_reservas(), menu_publicado=db.menu_publicado(),
                   menu=db.menu_actual(), precio=db.precio_para(u), modo_presentacion=db.modo_presentacion(),
                   referencia=f"SARA-{u['ficha'] or u['id']}-{date.today():%Y%m%d}")


@app.post("/api/reservar")
@requiere("Aprendiz", "Instructor")
def api_reservar(u):
    if not db.horario_reservas():
        return error("Solo puedes reservar entre 7:00 a. m. y 9:00 a. m. (o activa el Modo presentación).")
    if not db.menu_publicado():
        return error("El administrador aún no ha publicado el menú del día.")
    if db.reserva_de_hoy(u["id"]):
        return error("Ya reservaste hoy: solo puedes reservar un almuerzo por día.")
    if u.biometria_pendiente:
        return error("Primero registra tu rostro: sin el registro biométrico no puedes acceder al comedor.")
    if u["rol"] == "Instructor":
        db.reservar_a_credito(u)
    else:
        db.reservar(u)
    return jsonify(ok=True, reserva=db.reserva_de_hoy(u["id"]))


@app.get("/api/historial")
@requiere()
def api_historial(u):
    return jsonify(reservas=db.reservas(u["id"]), accesos=[a for a in db.accesos(limite=1000) if a["usuario_id"] == u["id"]][:50])


@app.get("/api/deuda")
@requiere("Instructor")
def api_deuda(u):
    d = db.deudas(u["id"])
    return jsonify(deudas=d, pendiente=sum(x["monto"] for x in d if not x["pagado"]))


@app.get("/api/observaciones")
@requiere()
def api_observaciones(u):
    todas = u["rol"] == "Administrador"
    return jsonify(observaciones=db.observaciones(None if todas else u["id"]), categorias=db.CATEGORIAS_OBS)


@app.post("/api/observaciones")
@requiere("Aprendiz", "Instructor")
def api_nueva_observacion(u):
    d = datos()
    titulo, desc = d.get("titulo", "").strip(), d.get("descripcion", "").strip()
    if not titulo or not desc:
        return error("Escribe el título y la descripción.")
    db.guardar_observacion({"usuario_id": u["id"], "autor": u["nombre"], "rol": u["rol"].lower(),
                            "categoria": d.get("categoria", "otro"), "titulo": titulo[:80], "descripcion": desc})
    return jsonify(ok=True)


# ══ Registro biométrico (4 a 6 fotos -> vectores) ════════════════════
def _decodificar(foto):
    if "," in foto[:100]:
        foto = foto.split(",", 1)[1]
    img = cv2.imdecode(np.frombuffer(base64.b64decode(foto), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("no es una imagen")
    return img


@app.post("/api/biometria/revisar")
@requiere()
def api_biometria_revisar(u):
    """Revisa UNA foto apenas se toma y dice si sirve (y dónde está la cara)."""
    try:
        img = _decodificar(datos().get("foto", ""))
    except Exception:
        return error("La imagen no se pudo leer.")
    r, _, problema = reconocedor().revisar_foto(img)
    escala = img.shape[1] / ANCHO
    return jsonify(ok=not problema, problema=problema, caja=[round(v * escala) for v in r.caja] if r else None,
                   ojos=bool(r and r.ojos_reales))


@app.post("/api/biometria")
@requiere()
def api_biometria(u):
    d = request.get_json(silent=True) or {}
    objetivo = u
    if d.get("usuario") and d["usuario"] != u["id"]:
        if u["rol"] != "Administrador":
            return error("Solo el administrador puede registrar el rostro de otra persona.", 403)
        objetivo = db.usuario(d["usuario"])
        if objetivo is None:
            return error("Usuario no encontrado.", 404)
    if not d.get("consentimiento"):
        return error("Debes aceptar la autorización de datos biométricos (Ley 1581 de 2012).")
    fotos = d.get("fotos") or []
    if not ajustes.FOTOS_MINIMAS <= len(fotos) <= ajustes.FOTOS_MAXIMAS:
        return error(f"Se necesitan entre {ajustes.FOTOS_MINIMAS} y {ajustes.FOTOS_MAXIMAS} fotos.")
    rec = reconocedor()
    vectores, imagenes, problemas = [], [], []
    for i, f in enumerate(fotos, 1):
        try:
            img = _decodificar(f)
        except Exception:
            problemas.append(f"Foto {i}: no se pudo leer")
            continue
        r, v, p = rec.revisar_foto(img)
        if p:
            problemas.append(f"Foto {i}: {p}")
        else:
            vectores.append(v)
            imagenes.append((reducir(img), r))
    if len(vectores) < ajustes.FOTOS_MINIMAS:
        return error(f"Solo {len(vectores)} foto(s) sirven; se necesitan al menos {ajustes.FOTOS_MINIMAS}. " + " · ".join(problemas))
    # 1) Todas las fotos deben ser de la misma persona.
    if min(similitud(vectores[0], v) for v in vectores[1:]) < ajustes.SIMILITUD_MISMA_PERSONA:
        return error("Las fotos no parecen de la misma persona (o la cara se tapó). Repite el registro con una sola persona.")
    # 2) El rostro no debe estar registrado en otra cuenta.
    otros = {}
    for uid, v in db.cargar_rostros():
        if uid != objetivo["id"]:
            otros.setdefault(uid, []).append(v)
    for uid, vs in otros.items():
        if max(similitud(a, b) for a in vectores for b in vs) >= ajustes.SIMILITUD_DUPLICADO:
            o = db.usuario(uid)
            return error(f"Este rostro ya está registrado en la cuenta de {o['nombre'] if o else 'otro usuario'}.")
    # 3) Guardar los vectores (y las caras alineadas de 112x112, por si luego se entrena otro modelo).
    db.guardar_biometria(objetivo["id"], vectores)
    if ajustes.GUARDAR_FOTOS:
        try:
            carpeta = ajustes.CARPETA_FOTOS / db.nombre_carpeta(objetivo)
            carpeta.mkdir(parents=True, exist_ok=True)
            for viejo in carpeta.glob("*.jpg"):
                viejo.unlink()
            for i, (img, r) in enumerate(imagenes, 1):
                cv2.imwrite(str(carpeta / f"cara_{i}.jpg"), rec.alinear(img, r))
        except OSError as exc:
            log.warning("No se pudieron guardar las fotos: %s", exc)
    return jsonify(ok=True, vectores=len(vectores), descartadas=problemas)


# ══ Administrador ════════════════════════════════════════════════════
@app.get("/api/admin/resumen")
@requiere("Administrador")
def api_admin_resumen(u):
    todos = db.usuarios()
    acc = db.accesos(True)
    return jsonify(n_usuarios=len(todos), n_aprendices=sum(1 for x in todos if x["rol"] == "Aprendiz"),
                   n_instructores=sum(1 for x in todos if x["rol"] == "Instructor"),
                   n_biometria=sum(1 for x in todos if x.tiene_biometria), n_pendientes=sum(1 for x in todos if x.biometria_pendiente),
                   reservas_hoy=len([r for r in db.reservas(solo_hoy=True) if r["estado"] != "cancelado"]),
                   ingresos_hoy=sum(1 for a in acc if a["permitido"]), rechazos_hoy=sum(1 for a in acc if not a["permitido"]),
                   recaudo_hoy=sum(t["monto"] for t in db.transacciones() if t["fecha"][:10] == db.hoy_txt() and t["estado"] == "completado"),
                   camara=db.estado_camara())


@app.get("/api/accesos")
@requiere("Administrador")
def api_accesos(u):
    l = db.accesos(request.args.get("filtro", "hoy") == "hoy", 300)
    return jsonify(accesos=l, permitidos=sum(1 for a in l if a["permitido"]), denegados=sum(1 for a in l if not a["permitido"]),
                   camara=db.estado_camara())


@app.get("/api/admin/cuentas")
@requiere("Administrador")
def api_admin_cuentas(u):
    return jsonify(cuentas=[usuario_json(x) for x in db.usuarios()], yo=u["id"])


@app.post("/api/admin/rol")
@requiere("Administrador")
def api_admin_rol(u):
    d = datos()
    x = db.usuario(d.get("id", ""))
    nuevo = d.get("rol") or None
    if not x or nuevo not in (None, *db.ROLES):
        return error("Datos inválidos.")
    if x["id"] == u["id"]:
        return error("No puedes cambiar tu propio rol.")
    x = dict(x)
    x["rol"] = nuevo
    db.guardar_usuario(x)
    return jsonify(ok=True)


@app.post("/api/admin/beneficiario")
@requiere("Administrador")
def api_admin_beneficiario(u):
    x = db.usuario(datos().get("id", ""))
    if not x:
        return error("Usuario no encontrado.", 404)
    x = dict(x)
    x["beneficiario"] = 0 if x["beneficiario"] else 1
    db.guardar_usuario(x)
    return jsonify(ok=True)


@app.post("/api/admin/borrar-rostro")
@requiere("Administrador")
def api_admin_borrar_rostro(u):
    x = db.usuario(datos().get("id", ""))
    if not x:
        return error("Usuario no encontrado.", 404)
    db.borrar_rostros(x["id"])
    return jsonify(ok=True)


@app.get("/api/admin/menus")
@requiere("Administrador")
def api_admin_menus(u):
    return jsonify(actual=db.menu_actual(), historial=db.historial_menus(), tipos=db.TIPOS_PLATO)


@app.post("/api/admin/menu")
@requiere("Administrador")
def api_admin_menu(u):
    platos = [(p.get("tipo", ""), p.get("nombre", "").strip(), [i.strip() for i in p.get("ingredientes", []) if i.strip()])
              for p in (request.get_json(silent=True) or {}).get("platos", [])]
    if not any(p[1] for p in platos):
        return error("Escribe al menos un plato.")
    db.publicar_menu(platos)
    return jsonify(ok=True)


@app.get("/api/admin/config")
@requiere("Administrador")
def api_admin_config(u):
    return jsonify(precio_almuerzo=db.precio_almuerzo(), precio_visitante=db.precio_visitante(),
                   modo_presentacion=db.modo_presentacion(),
                   reglas=[{"clave": k, "texto": t, "activa": db.regla(k)} for k, (t, _) in db.REGLAS.items()])


@app.post("/api/admin/config")
@requiere("Administrador")
def api_admin_guardar_config(u):
    d = request.get_json(silent=True) or {}
    try:
        if "precio_almuerzo" in d:
            db.guardar_config("precio_almuerzo", float(d["precio_almuerzo"]))
        if "precio_visitante" in d:
            db.guardar_config("precio_visitante", float(d["precio_visitante"]))
    except (TypeError, ValueError):
        return error("Escribe precios válidos (solo números).")
    for k in db.REGLAS:
        if k in d:
            db.set_regla(k, verdadero(d[k]))
    return jsonify(ok=True)


@app.get("/api/admin/aforo")
@requiere("Administrador")
def api_admin_aforo(u):
    return jsonify(intervalos=db.intervalos_aforo(), maximo=db.AFORO_MAXIMO,
                   almuerzos=len([r for r in db.reservas(solo_hoy=True) if r["estado"] != "cancelado"]))


@app.get("/api/admin/deudas")
@requiere("Administrador")
def api_admin_deudas(u):
    d = db.deudas()
    return jsonify(deudas=d, pendiente=sum(x["monto"] for x in d if not x["pagado"]))


@app.post("/api/admin/deudas")
@requiere("Administrador")
def api_admin_pagar(u):
    db.marcar_pagado((request.get_json(silent=True) or {}).get("ids", []))
    return jsonify(ok=True)


@app.post("/api/admin/observacion")
@requiere("Administrador")
def api_admin_observacion(u):
    d = datos()
    o = db.observacion(d.get("id", ""))
    if not o:
        return error("Observación no encontrada.", 404)
    o["estado"] = d.get("estado", o["estado"])
    o["respuesta"] = d.get("respuesta", o["respuesta"] or "").strip()
    db.guardar_observacion(o)
    return jsonify(ok=True)


@app.get("/api/admin/transacciones")
@requiere("Administrador")
def api_admin_transacciones(u):
    t = db.transacciones()
    return jsonify(transacciones=t[:300], total=sum(x["monto"] for x in t if x["estado"] == "completado"))


@app.get("/api/admin/camara")
@requiere("Administrador")
def api_admin_camara(u):
    return jsonify(clave=db.clave_camara(), ips=_ips(), puerto=ajustes.PUERTO, estado=db.estado_camara(),
                   personas=len({uid for uid, _ in db.cargar_rostros()}))


# ══ API de la Raspberry Pi (cámara del comedor) ══════════════════════
@app.get("/api/camara/vectores")
@requiere_camara
def api_camara_vectores():
    """Vectores faciales de todas las personas registradas (la Raspberry los compara con lo que ve la cámara)."""
    usuarios = {u["id"]: u for u in db.usuarios()}
    personas = {}
    for uid, v in db.cargar_rostros():
        if uid in usuarios:
            p = personas.setdefault(uid, {"id": uid, "nombre": usuarios[uid]["nombre"], "vectores": []})
            p["vectores"].append([round(float(x), 6) for x in v])
    return jsonify(personas=list(personas.values()))


@app.post("/api/camara/acceso")
@requiere_camara
def api_camara_acceso():
    """La Raspberry reconoció (o no) a alguien: se aplican las reglas, se guarda en el historial y se responde."""
    d = request.get_json(silent=True) or {}
    detalle = str(d.get("detalle", ""))[:300]
    u = db.usuario(d["usuario_id"]) if d.get("usuario_id") else None
    if u is None:
        motivo = "Rostro no registrado. Regístralo en la página de SARA."
        db.guardar_acceso("", "Rostro no registrado", False, f"{motivo} · {detalle}", "facial")
        return jsonify(permitido=False, titulo="Acceso denegado", nombre="", dato="", motivo=motivo)
    permitido, motivo = db.evaluar_acceso(u)
    try:
        sim = f"Coincidencia {float(d.get('similitud')) * 100:.0f} % · "
    except (TypeError, ValueError):
        sim = ""
    db.guardar_acceso(u["id"], u["nombre"], permitido, sim + (detalle if permitido else f"{motivo} · {detalle}"), "facial")
    dato = (f"Aprendiz · Ficha {u['ficha']}" if u["ficha"] else "Aprendiz") if u["rol"] == "Aprendiz" else (u["rol"] or "Sin rol")
    return jsonify(permitido=permitido, titulo="¡Siga! Acceso permitido" if permitido else "Acceso denegado",
                   nombre=u["nombre"], dato=dato, motivo=motivo)


@app.post("/api/camara/latido")
@requiere_camara
def api_camara_latido():
    """La Raspberry avisa que sigue conectada; recibe los últimos ingresos de hoy."""
    db.latido_camara(str((request.get_json(silent=True) or {}).get("info", "Raspberry Pi"))[:200])
    return jsonify(ok=True, historial=[{"nombre": a["nombre"], "hora": a["hora"][11:16], "permitido": bool(a["permitido"])}
                                       for a in db.accesos(True, 6)])


def _ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return ips


if __name__ == "__main__":
    url = f"http://localhost:{ajustes.PUERTO}"
    print("\n  SARA lista.")
    print(f"  En este equipo:      {url}")
    for ip in _ips():
        print(f"  Desde la Raspberry:  http://{ip}:{ajustes.PUERTO}")
    print(f"  Clave de la cámara:  {db.clave_camara()}")
    print("  Para detener: Ctrl + C\n")
    try:
        reconocedor()
    except Exception as exc:
        print(f"  ⚠ Reconocimiento facial no disponible: {exc}")
    if "--sin-navegador" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    app.run(host="0.0.0.0", port=ajustes.PUERTO, threaded=True, debug=False)
