# SARA Web (Python) – página web + cámara en la Raspberry Pi

Es el SARA del proyecto C#, pasado a **HTML + CSS + JavaScript** (las páginas, con el mismo diseño)
y **Python + Flask** (el servidor y la base de datos SQLite).

## Cómo funciona

```
 PC (servidor SARA)                                   Raspberry Pi (cámara)
 ─────────────────                                    ─────────────────────
 1. Página SARA: crear cuenta                         4. sara_camara.py descarga los vectores
 2. Registro biométrico: 4 a 6 fotos (webcam)  ──►    5. La persona se para frente a la cámara
 3. Cada foto → vector de 128 números → BD            6. Compara, vota y pregunta al servidor
                                                ◄──   7. Ventana VERDE (acceso) o ROJA (denegado)
 8. El historial aparece en la página (Ingresos)          (se mira por VNC Viewer)
```

| Archivo | Qué hace |
|---|---|
| `app.py` | Servidor: páginas y API (`/api/...`). La Raspberry usa `/api/camara/...` con una clave. |
| `static/*.html`, `static/css/sara.css`, `static/js/*.js` | Las páginas: inicio, login / crear cuenta, panel (aprendiz, instructor, administrador), registro biométrico. |
| `reconocimiento.py` | Cara → vector: **Haar cascades** de OpenCV (cara y ojos) + alineación + **SFace** (128 números). Lo usan el PC y la Raspberry, así los vectores se pueden comparar. |
| `sara_camara.py` | Ventana de la cámara en la Raspberry (la que se ve por VNC). |
| `camara.py` | Lee la Pi Camera (Picamera2) o una webcam USB. |
| `db.py`, `seguridad.py`, `ajustes.py` | Base de datos (mismas tablas que el C#), contraseñas PBKDF2, configuración. |
| `modelos/haarcascades/*.xml` | Haar cascades de github.com/opencv/opencv/tree/4.x/data/haarcascades (ya vienen entrenados). |
| `modelos/face_recognition_sface_2021dec.onnx` | Modelo que convierte la cara en vector. |

**¿Hay que entrenar el modelo?** No. Los Haar cascades y SFace ya vienen entrenados. "Registrar" a una
persona es guardar sus 4–6 vectores; desde ese momento la Raspberry la reconoce, sin reentrenar.
Las caras alineadas (112×112) también se guardan en `datos/fotos_registro/` por si luego quieren entrenar otro modelo.

## 1. Encender el servidor en el PC
En PowerShell, dentro de `Modelo-SARA\sara_web`:
```
.\venv\Scripts\python.exe app.py
```
Se abre `http://localhost:5000`. La consola muestra la **IP para la Raspberry** y la **clave de la cámara**.
Para detener: **Ctrl + C**. (Si falta el entorno: `py -m venv venv` y `.\venv\Scripts\python.exe -m pip install -r requirements.txt`.)

> El registro biométrico usa la webcam **del navegador**, y los navegadores solo la permiten en `http://localhost`
> (o https). Por eso el registro se hace en el mismo PC del servidor. Desde otro equipo se pueden **subir fotos**.

## 2. Crear cuentas y registrar rostros
1. **Crear cuenta → Administrador** (la primera vez).
2. Crea la cuenta de la persona (Aprendiz, Instructor…). Al crearla pasa directo al **registro biométrico**.
3. Sigue las 6 indicaciones (frente, izquierda, derecha, sonrisa, barbilla, frente). Cada foto se revisa al
   instante (✔ verde o ✖ rojo con el motivo). Con **4 a 6 fotos válidas** + la autorización (Ley 1581) → **Guardar**.
   El administrador también puede registrar a otra persona: **Gestión → Cuentas → botón de cámara**.

## 3. La Raspberry Pi
**Una sola vez** (en el PC, PowerShell, en `Modelo-SARA`): copia el proyecto
```
.\subir_a_raspberry.ps1
```
En la Raspberry (terminal en el escritorio VNC) revisa que estén Tk y OpenCV:
```
sudo apt install -y python3-tk python3-opencv
```
(`onnxruntime` ya está en `~/Modelo-SARA/venv`; si no: `~/Modelo-SARA/venv/bin/pip install onnxruntime`.)

**Cada vez**: en la página SARA entra como administrador → **Gestión → Raspberry Pi** y copia el comando
(ya trae la IP del PC y la clave). Pégalo en la terminal de la Raspberry; es parecido a:
```
cd ~/Modelo-SARA/sara_web
../venv/bin/python sara_camara.py --servidor http://192.168.1.109:5000 --clave abc123
```
Se abre la ventana **"SARA · Cámara del comedor"** (míralo con VNC Viewer):
- Recuadro **verde** = cara conocida, **rojo** = desconocida, **naranja** = acércate.
- Tras ~2 s decide y muestra **VERDE "¡Siga! Acceso permitido"** o **ROJO "Acceso denegado"** con el motivo.
- A la derecha: últimos ingresos de hoy y si está conectada al servidor.
- **F11** pantalla completa · **Q** salir. Con webcam USB: agrega `--camara webcam`.

El PC y la Raspberry deben estar en la **misma red**. Si la ventana dice "No se pudo conectar", revisa la IP
y que el **Firewall de Windows** permita Python en redes privadas.

## 4. Ver el historial
Administrador → **Reportes → Ingresos**: se actualiza solo cada 2 s y avisa con cada intento (nombre,
resultado, % de coincidencia). La pestaña **Raspberry Pi** muestra si la cámara está conectada.

## Reglas de acceso
En **Gestión → Precios y reglas** (todas apagadas para las pruebas, así basta con estar registrado):
- Exigir reserva del día · Solo un ingreso por día · Validar horario de almuerzo (12:00 m. – 1:30 p. m.).

## Ajustes útiles
- `reconocimiento.py` → `UMBRAL_SIMILITUD = 0.55`: súbelo (0,60) si confunde personas; bájalo (0,45–0,50) si no reconoce a alguien registrado.
- Variables de entorno: `SARA_PUERTO` (puerto, 5000), `SARA_DATOS` (carpeta de la base de datos).
