"""
interfaz_pruebas.py - Interfaz TEMPORAL para pruebas reales del sistema SARA.

Muestra la cámara en vivo con el procesamiento completo:
    cámara -> detección SCRFD -> brillo facial L -> corrección de equidad
    -> alineación 112x112 -> embedding ArcFace -> comparación con registrados
    -> decisión de acceso (N frames consecutivos).

Permite:
    - Registrar personas de prueba (se guarda SOLO su embedding, nunca fotos).
    - Ver en vivo similitud, brillo facial, corrección aplicada y tiempos.
    - Comparar la similitud con y sin la corrección de equidad.
    - Hacer pruebas controladas: se indica quién está frente a la cámara, su
      tono de piel (escala Monk 1-10) y la condición de luz; el sistema mide
      durante unos segundos y guarda el resultado en un CSV para el informe.

Uso:
    python interfaz_pruebas.py --webcam      # en el PC con la webcam
    python3 interfaz_pruebas.py              # en la Raspberry Pi (cámara CSI)

Privacidad (Ley 1581): no se guardan imágenes. usuarios_prueba.npz contiene
embeddings (dato biométrico): bórrelo al terminar las pruebas.
"""

import argparse
import csv
import datetime
import logging
import math
import queue
import threading
import time
from collections import Counter, defaultdict

import tkinter as tk
from tkinter import messagebox, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

import config
import equidad
from camara import CamaraPi
from vision import (DetectorSCRFD, ReconocedorArcFace, estimar_pose, medir_tiempo,
                    nitidez)

log = logging.getLogger("sara.interfaz_pruebas")

DESCONOCIDO = "Desconocido"
TONOS_MONK = ["Sin indicar"] + [f"Monk {i}" for i in range(1, 11)]
CONDICIONES_LUZ = ["Normal (interior)", "Poca luz", "Contraluz", "Luz fuerte / sobreexpuesto",
                   "Exterior / luz natural", "Luz lateral"]
COLUMNAS_CSV = ["fecha", "persona_real", "tono_monk", "condicion_luz", "correccion_activa",
                "umbral", "ev", "resultado", "decision", "tiempo_decision_s", "frames",
                "frames_con_rostro", "pct_frames_correctos", "sim_media", "sim_min",
                "l_facial_medio", "pct_frames_corregidos", "fps_proceso", "det_ms", "rec_ms"]


# ---------------------------------------------------------------------------
# Base de usuarios de prueba (solo embeddings)
# ---------------------------------------------------------------------------
class BaseUsuarios:
    """Cada persona tiene VARIAS muestras (embeddings), cada una con su pose.

    Al reconocer, la similitud con una persona es la de su muestra más
    parecida: un rostro girado se compara con las muestras giradas.
    """

    def __init__(self, ruta=config.ARCHIVO_USUARIOS_PRUEBA):
        self._ruta = ruta
        self._lock = threading.Lock()
        self._datos = {}   # nombre -> {"embs": (k, 512), "poses": [str]}
        if ruta.exists():
            with np.load(ruta) as z:
                poses = z["poses"] if "poses" in z.files else ["frente"] * len(z["nombres"])
                for nombre, emb, pose in zip(z["nombres"], z["embeddings"], poses):
                    d = self._datos.setdefault(str(nombre), {"embs": [], "poses": []})
                    d["embs"].append(emb.astype(np.float32))
                    d["poses"].append(str(pose))
            for d in self._datos.values():
                d["embs"] = np.array(d["embs"], np.float32)
            log.info("Usuarios de prueba cargados: %d", len(self._datos))

    def nombres(self):
        with self._lock:
            return sorted(self._datos)

    def resumen(self, nombre):
        """Texto con las muestras por pose, p. ej. 'frente 4, lado1 3'."""
        with self._lock:
            d = self._datos.get(nombre)
        if not d:
            return ""
        c = Counter(p.rstrip("12") for p in d["poses"])
        return ", ".join(f"{p} {n}" for p, n in c.items())

    def agregar(self, nombre, embs, poses, reemplazar=True):
        nuevos = np.asarray(embs, np.float32).reshape(-1, 512)
        with self._lock:
            previo = self._datos.get(nombre)
            if previo is not None and not reemplazar:
                nuevos = np.vstack([previo["embs"], nuevos])
                poses = list(previo["poses"]) + list(poses)
            self._datos[nombre] = {"embs": nuevos, "poses": list(poses)}
            self._guardar()

    def eliminar(self, nombre):
        with self._lock:
            self._datos.pop(nombre, None)
            self._guardar()

    def buscar(self, emb):
        """(nombre, similitud, pose de la muestra) de la persona más parecida."""
        mejor = (None, math.nan, "")
        with self._lock:
            for nombre, d in self._datos.items():
                sims = d["embs"] @ emb
                k = int(np.argmax(sims))
                if mejor[0] is None or sims[k] > mejor[1]:
                    mejor = (nombre, float(sims[k]), d["poses"][k])
        return mejor

    def similitud_con(self, nombre, emb):
        with self._lock:
            d = self._datos.get(nombre)
        return math.nan if d is None else float((d["embs"] @ emb).max())

    def _guardar(self):
        self._ruta.parent.mkdir(parents=True, exist_ok=True)
        nombres, poses, embs = [], [], []
        for n, d in self._datos.items():
            nombres += [n] * len(d["embs"])
            poses += d["poses"]
            embs.append(d["embs"])
        embs = np.vstack(embs) if embs else np.zeros((0, 512), np.float32)
        np.savez(self._ruta, nombres=np.array(nombres), poses=np.array(poses), embeddings=embs)


# ---------------------------------------------------------------------------
# Hilo de procesamiento (detección + reconocimiento), separado de la interfaz
# ---------------------------------------------------------------------------
class Procesador:
    def __init__(self, cam, base):
        self.cam = cam
        self.base = base
        self.detector = DetectorSCRFD()
        self.reconocedor = ReconocedorArcFace()
        self.aplicar_correccion = True
        self.umbral = config.REC_UMBRAL_SIMILITUD
        self.mensajes = queue.Queue()   # avisos para la interfaz (thread-safe)

        self._lock = threading.Lock()
        self._resultado = None
        self._parar = threading.Event()
        self._hilo = None
        self._racha = (None, 0)
        self._fps = 0.0
        self._sim_sin = (0.0, math.nan)   # (hora del cálculo, valor)
        self._registro = None   # dict mientras se registra a alguien
        self._prueba = None     # dict mientras dura una prueba

    def iniciar(self):
        self._hilo = threading.Thread(target=self._bucle, name="hilo-proceso", daemon=True)
        self._hilo.start()

    def detener(self):
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=3)

    def resultado(self):
        with self._lock:
            return self._resultado

    def registrando(self):
        return self._registro is not None

    def probando(self):
        return self._prueba is not None

    def estado_registro(self):
        """Copia del estado del registro para la interfaz (o None)."""
        reg = self._registro
        if reg is None:
            return None
        return {"paso": reg["paso"], "conteos": list(reg["conteos"]),
                "omitidos": set(reg["omitidos"])}

    def solicitar_registro(self, nombre, reemplazar=True):
        ahora = time.monotonic()
        self._registro = {"nombre": nombre, "reemplazar": reemplazar, "paso": 0,
                          "conteos": [0] * len(config.REG_PASOS), "omitidos": set(),
                          "embs": [], "poses": [], "t_ultima": 0.0, "t_paso": ahora,
                          "giros": [], "inclinaciones": [], "giro0": 0.0, "incl0": None,
                          "signo_lado": 0, "signo_vertical": 0}

    def cancelar_registro(self):
        if self._registro is not None:
            self._registro = None
            self.mensajes.put(("error", "Registro cancelado."))

    def iniciar_prueba(self, persona, tono, luz):
        self._prueba = {"persona": persona, "tono": tono, "luz": luz,
                        "t_inicio": time.monotonic(), "frames": 0, "con_rostro": 0,
                        "correctos": 0, "sims": [], "ls": [], "corregidos": 0,
                        "decision": None, "t_decision": None, "det": [], "rec": []}
        self._racha = (None, 0)

    # ------------------------------------------------------------------
    def _bucle(self):
        ultimo, t_anterior, t_inicio = -1, None, 0.0
        periodo = 1.0 / config.PROC_FPS_MAX
        while not self._parar.is_set():
            # Tope de análisis por segundo: el video se sigue mostrando fluido (lo pinta la
            # interfaz con cada cuadro de la cámara) y la CPU no se satura analizando.
            espera = periodo - (time.monotonic() - t_inicio)
            if espera > 0:
                self._parar.wait(espera)
                continue
            frame, numero, meta = self.cam.obtener_frame()
            if frame is None:
                with self._lock:
                    self._resultado = None
                self._racha = (None, 0)
                time.sleep(0.05)
                continue
            if numero == ultimo:
                time.sleep(0.005)
                continue
            ultimo = numero
            t_inicio = time.monotonic()
            try:
                res = self._procesar(frame)
            except Exception:
                log.exception("Error procesando frame")
                continue
            ahora = time.monotonic()
            if t_anterior:
                inst = 1.0 / max(ahora - t_anterior, 1e-6)
                self._fps = inst if self._fps == 0 else 0.9 * self._fps + 0.1 * inst
            t_anterior = ahora
            res["fps"] = self._fps
            res["meta"] = meta
            self._atender_registro(res)
            self._atender_prueba(res)
            with self._lock:
                self._resultado = res

    def _procesar(self, frame):
        rostros, t_det = medir_tiempo(self.detector.detectar, frame)
        res = {"frame": frame, "rostros": rostros, "principal": None, "t_det": t_det,
               "t_rec": 0.0, "l_frame": equidad.medir_l(frame), "l_facial": math.nan,
               "rect_piel": None, "tipo": equidad.NINGUNA, "alineado": None,
               "corregido": None, "emb": None, "nombre": None, "sim": math.nan,
               "sim_sin": math.nan, "identidad": None, "acceso": "SIN ROSTRO",
               "pose_muestra": "", "giro": math.nan, "inclinacion": math.nan,
               "nitidez": math.nan}
        if not rostros or rostros[0].puntos is None:
            self._racha = (None, 0)
            return res

        r = rostros[0]   # se reconoce solo el rostro más grande (el más cercano)
        rect = equidad.region_piel(r.como_xywh(), frame.shape)
        l_facial = equidad.medir_l(frame, rect)
        tipo = equidad.decidir_correccion(l_facial) if self.aplicar_correccion else equidad.NINGUNA

        t0 = time.perf_counter()
        alineado = self.reconocedor.alinear(frame, r.puntos)
        corregido = equidad.corregir(alineado, tipo)
        emb = self.reconocedor.embedding(corregido)
        nombre, sim, pose_muestra = self.base.buscar(emb)
        sim_sin = math.nan
        if tipo != equidad.NINGUNA and nombre is not None:
            # Comparación: ¿cuánto habría dado sin la corrección? Es solo informativo y
            # cuesta un segundo vector, así que se calcula como máximo una vez por segundo.
            ahora = time.monotonic()
            if ahora - self._sim_sin[0] >= 1.0:
                self._sim_sin = (ahora, self.base.similitud_con(
                    nombre, self.reconocedor.embedding(alineado)))
            sim_sin = self._sim_sin[1]
        t_rec = (time.perf_counter() - t0) * 1000.0

        identidad = nombre if (nombre is not None and sim >= self.umbral) else DESCONOCIDO
        previo, cuenta = self._racha
        self._racha = (identidad, cuenta + 1 if identidad == previo else 1)
        if self._racha[1] >= config.REC_FRAMES_CONSECUTIVOS:
            acceso = "DENEGADO" if identidad == DESCONOCIDO else "PERMITIDO"
        else:
            acceso = "VERIFICANDO"

        giro, inclinacion = estimar_pose(r.puntos)
        res.update(pose_muestra=pose_muestra, giro=giro, inclinacion=inclinacion,
                   nitidez=nitidez(alineado))
        res.update(principal=r, l_facial=l_facial, rect_piel=rect, tipo=tipo,
                   alineado=alineado, corregido=corregido, emb=emb, nombre=nombre,
                   sim=sim, sim_sin=sim_sin, identidad=identidad, acceso=acceso, t_rec=t_rec)
        return res

    def _atender_registro(self, res):
        """Registro guiado: frente, un lado, el otro lado, arriba y abajo."""
        reg = self._registro
        if reg is None:
            return
        ahora = time.monotonic()
        clave, instruccion, objetivo = config.REG_PASOS[reg["paso"]]
        info = {"instruccion": instruccion, "paso": reg["paso"], "clave": clave,
                "muestras": reg["conteos"][reg["paso"]], "objetivo": objetivo,
                "restante": max(0.0, config.REG_TIEMPO_PASO_S - (ahora - reg["t_paso"])),
                "en_zona": False, "motivo": "", "eje": None, "valor": math.nan, "zonas": []}
        res["registro"] = info

        # Tiempo agotado en este paso
        if ahora - reg["t_paso"] > config.REG_TIEMPO_PASO_S:
            if clave == "frente":
                self._registro = None
                self.mensajes.put(("error", "Registro cancelado: no se obtuvo un rostro de "
                                            "frente claro. Mejore la luz y acérquese."))
                return
            reg["omitidos"].add(reg["paso"])
            self._siguiente_paso(reg, ahora)
            return

        # Calidad de la muestra
        r = res["principal"]
        if len(res["rostros"]) != 1 or r is None or res["emb"] is None:
            info["motivo"] = "Debe haber UN solo rostro en la imagen"
            return
        if r.confianza < config.REG_CONFIANZA_MIN:
            info["motivo"] = "Rostro poco claro (mejore la luz)"
            return
        if r.bbox[2] - r.bbox[0] < config.REG_ANCHO_ROSTRO_MIN_PX:
            info["motivo"] = "Acerquese a la camara"
            return

        # ¿Está en la pose pedida? (giro e inclinación relativos a los de frente)
        dg = res["giro"] - reg["giro0"]
        di = res["inclinacion"] - (reg["incl0"] if reg["incl0"] is not None else res["inclinacion"])
        lmin, lmax = config.REG_GIRO_LADO_MIN, config.REG_GIRO_LADO_MAX
        vmin, vmax = config.REG_INCLINACION_MIN, config.REG_INCLINACION_MAX
        if clave == "frente":
            info.update(eje="giro", valor=res["giro"],
                        zonas=[(-config.REG_GIRO_FRENTE_MAX, config.REG_GIRO_FRENTE_MAX)])
            en_zona = abs(res["giro"]) <= config.REG_GIRO_FRENTE_MAX
        elif clave.startswith("lado"):
            signo = reg["signo_lado"] if clave == "lado1" else -reg["signo_lado"]
            zonas = [(-lmax, -lmin), (lmin, lmax)]
            if signo:
                zonas = [zonas[1] if signo > 0 else zonas[0]]
            info.update(eje="giro", valor=dg, zonas=zonas)
            en_zona = lmin <= abs(dg) <= lmax and (signo == 0 or np.sign(dg) == signo)
            if abs(dg) > lmax:
                info["motivo"] = "Demasiado girado: vuelva un poco hacia la camara"
        else:
            signo = reg["signo_vertical"] if clave == "vertical1" else -reg["signo_vertical"]
            zonas = [(-vmax, -vmin), (vmin, vmax)]
            if signo:
                zonas = [zonas[1] if signo > 0 else zonas[0]]
            info.update(eje="inclinacion", valor=di, zonas=zonas)
            en_zona = (vmin <= abs(di) <= vmax and abs(dg) <= lmin
                       and (signo == 0 or np.sign(di) == signo))
            if not en_zona and abs(dg) > lmin:
                info["motivo"] = "Mantenga la cara de frente (sin girar a los lados)"
        info["en_zona"] = en_zona
        if not en_zona:
            return
        if res["nitidez"] < config.REG_NITIDEZ_MIN:
            info["motivo"] = "Imagen borrosa: quedese quieto un momento"
            return
        if ahora - reg["t_ultima"] < config.REG_INTERVALO_S:
            return
        # Una muestra girada debe parecerse a las de frente (evita otra persona)
        if clave != "frente" and reg["embs"]:
            frente = np.array([e for e, p in zip(reg["embs"], reg["poses"]) if p == "frente"])
            if float((frente @ res["emb"]).max()) < config.REG_SIMILITUD_MIN:
                info["motivo"] = "La muestra no coincide con las de frente"
                return

        # Muestra aceptada
        if clave == "lado1" and reg["signo_lado"] == 0:
            reg["signo_lado"] = int(np.sign(dg))
        if clave == "vertical1" and reg["signo_vertical"] == 0:
            reg["signo_vertical"] = int(np.sign(di))
        reg["embs"].append(res["emb"])
        reg["poses"].append(clave)
        reg["t_ultima"] = ahora
        if clave == "frente":
            reg["giros"].append(res["giro"])
            reg["inclinaciones"].append(res["inclinacion"])
        reg["conteos"][reg["paso"]] += 1
        info["muestras"] = reg["conteos"][reg["paso"]]
        if reg["conteos"][reg["paso"]] >= objetivo:
            if clave == "frente":
                # Referencia de "de frente" propia de esta persona
                reg["giro0"] = float(np.median(reg["giros"]))
                reg["incl0"] = float(np.median(reg["inclinaciones"]))
            self._siguiente_paso(reg, ahora)

    def _siguiente_paso(self, reg, ahora):
        reg["paso"] += 1
        reg["t_paso"] = ahora
        reg["t_ultima"] = ahora
        if reg["paso"] < len(config.REG_PASOS):
            return
        self._registro = None
        embs = np.array(reg["embs"])
        frente = embs[[p == "frente" for p in reg["poses"]]]
        centro = frente.mean(axis=0)
        centro /= np.linalg.norm(centro) + 1e-9
        consistencia = float((frente @ centro).min())
        self.base.agregar(reg["nombre"], embs, reg["poses"], reemplazar=reg["reemplazar"])
        omitidos = [config.REG_PASOS[i][0] for i in sorted(reg["omitidos"])]
        texto = (f"{reg['nombre']} registrado con {len(embs)} muestras.\n"
                 f"Consistencia de las muestras de frente: {consistencia:.2f}")
        if consistencia < 0.6:
            texto += "\nAVISO: muestras de frente poco consistentes; repita con mejor luz."
        if omitidos:
            texto += ("\nPoses omitidas por tiempo: " + ", ".join(omitidos) +
                      ".\nPuede repetir el registro eligiendo 'Agregar' para completarlas.")
        self.mensajes.put(("registro", texto))

    def _atender_prueba(self, res):
        p = self._prueba
        if p is None:
            return
        transcurrido = time.monotonic() - p["t_inicio"]
        p["frames"] += 1
        p["det"].append(res["t_det"])
        if res["identidad"] is not None:
            p["con_rostro"] += 1
            p["rec"].append(res["t_rec"])
            p["ls"].append(res["l_facial"])
            if res["tipo"] != equidad.NINGUNA:
                p["corregidos"] += 1
            if res["identidad"] == p["persona"]:
                p["correctos"] += 1
            if p["persona"] != DESCONOCIDO and not math.isnan(res["sim"]):
                p["sims"].append(self.base.similitud_con(p["persona"], res["emb"]))
            if p["decision"] is None and res["acceso"] in ("PERMITIDO", "DENEGADO"):
                p["decision"] = res["identidad"] if res["acceso"] == "PERMITIDO" else DESCONOCIDO
                p["t_decision"] = transcurrido
        res["prueba"] = f"PRUEBA en curso: {max(0.0, config.PRUEBA_DURACION_S - transcurrido):.1f} s"
        if transcurrido >= config.PRUEBA_DURACION_S:
            self._prueba = None
            self.mensajes.put(("prueba", self._cerrar_prueba(p)))

    def _cerrar_prueba(self, p):
        decision = p["decision"] or "Sin decisión"
        if decision == "Sin decisión":
            resultado = "FALSO RECHAZO" if p["persona"] != DESCONOCIDO else "Sin decisión"
        elif p["persona"] == DESCONOCIDO:
            resultado = "Acierto (rechazado)" if decision == DESCONOCIDO else "FALSA ACEPTACION"
        elif decision == p["persona"]:
            resultado = "Acierto"
        elif decision in (DESCONOCIDO, "Sin decisión"):
            resultado = "FALSO RECHAZO"
        else:
            resultado = "FALSA ACEPTACION (otra persona)"

        def media(v):
            v = [x for x in v if not math.isnan(x)]
            return round(float(np.mean(v)), 3) if v else ""

        return {
            "fecha": datetime.datetime.now().isoformat(timespec="seconds"),
            "persona_real": p["persona"], "tono_monk": p["tono"], "condicion_luz": p["luz"],
            "correccion_activa": self.aplicar_correccion, "umbral": round(self.umbral, 2),
            "ev": round(self.cam.ev, 1), "resultado": resultado, "decision": decision,
            "tiempo_decision_s": round(p["t_decision"], 2) if p["t_decision"] is not None else "",
            "frames": p["frames"], "frames_con_rostro": p["con_rostro"],
            "pct_frames_correctos": round(100 * p["correctos"] / max(p["con_rostro"], 1), 1),
            "sim_media": media(p["sims"]),
            "sim_min": round(min(p["sims"]), 3) if p["sims"] else "",
            "l_facial_medio": media(p["ls"]),
            "pct_frames_corregidos": round(100 * p["corregidos"] / max(p["con_rostro"], 1), 1),
            "fps_proceso": round(p["frames"] / config.PRUEBA_DURACION_S, 1),
            "det_ms": media(p["det"]), "rec_ms": media(p["rec"]),
        }


# ---------------------------------------------------------------------------
# Interfaz gráfica
# ---------------------------------------------------------------------------
COLOR_ACCESO = {"PERMITIDO": "#1b8a3a", "DENEGADO": "#c0392b",
                "VERIFICANDO": "#d68910", "SIN ROSTRO": "#555555"}


class Interfaz:
    def __init__(self, cam, procesador, base, ancho_video):
        self.cam, self.proc, self.base = cam, procesador, base
        self.ancho_video = ancho_video
        self._imagenes = {}
        self._pintado = None        # (número de cuadro, análisis) ya dibujado en el video
        self._res_mostrado = None   # análisis cuyos datos ya están en los paneles

        self.raiz = tk.Tk()
        self.raiz.title("SARA - Interfaz de pruebas (temporal)")
        self.raiz.protocol("WM_DELETE_WINDOW", self.raiz.destroy)

        self.video = tk.Label(self.raiz, bg="black")
        self.video.grid(row=0, column=0, sticky="n", padx=6, pady=6)
        panel = ttk.Frame(self.raiz, padding=6)
        panel.grid(row=0, column=1, sticky="nsew")

        self.lbl_acceso = tk.Label(panel, text="SIN ROSTRO", font=("Segoe UI", 20, "bold"),
                                   fg="white", bg=COLOR_ACCESO["SIN ROSTRO"], width=18, pady=8)
        self.lbl_acceso.pack(fill="x")
        self.lbl_identidad = ttk.Label(panel, text="", font=("Segoe UI", 12))
        self.lbl_identidad.pack(anchor="w", pady=(4, 0))

        caras = ttk.Frame(panel)
        caras.pack(fill="x", pady=4)
        ttk.Label(caras, text="Rostro alineado").grid(row=0, column=0)
        ttk.Label(caras, text="Lo que ve el modelo").grid(row=0, column=1)
        self.img_alineado = tk.Label(caras, bg="#222", width=140, height=140)
        self.img_alineado.grid(row=1, column=0, padx=2)
        self.img_corregido = tk.Label(caras, bg="#222", width=140, height=140)
        self.img_corregido.grid(row=1, column=1, padx=2)

        self.lbl_datos = ttk.Label(panel, text="", font=("Consolas", 10), justify="left")
        self.lbl_datos.pack(anchor="w", pady=4)

        pestanas = ttk.Notebook(panel)
        pestanas.pack(fill="both", expand=True)
        pestanas.add(self._pestana_ajustes(pestanas), text="Ajustes")
        pestanas.add(self._pestana_registro(pestanas), text="Registro")
        pestanas.add(self._pestana_pruebas(pestanas), text="Pruebas")

        self.raiz.bind("<Key>", self._tecla)
        self._refrescar_usuarios()

    # ---------------- pestañas ----------------
    def _pestana_ajustes(self, padre):
        f = ttk.Frame(padre, padding=8)
        self.var_correccion = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="Aplicar corrección de equidad (CLAHE / gamma)",
                        variable=self.var_correccion,
                        command=lambda: setattr(self.proc, "aplicar_correccion",
                                                self.var_correccion.get())).pack(anchor="w")
        ttk.Label(f, text="Umbral de similitud:").pack(anchor="w", pady=(10, 0))
        self.var_umbral = tk.DoubleVar(value=self.proc.umbral)
        self.lbl_umbral = ttk.Label(f, text=f"{self.proc.umbral:.2f}")
        ttk.Scale(f, from_=0.20, to=0.80, variable=self.var_umbral,
                  command=self._cambiar_umbral).pack(fill="x")
        self.lbl_umbral.pack(anchor="w")
        ttk.Label(f, text="Compensación de exposición (EV):").pack(anchor="w", pady=(10, 0))
        fila = ttk.Frame(f)
        fila.pack(anchor="w")
        ttk.Button(fila, text="EV -", width=6,
                   command=lambda: self.cam.ajustar_ev(-config.EV_PASO)).pack(side="left")
        ttk.Button(fila, text="EV 0", width=6,
                   command=lambda: self.cam.establecer_ev(config.EV_BASE)).pack(side="left", padx=4)
        ttk.Button(fila, text="EV +", width=6,
                   command=lambda: self.cam.ajustar_ev(config.EV_PASO)).pack(side="left")
        ttk.Label(f, text="Teclas: + / - EV, 0 EV base, c corrección on/off",
                  foreground="#777").pack(anchor="w", pady=(10, 0))
        return f

    def _pestana_registro(self, padre):
        f = ttk.Frame(padre, padding=8)
        ttk.Label(f, text="Nombre de la persona:").pack(anchor="w")
        self.var_nombre = tk.StringVar()
        ttk.Entry(f, textvariable=self.var_nombre).pack(fill="x")
        fila = ttk.Frame(f)
        fila.pack(fill="x", pady=4)
        ttk.Button(fila, text="Iniciar registro guiado",
                   command=self._registrar).pack(side="left", fill="x", expand=True)
        ttk.Button(fila, text="Cancelar", command=self.proc.cancelar_registro).pack(side="left",
                                                                                  padx=(4, 0))
        self.lbl_pasos = []
        for _, instruccion, objetivo in config.REG_PASOS:
            lbl = ttk.Label(f, text=f"○ {instruccion} (0/{objetivo})", foreground="#777")
            lbl.pack(anchor="w")
            self.lbl_pasos.append(lbl)
        ttk.Label(f, text="Registrados:").pack(anchor="w", pady=(6, 0))
        self.lista_usuarios = tk.Listbox(f, height=5)
        self.lista_usuarios.pack(fill="both", expand=True)
        ttk.Button(f, text="Eliminar seleccionado", command=self._eliminar).pack(fill="x", pady=4)
        return f

    def _actualizar_pasos(self):
        est = self.proc.estado_registro()
        for i, (lbl, (_, instruccion, objetivo)) in enumerate(zip(self.lbl_pasos,
                                                                    config.REG_PASOS)):
            if est is None:
                lbl.configure(text=f"○ {instruccion} (0/{objetivo})", foreground="#777")
                continue
            n = est["conteos"][i]
            if i in est["omitidos"]:
                lbl.configure(text=f"✖ {instruccion} (omitido)", foreground="#c0392b")
            elif n >= objetivo:
                lbl.configure(text=f"✔ {instruccion} ({n}/{objetivo})", foreground="#1b8a3a")
            elif i == est["paso"]:
                lbl.configure(text=f"▶ {instruccion} ({n}/{objetivo})", foreground="#d68910")
            else:
                lbl.configure(text=f"○ {instruccion} ({n}/{objetivo})", foreground="#777")

    def _pestana_pruebas(self, padre):
        f = ttk.Frame(padre, padding=8)
        ttk.Label(f, text="¿Quién está frente a la cámara?").pack(anchor="w")
        self.cmb_persona = ttk.Combobox(f, state="readonly")
        self.cmb_persona.pack(fill="x")
        ttk.Label(f, text="Tono de piel (escala Monk):").pack(anchor="w", pady=(6, 0))
        self.cmb_tono = ttk.Combobox(f, state="readonly", values=TONOS_MONK)
        self.cmb_tono.current(0)
        self.cmb_tono.pack(fill="x")
        ttk.Label(f, text="Condición de luz:").pack(anchor="w", pady=(6, 0))
        self.cmb_luz = ttk.Combobox(f, state="readonly", values=CONDICIONES_LUZ)
        self.cmb_luz.current(0)
        self.cmb_luz.pack(fill="x")
        ttk.Button(f, text=f"Iniciar prueba ({config.PRUEBA_DURACION_S:.0f} s)",
                   command=self._iniciar_prueba).pack(fill="x", pady=(8, 2))
        ttk.Button(f, text="Ver resumen de pruebas", command=self._ver_resumen).pack(fill="x")
        self.lbl_prueba = ttk.Label(f, text="", wraplength=330, justify="left")
        self.lbl_prueba.pack(anchor="w", pady=6)
        return f

    # ---------------- acciones ----------------
    def _cambiar_umbral(self, _=None):
        self.proc.umbral = round(self.var_umbral.get(), 2)
        self.lbl_umbral.configure(text=f"{self.proc.umbral:.2f}")

    def _tecla(self, ev):
        if isinstance(self.raiz.focus_get(), (tk.Entry, ttk.Entry)):
            return
        if ev.char == "+":
            self.cam.ajustar_ev(config.EV_PASO)
        elif ev.char == "-":
            self.cam.ajustar_ev(-config.EV_PASO)
        elif ev.char == "0":
            self.cam.establecer_ev(config.EV_BASE)
        elif ev.char in ("c", "C"):
            self.var_correccion.set(not self.var_correccion.get())
            self.proc.aplicar_correccion = self.var_correccion.get()

    def _registrar(self):
        nombre = self.var_nombre.get().strip()
        if not nombre:
            messagebox.showwarning("Registro", "Escriba el nombre de la persona.")
            return
        if nombre == DESCONOCIDO:
            messagebox.showwarning("Registro", "Ese nombre está reservado.")
            return
        if self.proc.registrando() or self.proc.probando():
            return
        reemplazar = True
        if nombre in self.base.nombres():
            r = messagebox.askyesnocancel(
                "Registro", f"{nombre} ya está registrado ({self.base.resumen(nombre)}).\n\n"
                            "Sí = AGREGAR estas muestras a las que ya tiene\n"
                            "No = REEMPLAZAR todas sus muestras")
            if r is None:
                return
            reemplazar = not r
        self.proc.solicitar_registro(nombre, reemplazar)

    def _eliminar(self):
        sel = self.lista_usuarios.curselection()
        if sel:
            self.base.eliminar(self._nombres_lista[sel[0]])
            self._refrescar_usuarios()

    def _refrescar_usuarios(self):
        nombres = self.base.nombres()
        self._nombres_lista = nombres
        self.lista_usuarios.delete(0, "end")
        for n in nombres:
            self.lista_usuarios.insert("end", f"{n}  ({self.base.resumen(n)})")
        self.cmb_persona.configure(values=nombres + [DESCONOCIDO])
        if self.cmb_persona.get() not in nombres + [DESCONOCIDO]:
            self.cmb_persona.set(nombres[0] if nombres else DESCONOCIDO)

    def _iniciar_prueba(self):
        if self.proc.probando() or self.proc.registrando():
            return
        if not self.base.nombres():
            messagebox.showwarning("Pruebas", "Primero registre al menos una persona.")
            return
        self.lbl_prueba.configure(text="Prueba en curso...")
        self.proc.iniciar_prueba(self.cmb_persona.get(), self.cmb_tono.get(), self.cmb_luz.get())

    def _guardar_resultado(self, fila):
        ruta = config.ARCHIVO_RESULTADOS_PRUEBA
        ruta.parent.mkdir(parents=True, exist_ok=True)
        nuevo = not ruta.exists()
        with open(ruta, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNAS_CSV, delimiter=";")
            if nuevo:
                w.writeheader()
            w.writerow(fila)
        log.info("Resultado de prueba: %s", fila)

    def _ver_resumen(self):
        ruta = config.ARCHIVO_RESULTADOS_PRUEBA
        if not ruta.exists():
            messagebox.showinfo("Resumen", "Aún no hay pruebas guardadas.")
            return
        with open(ruta, encoding="utf-8-sig") as f:
            filas = list(csv.DictReader(f, delimiter=";"))
        grupos = defaultdict(Counter)
        for fl in filas:
            clave = (fl["tono_monk"], fl["condicion_luz"],
                     "con corr." if fl["correccion_activa"] == "True" else "sin corr.")
            r = fl["resultado"]
            grupos[clave]["total"] += 1
            grupos[clave]["aciertos"] += r.startswith("Acierto")
            grupos[clave]["falso_rechazo"] += r == "FALSO RECHAZO"
            grupos[clave]["falsa_aceptacion"] += r.startswith("FALSA ACEPTACION")
        lineas = [f"{'Tono':<12}{'Luz':<28}{'Corrección':<12}{'N':>4}{'Acierto':>9}"
                  f"{'F.Rech':>8}{'F.Acep':>8}", "-" * 81]
        for (tono, luz, corr), c in sorted(grupos.items()):
            n = c["total"]
            lineas.append(f"{tono:<12}{luz[:27]:<28}{corr:<12}{n:>4}"
                          f"{100 * c['aciertos'] / n:>8.0f}%{100 * c['falso_rechazo'] / n:>7.0f}%"
                          f"{100 * c['falsa_aceptacion'] / n:>7.0f}%")
        lineas += ["", f"Total de pruebas: {len(filas)}", f"Archivo: {ruta}"]
        v = tk.Toplevel(self.raiz)
        v.title("Resumen de pruebas")
        t = tk.Text(v, font=("Consolas", 10), width=84, height=min(30, len(lineas) + 2))
        t.insert("1.0", "\n".join(lineas))
        t.configure(state="disabled")
        t.pack(padx=6, pady=6)

    # ---------------- dibujo ----------------
    def _mostrar(self, etiqueta, clave, img_bgr):
        img = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)))
        etiqueta.configure(image=img)
        self._imagenes[clave] = img

    def _vista(self, res, frame=None):
        """Dibuja el video. frame = cuadro en vivo de la cámara; encima se pintan los
        recuadros del último análisis (puede ser de un cuadro un poco anterior)."""
        if frame is None or frame.shape != res["frame"].shape:
            frame = res["frame"]
        e = self.ancho_video / frame.shape[1]
        if abs(e - 1.0) < 0.01:
            vista = frame.copy()
        else:
            vista = cv2.resize(frame, None, fx=e, fy=e, interpolation=cv2.INTER_AREA)
        for i, r in enumerate(res["rostros"]):
            x1, y1, x2, y2 = (r.bbox * e).astype(int)
            if i == 0 and res["identidad"] is not None:
                color = {"PERMITIDO": (60, 200, 60), "DENEGADO": (40, 40, 220)}.get(
                    res["acceso"], (0, 200, 255))
            else:
                color = (160, 160, 160)
            cv2.rectangle(vista, (x1, y1), (x2, y2), color, 2)
            if r.puntos is not None:
                for px, py in (r.puntos * e).astype(int):
                    cv2.circle(vista, (px, py), 2, (255, 255, 0), -1)
            if i == 0 and res["identidad"] is not None:
                txt = f"{res['identidad']} {res['sim']:.2f}" if not math.isnan(res["sim"]) \
                    else res["identidad"]
                cv2.putText(vista, txt, (x1, max(15, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX,
                            0.6, (0, 0, 0), 4, cv2.LINE_AA)
                cv2.putText(vista, txt, (x1, max(15, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX,
                            0.6, color, 1, cv2.LINE_AA)
        if res["rect_piel"]:
            x0, y0, x1, y1 = (int(v * e) for v in res["rect_piel"])
            cv2.rectangle(vista, (x0, y0), (x1, y1), (0, 255, 255), 1)
        if res.get("registro"):
            self._dibujar_guia(vista, res["registro"])
        elif res.get("prueba"):
            cv2.rectangle(vista, (0, vista.shape[0] - 34), (vista.shape[1], vista.shape[0]),
                          (0, 0, 0), -1)
            cv2.putText(vista, res["prueba"], (10, vista.shape[0] - 11),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 1, cv2.LINE_AA)
        return vista

    @staticmethod
    def _dibujar_guia(vista, info):
        """Instrucción del paso actual y medidor de pose con la zona objetivo."""
        alto, ancho = vista.shape[:2]
        cv2.rectangle(vista, (0, alto - 110), (ancho, alto), (0, 0, 0), -1)
        total = len(config.REG_PASOS)
        titulo = (f"Paso {info['paso'] + 1}/{total}: {info['instruccion']}  "
                  f"[{info['muestras']}/{info['objetivo']}]")
        cv2.putText(vista, titulo, (10, alto - 84), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                    (0, 255, 255), 1, cv2.LINE_AA)
        if info["motivo"]:
            estado, color = info["motivo"], (80, 160, 255)
        elif info["en_zona"]:
            estado, color = "Bien! mantengase asi...", (80, 220, 80)
        else:
            estado, color = "Mueva la cabeza hasta que el marcador entre en la zona verde", \
                (200, 200, 200)
        cv2.putText(vista, f"{estado}   ({info['restante']:.0f} s)", (10, alto - 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
        if info["eje"] is None or math.isnan(info["valor"]):
            return
        # Medidor: barra horizontal con zonas objetivo (verde) y marcador actual
        rango = 1.1 if info["eje"] == "giro" else 0.45
        x0, x1, y = 40, ancho - 40, alto - 28

        def a_px(v):
            return int(x0 + (np.clip(v, -rango, rango) + rango) / (2 * rango) * (x1 - x0))

        cv2.rectangle(vista, (x0, y - 8), (x1, y + 8), (70, 70, 70), -1)
        for a, b in info["zonas"]:
            cv2.rectangle(vista, (a_px(a), y - 8), (a_px(b), y + 8), (40, 140, 40), -1)
        cv2.line(vista, (a_px(0), y - 12), (a_px(0), y + 12), (160, 160, 160), 1)
        xm = a_px(info["valor"])
        cv2.circle(vista, (xm, y), 9, (80, 220, 80) if info["en_zona"] else (0, 200, 255), -1)
        etiqueta = "giro" if info["eje"] == "giro" else "arriba / abajo"
        cv2.putText(vista, etiqueta, (x0, y - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                    (200, 200, 200), 1, cv2.LINE_AA)

    def _sin_camara(self):
        alto = self.ancho_video * 3 // 4
        v = np.zeros((alto, self.ancho_video, 3), np.uint8)
        cv2.putText(v, f"CAMARA: {self.cam.estado.value}", (20, 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 255), 2, cv2.LINE_AA)
        msg = self.cam.mensaje.encode("ascii", "replace").decode()
        for i in range(0, len(msg), 60):
            cv2.putText(v, msg[i:i + 60], (20, 110 + 28 * (i // 60)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        return v

    def _ciclo(self):
        while not self.proc.mensajes.empty():
            tipo, contenido = self.proc.mensajes.get()
            if tipo == "registro":
                self._refrescar_usuarios()
                self.var_nombre.set("")
                messagebox.showinfo("Registro", contenido)
            elif tipo == "error":
                messagebox.showwarning("Registro", contenido)
            elif tipo == "prueba":
                self._guardar_resultado(contenido)
                c = contenido
                self.lbl_prueba.configure(text=(
                    f"Resultado: {c['resultado']}\nDecisión: {c['decision']} "
                    f"en {c['tiempo_decision_s'] or '-'} s\n"
                    f"Frames correctos: {c['pct_frames_correctos']}% de {c['frames_con_rostro']}\n"
                    f"Similitud media: {c['sim_media']} (mín {c['sim_min']})\n"
                    f"L facial medio: {c['l_facial_medio']} | corregidos {c['pct_frames_corregidos']}%\n"
                    "Guardado en resultados_pruebas.csv"))

        self._actualizar_pasos()
        res = self.proc.resultado()
        if res is None:
            self._mostrar(self.video, "video", self._sin_camara())
            self.lbl_acceso.configure(text="SIN CAMARA", bg="#555555")
            self._pintado = self._res_mostrado = None
        else:
            # Video en vivo: se pinta cada cuadro nuevo de la cámara, no solo los analizados.
            vivo, numero, _ = self.cam.obtener_frame()
            clave = (numero, id(res))
            if clave != self._pintado:
                self._pintado = clave
                self._mostrar(self.video, "video", self._vista(res, vivo))
            if id(res) == self._res_mostrado:
                self.raiz.after(config.INTERFAZ_REPINTAR_MS, self._ciclo)
                return
            self._res_mostrado = id(res)
            acceso = res["acceso"]
            self.lbl_acceso.configure(text=f"ACCESO {acceso}" if acceso in ("PERMITIDO", "DENEGADO")
                                      else acceso, bg=COLOR_ACCESO[acceso])
            if res["identidad"] is None:
                self.lbl_identidad.configure(text="")
            else:
                mas_parecido = res["nombre"] or "(nadie registrado)"
                self.lbl_identidad.configure(
                    text=f"Más parecido: {mas_parecido}   similitud {res['sim']:.3f}"
                    if not math.isnan(res["sim"]) else f"Más parecido: {mas_parecido}")
            if res["alineado"] is not None:
                self._mostrar(self.img_alineado, "al", cv2.resize(res["alineado"], (140, 140)))
                self._mostrar(self.img_corregido, "co", cv2.resize(res["corregido"], (140, 140)))
            meta = res.get("meta") or {}
            sim_sin = "" if math.isnan(res["sim_sin"]) else f"{res['sim_sin']:.3f}"
            self.lbl_datos.configure(text="\n".join([
                f"Cámara: {self.cam.estado.value}  {res['frame'].shape[1]}x{res['frame'].shape[0]}",
                f"FPS cámara {self.cam.fps:5.1f} | FPS proceso {res['fps']:5.1f}",
                f"Detección {res['t_det']:6.1f} ms | Reconoc. {res['t_rec']:6.1f} ms",
                f"Rostros: {len(res['rostros'])}  conf. "
                + (f"{res['principal'].confianza:.2f}" if res["principal"] else "-"),
                f"L facial {res['l_facial']:6.1f} | L frame {res['l_frame']:6.1f}",
                f"Corrección: {res['tipo']}",
                f"Similitud sin corrección: {sim_sin or '-'}",
                f"Coincide con muestra: {res['pose_muestra'] or '-'}",
                f"Giro {res['giro']:+.2f} | Incl. {res['inclinacion']:.2f}"
                f" | Nitidez {res['nitidez']:.0f}",
                f"EV {self.cam.ev:+.1f} | exp {meta.get('ExposureTime', 0) / 1000:.1f} ms"
                f" | gan {meta.get('AnalogueGain', 0):.2f}",
                f"Umbral {self.proc.umbral:.2f} | {config.REC_FRAMES_CONSECUTIVOS} frames seguidos",
            ]))
        self.raiz.after(config.INTERFAZ_REPINTAR_MS, self._ciclo)

    def ejecutar(self):
        self.raiz.after(config.INTERFAZ_REPINTAR_MS, self._ciclo)
        self.raiz.mainloop()


def main():
    parser = argparse.ArgumentParser(description="Interfaz temporal de pruebas de SARA")
    parser.add_argument("--webcam", action="store_true", help="usar la webcam del PC")
    parser.add_argument("--indice", type=int, default=0, help="índice de la webcam (0, 1, ...)")
    parser.add_argument("--ancho-video", type=int, default=640,
                        help="ancho de la vista de video en pantalla (px)")
    args = parser.parse_args()

    config.configurar_logging()
    if args.webcam:
        from camara_webcam import CamaraWebcam
        cam = CamaraWebcam(indice=args.indice)
    else:
        cam = CamaraPi()
    base = BaseUsuarios()
    proc = Procesador(cam, base)
    cam.iniciar()
    proc.iniciar()
    try:
        Interfaz(cam, proc, base, args.ancho_video).ejecutar()
    finally:
        proc.detener()
        cam.detener()


if __name__ == "__main__":
    main()
