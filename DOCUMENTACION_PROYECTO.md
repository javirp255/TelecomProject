# Documentación del proyecto — Túnel de Transmisión Confiable sobre UDP

Documento generado a partir de la lectura del código actual (rama `bloque-b-chami`, último commit `7cf2283`).
Autores: **Javier** (Bloque A: protocolo, errores y ARQ) y **Chami** (Bloque B: red UDP, proxy de canal, consola e interfaz web).

---

## 1. Qué es

UDP no garantiza entrega, orden ni integridad. Este proyecto construye **encima de UDP** un túnel confiable y lo prueba contra un **canal ruidoso simulado** (un proxy que daña, pierde, retrasa y reordena paquetes).

```
 Nodo A (UDP 9002)  <──>  Proxy ruidoso (UDP 9000)  <──>  Nodo B (UDP 9001)
   emite y recibe          ruido / pérdida / retardo         emite y recibe
                           reorden / perfil del canal
```

Cada nodo envía y recibe a la vez. Todo el tráfico pasa por el proxy, que decide qué le ocurre a cada datagrama.

Los conceptos de telecomunicaciones que se demuestran:

| Concepto | Dónde |
|---|---|
| Detección de errores: CRC, VRC, LRC | `errores.py` |
| Corrección de errores: código Hamming (1 bit) y distancia Hamming | `errores.py` |
| Control de flujo y errores: ARQ Go-Back-N con ACK/NACK | `arq.py`, `nodo.py` |
| Medios guiados y no guiados (par trenzado, coaxial, fibra, satélite, estación terrena, infrarrojo) | `proxy.py` |
| Sentido de transmisión: Simplex, Half-Duplex, Full-Duplex | `proxy.py` |
| Sincronía: Asíncrono, Síncrono, Isócrono | `proxy.py` |
| Ruido, atenuación (pérdida), distorsión (retardo, jitter, reorden) | `proxy.py` |

---

## 2. Estructura del repositorio

| Archivo | Líneas | Bloque | Función |
|---|---|---|---|
| `trama.py` | 164 | A | Estructura `Trama`, serialización JSON, fragmentación y reconstrucción de texto y archivos |
| `errores.py` | 211 | A | CRC, VRC, LRC, Hamming, distancia Hamming y utilidades de bits |
| `arq.py` | 135 | A | `ControlARQ` (emisor) y `ReceptorARQ` (receptor), Go-Back-N |
| `nodo.py` | 693 | B | `NodoUDP`: sockets, protección de tramas, ARQ en red, consola `rich` |
| `proxy.py` | 429 | B | `ProxyRuidoso`: canal simulado y consola de control |
| `web.py` | 620 | B | Servidor HTTP local + SSE; reutiliza `NodoUDP` y `ProxyRuidoso` y expone las demos |
| `web/index.html` | 883 | B | Interfaz principal del túnel |
| `web/demo.html`, `demo-lrc.html`, `demo-2d.html`, `demo-hamming.html` | ~165 c/u | B | Demos didácticas de VRC, LRC, VRC+LRC y Hamming |
| `muestras/` | — | — | Imágenes de prueba (`prueba.png`) |
| `README.md` | 207 | — | Guía de uso, red real Mac↔Windows y guion de la demo |
| `INSTRUCCIONES_CHAMI.md` | 52 | — | Mapa de archivos y reparto de trabajo (documento original) |
| `requirements.txt` | 1 | — | Única dependencia externa: `rich` |
| `.gitignore` | — | — | Ignora `recibidos/`, `subidas/`, `__pycache__/`, `.venv/`, `muestras/recibida_*` |

Carpetas que se crean al ejecutar: `recibidos/` (archivos que llegan al receptor, como `rx_<nombre>`) y `subidas/` (imágenes subidas desde la web).

---

## 3. Bloque A: protocolo, errores y ARQ

### 3.1 `trama.py`

`Trama` es un `dataclass` con cinco campos:

| Campo | Tipo | Significado |
|---|---|---|
| `seq` | int | Número de secuencia |
| `tipo` | str | `DATA`, `ACK`, `NACK` o `EOF` |
| `payload` | str | Datos (texto o fragmento Base64) |
| `perfil` | str | Etiqueta del canal, p. ej. `guiado (fibra_optica) / Full-Duplex / Asíncrono` |
| `control` | dict | Diccionario extensible: metadatos y campos de protección |

Métodos: `a_json`, `a_bytes`, `desde_json`, `desde_bytes`. En red viaja como JSON UTF-8.

Funciones:
- `fragmentar_texto(texto, tamano_bloque)`: parte una cadena en bloques fijos.
- `crear_tramas_de_texto(texto, tamano_bloque=8)`: genera tramas `DATA` numeradas y una `EOF` final con `total_data`.
- `crear_tramas_de_archivo(ruta, tamano_bloque=512)`: lee el archivo, lo pasa a Base64 y lo fragmenta; la `EOF` lleva `archivo`, `total_data` y `bytes_originales`.
- `reconstruir_texto(tramas)` y `reconstruir_archivo(tramas, ruta_salida)`: ordenan por `seq`, concatenan y (en archivos) decodifican Base64.

`nodo.py` usa bloques de **8 caracteres** para texto y de **256** para archivos.

### 3.2 `errores.py`

**Utilidades:** `texto_a_bits`, `bits_a_texto`, `voltear_bit`, `distancia_hamming`.

**CRC** (división módulo 2):
- `calcular_crc(bits, generador="10011")` y `verificar_crc(...)`. El generador por defecto es CRC-4 (x⁴+x+1).
- `nodo.py` lo invoca con `GENERADOR_CRC = "11000000000000101"`, es decir **CRC-16** (x¹⁶+x¹⁵+x²+1).

**VRC y LRC** (paridad par, bloques de 8 bits; el último bloque se rellena con ceros):
- `calcular_vrc(bits)`: un bit de paridad por cada byte (paridad vertical). `verificar_vrc(bits, valor)`.
- `calcular_lrc(bits)`: byte resultante del XOR de todos los bytes (paridad por columna). `verificar_lrc(bits, valor)`.
- Combinados forman una paridad bidimensional.

**Hamming:**
- `codificar_hamming(bits_datos)`: paridad par con bits de paridad en posiciones potencia de 2 (base 1). Para 8 bits de datos la palabra es de 12.
- `decodificar_hamming(bits)`: calcula el síndrome, corrige 1 bit y devuelve `{corregido, posicion_error, bits_corregidos, datos}`. Con 2 o más bits dañados el síndrome apunta a una posición equivocada y **corrige mal sin avisar**; por eso se combina con CRC.

### 3.3 `arq.py` — Go-Back-N

`ControlARQ` (emisor): `tamano_ventana` (2 por defecto), `max_reintentos`, `base`, `siguiente_seq`, `reintentos_por_seq`, `eventos`.
- `puede_enviar(total)`: hay espacio en la ventana y quedan tramas.
- `registrar_envio(seq)`, `recibir_ack(seq)` (ACK acumulativo, desliza la ventana).
- `manejar_nack_o_timeout(seq_fallida, tramas, motivo)`: devuelve las tramas a retransmitir desde `max(base, seq_fallida)` hasta la última enviada, y cuenta los reintentos.

`ReceptorARQ`: espera `esperado_seq`. `procesar_trama(trama, error_detectado)` devuelve `("ACK", seq)` si la trama es la esperada y válida, o `("NACK", esperado_seq)` si hay error o llega fuera de orden.

---

## 4. Bloque B: nodo, proxy y web

### 4.1 `nodo.py` — `NodoUDP`

Un hilo escucha el socket y procesa `DATA`/`EOF` (lado receptor) y `ACK`/`NACK` (respuestas a su propio emisor). La consola `rich` permite enviar y configurar.

**Protección de cada trama (lado emisor, `proteger_trama`):**
1. Convierte el payload a bits.
2. Por cada detector activo guarda su valor en `control[<clave>]` (`crc`, `vrc`, `lrc`).
3. Con Hamming activo codifica los bits en `control["hamming"]` y **vacía el payload**: los datos viajan dentro de la palabra Hamming.
4. Las tramas `EOF` no llevan datos; los detectores usan el texto del tipo como bits.

**Verificación (lado receptor, `verificar_trama`):**
1. Si hay `hamming`, decodifica y corrige 1 bit.
2. Comprueba todos los detectores presentes en `control`.
3. Si alguno falla, la trama es inválida y se responde `NACK`.
4. Sin detectores se acepta tal cual ("sin detección").
5. Si un detector llega pero el `errores.py` local no lo tiene, se acepta y se avisa (`sin soporte local`).

**Detectores extensibles:** `DETECTORES` se arma al arrancar buscando en `errores.py` las funciones `calcular_<clave>` y `verificar_<clave>` para `crc`, `vrc` y `lrc`. Con VRC y LRC ya implementados, quedan disponibles sin cambiar `Trama` ni el proxy.

**Modos de protección** (cadena con `+`): `ninguna`, `crc`, `vrc`, `lrc`, `hamming`, y combinaciones como `crc+hamming` o `vrc+lrc+hamming`. Por defecto: `ninguna`.

**Emisor confiable (`enviar_tramas_confiable`):**
- Genera un `id_tx` por transferencia, de modo que el receptor se reinicia solo y descarta respuestas viejas.
- Bucle Go-Back-N: envía mientras haya ventana libre, espera respuesta con `timeout_seg`.
  - `ACK(n)`: desliza la ventana.
  - `NACK(n)`: confirma lo anterior a `n` y retransmite desde `n`. Los NACK repetidos por tramas que ya iban detrás se ignoran (`nack_repetidos`) para no reenviar de más.
  - Timeout: retransmite desde la base.
- Se aborta si una trama supera `max_reintentos` (20) o tras **5 timeouts seguidos** sin respuesta (`LIMITE_SIN_RESPUESTA`), que es lo que ocurre en Simplex o con el enlace caído.
- Una transmisión a la vez por nodo (`_enviando`).

**Receptor (`_manejar_trama_datos`):** detecta transferencia nueva (solo la inicia una trama `seq=0`), re-confirma duplicados de transferencias ya terminadas, lleva estadísticas (`aceptadas`, `corregidas`, `rechazadas`, `duplicadas`, `fuera_orden`) y al recibir la `EOF` reconstruye el texto o el archivo.

**`sanear_base64`:** sin protección el ruido puede dejar caracteres fuera del alfabeto Base64. Cada carácter inválido se cambia por `A` y cada bloque conserva su largo, para reconstruir el archivo *con* su daño en vez de fallar entero.

**Eventos:** `on_evento` publica eventos estructurados (`TX_INICIO`, `TX`, `RTX-*`, `ACK`, `NACK`, `TIMEOUT`, `TX_FIN`, `RX_INICIO`, `RX`, `RX_FIN`, `RX_ERROR`). La web se alimenta de ellos.

**Comandos de consola:** `msg <texto>`, `img <ruta>`, `peer <ip> [puerto]`, `ventana <n>`, `timeout <s>`, `proteccion <modo>`, `hamming on|off`, `det <clave> on|off`, `estado`, `ayuda`, `salir`.

**Argumentos:** `--rol a|b`, `--nombre`, `--bind-host`, `--bind-port`, `--peer-host`, `--peer-port`, `--ventana`, `--timeout`, `--proteccion`.

### 4.2 `proxy.py` — `ProxyRuidoso`

Reenvía A↔B aplicando, en este orden:

1. **Ruteo:** por IP:puerto de origen, con respaldo por solo puerto (útil con NAT o hotspot).
2. **Canal ideal:** si `activo=False`, reenvía sin tocar nada.
3. **Simplex:** bloquea todo lo que va de B a A.
4. **Pérdida:** `prob_perdida + perdida_base_del_medio × 0.25`.
5. **Ruido:** solo a tramas `DATA`/`EOF`. Con probabilidad `prob_ruido` (0.5 por defecto) voltea `bits_error` bits. Si la trama lleva `control["hamming"]` los voltea ahí; si no, en el payload.
6. **Perfil:** reescribe el campo `perfil` con el medio, el sentido y la sincronía actuales.
7. **Retardo:** latencia del medio + retardo fijo + jitter (excepto en Isócrono) + tiempo de transmisión (`bits / velocidad`; en Asíncrono se suman 2 bits por byte).
8. **Reorden:** retiene un paquete y lo suelta después del siguiente (o al expirar el socket si no llega nada más).
9. **Half-Duplex:** un `Lock` hace que solo un sentido transmita a la vez.

**Medios:**

| Medio | Tipo | Latencia | Pérdida base | Velocidad |
|---|---|---|---|---|
| `par_trenzado` | guiado | 15 ms | 2 % | 10 Mbit/s |
| `coaxial` | guiado | 10 ms | 1 % | 10 Mbit/s |
| `fibra_optica` | guiado | 3 ms | 0.1 % | 100 Mbit/s |
| `satelite` | no guiado | 250 ms | 8 % | 2 Mbit/s |
| `estacion_terrena` | no guiado | 60 ms | 5 % | 2 Mbit/s |
| `infrarrojo` | no guiado | 25 ms | 6 % | 115.2 kbit/s |

La "pérdida base" es la tasa propia del medio; el proxy aplica solo el 25 % de ella (por eso la tabla de estado muestra `perdida_base × 25`).

**Comandos de consola:** `b<N>`, `pruido`, `loss`, `delay`, `jitter`, `reord`, `medio`, `modo s|h|f`, `sync a|s|i`, `on|off`, `limpio`, `estado`, `ayuda`, `salir`.

**Argumentos:** `--listen`, `--nodo-a`, `--nodo-b`, `--ruido`, `--prob-ruido`, `--perdida`, `--retardo`, `--jitter`, `--reordenar`, `--medio`, `--sentido`, `--sincronia`.

**Estadísticas:** `recibidos`, `reenviados`, `descartados`, `alterados`, `reordenados`, `bloqueados`.

### 4.3 `web.py` — interfaz web

Servidor `ThreadingHTTPServer` con la biblioteca estándar (sin dependencias nuevas). No reescribe el protocolo: instancia los mismos `NodoUDP` y `ProxyRuidoso`, se suscribe a sus eventos con un `BusEventos` y los envía al navegador por **Server-Sent Events**.

**Modos de arranque:**

| Comando | Qué corre |
|---|---|
| `python web.py` | Simulación local: Proxy + Nodo A + Nodo B en un proceso |
| `python web.py --rol b --proxy --nodo-a IP_MAC:9002` | Windows: Nodo B + proxy |
| `python web.py --rol a --peer-host IP_WIN` | Mac: solo Nodo A |

Opciones: `--timeout`, `--proteccion`, `--web-host`, `--web-port` (8000), `--no-abrir`.

**Ajustes automáticos:**
- Canal inicial: fibra óptica, Full-Duplex, Asíncrono, con ruido sobre la mitad de las tramas.
- `timeout_auto`: `max(1.0, 2 × (latencia + retardo + jitter) + 0.6)`; se reaplica a los nodos cada vez que cambia el canal.
- Protección inicial: ninguna.

**Endpoints:**

| Método | Ruta | Función |
|---|---|---|
| GET | `/`, `/index.html` | Interfaz principal |
| GET | `/demo`, `/demo-lrc`, `/demo-2d`, `/demo-hamming` | Páginas de demos |
| GET | `/api/estado` | Estado de nodos, proxy, opciones y muestras |
| GET | `/api/eventos` | Flujo SSE (con historial de 600 eventos y un ping cada 10 s) |
| GET | `/archivos/{muestras,subidas,recibidos}/<nombre>` | Archivos (se usa `.name` para evitar `../`) |
| POST | `/api/canal` | Ajustes del canal; `reiniciar_stats` pone los contadores en 0 |
| POST | `/api/errores` | Detectores, Hamming, ventana, timeout, reintentos |
| POST | `/api/destino` | Cambia la IP del proxy de un nodo |
| POST | `/api/enviar/texto`, `/muestra`, `/archivo` | Envíos (subida limitada a 2 MB) |
| POST | `/api/demo/{vrc,lrc,2d,hamming}` | Cálculos de las demos, con el código real de `errores.py` |

Un envío mientras el nodo ya transmite responde `409`.

### 4.4 Interfaz y demos (`web/`)

**`index.html`** (zonas): Enviar (texto, muestra o subida; sentido A→B o B→A), Protección contra errores (Sin protección / CRC / Hamming / CRC+Hamming; VRC y LRC aparecen solos al estar disponibles), Canal ruidoso (ruido, pérdida, retraso, escenarios Limpio / 1 bit / 3 bits / Pérdida, medio y sentido), Monitor (5 contadores: enviadas, corregidas, retransmitidas, perdidas, llegaron dañadas; barra de progreso y registro en frases simples) y "Lo que llegó" (comparación con el original: letras alteradas en texto; original, recibida y mapa de píxeles dañados en imagen, con visor de comparación).

Las imágenes se reducen a un máximo de 192 px y se envían como **BMP sin compresión**, de modo que cada bit dañado se ve como un píxel cambiado. En PNG o JPG un solo bit suele dañar todo el archivo. Si el ruido alcanza el encabezado del BMP, la imagen no se puede abrir y la página lo explica.

**Demos didácticas** (con enlace cruzado entre ellas): se hace clic en los bits para dañarlos y se ve cómo reacciona el receptor.

| Página | Qué muestra |
|---|---|
| `/demo` | VRC: bit de paridad por byte (hasta 16 caracteres) |
| `/demo-lrc` | LRC: paridad por columna (hasta 8 caracteres) |
| `/demo-2d` | VRC + LRC: paridad bidimensional (hasta 8 caracteres) |
| `/demo-hamming` | Hamming: un carácter (8 bits → palabra de 12), los 4 grupos de paridad y el síndrome |

---

## 5. Cómo viaja una trama

1. `trama.py` parte el texto (o el Base64 de la imagen) en tramas `DATA` numeradas más una `EOF`.
2. `nodo.py` añade `id_tx`, calcula los detectores activos y, si corresponde, codifica con Hamming.
3. El proxy aplica el canal: pierde, daña bits de la palabra Hamming (o del payload), retrasa o reordena.
4. El receptor corrige con Hamming (1 bit), verifica los detectores y responde `ACK` o `NACK`.
5. `arq.py` (Go-Back-N) retransmite ante `NACK` o timeout.
6. Con `EOF` confirmada se reconstruye el mensaje o archivo (`recibidos/rx_<nombre>`).

### Campos de `trama.control`

| Clave | La pone | Contenido |
|---|---|---|
| `modo`, `archivo`, `total_data`, `bytes_originales` | `trama.py` | Metadatos del mensaje o archivo |
| `id_tx` | `nodo.py` | Identificador de la transferencia |
| `crc` | `nodo.py` → `calcular_crc` | Residuo CRC-16 de los bits de datos |
| `vrc`, `lrc` | `nodo.py` → `calcular_vrc/lrc` | Paridades, si están activas |
| `hamming` | `nodo.py` → `codificar_hamming` | Palabra que transporta los datos |
| `origen` | `nodo.py` | Quién responde (en ACK/NACK) |

### Resultado según la protección

| Protección | Con 1 bit de ruido | Con 2 o más bits |
|---|---|---|
| Sin protección | Llega dañado y nadie lo nota | Llega dañado |
| CRC | Detecta, `NACK`, retransmite | Detecta, `NACK`, retransmite |
| Hamming | Corrige sin retransmitir | **Se equivoca y pasa dañado** |
| CRC + Hamming | Corrige sin retransmitir | El CRC detecta, `NACK`, retransmite |
| VRC / LRC | Detectan (los pares de errores en el mismo byte o columna pueden escapar al VRC o al LRC por separado) | Combinados cubren más casos |

---

## 6. Ejecución

```bash
pip install -r requirements.txt        # Windows: py -m pip install -r requirements.txt
```

**Consola (3 terminales):**
```bash
python proxy.py
python nodo.py --rol b
python nodo.py --rol a --proteccion crc+hamming
```
Dentro de un nodo: `msg HOLA MUNDO` o `img muestras/prueba.png`.

**Sin proxy (canal ideal):** `python nodo.py --rol b --peer-port 9002` y `python nodo.py --rol a --peer-port 9001`.

**Web (recomendado para la demo):** `python web.py` y abrir http://127.0.0.1:8000.

> No ejecutar `web.py` junto a `proxy.py` o `nodo.py` en la misma máquina: comparten los puertos UDP 9000–9002.

**Pruebas rápidas de módulos:** `python trama.py`, `python errores.py` y `python arq.py` incluyen una demostración en su bloque `__main__`.

### Red real Mac ↔ Windows

Reparto: Windows (Chami) corre proxy + Nodo B; Mac (Javier) corre Nodo A.

| | Mac | Windows |
|---|---|---|
| IP por cable | `192.168.50.1` | `192.168.50.2` |
| Máscara | `255.255.255.0` | `255.255.255.0` |

```bash
py proxy.py --nodo-a IP_MAC:9002 --nodo-b 127.0.0.1:9001   # Windows
py nodo.py --rol b                                          # Windows
python3 nodo.py --rol a --peer-host IP_WIN                  # Mac
```

Con la web: `py web.py --rol b --proxy --nodo-a IP_MAC:9002` (Windows) y `python3 web.py --rol a --peer-host IP_WIN` (Mac). Para pasar de cable a hotspot basta con `peer <nueva-ip>` en la Mac y reiniciar el proxy con la nueva `--nodo-a`. Se necesita abrir los puertos UDP 9000–9002 en el firewall de Windows y permitir `python3` en macOS. El detalle de la configuración de red y firewall está en `README.md`.

---

## 7. Historial reciente (rama `bloque-b-chami`)

| Commit | Cambio |
|---|---|
| `7cf2283` | Botón "Limpiar contadores"; se quita la sincronía del panel web |
| `8f9d4fa` | Corrige el contador de tramas dañadas, la explicación de detectores débiles y el texto del tamaño de imagen |
| `32d922a` | Imágenes más grandes con visor de comparación; reducción más suave |
| `a74d9f1` | VRC y LRC en `errores.py` y demos web (VRC, LRC, VRC+LRC, Hamming) |
| `7b1309b` | Interfaz web, protección opcional y ARQ más eficiente |
| `4527934` | Proxy bidireccional y nodo con detectores extensibles |
| `5672fa3` | Comunicación bidireccional TX/RX con proxy y ARQ |
| `335676b`, `f9d1ede`, `84d24ce`, `5cf999e` | Base de Bloque A: tramas, ARQ, errores |

---

## 8. Observaciones sobre la documentación existente

Al contrastar el código con los documentos del repositorio se detectaron estos puntos:

1. **`README.md` dice que VRC y LRC están "pendientes (Javier)"**, pero ya existen en `errores.py` (commit `a74d9f1`) y `nodo.py` los detecta solos. Conviene actualizar esa fila.
2. **`INSTRUCCIONES_CHAMI.md` está desfasado:** dice que `errores.py` "se irá ampliando con VRC y LRC", menciona las interfaces `RS-232C`, `RS-449`, `X.21` y `X.22` como parte del proxy (no existen en el código) y habla de una entrega del 2 de diciembre de 2026.
3. **El CRC por defecto de `errores.py` es de 4 bits** (`"10011"`), pero el túnel usa **CRC-16** porque `nodo.py` pasa su propio generador. El README ya lo indica como CRC-16.
4. **La sincronía** (Asíncrono / Síncrono / Isócrono) solo se cambia desde la consola del proxy; el panel web ya no la ofrece, aunque `web.py` todavía acepta `sincronia` en `/api/canal`.
5. **`ReceptorARQ`** acepta un `error_detectado` externo; la verificación real de errores ocurre en `nodo.py` (`verificar_trama`), no en `arq.py`.
6. **Los pares de errores** (dos bits en la misma columna y fila) escapan al VRC o al LRC por separado; la demo `/demo-2d` sirve para mostrarlo.
