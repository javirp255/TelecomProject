# Arquitectura y Archivos del Proyecto — Túnel UDP Confiable

## Objetivo de este documento
Este archivo está diseñado para entregárselo a la IA de **Chami** (y para que ambos tengamos claro el mapa del sistema). Explica **qué hace cada archivo** del repositorio `TelecomProject`, cómo se reparte el trabajo entre **Javier** (macOS) y **Chami** (Windows), y cómo se conectan ambos bloques hacia la entrega de mañana (miércoles 2 de diciembre de 2026) a las **12:00 a. m.**

---

## Estructura de archivos y responsabilidad

### Archivos generales y pruebas
- **`README.md`**: Descripción general del proyecto, propósito del túnel confiable sobre UDP, cómo ejecutarlo y guion/resumen de la demostración en vivo (4–5 minutos).
- **`requirements.txt`**: Dependencias externas de Python (principalmente `rich` para la interfaz y monitoreo en consola).
- **`instrucciones_chami.md`** *(o `INSTRUCCIONES_CHAMI.md`)*: Indicaciones generales de trabajo, roles y dinámica de avance.
- **`muestras/`**: Carpeta con archivos de prueba (como imágenes ligeras, por ejemplo `prueba.png`) para validar envío, detección/corrección de errores y reconstrucción.

### Bloque A — Javier (Protocolo, Errores y ARQ)
- **`trama.py`**:
  - Define la estructura de cada trama (`seq`, `tipo` como `DATA`/`ACK`/`NACK`/`EOF`, `payload`, `perfil` y `control`).
  - Serializa/deserializa tramas (`a_json`, `a_bytes`, `desde_json`, `desde_bytes`), fragmenta mensajes/datos y reconstruye el contenido recibido.
- **`errores.py`**:
  - Implementa las rutinas de detección, medición y corrección de errores: **CRC**, **Distancia Hamming** y **Código Hamming** (corrección de 1 bit), además de utilidades de conversión a bits y simulación de alteración de bits.
  - Se irá ampliando con **VRC** y **LRC** conforme avance el sistema.
- **`arq.py`**:
  - Implementa el control de secuencia y retransmisiones (**Go-Back-N** inicial con `ControlARQ` y `ReceptorARQ`, evaluando extenderlo a Rechazo Selectivo si alcanza el tiempo).
  - Gestiona ventanas, `ACK`/`NACK`, reintentos y qué tramas retransmitir.

### Bloque B — Chami (Red UDP, Proxy de Canal y Consola)
- **`proxy.py`**:
  - Actúa como intermediario UDP entre emisor y receptor para simular un **canal ruidoso**.
  - Debe permitir activar o ajustar en vivo (por teclado/menú o parámetros):
    - **Ruido:** alterar 1 bit o varios bits en el paquete/trama.
    - **Atenuación / Pérdida:** descartar paquetes o simular pérdida de señal.
    - **Distorsión / Retraso:** agregar latencia/retardo o alterar orden cuando aplique.
    - **Perfiles de canal, interfaz y modo:** opciones configurables para medio guiado (par trenzado, coaxial, fibra óptica) vs. no guiado (satélite, estaciones terrenas, infrarrojo), interfaces (`RS-232C`, `RS-449`, `X.21`, `X.22`) y modos (`Simplex`, `Half-Duplex`, `Full-Duplex`; `Asíncrono`, `Síncrono`, `Isócrono`).
- **`nodo.py`**:
  - Maneja los **sockets UDP** (`AF_INET`, `SOCK_DGRAM`) para enviar y recibir (con capacidad de actuar en ambos roles para pruebas bidireccionales y alternancia).
  - Conecta `trama.py`, `errores.py` y `arq.py` con el envío/recepción de datagramas.
  - Muestra el estado en consola usando `rich` y guarda/abre las imágenes recibidas (`start` en Windows, `open` en macOS).

---

## Flujo general de comunicación
1. `nodo.py` toma el texto o archivo de prueba (por ejemplo una imagen de `muestras/`), lo divide y usa `trama.py` para construir las tramas.
2. Se calculan los campos de control de errores con `errores.py` y se adjuntan a la trama.
3. `nodo.py` envía los datagramas UDP hacia `proxy.py` (o directo en pruebas sin proxy).
4. `proxy.py` aplica opcionalmente ruido, pérdida/atenuación o retraso/distorsión según el perfil/configuración y reenvía al destino.
5. El `nodo.py` receptor recibe la trama, valida/corrige/mide con `errores.py`, coordina `ACK`/`NACK` y retransmisiones con `arq.py`, y reconstruye el mensaje o archivo final.

---

## Pautas de coordinación
- **Avance incremental:** Primero lograr el ciclo completo en `127.0.0.1` (texto e imagen ligera, CRC + Hamming 1 bit + ARQ básico + ruido/pérdida en `proxy.py`), y luego pasar a pruebas reales entre macOS y Windows (cable Ethernet y red inalámbrica/hotspot) y sumar más métodos/perfiles.
- **Respetar los módulos:** Mantener las interfaces limpias entre el Bloque A y el Bloque B para evitar conflictos en Git.