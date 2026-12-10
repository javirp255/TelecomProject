# Túnel de Transmisión Confiable sobre UDP con Proxy de Canal Ruidoso

Proyecto de Javier (Bloque A: `trama.py`, `errores.py`, `arq.py`) y Chami (Bloque B: `proxy.py`, `nodo.py`, `web.py` y la carpeta `web/`).

```
 Nodo A (puerto 9002)  <──UDP──>  Proxy ruidoso (9000)  <──UDP──>  Nodo B (puerto 9001)
   envía y recibe                 ruido / pérdida /                  envía y recibe
                                  retardo / reorden / perfiles
```

## Instalación

```bash
pip install -r requirements.txt     # Windows: py -m pip install -r requirements.txt
```

## Prueba local (3 terminales en la misma máquina)

```bash
python proxy.py            # terminal 1
python nodo.py --rol b     # terminal 2
python nodo.py --rol a     # terminal 3
```

En cualquiera de los nodos: `msg HOLA MUNDO` o `img <ruta de una imagen>` (por ejemplo `img muestras/prueba.png`, si la carpeta `muestras/` tiene imágenes con contenido).

Sin proxy (nodo contra nodo, canal ideal):
```bash
python nodo.py --rol b --peer-port 9002
python nodo.py --rol a --peer-port 9001
```
La imagen recibida se guarda en `recibidos/rx_<nombre>` y se abre sola.

## Interfaz web (recomendada para la demo)

No necesita instalar nada más: usa la biblioteca estándar de Python (`http.server` con Server-Sent Events) y los mismos `NodoUDP` y `ProxyRuidoso` de la consola. No reescribe el protocolo.

```bash
python web.py        # Windows: py web.py   ·   macOS: python3 web.py
```
Se abre http://127.0.0.1:8000 con **Proxy + Nodo A + Nodo B** corriendo en el mismo proceso (simulación local).

| Zona | Qué permite |
|---|---|
| Emisor / Receptor | alterna la vista; la topología muestra los puertos UDP y quién emite |
| Enviar | texto o imagen (de `muestras/` o subida), sentido A→B o B→A |
| Protección contra errores | **Sin protección** (por defecto) / **CRC** / **Hamming** / **CRC + Hamming**, y también **VRC**, **LRC** y sus combinaciones con Hamming (la web ofrece cada detector que encuentre en `errores.py`) |
| Canal ruidoso | ruido (bits dañados), pérdida y retraso, más los escenarios Limpio / 1 bit / 3 bits / Pérdida. Perfil del canal: sentido (Simplex / Half / Full-Duplex). El medio de transmisión no se muestra en la web: queda fijo en par trenzado, aunque sigue activo en el proceso (latencia, pérdida base y velocidad). El medio (par trenzado, coaxial, fibra, satélite, estación terrena, infrarrojo) y la sincronía (Asíncrono / Síncrono / Isócrono) solo se cambian desde la consola del proxy (`medio <nombre>`, `sync a\|s\|i`) |
| Monitor | 5 contadores (enviadas, corregidas, retransmitidas, perdidas, **llegaron dañadas**), barra de progreso y un registro en frases simples |
| Lo que llegó / Original | en la vista **Receptor**, "Lo que llegó" muestra el texto o la imagen tal como se reconstruyó (los caracteres de control dañados se ven como `�`) y "Original" muestra lo que se envió sin errores, para compararlos a ojo. Las imágenes se pueden ampliar con un clic |
| Demos de errores | el enlace "Demos de errores →" abre las páginas didácticas (ver más abajo) |

### Con y sin protección

| Protección | Con ruido en el canal |
|---|---|
| Sin protección | los datos dañados se aceptan tal cual: letras cambiadas, píxeles de colores |
| CRC | detecta cada trama dañada, la rechaza (NACK) y se reenvía; llega intacto |
| Hamming | corrige 1 bit sin reenviar; con 2 o más bits se equivoca y pasa dañado |
| CRC + Hamming | corrige 1 bit y, si el daño es mayor, el CRC lo detecta y se reenvía; llega intacto |

Las imágenes se reducen a un máximo de 192 px y se envían como **BMP sin compresión**, así cada bit dañado se ve como un píxel cambiado. En un PNG o JPG comprimido, un solo bit suele dañar el archivo entero. Si el ruido alcanza el encabezado del BMP (los primeros bytes), la imagen no se puede abrir y la página lo explica.
Sin protección, el receptor reemplaza los caracteres Base64 inválidos para poder reconstruir el archivo *con* su daño, en vez de fallar.

El "Original" llega al receptor por un canal TCP aparte y sin ruido (puerto 9100, `--orig-port`), usado solo para comparar. No forma parte del túnel UDP ni afecta al envío; si ese puerto no está disponible, la web del receptor muestra solo lo recibido.

La web ajusta sola lo técnico:
- **Ruido:** afecta a la mitad de las tramas, en todos los modos, para que la comparación sea justa.
- **ARQ:** ventana de 2 y un timeout que acompaña a la latencia del medio y al retraso.
- **Canal inicial:** par trenzado (oculto en la web) y Full-Duplex (la sincronía queda en Asíncrono; el medio y la sincronía se cambian desde la consola).

El jitter y el reordenamiento siguen disponibles desde la consola, en `proxy.py`.

### Demos didácticas de detección y corrección

Páginas donde se hace clic en los bits para dañarlos y se ve cómo reacciona el receptor. Usan el código real de `errores.py` y se alcanzan desde el enlace "Demos de errores →" (o directo en la URL):

| Página | Qué muestra |
|---|---|
| `/demo` | VRC: un bit de paridad por cada byte (hasta 16 caracteres) |
| `/demo-lrc` | LRC: paridad por columna (hasta 8 caracteres) |
| `/demo-crc` | CRC: división módulo 2 (hasta 8 caracteres). La demo usa CRC-4 (generador `10011`) para que se pueda seguir; el túnel real usa CRC-16 |
| `/demo-hamming` | Hamming: un carácter (8 bits de datos → palabra de 12), los grupos de paridad y el síndrome que ubica el bit dañado |

Todas las páginas de la web tienen un botón para cambiar entre modo claro y oscuro.

En red real (cada equipo abre su propia web):
```bash
py web.py --rol b --proxy --nodo-a IP_MAC:9002      # Windows (Chami): Nodo B + proxy
python3 web.py --rol a --peer-host IP_WIN           # Mac (Javier): Nodo A
```
El canal se controla desde la web del equipo que corre el proxy. No corras `web.py` al mismo tiempo que `proxy.py` o `nodo.py` en la misma máquina, porque usan los mismos puertos (9000–9002).

## Cómo viaja una trama

1. `trama.py` parte el texto (o la imagen en Base64) en tramas `DATA` numeradas y una `EOF` al final.
2. `nodo.py` protege cada trama según el modo elegido (por defecto, ninguno): calcula los detectores activos (**CRC-16**, VRC, LRC) sobre los bits del payload y, si Hamming está activo, los codifica con **Hamming**.
   Con Hamming los datos viajan *dentro* de la palabra Hamming (`control.hamming`) y el payload va vacío.
3. El proxy aplica el canal: voltea bits de la palabra Hamming, descarta, retrasa o reordena.
4. El receptor decodifica Hamming (corrige 1 bit), verifica el CRC y responde `ACK` o `NACK`.
5. `arq.py` (Go-Back-N con ventana) retransmite ante `NACK` o timeout.

### Campos de `trama.control` (diccionario extensible)

| Clave | Quién la pone | Contenido |
|---|---|---|
| `modo`, `archivo`, `total_data`, `bytes_originales` | `trama.py` | metadatos del mensaje o archivo |
| `id_tx` | `nodo.py` | identifica cada transferencia (el receptor se reinicia solo) |
| `crc` | `nodo.py` → `errores.calcular_crc` | residuo CRC-16 de los bits de datos |
| `vrc`, `lrc` | `nodo.py` → `errores.calcular_vrc/lrc` | paridades por byte y por columna, si están activas |
| `hamming` | `nodo.py` → `errores.codificar_hamming` | palabra Hamming que transporta los datos |

`crc`, `vrc` y `lrc` ya están implementados en `errores.py`. Los detectores son extensibles: para sumar uno nuevo, en `errores.py` basta con definir (ejemplo con `vrc`):
```python
def calcular_vrc(bits: str) -> str: ...          # bits = cadena '0'/'1' de los datos
def verificar_vrc(bits: str, valor) -> bool: ...
```
(la clave nueva también debe agregarse a `CLAVES_DETECCION` en `nodo.py`). `nodo.py` lo detecta al arrancar y lo muestra en `estado`, y se puede prender o apagar con `det vrc on|off`.
No hay que cambiar `Trama` ni `proxy.py`: el proxy conserva todas las claves de `control`.
Si un nodo recibe un detector que su `errores.py` todavía no tiene, acepta la trama y lo avisa (`sin soporte local: VRC`).

| Ruido en el proxy (con protección CRC + Hamming) | Qué pasa en el receptor |
|---|---|
| `b1` (1 bit) | Hamming lo corrige → `ACK` (línea amarilla) |
| `b2`, `b3` (2 o más bits) | Hamming no alcanza, el CRC lo detecta → `NACK` → retransmisión |
| `loss 0.3` | La trama no llega → timeout → retransmisión |

## Comandos del proxy

| Comando | Efecto |
|---|---|
| `b0` `b1` `b3` … | bits alterados por trama |
| `pruido 0..1` | fracción de tramas que reciben ruido (por defecto 0.5) |
| `loss 0..1` | probabilidad extra de pérdida |
| `delay s` / `jitter s` | retardo fijo / variación aleatoria |
| `reord 0..1` | probabilidad de reordenar paquetes |
| `medio par_trenzado \| coaxial \| fibra_optica \| satelite \| estacion_terrena \| infrarrojo` | latencia, pérdida base y velocidad del medio (de 115.2 kbit/s en infrarrojo a 100 Mbit/s en fibra) |
| `modo s \| h \| f` | Simplex (sin canal de retorno: el ARQ no puede funcionar) / Half-Duplex (un sentido a la vez) / Full-Duplex |
| `sync a \| s \| i` | Asíncrono (+25 % de bits de arranque y parada) / Síncrono / Isócrono (sin jitter) |
| `on` / `off` | canal ruidoso / canal ideal |
| `limpio`, `estado`, `ayuda`, `salir` | |

## Comandos del nodo

`msg <texto>`, `img <ruta>`, `peer <ip> [puerto]` (cambia entre cable y Wi-Fi sin reiniciar),
`ventana <n>` (1 = parada y espera), `timeout <s>`, `proteccion ninguna|crc|vrc|lrc|hamming|crc+hamming|vrc+lrc+hamming…`,
`hamming on|off`, `det crc|vrc|lrc on|off`, `estado`, `ayuda`, `salir`.

Al arrancar: `python nodo.py --rol a --proteccion crc+hamming` (por defecto: `ninguna`).
El emisor aborta si una trama supera 20 reintentos, o si pasan 5 timeouts seguidos sin ninguna respuesta (enlace caído o Simplex).

## Red real Mac ↔ Windows

Reparto sugerido: **Windows (Chami)** corre el proxy y el Nodo B, y la **Mac (Javier)** corre el Nodo A.

### Cable Ethernet (medio guiado, sin router)

| | Mac (Javier) | Windows (Chami) |
|---|---|---|
| IP | `192.168.50.1` | `192.168.50.2` |
| Máscara | `255.255.255.0` | `255.255.255.0` |

**Windows** (PowerShell como administrador; revisa el nombre del adaptador con `Get-NetAdapter`):
```powershell
New-NetIPAddress -InterfaceAlias "Ethernet" -IPAddress 192.168.50.2 -PrefixLength 24
# Para deshacer:  Remove-NetIPAddress -InterfaceAlias "Ethernet" -IPAddress 192.168.50.2
```
**macOS** (el nombre del servicio sale de `networksetup -listallnetworkservices`; con adaptador USB suele ser "USB 10/100/1000 LAN"):
```bash
sudo networksetup -setmanual "USB 10/100/1000 LAN" 192.168.50.1 255.255.255.0
# Para deshacer:  sudo networksetup -setdhcp "USB 10/100/1000 LAN"
```
Prueba con `ping 192.168.50.1` / `ping 192.168.50.2`. Windows bloquea el ping entrante por defecto: si falla desde la Mac, prueba directamente con UDP.

### Hotspot Wi-Fi (medio no guiado)

Conecta las dos máquinas al mismo hotspot y busca las IP con `ipconfig` (Windows) e `ipconfig getifaddr en0` (Mac).
Cambia de medio sin reiniciar nada: en el nodo, `peer <nueva-ip>`.

### Arranque en red

Windows (Chami), con `IP_MAC` igual a `192.168.50.1` (cable) o a la IP de la Mac en el hotspot:
```bash
py proxy.py --nodo-a IP_MAC:9002 --nodo-b 127.0.0.1:9001
py nodo.py --rol b
```
Mac (Javier), con `IP_WIN` igual a `192.168.50.2` o a la IP de Windows en el hotspot:
```bash
python3 nodo.py --rol a --peer-host IP_WIN
```

Si cambian de cable a Wi-Fi, hay que reiniciar el proxy con la nueva `--nodo-a`. En la Mac basta con escribir `peer <IP_WIN nueva>`.

### Firewall

- **Windows:** la primera vez que corre aparece un aviso; marca *Redes privadas* y *públicas* y luego *Permitir*. Si no aparece, en PowerShell como administrador:
  ```powershell
  New-NetFirewallRule -DisplayName "TelecomProject UDP" -Direction Inbound -Protocol UDP -LocalPort 9000-9002 -Action Allow
  ```
  Si usas la web en red real, abre también el puerto TCP 9100 (solo lo usa la comparación con el "Original"):
  ```powershell
  New-NetFirewallRule -DisplayName "TelecomProject Original" -Direction Inbound -Protocol TCP -LocalPort 9100 -Action Allow
  ```
  Además, la red del cable directo suele quedar como *Pública*: o se permite también ahí, o se cambia con
  `Set-NetConnectionProfile -InterfaceAlias "Ethernet" -NetworkCategory Private`.
- **macOS:** Ajustes del Sistema → Red → Firewall → Opciones → permitir conexiones entrantes de `python3` (o desactivarlo durante la demo).

## Guion de la demo en vivo (4–5 min)

Antes de empezar: proxy y Nodo B en Windows, Nodo A en la Mac (o los tres en localhost como respaldo).

| Tiempo | Quién | Acción | Qué se explica |
|---|---|---|---|
| 0:00–0:30 | Javier | Mostrar el diagrama A ↔ Proxy ↔ B | UDP no es confiable; el túnel lo vuelve confiable con detección/corrección + ARQ |
| 0:30–1:00 | Web | Escenario **Limpio**, enviar un texto | Trama JSON (seq, tipo, payload, control), ACK por trama, texto reconstruido |
| 1:00–1:45 | Web | **Sin protección** + **3 bits**: enviar texto y luego una imagen | Las letras y los píxeles llegan cambiados y nadie lo nota (contador "Llegaron dañadas") |
| 1:45–2:15 | Web | **Hamming** + **1 bit** | Hamming ubica y corrige el bit (síndrome, distancia 1) sin retransmitir |
| 2:15–2:45 | Web | **CRC + Hamming** + **3 bits**, misma imagen | Hamming no alcanza, CRC-16 detecta → NACK → Go-Back-N retransmite; la imagen llega idéntica |
| 2:45–3:15 | Web | Escenario **Pérdida** y otro texto | Pérdida (atenuación) → timeout → retransmisión |
| 3:15–3:45 | Web | Sentido B → A y retraso alto (control **Retraso**) | Más latencia en el canal; el timeout se ajusta solo |
| 3:45–4:15 | Web | Sentido del canal **Simplex** y enviar | Sin canal de retorno no hay ACK: tras 5 timeouts el ARQ aborta. Volver a Full-Duplex |
| 4:15–4:45 | Web (Mac) | Cambiar la IP del proxy (si hay tiempo) | Mismo túnel por cable Ethernet y por hotspot Wi-Fi |

## Consejos para la demo

- En la consola, con `medio satelite` sube el timeout del nodo (`timeout 1.5`); la web lo hace sola.
- En la web, cualquier imagen sirve: se reduce a un máximo de 192 px (hasta unas 580 tramas). Con CRC y 3 bits de ruido tarda de 10 a 20 s en localhost.
