"""
test_camara.py - Prueba en vivo del Módulo 1 (camara.py).

Verifica desde el primer día:
    - Que la cámara CSI entrega frames a través de Picamera2 -> NumPy -> OpenCV.
    - FPS real de la cámara y FPS del bucle de procesamiento.
    - Resolución efectiva del flujo de video.
    - Brillo facial L medio (canal L de LAB) medido SOLO en la región del
      rostro, comparado con el L del frame completo. En contraluz se verá que
      el frame completo parece "bien expuesto" mientras el rostro está
      subexpuesto: esa es la razón técnica de la sección de equidad.
    - Que la compensación de exposición (EV) responde (teclas + y -).
    - Que la captura a resolución máxima (3280x2464) funciona (tecla f).

DETECTOR PROVISIONAL: este test usa el clasificador Haar incluido en OpenCV
solo para ubicar el rostro y medir su brillo. Haar es un detector antiguo y
menos fiable con rostros oscuros o subexpuestos; en el sistema final se usa
SCRFD (InsightFace). Si Haar no encuentra el rostro, se mide una región
central como referencia y se indica en pantalla.

Privacidad (Ley 1581): este script NO guarda imágenes en disco.

Uso:
    python3 test_camara.py                          # con ventana (monitor HDMI)
    python3 test_camara.py --sin-ventana --segundos 30   # por SSH, solo consola

Teclas (modo ventana):
    +  /  -   subir / bajar EV en pasos de config.EV_PASO
    0         volver a EV_BASE
    f         probar captura a resolución máxima (no se guarda)
    q / Esc   salir
"""

import argparse
import logging
import math
import os
import threading
import time

import cv2
import numpy as np

import config
from camara import CamaraPi

log = logging.getLogger("sara.test_camara")

ANCHO_VISTA = 800          # ancho de la vista previa en pantalla (píxeles)
ANCHO_DETECCION = 480      # el detector provisional trabaja sobre una copia reducida


# ---------------------------------------------------------------------------
# Detector provisional y medición de brillo
# ---------------------------------------------------------------------------
class DetectorProvisional:
    """Detector Haar de OpenCV, usado SOLO en este test (no en el sistema final)."""

    def __init__(self):
        ruta = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        self._clasificador = cv2.CascadeClassifier(ruta)
        if self._clasificador.empty():
            raise RuntimeError(f"No se pudo cargar el clasificador Haar: {ruta}")

    def detectar(self, frame_bgr):
        """Devuelve una lista de rostros (x, y, w, h) en coordenadas del frame."""
        escala = ANCHO_DETECCION / frame_bgr.shape[1]
        pequeno = cv2.resize(frame_bgr, None, fx=escala, fy=escala,
                             interpolation=cv2.INTER_AREA)
        gris = cv2.equalizeHist(cv2.cvtColor(pequeno, cv2.COLOR_BGR2GRAY))
        rostros = self._clasificador.detectMultiScale(
            gris, scaleFactor=1.15, minNeighbors=5, minSize=(40, 40))
        return [tuple(int(v / escala) for v in r) for r in rostros]


def region_piel(bbox, forma, factor=config.FACTOR_ROI_PIEL):
    """Reduce el bounding box a su parte central (piel), excluyendo fondo y cabello."""
    x, y, w, h = bbox
    alto, ancho = forma[:2]
    nw, nh = w * factor, h * factor
    x0 = int(max(0, x + (w - nw) / 2))
    y0 = int(max(0, y + (h - nh) / 2))
    x1 = int(min(ancho, x0 + nw))
    y1 = int(min(alto, y0 + nh))
    return x0, y0, x1, y1


def medir_l(frame_bgr, rect=None):
    """L medio (0-255) del canal de luminosidad LAB en la región dada o en todo el frame."""
    if rect is not None:
        x0, y0, x1, y1 = rect
        region = frame_bgr[y0:y1, x0:x1]
    else:
        # Para el frame completo basta una versión reducida (más rápido, mismo promedio)
        region = cv2.resize(frame_bgr, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    if region.size == 0:
        return math.nan
    return float(cv2.cvtColor(region, cv2.COLOR_BGR2LAB)[:, :, 0].mean())


def clasificar_l(valor):
    """Clasifica el brillo facial según los umbrales de equidad de config.py."""
    if math.isnan(valor):
        return "SIN DATO"
    if valor < config.L_UMBRAL_BAJO:
        return "BAJO -> CLAHE+gamma"
    if valor > config.L_UMBRAL_ALTO:
        return "ALTO -> gamma inv/-EV"
    return "NORMAL"


# ---------------------------------------------------------------------------
# Estadísticas de la sesión de prueba
# ---------------------------------------------------------------------------
class Estadisticas:
    def __init__(self):
        self.t_inicio = time.monotonic()
        self.frames_procesados = 0
        self.frames_con_rostro = 0
        self.l_valores = []
        self.fps_proceso = 0.0
        self._t_anterior = None

    def registrar(self, l_facial, hay_rostro):
        ahora = time.monotonic()
        if self._t_anterior:
            inst = 1.0 / max(ahora - self._t_anterior, 1e-6)
            self.fps_proceso = inst if self.fps_proceso == 0 else 0.9 * self.fps_proceso + 0.1 * inst
        self._t_anterior = ahora
        self.frames_procesados += 1
        if hay_rostro and not math.isnan(l_facial):
            self.frames_con_rostro += 1
            self.l_valores.append(l_facial)

    def resumen(self):
        dur = time.monotonic() - self.t_inicio
        lineas = [f"Duración: {dur:.1f} s | frames procesados: {self.frames_procesados} "
                  f"| FPS proceso medio: {self.frames_procesados / max(dur, 1e-6):.1f}",
                  f"Frames con rostro: {self.frames_con_rostro}"]
        if self.l_valores:
            arr = np.array(self.l_valores)
            lineas.append(f"L facial: min {arr.min():.1f} | media {arr.mean():.1f} | "
                          f"max {arr.max():.1f} | desv {arr.std():.1f}")
            lineas.append(f"Frames L<{config.L_UMBRAL_BAJO}: {(arr < config.L_UMBRAL_BAJO).sum()} | "
                          f"L>{config.L_UMBRAL_ALTO}: {(arr > config.L_UMBRAL_ALTO).sum()}")
        return "\n".join(lineas)


# ---------------------------------------------------------------------------
# Procesamiento de cada frame
# ---------------------------------------------------------------------------
def analizar(frame, detector):
    """Detecta el rostro y mide brillos. Devuelve un dict con los resultados."""
    rostros = detector.detectar(frame)
    if rostros:
        bbox = max(rostros, key=lambda r: r[2] * r[3])  # el rostro más grande
        rect = region_piel(bbox, frame.shape)
        origen = "rostro"
    else:
        alto, ancho = frame.shape[:2]
        bbox = None
        rect = region_piel((ancho // 3, alto // 4, ancho // 3, alto // 2), frame.shape, 1.0)
        origen = "ROI central (sin rostro)"
    return {
        "rostros": rostros,
        "bbox": bbox,
        "rect": rect,
        "origen": origen,
        "l_facial": medir_l(frame, rect),
        "l_frame": medir_l(frame),
    }


def texto_con_borde(img, texto, pos, escala=0.6, color=(255, 255, 255)):
    """Escribe texto legible sobre cualquier fondo (borde negro). Solo ASCII."""
    cv2.putText(img, texto, pos, cv2.FONT_HERSHEY_SIMPLEX, escala, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(img, texto, pos, cv2.FONT_HERSHEY_SIMPLEX, escala, color, 1, cv2.LINE_AA)


def dibujar_vista(frame, res, cam, stats, aviso):
    """Construye la vista previa reducida con la información superpuesta."""
    escala = ANCHO_VISTA / frame.shape[1]
    vista = cv2.resize(frame, None, fx=escala, fy=escala, interpolation=cv2.INTER_AREA)

    def esc(v):
        return int(v * escala)

    for (x, y, w, h) in res["rostros"]:
        cv2.rectangle(vista, (esc(x), esc(y)), (esc(x + w), esc(y + h)), (0, 255, 0), 2)
    x0, y0, x1, y1 = res["rect"]
    color_roi = (0, 255, 255) if res["bbox"] else (128, 128, 128)
    cv2.rectangle(vista, (esc(x0), esc(y0)), (esc(x1), esc(y1)), color_roi, 1)

    meta = cam.obtener_frame()[2]
    exp_ms = meta.get("ExposureTime", 0) / 1000
    ganancia = meta.get("AnalogueGain", 0)
    clase = clasificar_l(res["l_facial"])
    color_l = {"NORMAL": (0, 255, 0)}.get(clase, (0, 165, 255))

    lineas = [
        (f"FPS camara: {cam.fps:4.1f}  |  FPS proceso: {stats.fps_proceso:4.1f}", (255, 255, 255)),
        (f"Resolucion: {frame.shape[1]}x{frame.shape[0]}  |  EV: {cam.ev:+.1f}", (255, 255, 255)),
        (f"Exposicion: {exp_ms:5.1f} ms  |  Ganancia: {ganancia:4.2f}", (255, 255, 255)),
        (f"L facial: {res['l_facial']:5.1f}  [{clase}]", color_l),
        (f"L frame completo: {res['l_frame']:5.1f}   ({res['origen']})", (255, 255, 255)),
    ]
    if len(res["rostros"]) > 1:
        lineas.append((f"{len(res['rostros'])} rostros en escena", (0, 165, 255)))
    for i, (texto, color) in enumerate(lineas):
        texto_con_borde(vista, texto, (10, 25 + 24 * i), color=color)
    texto_con_borde(vista, "+/- EV   0 EV base   f alta res   q salir",
                    (10, vista.shape[0] - 12), 0.5, (200, 200, 200))
    if aviso:
        texto_con_borde(vista, aviso, (10, vista.shape[0] - 40), 0.6, (0, 255, 255))
    return vista


def vista_sin_camara(cam):
    """Pantalla negra con el estado de la cámara (desconectada / conectando)."""
    vista = np.zeros((ANCHO_VISTA * 3 // 4, ANCHO_VISTA, 3), np.uint8)
    texto_con_borde(vista, f"CAMARA: {cam.estado.value}", (20, 60), 1.0, (0, 0, 255))
    # El mensaje puede ser largo: se parte en líneas de ~60 caracteres
    palabras, linea, y = cam.mensaje.split(), "", 110
    for p in palabras:
        if len(linea) + len(p) > 60:
            texto_con_borde(vista, linea, (20, y), 0.55)
            linea, y = "", y + 28
        linea += p + " "
    if linea:
        texto_con_borde(vista, linea, (20, y), 0.55)
    texto_con_borde(vista, f"Reintento automatico cada {config.CAM_REINTENTO_S:.0f} s",
                    (20, y + 50), 0.6, (200, 200, 200))
    return vista


# ---------------------------------------------------------------------------
# Prueba de captura en alta resolución
# ---------------------------------------------------------------------------
def probar_alta_resolucion(cam, detector, al_terminar):
    """Captura 1 frame a 3280x2464, mide el L facial y lo descarta (no se guarda)."""
    t0 = time.monotonic()
    frames = cam.capturar_alta_resolucion(cantidad=1)
    dur = time.monotonic() - t0
    if not frames:
        al_terminar("Captura alta resolucion FALLO (ver debug.log)")
        return
    frame = frames[0]
    res = analizar(frame, detector)
    msg = (f"Alta res OK: {frame.shape[1]}x{frame.shape[0]} en {dur:.2f} s | "
           f"L facial {res['l_facial']:.1f} ({res['origen']})")
    log.info(msg)
    del frames, frame  # se descarta: nunca se escribe en disco
    al_terminar(msg)


# ---------------------------------------------------------------------------
# Modos de ejecución
# ---------------------------------------------------------------------------
def ejecutar_con_ventana(cam, detector, segundos):
    """Vista previa en una ventana Tkinter (la misma tecnología de la interfaz final)."""
    import tkinter as tk
    try:
        from PIL import Image, ImageTk
    except ImportError:
        Image = ImageTk = None
        log.info("Pillow/ImageTk no disponible: se usará PhotoImage con formato PPM")

    stats = Estadisticas()
    estado = {"ultimo": -1, "aviso": "", "t_aviso": 0.0, "img": None}

    raiz = tk.Tk()
    raiz.title("SARA - Prueba de camara (Modulo 1)")
    raiz.configure(bg="black")
    etiqueta = tk.Label(raiz, bg="black")
    etiqueta.pack()

    def poner_aviso(texto):
        estado["aviso"], estado["t_aviso"] = texto, time.monotonic()

    def al_teclear(evento):
        tecla = evento.char
        if tecla in ("q", "Q") or evento.keysym == "Escape":
            raiz.destroy()
        elif tecla == "+":
            poner_aviso(f"EV -> {cam.ajustar_ev(config.EV_PASO):+.1f}")
        elif tecla == "-":
            poner_aviso(f"EV -> {cam.ajustar_ev(-config.EV_PASO):+.1f}")
        elif tecla == "0":
            poner_aviso(f"EV -> {cam.establecer_ev(config.EV_BASE):+.1f}")
        elif tecla in ("f", "F"):
            poner_aviso("Capturando a resolucion maxima...")
            threading.Thread(target=probar_alta_resolucion,
                             args=(cam, detector, poner_aviso), daemon=True).start()

    raiz.bind("<Key>", al_teclear)

    def mostrar(vista_bgr):
        if ImageTk is not None:
            img = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(vista_bgr, cv2.COLOR_BGR2RGB)))
        else:
            ok, buf = cv2.imencode(".ppm", vista_bgr)
            img = tk.PhotoImage(data=buf.tobytes(), format="PPM")
        etiqueta.configure(image=img)
        estado["img"] = img  # mantener referencia para que Tk no la borre

    def ciclo():
        if segundos and time.monotonic() - stats.t_inicio > segundos:
            raiz.destroy()
            return
        if estado["aviso"] and time.monotonic() - estado["t_aviso"] > 6:
            estado["aviso"] = ""
        frame, numero, _ = cam.obtener_frame()
        if frame is None:
            mostrar(vista_sin_camara(cam))
        elif numero != estado["ultimo"]:
            estado["ultimo"] = numero
            res = analizar(frame, detector)
            stats.registrar(res["l_facial"], res["bbox"] is not None)
            mostrar(dibujar_vista(frame, res, cam, stats, estado["aviso"]))
        raiz.after(10, ciclo)

    raiz.after(10, ciclo)
    raiz.mainloop()
    return stats


def ejecutar_sin_ventana(cam, detector, segundos):
    """Modo consola (SSH): imprime el estado cada 2 segundos."""
    stats = Estadisticas()
    ultimo, t_reporte = -1, 0.0
    try:
        while not segundos or time.monotonic() - stats.t_inicio < segundos:
            frame, numero, meta = cam.obtener_frame()
            if frame is None or numero == ultimo:
                time.sleep(0.01)
                if frame is None and time.monotonic() - t_reporte > 2:
                    print(f"[{cam.estado.value}] {cam.mensaje}")
                    t_reporte = time.monotonic()
                continue
            ultimo = numero
            res = analizar(frame, detector)
            stats.registrar(res["l_facial"], res["bbox"] is not None)
            if time.monotonic() - t_reporte > 2:
                print(f"FPS cam {cam.fps:4.1f} | FPS proc {stats.fps_proceso:4.1f} | "
                      f"{frame.shape[1]}x{frame.shape[0]} | EV {cam.ev:+.1f} | "
                      f"exp {meta.get('ExposureTime', 0) / 1000:5.1f} ms | "
                      f"gan {meta.get('AnalogueGain', 0):4.2f} | "
                      f"L facial {res['l_facial']:5.1f} [{clasificar_l(res['l_facial'])}] | "
                      f"L frame {res['l_frame']:5.1f} | {res['origen']}")
                t_reporte = time.monotonic()
    except KeyboardInterrupt:
        pass
    return stats


def main():
    parser = argparse.ArgumentParser(description="Prueba en vivo de camara.py")
    parser.add_argument("--sin-ventana", action="store_true",
                        help="solo consola (útil por SSH)")
    parser.add_argument("--segundos", type=float, default=0,
                        help="duración de la prueba (0 = hasta cerrar)")
    parser.add_argument("--webcam", action="store_true",
                        help="usar la webcam del PC en vez de la cámara de la Raspberry")
    args = parser.parse_args()

    config.configurar_logging()
    log.info("=== Inicio test_camara.py | OpenCV %s | NumPy %s ===",
             cv2.__version__, np.__version__)

    con_ventana = not args.sin_ventana
    hay_pantalla = (os.name == "nt"
                    or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if con_ventana and not hay_pantalla:
        log.warning("No hay pantalla gráfica disponible: se usa modo consola")
        con_ventana = False

    detector = DetectorProvisional()
    if args.webcam:
        from camara_webcam import CamaraWebcam
        camara = CamaraWebcam()
    else:
        camara = CamaraPi()
    with camara as cam:
        if con_ventana:
            stats = ejecutar_con_ventana(cam, detector, args.segundos)
        else:
            stats = ejecutar_sin_ventana(cam, detector, args.segundos)

    resumen = stats.resumen()
    print("\n=== RESUMEN DE LA PRUEBA ===\n" + resumen)
    log.info("Resumen test_camara:\n%s", resumen)


if __name__ == "__main__":
    main()
