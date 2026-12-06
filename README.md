# Túnel de Transmisión Confiable sobre UDP con Proxy de Canal Ruidoso

Proyecto de Javier (Bloque A: `trama.py`, `errores.py`, `arq.py`) y Chami (Bloque B: `proxy.py`, `nodo.py`).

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

En cualquiera de los nodos: `msg HOLA MUNDO` o `img muestras/foto.png`.

Sin proxy (nodo contra nodo, canal ideal):
```bash
python nodo.py --rol b --peer-port 9002
python nodo.py --rol a --peer-port 9001
```
La imagen recibida se guarda en `recibidos/rx_<nombre>` y se abre sola.

## Cómo viaja una trama

1. `trama.py` parte el texto (o la imagen en Base64) en tramas `DATA` numeradas y una `EOF` al final.
2. `nodo.py` protege cada trama: calcula **CRC-16** sobre los bits del payload y los codifica con **Hamming**.
   Los datos viajan *dentro* de la palabra Hamming (`control.hamming`).
3. El proxy aplica el canal: voltea bits de la palabra Hamming, descarta, retrasa o reordena.
4. El receptor decodifica Hamming (corrige 1 bit), verifica el CRC y responde `ACK` o `NACK`.
5. `arq.py` (Go-Back-N con ventana) retransmite ante `NACK` o timeout.

### Campos de `trama.control` (diccionario extensible)

| Clave | Quién la pone | Contenido |
|---|---|---|
| `modo`, `archivo`, `total_data`, `bytes_originales` | `trama.py` | metadatos del mensaje o archivo |
| `id_tx` | `nodo.py` | identifica cada transferencia (el receptor se reinicia solo) |
| `crc` | `nodo.py` → `errores.calcular_crc` | residuo CRC-16 de los bits de datos |
| `vrc`, `lrc` | `nodo.py` → `errores.calcular_vrc/lrc` | **pendiente (Javier)**: se activan solos al existir |
| `hamming` | `nodo.py` → `errores.codificar_hamming` | palabra Hamming que transporta los datos |

Para sumar un detector, en `errores.py` basta con definir:
```python
def calcular_vrc(bits: str) -> str: ...          # bits = cadena '0'/'1' de los datos
def verificar_vrc(bits: str, valor) -> bool: ...
```
(lo mismo con `lrc`). `nodo.py` lo detecta al arrancar y lo muestra en `estado`, y se puede prender o apagar con `det vrc on|off`.
No hay que cambiar `Trama` ni `proxy.py`: el proxy conserva todas las claves de `control`.
Si un nodo recibe un detector que su `errores.py` todavía no tiene, acepta la trama y lo avisa (`sin soporte local: VRC`).

| Ruido en el proxy | Qué pasa en el receptor |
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
| `medio par_trenzado \| coaxial \| fibra_optica \| satelite \| estacion_terrena \| infrarrojo` | latencia y pérdida base |
| `iface RS-232C \| RS-449 \| X.21 \| X.22` | velocidad de la interfaz (20 kbps … 2 Mbps, escalado) |
| `modo s \| h \| f` | Simplex (sin canal de retorno: el ARQ no puede funcionar) / Half-Duplex (un sentido a la vez) / Full-Duplex |
| `sync a \| s \| i` | Asíncrono (+25 % de bits de arranque y parada) / Síncrono / Isócrono (sin jitter) |
| `on` / `off` | canal ruidoso / canal ideal |
| `limpio`, `estado`, `ayuda`, `salir` | |

## Comandos del nodo

`msg <texto>`, `img <ruta>`, `peer <ip> [puerto]` (cambia entre cable y Wi-Fi sin reiniciar),
`ventana <n>` (1 = parada y espera), `timeout <s>`, `hamming on|off`, `estado`, `salir`.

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
  Además, la red del cable directo suele quedar como *Pública*: o se permite también ahí, o se cambia con
  `Set-NetConnectionProfile -InterfaceAlias "Ethernet" -NetworkCategory Private`.
- **macOS:** Ajustes del Sistema → Red → Firewall → Opciones → permitir conexiones entrantes de `python3` (o desactivarlo durante la demo).

## Guion de la demo en vivo (4–5 min)

Antes de empezar: proxy y Nodo B en Windows, Nodo A en la Mac (o los tres en localhost como respaldo).

| Tiempo | Quién | Acción | Qué se explica |
|---|---|---|---|
| 0:00–0:30 | Javier | Mostrar el diagrama A ↔ Proxy ↔ B | UDP no es confiable; el túnel lo vuelve confiable con detección/corrección + ARQ |
| 0:30–1:00 | Nodo A | `msg HOLA MUNDO` con el canal limpio (`b0`) | Trama JSON (seq, tipo, payload, control), ACK por trama, texto reconstruido |
| 1:00–1:45 | Proxy → Nodo A | `b1`, `pruido 1`, `msg CORRECCION HAMMING` | Líneas amarillas: Hamming ubica y corrige el bit (síndrome, distancia 1) sin retransmitir |
| 1:45–2:30 | Proxy → Nodo A | `b3`, `pruido 0.5`, `msg TRES BITS` | Hamming no alcanza, CRC-16 detecta → NACK → Go-Back-N retransmite |
| 2:30–3:00 | Proxy → Nodo A | `limpio`, `loss 0.3` y otro `msg` | Pérdida (atenuación) → timeout → retransmisión |
| 3:00–3:45 | Proxy → Nodo B | `loss 0`, `b1`, `medio satelite`; en el nodo, `timeout 1.5` e `img muestras/<imagen>` | Medio no guiado con más latencia; la imagen llega en sentido B → A y se abre sola |
| 3:45–4:15 | Proxy → Nodo A | `modo s` y luego `msg X` | Simplex: sin canal de retorno no hay ACK, el ARQ aborta. `modo f` para volver |
| 4:15–4:45 | Nodo A | `peer <ip wifi>` (si hay tiempo) | Mismo túnel por cable Ethernet y por hotspot Wi-Fi |

## Consejos para la demo

- Con `medio satelite`, sube el timeout del nodo (`timeout 1.5`) para evitar retransmisiones falsas.
- Usa imágenes pequeñas (10 a 30 KB). Con pérdida, una de 23 KB tarda unos 15 s; con `ventana 4` baja el tiempo.
