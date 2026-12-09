"""
sara_camara.py - Ventana de la cámara del comedor (corre en la Raspberry Pi y se mira por VNC).

  1. Descarga del servidor SARA los vectores de las personas registradas (cada 10 s).
  2. Lee la cámara, busca la cara (Haar cascades) y la convierte en vector (SFace).
  3. Compara con los vectores registrados; junta varias muestras (~2 s) y vota.
  4. Envía el resultado al servidor, que aplica las reglas, lo guarda en el historial
     y responde si hay acceso. La ventana lo muestra en VERDE (permitido) o ROJO (denegado).

Uso (en la Raspberry, dentro de Modelo-SARA/sara_web):
    ../venv/bin/python sara_camara.py --servidor http://IP-DEL-PC:5000 --clave CLAVE
La IP y la clave aparecen en la página de SARA: Administrador → Gestión → Raspberry Pi.
"""

import argparse
import json
import logging
import platform
import queue
import socket
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from collections import Counter

import cv2
import numpy as np

from camara import Camara
from reconocimiento import ANCHO, UMBRAL_SIMILITUD, Reconocedor, reducir

log = logging.getLogger("sara")

VERDE, VERDE_OSCURO, NARANJA, ROJO = "#39A900", "#1A5208", "#F27C00", "#C8102E"
FONDO, PANEL, TEXTO, GRIS = "#0F1A0B", "#18261A", "#FFFFFF", "#9CA3AF"

VENTANA_VOTO_S = 2.0      # tiempo juntando muestras antes de decidir
MUESTRAS_MAX = 5          # o decide antes si ya tiene estas muestras
MUESTRAS_MIN = 2
MOSTRAR_RESULTADO_S = 5   # cuánto queda el letrero verde/rojo
ESPERA_MISMA_PERSONA_S = 8
ESPERA_DESCONOCIDO_S = 20   # un rostro no registrado se anota en el historial máximo cada 20 s
TAM_MIN_CARA = 0.12       # la cara debe medir al menos el 12 % del ancho de la imagen
REPINTAR_MS = 66          # la ventana se actualiza ~15 veces por segundo (suficiente y alivia el VNC)


# ══ Conexión con el servidor SARA ═══════════════════════════════════════
class Servidor:
    def __init__(self, url, clave):
        self.url = url.rstrip("/")
        self.clave = clave
        self.personas = []          # [(id, nombre, matriz Nx128)]
        self.historial = []
        self.conectado = False
        self.error = "Conectando con el servidor…"
        self.ultima_sync = 0.0

    def _pedir(self, ruta, datos=None, espera=6):
        cuerpo = json.dumps(datos).encode() if datos is not None else None
        req = urllib.request.Request(self.url + ruta, data=cuerpo, method="POST" if cuerpo else "GET",
                                     headers={"X-Clave-Camara": self.clave, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=espera) as r:
                res = json.loads(r.read().decode())
            self.conectado, self.error = True, ""
            return res
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode()).get("error", str(e))
            except Exception:
                msg = str(e)
            self.conectado, self.error = False, msg
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            self.conectado = False
            self.error = f"No se pudo conectar a {self.url} ({getattr(e, 'reason', e)})"
        return None

    def sincronizar(self):
        r = self._pedir("/api/camara/vectores")
        if r is not None:
            self.personas = [(p["id"], p["nombre"], np.array(p["vectores"], dtype=np.float32))
                             for p in r["personas"] if p["vectores"]]
            self.ultima_sync = time.time()

    def latido(self, info):
        r = self._pedir("/api/camara/latido", {"info": info}, espera=4)
        if r is not None:
            self.historial = r.get("historial", [])

    def acceso(self, usuario_id, sim, detalle):
        return self._pedir("/api/camara/acceso", {"usuario_id": usuario_id, "similitud": sim, "detalle": detalle})

    def identificar(self, v):
        """(id, nombre, similitud) de la persona más parecida; id=None si nadie supera el umbral."""
        mejor = (None, "", 0.0)
        for pid, nombre, m in self.personas:
            s = float(np.max(m @ v))
            if s > mejor[2]:
                mejor = (pid, nombre, s)
        return mejor if mejor[2] >= UMBRAL_SIMILITUD else (None, mejor[1], mejor[2])


# ══ Proceso de reconocimiento (hilo aparte) ════════════════════════════
class Analizador(threading.Thread):
    def __init__(self, cam, rec, srv, salida):
        super().__init__(name="analizador", daemon=True)
        self.cam, self.rec, self.srv, self.salida = cam, rec, srv, salida
        self.cajas = []              # [(x, y, w, h, color)] en coordenadas de 640 px
        self.estado = "Buscando rostro…"
        self.parar = threading.Event()
        self._muestras = []
        self._t_inicio = 0.0
        self._bloqueado_hasta = 0.0
        self._ultimo_envio = {}      # id -> hora
        self.fps = 0.0               # cuadros analizados por segundo
        self.ms_deteccion = 0.0      # tiempo de búsqueda de la cara (promedio)
        self.ms_vector = 0.0         # tiempo de SFace (promedio)

    def run(self):
        ultimo = -1
        t0, cuenta = time.time(), 0
        while not self.parar.is_set():
            n, frame = self.cam.leer()
            if frame is None or n == ultimo:
                time.sleep(0.01)
                continue
            ultimo = n
            try:
                self._procesar(reducir(frame))
            except Exception as exc:
                log.exception("Error analizando: %s", exc)
                time.sleep(0.5)
            cuenta += 1
            if time.time() - t0 >= 1:
                self.fps, t0, cuenta = cuenta / (time.time() - t0), time.time(), 0

    @staticmethod
    def _promedio(anterior, nuevo):
        return nuevo if anterior == 0 else anterior * 0.8 + nuevo * 0.2

    def _procesar(self, img):
        ahora = time.time()
        t = time.perf_counter()
        rostros = self.rec.detectar(img, rapido=True)
        self.ms_deteccion = self._promedio(self.ms_deteccion, (time.perf_counter() - t) * 1000)
        if not rostros:
            self.cajas = []
            if self._muestras and ahora - self._t_inicio > VENTANA_VOTO_S:
                self._muestras = []
            if ahora >= self._bloqueado_hasta:
                self.estado = "Buscando rostro…"
            return
        r = rostros[0]
        x, y, w, h = r.caja
        if ahora < self._bloqueado_hasta:
            self.cajas = [(x, y, w, h, GRIS)]
            self.estado = "Resultado en pantalla"
            return
        if w < ANCHO * TAM_MIN_CARA:
            self.cajas = [(x, y, w, h, NARANJA)]
            self.estado = "Acércate un poco a la cámara"
            return
        if not self.srv.personas and self.srv.ultima_sync == 0:
            self.cajas = [(x, y, w, h, NARANJA)]
            self.estado = "Esperando datos del servidor…"
            return
        t = time.perf_counter()
        v = self.rec.vector(img, r)
        self.ms_vector = self._promedio(self.ms_vector, (time.perf_counter() - t) * 1000)
        pid, nombre, sim = self.srv.identificar(v)
        if not self._muestras:
            self._t_inicio = ahora
        self._muestras.append((pid, nombre, sim))
        self.cajas = [(x, y, w, h, VERDE if pid else ROJO)]
        self.estado = f"Analizando… {len(self._muestras)}/{MUESTRAS_MAX}"
        if len(self._muestras) >= MUESTRAS_MAX or (ahora - self._t_inicio >= VENTANA_VOTO_S and len(self._muestras) >= MUESTRAS_MIN):
            self._decidir()

    def _decidir(self):
        muestras, self._muestras = self._muestras, []
        votos = Counter(m[0] for m in muestras)
        ganador, cuenta = votos.most_common(1)[0]
        if ganador is not None and cuenta * 2 > len(muestras):
            sims = [m[2] for m in muestras if m[0] == ganador]
            nombre = next(m[1] for m in muestras if m[0] == ganador)
            sim = max(sims)
        else:
            ganador, nombre, sim = None, "", max(m[2] for m in muestras)
        clave = ganador or "desconocido"
        ahora = time.time()
        self._bloqueado_hasta = ahora + MOSTRAR_RESULTADO_S
        espera = ESPERA_DESCONOCIDO_S if ganador is None else ESPERA_MISMA_PERSONA_S
        if ahora - self._ultimo_envio.get(clave, 0) < espera:
            self._bloqueado_hasta = ahora + 1.5
            self.estado = "Ya registrado hace un momento"
            return
        self._ultimo_envio[clave] = ahora
        detalle = f"Raspberry · {cuenta}/{len(muestras)} muestras"
        self.estado = "Consultando al servidor…"
        log.info("Decisión: %s (%s) similitud %.2f", nombre or "desconocido", ganador, sim)
        res = self.srv.acceso(ganador, round(sim, 4), detalle)
        if res is None:
            res = {"permitido": None, "titulo": "Sin conexión con SARA", "nombre": nombre,
                   "dato": "", "motivo": self.srv.error}
        res["similitud"] = sim
        self.salida.put(res)
        self.estado = "Listo"


# ══ Ventana (Tk) ════════════════════════════════════════════════════════
def a_foto_tk(bgr):
    """Imagen BGR -> tk.PhotoImage sin necesitar Pillow (formato PPM, que Tk lee directo)."""
    ok, buf = cv2.imencode(".ppm", bgr)
    return tk.PhotoImage(data=buf.tobytes(), format="ppm")


class Ventana:
    def __init__(self, raiz, cam, srv, analizador, resultados, args):
        self.raiz, self.cam, self.srv, self.an, self.resultados, self.args = raiz, cam, srv, analizador, resultados, args
        self.foto = None
        self._cuadro_pintado = -1
        self._cajas_pintadas = None
        self.resultado = None
        self.t_resultado = 0.0
        raiz.title("SARA · Cámara del comedor")
        raiz.configure(bg=FONDO)
        raiz.geometry("1180x660")
        raiz.minsize(900, 520)
        if args.pantalla_completa:
            raiz.attributes("-fullscreen", True)
        raiz.bind("<Escape>", lambda e: raiz.attributes("-fullscreen", False))
        raiz.bind("<F11>", lambda e: raiz.attributes("-fullscreen", not raiz.attributes("-fullscreen")))
        raiz.bind("q", lambda e: self.cerrar())
        raiz.protocol("WM_DELETE_WINDOW", self.cerrar)

        # Encabezado
        cab = tk.Frame(raiz, bg=VERDE, height=56)
        cab.pack(fill="x")
        tk.Label(cab, text="  SARA", font=("DejaVu Sans", 20, "bold"), fg="white", bg=VERDE).pack(side="left", pady=8)
        tk.Label(cab, text="Control de ingreso al comedor · Reconocimiento facial", font=("DejaVu Sans", 11),
                 fg="#DFF3D0", bg=VERDE).pack(side="left", padx=8)
        self.reloj = tk.Label(cab, font=("DejaVu Sans", 16, "bold"), fg="white", bg=VERDE)
        self.reloj.pack(side="right", padx=16)

        cuerpo = tk.Frame(raiz, bg=FONDO)
        cuerpo.pack(fill="both", expand=True, padx=14, pady=14)
        cuerpo.columnconfigure(0, weight=3)
        cuerpo.columnconfigure(1, weight=2)
        cuerpo.rowconfigure(0, weight=1)

        # Video
        izq = tk.Frame(cuerpo, bg="#000")
        izq.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        self.video = tk.Label(izq, bg="#000")
        self.video.pack(fill="both", expand=True)
        self.estado_video = tk.Label(izq, font=("DejaVu Sans", 13, "bold"), fg="white", bg="#111", pady=6)
        self.estado_video.pack(fill="x")

        # Panel derecho
        der = tk.Frame(cuerpo, bg=FONDO)
        der.grid(row=0, column=1, sticky="nsew")
        self.tarjeta = tk.Frame(der, bg=PANEL, padx=20, pady=20)
        self.tarjeta.pack(fill="x")
        self.r_icono = tk.Label(self.tarjeta, font=("DejaVu Sans", 44, "bold"), bg=PANEL, fg=GRIS, text="◉")
        self.r_icono.pack()
        self.r_titulo = tk.Label(self.tarjeta, font=("DejaVu Sans", 22, "bold"), bg=PANEL, fg=TEXTO,
                                 text="Párate frente a la cámara", wraplength=400)
        self.r_titulo.pack(pady=(4, 2))
        self.r_nombre = tk.Label(self.tarjeta, font=("DejaVu Sans", 17), bg=PANEL, fg=TEXTO, wraplength=400)
        self.r_nombre.pack()
        self.r_dato = tk.Label(self.tarjeta, font=("DejaVu Sans", 11), bg=PANEL, fg="#DFF3D0")
        self.r_dato.pack()
        self.r_motivo = tk.Label(self.tarjeta, font=("DejaVu Sans", 12), bg=PANEL, fg=TEXTO, wraplength=400,
                                 text="Mira de frente, sin gorra ni gafas oscuras.")
        self.r_motivo.pack(pady=(8, 0))

        tk.Label(der, text="ÚLTIMOS INGRESOS DE HOY", font=("DejaVu Sans", 10, "bold"), bg=FONDO, fg=GRIS,
                 anchor="w").pack(fill="x", pady=(16, 4))
        self.lista = tk.Frame(der, bg=FONDO)
        self.lista.pack(fill="x")

        self.pie = tk.Label(der, font=("DejaVu Sans", 9), bg=FONDO, fg=GRIS, justify="left", anchor="w", wraplength=420)
        self.pie.pack(side="bottom", fill="x")
        self._hist_pintado = None
        self.tick()

    def cerrar(self):
        self.an.parar.set()
        self.cam.detener()
        self.raiz.destroy()

    def mostrar(self, res):
        p = res.get("permitido")
        color = VERDE if p else (NARANJA if p is None else ROJO)
        for w in (self.tarjeta, self.r_icono, self.r_titulo, self.r_nombre, self.r_dato, self.r_motivo):
            w.configure(bg=color)
        self.r_icono.configure(text="✔" if p else ("!" if p is None else "✖"), fg="white")
        self.r_titulo.configure(text=res.get("titulo", ""))
        self.r_nombre.configure(text=res.get("nombre") or ("Rostro no reconocido" if p is False else ""))
        dato = res.get("dato", "")
        if res.get("similitud") is not None and res.get("nombre"):
            dato = (dato + " · " if dato else "") + f"Coincidencia {res['similitud'] * 100:.0f} %"
        self.r_dato.configure(text=dato, fg="white")
        self.r_motivo.configure(text=res.get("motivo", ""))
        self.t_resultado = time.time()
        self.resultado = res
        threading.Thread(target=self.srv.latido, args=(self.args.info,), daemon=True).start()

    def limpiar(self):
        for w in (self.tarjeta, self.r_icono, self.r_titulo, self.r_nombre, self.r_dato, self.r_motivo):
            w.configure(bg=PANEL)
        self.r_icono.configure(text="◉", fg=GRIS)
        self.r_titulo.configure(text="Párate frente a la cámara")
        self.r_nombre.configure(text="")
        self.r_dato.configure(text="")
        self.r_motivo.configure(text="Mira de frente, sin gorra ni gafas oscuras.")
        self.resultado = None

    def pintar_historial(self):
        h = self.srv.historial
        if h == self._hist_pintado:
            return
        self._hist_pintado = list(h)
        for w in self.lista.winfo_children():
            w.destroy()
        if not h:
            tk.Label(self.lista, text="Aún no hay ingresos hoy.", bg=FONDO, fg=GRIS, font=("DejaVu Sans", 10)).pack(anchor="w")
        for a in h:
            fila = tk.Frame(self.lista, bg=PANEL, padx=10, pady=6)
            fila.pack(fill="x", pady=2)
            tk.Label(fila, text="●", fg=VERDE if a["permitido"] else ROJO, bg=PANEL, font=("DejaVu Sans", 12)).pack(side="left")
            tk.Label(fila, text=a["nombre"], fg=TEXTO, bg=PANEL, font=("DejaVu Sans", 11)).pack(side="left", padx=6)
            tk.Label(fila, text=a["hora"], fg=GRIS, bg=PANEL, font=("DejaVu Sans", 10)).pack(side="right")

    def tick(self):
        self.reloj.configure(text=time.strftime("%I:%M:%S %p"))
        try:
            while True:
                self.mostrar(self.resultados.get_nowait())
        except queue.Empty:
            pass
        if self.resultado and time.time() - self.t_resultado > MOSTRAR_RESULTADO_S:
            self.limpiar()

        n, frame = self.cam.leer()
        cajas = list(self.an.cajas)
        if frame is not None:
            # Solo se vuelve a pintar si llegó un cuadro nuevo o cambiaron los recuadros.
            if n != self._cuadro_pintado or cajas != self._cajas_pintadas:
                self._cuadro_pintado, self._cajas_pintadas = n, cajas
                img = cv2.flip(reducir(frame), 1)          # espejo: la persona se ve como en un espejo
                for x, y, w, h, color in cajas:
                    xe = img.shape[1] - x - w
                    bgr = tuple(int(color[i:i + 2], 16) for i in (5, 3, 1))
                    cv2.rectangle(img, (xe, y), (xe + w, y + h), bgr, 3)
                ancho = max(self.video.winfo_width(), 320)
                alto = max(self.video.winfo_height(), 240)
                # Solo se achica (nunca se agranda): agrandar gasta CPU y hace más pesado el VNC.
                esc = min(ancho / img.shape[1], alto / img.shape[0], 1.0)
                if esc < 0.98:
                    img = cv2.resize(img, (int(img.shape[1] * esc), int(img.shape[0] * esc)),
                                     interpolation=cv2.INTER_AREA)
                self.foto = a_foto_tk(img)
                self.video.configure(image=self.foto)
            self.estado_video.configure(text=self.an.estado, bg="#111")
        else:
            self.video.configure(image="", text=self.cam.estado, fg="white", font=("DejaVu Sans", 14))
            self.estado_video.configure(text=self.cam.estado, bg=ROJO)

        self.pintar_historial()
        conexion = f"● Conectado a {self.srv.url}" if self.srv.conectado else f"● {self.srv.error}"
        self.pie.configure(text=f"{conexion}\nPersonas registradas: {len(self.srv.personas)} · "
                                f"Cámara: {self.cam.tipo or '—'} ({self.cam.fps:.0f} fps)\n"
                                f"Análisis: {self.an.fps:.1f} fps · cara {self.an.ms_deteccion:.0f} ms · "
                                f"vector {self.an.ms_vector:.0f} ms\nF11 pantalla completa · Q salir",
                           fg=VERDE if self.srv.conectado else NARANJA)
        self.raiz.after(REPINTAR_MS, self.tick)


def hilo_servidor(srv, info, parar):
    t_sync = t_latido = 0.0
    while not parar.is_set():
        ahora = time.time()
        if ahora - t_sync >= 10:
            srv.sincronizar()
            t_sync = ahora
            log.info("Vectores: %d personas · %s", len(srv.personas), "ok" if srv.conectado else srv.error)
        if ahora - t_latido >= 5:
            srv.latido(info)
            t_latido = ahora
        parar.wait(1)


def main():
    p = argparse.ArgumentParser(description="Cámara del comedor SARA (Raspberry Pi)")
    p.add_argument("--servidor", required=True, help="Dirección de la página SARA, ej. http://192.168.1.50:5000")
    p.add_argument("--clave", required=True, help="Clave de la cámara (Administrador → Raspberry Pi)")
    p.add_argument("--camara", choices=["auto", "pi", "webcam"], default="auto")
    p.add_argument("--indice", type=int, default=0, help="Número de la webcam USB (si se usa webcam)")
    p.add_argument("--pantalla-completa", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    args.info = f"{socket.gethostname()} · {platform.machine()}"

    print("Cargando modelo de reconocimiento…")
    rec = Reconocedor()
    print("  " + rec.descripcion)
    srv = Servidor(args.servidor, args.clave)
    cam = Camara(args.camara, args.indice).iniciar()
    resultados = queue.Queue()
    an = Analizador(cam, rec, srv, resultados)
    an.start()
    threading.Thread(target=hilo_servidor, args=(srv, args.info, an.parar), daemon=True).start()

    raiz = tk.Tk()
    Ventana(raiz, cam, srv, an, resultados, args)
    raiz.mainloop()


if __name__ == "__main__":
    main()
