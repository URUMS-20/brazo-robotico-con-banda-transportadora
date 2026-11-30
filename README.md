# Brazo Robótico · The Genesis

Brazo de 6 articulaciones (7 servos) controlado desde una página web, con gemelo digital 3D,
visión artificial por color y banda transportadora. ESP32 + PCA9685 + Flask + OpenCV.

📖 **Documentación en línea:** https://urums-20.github.io/brazo-robotico-con-banda-transportadora/

## Contenido
| Carpeta | Qué es |
|---|---|
| `firmware_esp32/` | Firmware del ESP32 (PlatformIO) |
| `servidor_web/` | Servidor Flask, interfaz web, visión y gemelo 3D |
| `docs/` | Sitio de documentación (GitHub Pages) |
| `readme.txt`, `requerimientos.txt` | Documentación completa y requisitos |

## Interfaz y celda con cámara
El panel incluye una celda automática: la cámara reconoce un cubo de color (rojo, verde, azul o amarillo,
en 5 y 7 cm), la banda lo lleva al punto de toma y el brazo ejecuta las posturas que tú le enseñas. El gemelo
digital sigue el ciclo en vivo y también sirve para probarlo sin brazo ni cámara. Hay estaciones ESP-NOW
opcionales y un selector de puerto COM en la barra superior.

![Panel completo](docs/assets/img/interfaz/panel_inicio.png)

![Ciclo simulado en el gemelo digital](docs/assets/img/interfaz/ciclo_simulado.jpg)

| | |
|---|---|
| ![Ciclo banda primero](docs/assets/img/interfaz/flujo_banda_primero.png) | ![Pasos de preparación](docs/assets/img/interfaz/panel_pasos_celda.png) |

Las capturas son del panel en modo simulación con una escena de cámara simulada: sirven de referencia visual,
no son del brazo físico. Guía completa en la [documentación](https://urums-20.github.io/brazo-robotico-con-banda-transportadora/interfaz.html)
y notas del equipo en [`servidor_web/LEEME_GEMELO_VIVO.txt`](servidor_web/LEEME_GEMELO_VIVO.txt).

## Arranque rápido
```bash
cd servidor_web
python -m pip install -r requirements.txt
python app.py        # abre http://localhost:5000
```
Sin ESP32 conectado se usa un ESP32 simulado.
