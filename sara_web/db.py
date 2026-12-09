"""
db.py - Base de datos SQLite de SARA (port de Almacen.cs + BD.cs).

Usa las MISMAS tablas y formatos que la versión C#, así que el archivo sara.db de
%LOCALAPPDATA%\\SARA en Windows se puede copiar a la carpeta datos/ y seguir usándolo.
Fechas: texto "yyyy-MM-dd HH:mm:ss". Huellas faciales: BLOB de float32.
"""

import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta

import numpy as np

import ajustes
import seguridad

FORMATO = "%Y-%m-%d %H:%M:%S"
ROLES = ("Aprendiz", "Instructor", "Administrador")
CATEGORIAS_OBS = [("menu", "Menú y alimentación"), ("servicio", "Servicio"), ("instalaciones", "Instalaciones"),
                  ("horario", "Horarios"), ("otro", "Otro")]
TIPOS_PLATO = ["Sopa", "Plato fuerte", "Acompañante", "Bebida"]

INICIO_RESERVAS, FIN_RESERVAS = (7, 0), (9, 0)
INICIO_ALMUERZO, FIN_ALMUERZO = (12, 0), (13, 30)
AFORO_MAXIMO = 110


def F(d: datetime) -> str:
    return d.strftime(FORMATO)


def P(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s[:19], FORMATO)
    except ValueError:
        return None


def hoy_txt() -> str:
    return date.today().strftime("%Y-%m-%d")


def nuevo_id(prefijo="", largo=8) -> str:
    return prefijo + uuid.uuid4().hex[:largo]


@contextmanager
def conexion():
    ajustes.CARPETA_DATOS.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(ajustes.RUTA_BD, timeout=5)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA busy_timeout=4000")
        yield c
        c.commit()
    finally:
        c.close()


def _filas(sql, *p):
    with conexion() as c:
        return [dict(r) for r in c.execute(sql, p).fetchall()]


def _fila(sql, *p):
    l = _filas(sql, *p)
    return l[0] if l else None


def _ejecutar(sql, *p):
    with conexion() as c:
        c.execute(sql, p)


def iniciar():
    with conexion() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
            CREATE TABLE IF NOT EXISTS usuarios (
                id TEXT PRIMARY KEY, nombre TEXT NOT NULL, rol TEXT, ficha TEXT, tipo_documento TEXT, numero_documento TEXT,
                email TEXT, login TEXT, programa TEXT, beneficiario INTEGER NOT NULL DEFAULT 0, fecha_registro TEXT,
                fecha_biometria TEXT, consentimiento INTEGER NOT NULL DEFAULT 0, clave TEXT);
            CREATE TABLE IF NOT EXISTS rostros (
                usuario_id TEXT NOT NULL, indice INTEGER NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (usuario_id, indice));
            CREATE TABLE IF NOT EXISTS reservas (
                id TEXT PRIMARY KEY, usuario_id TEXT NOT NULL, fecha TEXT NOT NULL, menu TEXT, monto REAL NOT NULL,
                estado TEXT NOT NULL, hora TEXT, ingreso_facial INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS accesos (
                id TEXT PRIMARY KEY, usuario_id TEXT, nombre TEXT NOT NULL, hora TEXT NOT NULL, permitido INTEGER NOT NULL,
                detalle TEXT, manual INTEGER NOT NULL DEFAULT 0, metodo TEXT);
            CREATE TABLE IF NOT EXISTS config (clave TEXT PRIMARY KEY, valor TEXT);
            CREATE INDEX IF NOT EXISTS ix_reservas_usuario ON reservas(usuario_id, fecha);
            CREATE INDEX IF NOT EXISTS ix_accesos_hora ON accesos(hora);
            CREATE TABLE IF NOT EXISTS productos (
                id TEXT PRIMARY KEY, nombre TEXT NOT NULL, categoria TEXT NOT NULL, origen TEXT NOT NULL, proveedor TEXT,
                cantidad REAL NOT NULL, unidad TEXT NOT NULL, stock_minimo REAL NOT NULL, vence TEXT, lote TEXT,
                ingreso TEXT NOT NULL, observaciones TEXT);
            CREATE TABLE IF NOT EXISTS mermas (
                id TEXT PRIMARY KEY, producto_id TEXT, producto TEXT NOT NULL, categoria TEXT, cantidad REAL NOT NULL,
                unidad TEXT, razon TEXT NOT NULL, fecha TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS menus (id TEXT PRIMARY KEY, fecha TEXT NOT NULL, actual INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS menu_platos (
                menu_id TEXT NOT NULL REFERENCES menus(id) ON DELETE CASCADE, orden INTEGER NOT NULL, tipo TEXT NOT NULL,
                nombre TEXT NOT NULL, ingredientes TEXT, PRIMARY KEY (menu_id, orden));
            CREATE TABLE IF NOT EXISTS deudas (
                id TEXT PRIMARY KEY, instructor_id TEXT NOT NULL, instructor TEXT NOT NULL, programa TEXT, fecha TEXT NOT NULL,
                menu TEXT, monto REAL NOT NULL, pagado INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS transacciones (
                id TEXT PRIMARY KEY, tipo TEXT NOT NULL, usuario_id TEXT, usuario_nombre TEXT, rol TEXT, monto REAL NOT NULL,
                fecha TEXT NOT NULL, detalles TEXT, estado TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS observaciones (
                id TEXT PRIMARY KEY, usuario_id TEXT, autor TEXT, rol TEXT, categoria TEXT NOT NULL, titulo TEXT NOT NULL,
                descripcion TEXT NOT NULL, estado TEXT NOT NULL, fecha TEXT NOT NULL, respuesta TEXT);
            CREATE TABLE IF NOT EXISTS visitantes (
                id TEXT PRIMARY KEY, nombre TEXT NOT NULL, tipo_documento TEXT NOT NULL, numero_documento TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS visitante_almuerzos (
                visitante_id TEXT NOT NULL REFERENCES visitantes(id) ON DELETE CASCADE, fecha TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS produccion (
                fecha TEXT PRIMARY KEY, preparados INTEGER NOT NULL, entregados INTEGER NOT NULL, desperdicio INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS grupos (
                ficha TEXT PRIMARY KEY, tipo TEXT NOT NULL, programa TEXT, instructor TEXT, vocero TEXT,
                presentes INTEGER NOT NULL DEFAULT 0, fecha_presentes TEXT);
            CREATE INDEX IF NOT EXISTS ix_deudas_instructor ON deudas(instructor_id);
            CREATE INDEX IF NOT EXISTS ix_transacciones_fecha ON transacciones(fecha);
        """)
        cols = [r[1] for r in c.execute("PRAGMA table_info(usuarios)")]
        if "clave" not in cols:
            c.execute("ALTER TABLE usuarios ADD COLUMN clave TEXT")


# ── Configuración compartida ─────────────────────────────────────────
def leer_config(clave, defecto=None):
    f = _fila("SELECT valor FROM config WHERE clave=?", clave)
    return f["valor"] if f and f["valor"] is not None else defecto


def guardar_config(clave, valor):
    _ejecutar("INSERT INTO config (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
              clave, str(valor))


def modo_presentacion() -> bool:
    return leer_config("modo_presentacion") == "1"


def set_modo_presentacion(v: bool):
    guardar_config("modo_presentacion", "1" if v else "0")


# Reglas de acceso que el administrador puede activar. Para las pruebas vienen apagadas:
# así basta con registrar el rostro para que la cámara dé acceso.
REGLAS = {
    "exigir_reserva": ("Exigir reserva del día", False),
    "un_ingreso_por_dia": ("Solo un ingreso por día", False),
    "validar_horario": ("Validar horario de almuerzo (12:00 m. – 1:30 p. m.)", False),
}


def regla(nombre) -> bool:
    return leer_config("regla_" + nombre, "1" if REGLAS[nombre][1] else "0") == "1"


def set_regla(nombre, v: bool):
    guardar_config("regla_" + nombre, "1" if v else "0")


def clave_camara() -> str:
    """Clave que la Raspberry debe enviar para leer los vectores y registrar ingresos."""
    c = leer_config("clave_camara")
    if not c:
        c = uuid.uuid4().hex[:10]
        guardar_config("clave_camara", c)
    return c


def latido_camara(info: str):
    guardar_config("camara_latido", F(datetime.now()) + "|" + info)


def estado_camara():
    v = leer_config("camara_latido")
    if not v or "|" not in v:
        return {"conectada": False, "ultima": None, "info": ""}
    fecha, info = v.split("|", 1)
    d = P(fecha)
    return {"conectada": bool(d and (datetime.now() - d).total_seconds() < 30), "ultima": fecha, "info": info}


def precio_almuerzo() -> float:
    try:
        return float(leer_config("precio_almuerzo", "5000"))
    except ValueError:
        return 5000.0


def precio_visitante() -> float:
    try:
        return float(leer_config("precio_visitante", "8000"))
    except ValueError:
        return 8000.0


def _entre(ini, fin, t=None):
    t = t or datetime.now()
    m = t.hour * 60 + t.minute
    return ini[0] * 60 + ini[1] <= m < fin[0] * 60 + fin[1]


def horario_reservas() -> bool:
    return modo_presentacion() or _entre(INICIO_RESERVAS, FIN_RESERVAS)


def en_horario_almuerzo() -> bool:
    t = datetime.now()
    m = t.hour * 60 + t.minute
    return INICIO_ALMUERZO[0] * 60 + INICIO_ALMUERZO[1] <= m <= FIN_ALMUERZO[0] * 60 + FIN_ALMUERZO[1]


# ── Usuarios ─────────────────────────────────────────────────────────
class Usuario(dict):
    """Fila de la tabla usuarios con las propiedades de Usuario.cs."""
    __getattr__ = dict.get

    @property
    def activa(self):
        return bool(self.get("clave"))

    @property
    def primer_nombre(self):
        return (self["nombre"] or "").split(" ")[0]

    @property
    def requiere_biometria(self):
        return self.get("rol") in ("Aprendiz", "Instructor")

    @property
    def tiene_biometria(self):
        return bool(self.get("fecha_biometria"))

    @property
    def biometria_pendiente(self):
        return self.requiere_biometria and not self.tiene_biometria

    @property
    def estado_biometria(self):
        return "No aplica" if not self.requiere_biometria else "Registrada" if self.tiene_biometria else "Pendiente"

    @property
    def nombre_rol(self):
        return self.get("rol") or "Sin rol"


def usuarios() -> list[Usuario]:
    return [Usuario(r) for r in _filas("SELECT * FROM usuarios ORDER BY fecha_registro")]


def usuario(uid) -> Usuario | None:
    f = _fila("SELECT * FROM usuarios WHERE id=?", uid)
    return Usuario(f) if f else None


def guardar_usuario(u: dict):
    d = {"ficha": "", "tipo_documento": "CC", "numero_documento": "", "email": "", "login": "", "programa": "",
         "beneficiario": 0, "fecha_registro": F(datetime.combine(date.today(), datetime.min.time())),
         "fecha_biometria": None, "consentimiento": 0, "clave": None, "rol": None}
    d.update(u)
    d.setdefault("id", nuevo_id())
    _guardar_usuario_sql(d)
    return d["id"]


def _guardar_usuario_sql(d):
    campos = ["id", "nombre", "rol", "ficha", "tipo_documento", "numero_documento", "email", "login", "programa",
              "beneficiario", "fecha_registro", "fecha_biometria", "consentimiento", "clave"]
    valores = [d.get(k) for k in campos]
    set_ = ", ".join(f"{k}=excluded.{k}" for k in campos[1:])
    _ejecutar(f"INSERT INTO usuarios ({', '.join(campos)}) VALUES ({', '.join('?' * len(campos))}) "
              f"ON CONFLICT(id) DO UPDATE SET {set_}", *valores)


def hay_administrador() -> bool:
    return any(u["rol"] == "Administrador" and u.activa for u in usuarios())


_bloqueos: dict[str, tuple[int, float]] = {}
_bloqueo_lock = threading.Lock()


def iniciar_sesion(rol, identificador, ficha, clave):
    """Devuelve (usuario, error). Aprendiz: documento + ficha + clave. Otros: usuario o correo + clave."""
    identificador = identificador.strip()
    llave = f"{rol}:{identificador.lower()}"
    with _bloqueo_lock:
        fallos, hasta = _bloqueos.get(llave, (0, 0))
        if hasta > time.time():
            minutos = int((hasta - time.time()) // 60) + 1
            return None, f"Demasiados intentos fallidos. Espera {minutos} minuto(s) e inténtalo de nuevo."
    todos = usuarios()
    if rol == "Aprendiz":
        u = next((x for x in todos if x["rol"] == "Aprendiz" and x["numero_documento"] == identificador), None)
    else:
        i = identificador.lower()
        u = next((x for x in todos if x["rol"] == rol and ((x["login"] or "").lower() == i or (x["email"] or "").lower() == i)), None)
    if u is not None and not u.activa:
        return None, ("Tu cuenta fue cargada por administración pero aún no está activada. "
                      "Entra a «Crear cuenta» con tus datos para definir tu contraseña.")
    ok = u is not None and seguridad.verificar(clave, u["clave"]) and (rol != "Aprendiz" or u["ficha"] == ficha.strip())
    if not ok:
        with _bloqueo_lock:
            fallos = _bloqueos.get(llave, (0, 0))[0] + 1
            _bloqueos[llave] = (0, time.time() + 120) if fallos >= 5 else (fallos, 0)
        e = "Documento, ficha o contraseña incorrectos." if rol == "Aprendiz" else "Usuario o contraseña incorrectos."
        if fallos >= 5:
            e += " La cuenta quedó bloqueada 2 minutos."
        return None, e
    with _bloqueo_lock:
        _bloqueos.pop(llave, None)
    return u, ""


def crear_cuenta(rol, nombre, correo, clave, confirmacion, ficha="", tipo_doc="CC", documento="", login=""):
    """Crea la cuenta o activa una cargada por administración. Devuelve (usuario_id, error)."""
    nombre, correo, ficha, documento, login = (s.strip() for s in (nombre, correo, ficha, documento, login))
    todos = usuarios()
    if rol == "Administrador" and any(u["rol"] == "Administrador" and u.activa for u in todos):
        return None, "Las cuentas de administrador solo las asigna otro administrador (Gestión → Cuentas)."
    e = seguridad.validar_nombre(nombre)
    if not e and rol == "Aprendiz":
        e = seguridad.validar_ficha(ficha) or seguridad.validar_documento(documento)
    if not e and rol != "Aprendiz":
        e = seguridad.validar_usuario(login)
    e = e or seguridad.validar_correo(correo) or seguridad.validar_clave(clave, confirmacion)
    if e:
        return None, e
    if rol == "Aprendiz":
        existente = next((x for x in todos if x["numero_documento"] == documento), None)
    else:
        existente = next((x for x in todos if (x["login"] or "").lower() == login.lower()), None)
    if existente and existente.activa:
        return None, "Ya existe una cuenta con ese número de documento." if rol == "Aprendiz" else "Ese nombre de usuario ya está en uso."
    if existente and existente["rol"] and existente["rol"] != rol:
        return None, f"Ese {'documento' if rol == 'Aprendiz' else 'usuario'} está registrado con otro rol."
    if any(x is not existente and x.activa and (x["email"] or "").lower() == correo.lower() for x in todos):
        return None, "Ese correo electrónico ya está registrado en otra cuenta."
    u = existente or next((x for x in todos if not x.activa and (x["email"] or "").lower() == correo.lower()
                           and x["rol"] in (None, rol)), None) or Usuario(id=nuevo_id())
    u = dict(u)
    u.update(rol=rol, nombre=nombre, email=correo, clave=seguridad.hash_clave(clave))
    if rol == "Aprendiz":
        u.update(ficha=ficha, tipo_documento=tipo_doc, numero_documento=documento)
    else:
        u["login"] = login
        if rol == "Instructor" and not u.get("programa"):
            u["programa"] = "Tecnología en Gastronomía"
    guardar_usuario(u)
    return u["id"], ""


def restablecer_clave(correo, identificador, clave, confirmacion) -> str:
    correo, identificador = correo.strip().lower(), identificador.strip()
    u = next((x for x in usuarios() if x.activa and (x["email"] or "").lower() == correo
              and (x["numero_documento"] == identificador or (x["login"] or "").lower() == identificador.lower())), None)
    if u is None:
        return "No encontramos una cuenta con ese correo y ese documento o usuario."
    e = seguridad.validar_clave(clave, confirmacion)
    if e:
        return e
    u = dict(u)
    u["clave"] = seguridad.hash_clave(clave)
    guardar_usuario(u)
    return ""


# ── Huellas faciales (vectores float32 de SFace) ─────────────────────
def guardar_rostros(uid, vectores):
    with conexion() as c:
        c.execute("DELETE FROM rostros WHERE usuario_id=?", (uid,))
        for i, v in enumerate(vectores):
            c.execute("INSERT INTO rostros (usuario_id, indice, vector) VALUES (?, ?, ?)",
                      (uid, i, np.asarray(v, dtype="<f4").tobytes()))


def borrar_rostros(uid):
    _ejecutar("DELETE FROM rostros WHERE usuario_id=?", uid)
    u = usuario(uid)
    if u:
        u = dict(u)
        u["fecha_biometria"] = None
        guardar_usuario(u)


def cargar_rostros():
    return [(r["usuario_id"], np.frombuffer(r["vector"], dtype="<f4")) for r in _filas("SELECT usuario_id, vector FROM rostros")]


def guardar_biometria(uid, huellas):
    guardar_rostros(uid, huellas)
    u = dict(usuario(uid))
    u["fecha_biometria"] = F(datetime.now())
    u["consentimiento"] = 1
    guardar_usuario(u)


# ── Reservas, transacciones, deudas ─────────────────────────────────
def reservas(uid=None, solo_hoy=False):
    sql, p = "SELECT * FROM reservas WHERE 1=1", []
    if uid:
        sql += " AND usuario_id=?"
        p.append(uid)
    if solo_hoy:
        sql += " AND substr(fecha,1,10)=?"
        p.append(hoy_txt())
    return _filas(sql + " ORDER BY hora DESC", *p)


def reserva_de_hoy(uid):
    return next((r for r in reservas(uid, True) if r["estado"] != "cancelado"), None)


def guardar_reserva(r):
    campos = ["id", "usuario_id", "fecha", "menu", "monto", "estado", "hora", "ingreso_facial"]
    set_ = ", ".join(f"{k}=excluded.{k}" for k in campos[1:])
    _ejecutar(f"INSERT INTO reservas ({', '.join(campos)}) VALUES ({', '.join('?' * len(campos))}) "
              f"ON CONFLICT(id) DO UPDATE SET {set_}", *[r.get(k) for k in campos])


def guardar_transaccion(t):
    d = {"id": nuevo_id("trx-"), "tipo": "almuerzo", "rol": "aprendiz", "fecha": F(datetime.now()), "detalles": "",
         "estado": "completado"}
    d.update(t)
    campos = ["id", "tipo", "usuario_id", "usuario_nombre", "rol", "monto", "fecha", "detalles", "estado"]
    set_ = ", ".join(f"{k}=excluded.{k}" for k in campos[1:])
    _ejecutar(f"INSERT INTO transacciones ({', '.join(campos)}) VALUES ({', '.join('?' * len(campos))}) "
              f"ON CONFLICT(id) DO UPDATE SET {set_}", *[d.get(k) for k in campos])


def transacciones():
    return _filas("SELECT * FROM transacciones ORDER BY fecha DESC")


def precio_para(u) -> float:
    return 0.0 if u.get("beneficiario") else precio_almuerzo()


def reservar(u):
    menu = menu_actual()
    monto = precio_para(u)
    hoy0 = F(datetime.combine(date.today(), datetime.min.time()))
    r = {"id": nuevo_id("lunch-"), "usuario_id": u["id"], "fecha": hoy0, "menu": resumen_menu(menu), "monto": monto,
         "estado": "confirmado", "hora": F(datetime.now()), "ingreso_facial": 0}
    guardar_reserva(r)
    guardar_transaccion({"usuario_id": u["id"], "usuario_nombre": u["nombre"], "rol": "aprendiz", "monto": monto,
                         "detalles": r["menu"]})
    return r


def reservar_a_credito(u):
    menu = menu_actual()
    platos = [p["nombre"] for p in menu["platos"]] if menu else []
    texto = f"{platos[0]} + {platos[1]}" if len(platos) > 1 else resumen_menu(menu)
    monto = precio_almuerzo()
    hoy0 = F(datetime.combine(date.today(), datetime.min.time()))
    d = {"id": nuevo_id("d", 6), "instructor_id": u["id"], "instructor": u["nombre"], "programa": u.get("programa") or "",
         "fecha": hoy0, "menu": texto, "monto": monto, "pagado": 0}
    guardar_deuda(d)
    guardar_reserva({"id": nuevo_id("lunch-"), "usuario_id": u["id"], "fecha": hoy0, "menu": texto + " (crédito)",
                     "monto": monto, "estado": "confirmado", "hora": F(datetime.now()), "ingreso_facial": 0})
    guardar_transaccion({"usuario_id": u["id"], "usuario_nombre": u["nombre"], "rol": "instructor", "monto": monto,
                         "detalles": texto + " (crédito)", "estado": "pendiente"})
    return d


def deudas(instructor_id=None):
    if instructor_id:
        return _filas("SELECT * FROM deudas WHERE instructor_id=? ORDER BY fecha DESC", instructor_id)
    return _filas("SELECT * FROM deudas ORDER BY fecha DESC")


def guardar_deuda(d):
    campos = ["id", "instructor_id", "instructor", "programa", "fecha", "menu", "monto", "pagado"]
    set_ = ", ".join(f"{k}=excluded.{k}" for k in campos[1:])
    _ejecutar(f"INSERT INTO deudas ({', '.join(campos)}) VALUES ({', '.join('?' * len(campos))}) "
              f"ON CONFLICT(id) DO UPDATE SET {set_}", *[d.get(k) for k in campos])


def marcar_pagado(ids):
    for i in ids:
        d = _fila("SELECT * FROM deudas WHERE id=?", i)
        if not d or d["pagado"]:
            continue
        d["pagado"] = 1
        guardar_deuda(d)
        t = _fila("SELECT * FROM transacciones WHERE usuario_id=? AND estado='pendiente' AND substr(fecha,1,10)=?",
                  d["instructor_id"], d["fecha"][:10])
        if t:
            t["estado"] = "completado"
            guardar_transaccion(t)


# ── Menú ─────────────────────────────────────────────────────────────
def _cargar_menu(m):
    m["platos"] = _filas("SELECT tipo, nombre, ingredientes FROM menu_platos WHERE menu_id=? ORDER BY orden", m["id"])
    for p in m["platos"]:
        p["ingredientes"] = [x for x in (p["ingredientes"] or "").split("|") if x]
    return m


def menu_actual():
    m = _fila("SELECT * FROM menus WHERE actual=1 ORDER BY fecha DESC")
    return _cargar_menu(m) if m else None


def historial_menus():
    return [_cargar_menu(m) for m in _filas("SELECT * FROM menus WHERE actual=0 ORDER BY fecha DESC LIMIT 20")]


def menu_publicado() -> bool:
    m = menu_actual()
    return bool(m and any(p["nombre"].strip() for p in m["platos"]))


def resumen_menu(m) -> str:
    return " · ".join(p["nombre"] for p in m["platos"] if p["nombre"].strip()) if m else ""


def publicar_menu(platos):
    """platos: lista de (tipo, nombre, [ingredientes])."""
    mid = nuevo_id("menu-")
    with conexion() as c:
        c.execute("UPDATE menus SET actual=0")
        c.execute("INSERT INTO menus (id, fecha, actual) VALUES (?, ?, 1)", (mid, F(datetime.now())))
        for i, (tipo, nombre, ingr) in enumerate(platos):
            c.execute("INSERT INTO menu_platos (menu_id, orden, tipo, nombre, ingredientes) VALUES (?, ?, ?, ?, ?)",
                      (mid, i, tipo, nombre, "|".join(ingr)))


# ── Observaciones ────────────────────────────────────────────────────
def observaciones(uid=None):
    if uid:
        return _filas("SELECT * FROM observaciones WHERE usuario_id=? ORDER BY fecha DESC", uid)
    return _filas("SELECT * FROM observaciones ORDER BY fecha DESC")


def guardar_observacion(o):
    d = {"id": nuevo_id("sug-"), "estado": "nueva", "fecha": F(datetime.now()), "respuesta": ""}
    d.update(o)
    campos = ["id", "usuario_id", "autor", "rol", "categoria", "titulo", "descripcion", "estado", "fecha", "respuesta"]
    set_ = ", ".join(f"{k}=excluded.{k}" for k in campos[1:])
    _ejecutar(f"INSERT INTO observaciones ({', '.join(campos)}) VALUES ({', '.join('?' * len(campos))}) "
              f"ON CONFLICT(id) DO UPDATE SET {set_}", *[d.get(k) for k in campos])


def observacion(oid):
    return _fila("SELECT * FROM observaciones WHERE id=?", oid)


# ── Accesos al comedor (kiosco) ──────────────────────────────────────
def guardar_acceso(uid, nombre, permitido, detalle, metodo="facial", manual=False):
    _ejecutar("INSERT INTO accesos (id, usuario_id, nombre, hora, permitido, detalle, manual, metodo) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
              nuevo_id("i", 10), uid or "", nombre, F(datetime.now()), 1 if permitido else 0, detalle, 1 if manual else 0, metodo)


def accesos(solo_hoy=False, limite=None):
    sql = "SELECT * FROM accesos"
    p = []
    if solo_hoy:
        sql += " WHERE hora >= ?"
        p.append(hoy_txt() + " 00:00:00")
    sql += " ORDER BY hora DESC"
    if limite:
        sql += f" LIMIT {int(limite)}"
    return _filas(sql, *p)


def ingreso_hoy(uid):
    return _fila("SELECT * FROM accesos WHERE usuario_id=? AND permitido=1 AND hora >= ? ORDER BY hora", uid, hoy_txt() + " 00:00:00")


def intervalos_aforo():
    """Ingresos permitidos de hoy agrupados cada 15 minutos de 12:00 a 1:30 p. m."""
    hoy = [P(a["hora"]) for a in accesos(True) if a["permitido"]]
    l, acum = [], 0
    t = datetime.combine(date.today(), datetime.min.time()).replace(hour=12)
    fin = t.replace(hour=13, minute=30)
    while t < fin:
        n = sum(1 for h in hoy if h and t <= h < t + timedelta(minutes=15))
        acum += n
        l.append({"hora": t.strftime("%H:%M"), "entradas": n, "actual": acum})
        t += timedelta(minutes=15)
    return l


def evaluar_acceso(u):
    """Reglas del comedor (port de ControlAcceso.Evaluar). Devuelve (permitido, motivo)."""
    if not u.get("rol"):
        return False, "Tu cuenta no tiene un rol asignado. Comunícate con el administrador."
    res = [r for r in reservas(u["id"], True) if r["estado"] != "cancelado"]
    if regla("exigir_reserva") and u["rol"] != "Administrador":
        if not res:
            return False, "Rostro reconocido, pero no tienes reserva para hoy. Reserva tu almuerzo en SARA."
        if all(r["estado"] == "pendiente" for r in res):
            return False, "Tu reserva de hoy tiene el pago pendiente."
    if regla("un_ingreso_por_dia"):
        ing = ingreso_hoy(u["id"])
        if ing:
            h = P(ing["hora"])
            return False, f"Ya registraste tu ingreso hoy ({h.strftime('%I:%M %p') if h else ''}). Solo se permite un almuerzo por día."
    if regla("validar_horario") and not modo_presentacion() and not en_horario_almuerzo():
        return False, "Fuera del horario de almuerzo (12:00 m. a 1:30 p. m.)."
    if res:
        r = dict(res[0])
        r["ingreso_facial"] = 1
        guardar_reserva(r)
    return True, "Acceso permitido. Puedes seguir al comedor."


# ── Utilidades ───────────────────────────────────────────────────────
def normalizar(s: str) -> str:
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c.lower() if c.isalnum() else " " for c in s if unicodedata.category(c) != "Mn").strip()


def nombre_carpeta(u) -> str:
    s = unicodedata.normalize("NFD", u["nombre"])
    s = "".join(c.lower() if c.isalnum() else "_" for c in s if unicodedata.category(c) != "Mn")
    return s.strip("_") + "_" + u["id"]
