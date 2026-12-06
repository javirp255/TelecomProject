"""
nodo.py - Nodo UDP bidireccional con consola rich (Chami - Bloque B)

Cada nodo puede ENVIAR y RECIBIR al mismo tiempo:
  * Un hilo escucha el socket UDP: procesa tramas DATA/EOF (como receptor)
    y ACK/NACK (respuestas para su propio emisor).
  * La consola permite mandar texto (msg) o imágenes (img) de forma confiable
    usando ARQ (arq.py), CRC + Hamming (errores.py) y tramas JSON (trama.py).

Protección de cada trama DATA (lado emisor):
    payload -> bits -> CRC-16 (detección) + código Hamming (corrección de 1 bit)
    Los datos viajan DENTRO de la palabra Hamming; el proxy le mete ruido ahí.
Lado receptor:
    decodifica Hamming (corrige 1 bit) -> verifica CRC -> ACK o NACK.

Uso rápido en localhost:
    python proxy.py
    python nodo.py --rol b
    python nodo.py --rol a
"""
import argparse
import os
import platform
import queue
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import errores
from arq import ControlARQ, ReceptorARQ
from errores import (
    bits_a_texto,
    calcular_crc,
    codificar_hamming,
    decodificar_hamming,
    distancia_hamming,
    texto_a_bits,
    verificar_crc,
)
from trama import (
    Trama,
    crear_tramas_de_archivo,
    crear_tramas_de_texto,
    reconstruir_archivo,
    reconstruir_texto,
)

console = Console()

Direccion = Tuple[str, int]

GENERADOR_CRC = "11000000000000101"  # CRC-16 (x^16 + x^15 + x^2 + 1)
BLOQUE_TEXTO = 8
BLOQUE_ARCHIVO = 256
LIMITE_SIN_RESPUESTA = 5  # timeouts seguidos sin ningún ACK/NACK -> el enlace se da por caído
CARPETA_RECIBIDOS = Path("recibidos")
EXT_IMAGEN = (".png", ".jpg", ".jpeg", ".bmp", ".gif")

ROLES = {
    "a": {"nombre": "Nodo-A", "bind_port": 9002},
    "b": {"nombre": "Nodo-B", "bind_port": 9001},
}


# ----------------------------------------------------------------- red pura
def enviar_datagrama(sock: socket.socket, data: bytes, addr: Direccion) -> None:
    sock.sendto(data, addr)


def recibir_datagrama(sock: socket.socket, bufsize: int = 65535) -> Tuple[bytes, Direccion]:
    return sock.recvfrom(bufsize)


def abrir_archivo_visual(ruta: Path) -> None:
    """Abre la imagen recibida con el visor del sistema (start / open / xdg-open)."""
    try:
        sistema = platform.system()
        if sistema == "Windows":
            os.startfile(str(ruta))  # type: ignore[attr-defined]
        elif sistema == "Darwin":
            subprocess.run(["open", str(ruta)], check=False)
        else:
            subprocess.run(["xdg-open", str(ruta)], check=False)
    except Exception as exc:
        console.print(f"[yellow]No se pudo abrir {ruta}: {exc}[/yellow]")


# ---------------------------------------------------- detectores de error
# trama.control es un diccionario extensible. Cada detector guarda su valor
# bajo su propia clave (control["crc"], control["vrc"], control["lrc"], ...).
#
# Contrato para sumar un detector nuevo en errores.py (sin tocar Trama ni nodo.py):
#     calcular_<clave>(bits: str) -> valor          bits = cadena '0'/'1' de los datos
#     verificar_<clave>(bits: str, valor) -> bool
# y agregar <clave> a CLAVES_DETECCION. Si errores.py aún no tiene las funciones,
# el detector simplemente no se usa.
Detector = Tuple[Callable[[str], Any], Callable[[str, Any], bool]]

CLAVES_DETECCION = ("crc", "vrc", "lrc")

DETECTORES: Dict[str, Detector] = {
    "crc": (
        lambda bits: calcular_crc(bits, GENERADOR_CRC),
        lambda bits, valor: verificar_crc(bits, valor, GENERADOR_CRC),
    ),
}
for _clave in CLAVES_DETECCION:
    _calc = getattr(errores, f"calcular_{_clave}", None)
    _ver = getattr(errores, f"verificar_{_clave}", None)
    if _clave not in DETECTORES and callable(_calc) and callable(_ver):
        DETECTORES[_clave] = (_calc, _ver)


def bits_de_datos(trama: Trama) -> str:
    """Bits que protegen los detectores: el payload, o el tipo si la trama no lleva datos (EOF)."""
    return texto_a_bits(trama.payload) if trama.payload else texto_a_bits(trama.tipo)


# ------------------------------------------------- protección de las tramas
def proteger_trama(trama: Trama, detectores: Iterable[str], usar_hamming: bool) -> None:
    """
    Lado emisor: agrega a trama.control un valor por cada detector activo y,
    si corresponde, el código Hamming. Con Hamming, los datos viajan dentro del código.
    """
    bits = bits_de_datos(trama)
    for clave in detectores:
        calcular, _ = DETECTORES[clave]
        trama.control[clave] = calcular(bits)
    if usar_hamming and trama.payload:
        trama.control["hamming"] = codificar_hamming(bits)
        trama.payload = ""


def comprobar_detectores(control: Dict[str, Any], bits: str) -> Tuple[List[str], List[str], List[str]]:
    """Revisa cada detector presente en la trama. Devuelve (pasaron, fallaron, sin_soporte)."""
    pasaron, fallaron, sin_soporte = [], [], []
    for clave in CLAVES_DETECCION:
        if clave not in control:
            continue
        if clave not in DETECTORES:
            sin_soporte.append(clave)  # el otro nodo lo manda pero este errores.py no lo tiene
            continue
        _, verificar = DETECTORES[clave]
        (pasaron if verificar(bits, control[clave]) else fallaron).append(clave)
    return pasaron, fallaron, sin_soporte


def verificar_trama(trama: Trama) -> Tuple[bool, bool, str]:
    """
    Lado receptor: Hamming (corrige 1 bit) y luego todos los detectores presentes.
    Devuelve (valida, corregida, detalle). Si es válida y venía con Hamming,
    deja el payload reconstruido en trama.payload.
    """
    ham = trama.control.get("hamming")
    partes: List[str] = []
    corregida = False

    if ham:
        res = decodificar_hamming(ham)
        bits = res["datos"]
        if res["corregido"]:
            dist = distancia_hamming(ham, res["bits_corregidos"])
            partes.append(f"Hamming corrigió bit {res['posicion_error']} (distancia={dist})")
            corregida = True
        else:
            partes.append("Hamming sin error")
    else:
        bits = bits_de_datos(trama)

    pasaron, fallaron, sin_soporte = comprobar_detectores(trama.control, bits)
    if pasaron:
        partes.append(f"{'/'.join(c.upper() for c in pasaron)} OK")
    if sin_soporte:
        partes.append(f"sin soporte local: {'/'.join(c.upper() for c in sin_soporte)}")
    if fallaron:
        partes.append(f"FALLÓ {'/'.join(c.upper() for c in fallaron)}")
        if ham:
            partes.append("-> 2+ bits dañados")
        return False, False, ", ".join(partes)
    if not pasaron:
        partes.append("sin detección: se acepta tal cual")

    if ham:
        trama.payload = bits_a_texto(bits)
    return True, corregida, ", ".join(partes)


_ALFABETO_B64 = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")


def sanear_base64(tramas: List[Trama]) -> List[Trama]:
    """
    Sin protección, el ruido puede dejar caracteres que no son Base64 en el payload.
    Para que el archivo se pueda reconstruir *con* el daño (y no falle entero),
    cada carácter inválido se cambia por 'A' y cada bloque conserva su largo original.
    Si los datos llegaron intactos, no cambia nada.
    """
    datos = sorted((t for t in tramas if t.tipo == "DATA"), key=lambda t: t.seq)
    if not datos:
        return tramas
    largo_bloque = max(len(t.payload) for t in datos)
    limpias: List[Trama] = []
    for i, t in enumerate(datos):
        ultimo = i == len(datos) - 1
        texto = t.payload
        relleno = ""
        if ultimo:
            nucleo = texto.rstrip("=")
            relleno, texto = texto[len(nucleo):], nucleo
        texto = "".join(c if c in _ALFABETO_B64 else "A" for c in texto)
        if not ultimo:
            texto = texto[:largo_bloque].ljust(largo_bloque, "A")
        else:
            faltan = (-(len(texto) + len(relleno))) % 4
            texto += "A" * faltan
        limpias.append(Trama(seq=t.seq, tipo=t.tipo, payload=texto + relleno, perfil=t.perfil, control=t.control))
    return limpias


# Modos de protección: "ninguna", "crc", "hamming", "crc+hamming", "vrc+hamming"...
def parsear_proteccion(modo: str) -> Tuple[List[str], bool]:
    """'crc+hamming' -> (['crc'], True); 'ninguna' -> ([], False)."""
    partes = {p.strip().lower() for p in modo.split("+") if p.strip()} - {"ninguna"}
    desconocidas = partes - set(DETECTORES) - {"hamming"}
    if desconocidas:
        raise ValueError(f"Protección desconocida: {', '.join(sorted(desconocidas))} "
                         f"(disponibles: ninguna, hamming, {', '.join(DETECTORES)})")
    return [d for d in DETECTORES if d in partes], "hamming" in partes


def describir_proteccion(detectores: List[str], hamming: bool) -> str:
    partes = [d.upper() for d in detectores] + (["Hamming"] if hamming else [])
    return " + ".join(partes) if partes else "Sin protección"


# ===================================================================== nodo
class NodoUDP:
    def __init__(
        self,
        nombre: str,
        bind: Direccion,
        peer: Direccion,
        ventana: int = 2,
        timeout_seg: float = 1.0,
        max_reintentos: int = 20,
        usar_hamming: bool = True,
        detectores: Optional[List[str]] = None,
    ) -> None:
        self.nombre = nombre
        # Lista vacía = sin detección (los datos dañados se aceptan tal cual)
        self.detectores: List[str] = [d for d in (list(DETECTORES) if detectores is None else detectores) if d in DETECTORES]
        self.bind_addr = bind
        self.peer_addr = peer
        self.ventana = ventana
        self.timeout_seg = timeout_seg
        self.max_reintentos = max_reintentos
        self.usar_hamming = usar_hamming

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(self.bind_addr)
        self.sock.settimeout(0.2)

        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._respuestas: "queue.Queue[Tuple[str, int, str]]" = queue.Queue()  # (tipo, seq, id_tx)
        self._enviando = threading.Lock()  # una transmisión a la vez desde este nodo

        # Estado del lado receptor
        self.receptor = ReceptorARQ()
        self._rx_id: Optional[str] = None             # id de la transferencia en curso
        self._rx_id_terminado: Optional[str] = None   # id de la última transferencia completa
        self._rx_stats: Dict[str, int] = {}
        self._rx_inicio = 0.0
        self.recepcion_completa = threading.Event()   # útil para pruebas automáticas

        # Ganchos para interfaces externas (web.py). La consola funciona igual sin ellos.
        self.on_evento: Optional[Callable[[Dict[str, Any]], None]] = None
        self.abrir_imagenes = True

    # ---------------------------------------------------------- utilidades
    def _log(self, color: str, etiqueta: str, texto: str) -> None:
        console.print(f"[{color}][{self.nombre} {etiqueta}][/{color}] {texto}")

    def _emitir(self, evento: str, **datos: Any) -> None:
        """Publica un evento estructurado (lo usa la interfaz web para el monitor)."""
        if self.on_evento is None:
            return
        try:
            self.on_evento({"t": time.time(), "nodo": self.nombre, "evento": evento, **datos})
        except Exception:
            pass

    def _responder(self, tipo: str, seq: int, id_tx: str) -> None:
        resp = Trama(seq=seq, tipo=tipo, payload="", control={"id_tx": id_tx, "origen": self.nombre})
        enviar_datagrama(self.sock, resp.a_bytes(), self.peer_addr)

    # ===================================================== lado RECEPTOR
    def _nueva_recepcion(self, id_tx: str) -> None:
        self.receptor = ReceptorARQ()
        self._rx_id = id_tx
        self._rx_stats = {"aceptadas": 0, "corregidas": 0, "rechazadas": 0, "duplicadas": 0, "fuera_orden": 0}
        self._rx_inicio = time.time()
        self.recepcion_completa.clear()

    def _manejar_trama_datos(self, trama: Trama, tam: int = 0) -> None:
        id_tx = str(trama.control.get("id_tx", ""))
        base_evt = {
            "seq": trama.seq, "tipo": trama.tipo, "bytes": tam, "id_tx": id_tx,
            # para la web: ¿la trama traía algo con qué revisarla?
            "verificada": any(k in trama.control for k in CLAVES_DETECCION),
            "hamming": "hamming" in trama.control,
        }

        # Duplicado de una transferencia ya terminada (se perdió nuestro ACK): re-confirmar
        if id_tx and id_tx == self._rx_id_terminado:
            self._responder("ACK", trama.seq, id_tx)
            self._emitir("RX", resultado="duplicada", respuesta=f"ACK({trama.seq})",
                         detalle="transferencia ya completada", **base_evt)
            return

        if id_tx != self._rx_id:
            if trama.seq != 0:
                return  # trama huérfana de una transferencia que no vimos empezar
            self._nueva_recepcion(id_tx)
            self._log("bold magenta", "RX", f"Nueva transferencia id={id_tx} | perfil: {trama.perfil}")
            self._emitir("RX_INICIO", id_tx=id_tx, perfil=trama.perfil, modo=trama.control.get("modo", "texto"))

        st = self._rx_stats
        valida, corregida, detalle = verificar_trama(trama)
        esperado = self.receptor.esperado_seq

        if not valida:
            st["rechazadas"] += 1
            self._responder("NACK", esperado, id_tx)
            self._log("red", "RX", f"{trama.tipo}({trama.seq}) -> NACK({esperado}) | {detalle}")
            self._emitir("RX", resultado="rechazada", respuesta=f"NACK({esperado})", detalle=detalle, **base_evt)
            return

        if trama.seq < esperado:
            st["duplicadas"] += 1
            self._responder("ACK", esperado - 1, id_tx)
            self._log("dim", "RX", f"{trama.tipo}({trama.seq}) duplicada -> ACK({esperado - 1})")
            self._emitir("RX", resultado="duplicada", respuesta=f"ACK({esperado - 1})", detalle=detalle, **base_evt)
            return

        accion, seq_ref = self.receptor.procesar_trama(trama, error_detectado=False)
        self._responder(accion, seq_ref, id_tx)
        if accion == "ACK":
            st["aceptadas"] += 1
            if corregida:
                st["corregidas"] += 1
            color = "yellow" if corregida else "green"
        else:
            st["fuera_orden"] += 1
            color = "red"
            detalle = f"fuera de orden (esperaba {esperado})"
        self._log(color, "RX", f"{trama.tipo}({trama.seq}) -> {accion}({seq_ref}) | {detalle}")
        resultado = ("corregida" if corregida else "ok") if accion == "ACK" else "fuera_orden"
        self._emitir("RX", resultado=resultado, respuesta=f"{accion}({seq_ref})", detalle=detalle, **base_evt)

        if trama.tipo == "EOF" and accion == "ACK":
            self._finalizar_recepcion(trama)

    def _finalizar_recepcion(self, eof: Trama) -> None:
        self._rx_id_terminado = self._rx_id
        self._rx_id = None
        tramas = list(self.receptor.recibidas_en_orden)
        modo = eof.control.get("modo", "texto")
        segundos = time.time() - self._rx_inicio

        resumen = Table.grid(padding=(0, 2))
        for k, v in self._rx_stats.items():
            resumen.add_row(k, str(v))
        resumen.add_row("tiempo", f"{segundos:.2f} s")

        try:
            if modo == "archivo":
                nombre = Path(str(eof.control.get("archivo", "recibido.bin"))).name
                salida = reconstruir_archivo(sanear_base64(tramas), CARPETA_RECIBIDOS / f"rx_{nombre}")
                contenido = f"Archivo guardado en [bold]{salida}[/bold] ({salida.stat().st_size} bytes)"
            else:
                salida = None
                contenido = f"[bold]{reconstruir_texto(tramas)}[/bold]"
        except Exception as exc:
            console.print(Panel(f"[red]No se pudo reconstruir: {exc}[/red]", title="Recepción fallida"))
            self._emitir("RX_ERROR", detalle=str(exc))
            return

        console.print(Panel(contenido, title=f"{self.nombre}: recepción completa", border_style="green"))
        console.print(Panel(resumen, title="Estadísticas RX", expand=False))
        self._emitir(
            "RX_FIN",
            id_tx=self._rx_id_terminado,
            modo=modo,
            texto=reconstruir_texto(tramas) if salida is None else None,
            archivo=salida.name if salida is not None else None,
            bytes_archivo=salida.stat().st_size if salida is not None else None,
            stats=dict(self._rx_stats),
            segundos=round(segundos, 2),
        )
        self.recepcion_completa.set()
        if self.abrir_imagenes and salida is not None and salida.suffix.lower() in EXT_IMAGEN:
            abrir_archivo_visual(salida)

    # ============================================================ hilo RX
    def _manejar_datagrama(self, raw: bytes, src: Direccion) -> None:
        try:
            trama = Trama.desde_bytes(raw)
        except Exception:
            self._log("red", "RX", f"Datagrama ilegible de {src[0]}:{src[1]}, se descarta (lo cubre el timeout)")
            self._emitir("RX", resultado="ilegible", tipo="?", seq=None, bytes=len(raw),
                         detalle="datagrama no deserializable")
            return

        if trama.tipo in ("ACK", "NACK"):
            self._respuestas.put((trama.tipo, trama.seq, str(trama.control.get("id_tx", ""))))
            return

        with self._lock:
            self._manejar_trama_datos(trama, len(raw))

    def bucle_recepcion(self) -> None:
        while not self._stop.is_set():
            try:
                raw, src = recibir_datagrama(self.sock)
            except socket.timeout:
                continue
            except ConnectionResetError:
                continue  # Windows: ICMP "puerto inalcanzable" (el otro extremo aún no abre)
            except OSError:
                break
            try:
                self._manejar_datagrama(raw, src)
            except Exception as exc:
                self._log("red", "RX", f"Error procesando datagrama: {exc!r}")

    # ======================================================= lado EMISOR
    def _tx(self, trama: Trama, etiqueta: str, color: str) -> None:
        data = trama.a_bytes()
        enviar_datagrama(self.sock, data, self.peer_addr)
        self._log(color, etiqueta, f"{trama.tipo}({trama.seq})")
        evento, _, motivo = etiqueta.partition("-")
        self._emitir(evento, seq=trama.seq, tipo=trama.tipo, bytes=len(data), motivo=motivo or None)

    def enviar_tramas_confiable(self, tramas: List[Trama]) -> bool:
        """Envía las tramas con ARQ (ventana deslizante). Devuelve True si todas fueron confirmadas."""
        with self._enviando:
            id_tx = uuid.uuid4().hex[:6]
            for t in tramas:
                t.control["id_tx"] = id_tx
                proteger_trama(t, self.detectores, self.usar_hamming)

            while not self._respuestas.empty():  # respuestas viejas no aplican
                self._respuestas.get_nowait()

            total = len(tramas)
            control = ControlARQ(tamano_ventana=self.ventana, max_reintentos=self.max_reintentos)
            st = {"enviadas": 0, "retransmitidas": 0, "ACK": 0, "NACK": 0, "timeouts": 0}
            # Go-Back-N: si la trama k llega dañada, cada trama que ya venía detrás también
            # provoca un NACK(k). Esos NACK repetidos se cuentan aquí para no reenviar de más.
            nack_repetidos: Dict[int, int] = {}
            timeouts_seguidos = 0
            motivo_fallo = ""
            inicio = time.time()
            self._log(
                "bold blue", "TX",
                f"id={id_tx} | {total} tramas -> {self.peer_addr[0]}:{self.peer_addr[1]} "
                f"| ventana={self.ventana} | protección={describir_proteccion(self.detectores, self.usar_hamming)}",
            )
            self._emitir(
                "TX_INICIO", id_tx=id_tx, total=total, ventana=self.ventana,
                destino=f"{self.peer_addr[0]}:{self.peer_addr[1]}",
                detectores=list(self.detectores), hamming=self.usar_hamming,
            )

            def retransmitir(desde: int, motivo: str) -> None:
                for rt in control.manejar_nack_o_timeout(desde, tramas, motivo=motivo):
                    self._tx(rt, f"RTX-{motivo}", "yellow")
                    st["retransmitidas"] += 1

            while control.base < total and not self._stop.is_set():
                while control.puede_enviar(total):
                    t = tramas[control.siguiente_seq]
                    control.registrar_envio(t.seq)
                    self._tx(t, "TX", "blue")
                    st["enviadas"] += 1

                try:
                    tipo, seq, rid = self._respuestas.get(timeout=self.timeout_seg)
                except queue.Empty:
                    st["timeouts"] += 1
                    timeouts_seguidos += 1
                    if timeouts_seguidos > LIMITE_SIN_RESPUESTA:
                        motivo_fallo = "sin_respuesta"
                        break
                    self._emitir("TIMEOUT", seq=control.base, base=control.base, total=total)
                    nack_repetidos.clear()
                    retransmitir(control.base, "TIMEOUT")
                else:
                    if rid != id_tx:
                        continue
                    timeouts_seguidos = 0
                    st[tipo] += 1
                    if tipo == "ACK":
                        control.recibir_ack(seq)
                        self._log("cyan", "TX", f"ACK({seq}) -> base={control.base}")
                        self._emitir(tipo, seq=seq, tipo=tipo, base=control.base, total=total)
                    else:
                        self._log("red", "TX", f"NACK({seq})")
                        if seq - 1 >= control.base:          # NACK(n) confirma todo lo anterior a n
                            control.recibir_ack(seq - 1)
                        self._emitir(tipo, seq=seq, tipo=tipo, base=control.base, total=total)
                        if seq >= control.base:
                            if nack_repetidos.get(seq, 0) > 0:
                                nack_repetidos[seq] -= 1   # eco de tramas que ya venían detrás: se ignora
                            else:
                                en_camino = control.siguiente_seq - 1 - seq
                                retransmitir(seq, "NACK")
                                nack_repetidos[seq] = max(0, en_camino)

                if control.reintentos_por_seq.get(control.base, 0) > self.max_reintentos:
                    motivo_fallo = "reintentos"
                    break
            exito = not motivo_fallo and control.base >= total

            segundos = time.time() - inicio
            tabla = Table.grid(padding=(0, 2))
            for k, v in st.items():
                tabla.add_row(k, str(v))
            tabla.add_row("tiempo", f"{segundos:.2f} s")
            if exito:
                console.print(Panel(tabla, title=f"{self.nombre}: transmisión confirmada ({total} tramas)",
                                    border_style="green", expand=False))
            else:
                razon = (f"{LIMITE_SIN_RESPUESTA} timeouts seguidos sin respuesta del receptor"
                         if motivo_fallo == "sin_respuesta"
                         else f"la trama {control.base} superó {self.max_reintentos} reintentos")
                console.print(Panel(tabla, title=f"{self.nombre}: ABORTADA, {razon}", border_style="red", expand=False))
            self._emitir("TX_FIN", exito=exito, total=total, base=control.base, stats=st,
                         segundos=round(segundos, 2), id_tx=id_tx, motivo=motivo_fallo or None)
            return exito

    def enviar_texto(self, texto: str) -> bool:
        return self.enviar_tramas_confiable(crear_tramas_de_texto(texto, tamano_bloque=BLOQUE_TEXTO))

    def enviar_archivo(self, ruta: Path) -> bool:
        return self.enviar_tramas_confiable(crear_tramas_de_archivo(ruta, tamano_bloque=BLOQUE_ARCHIVO))

    # ========================================================== consola
    def mostrar_estado(self) -> None:
        tabla = Table(title=f"Estado de {self.nombre}", header_style="bold magenta")
        tabla.add_column("Parámetro")
        tabla.add_column("Valor")
        tabla.add_row("Escucha", f"{self.bind_addr[0]}:{self.bind_addr[1]}")
        tabla.add_row("Destino (proxy)", f"{self.peer_addr[0]}:{self.peer_addr[1]}")
        tabla.add_row("Ventana ARQ", str(self.ventana))
        tabla.add_row("Timeout / reintentos", f"{self.timeout_seg:.2f} s / {self.max_reintentos}")
        prot = describir_proteccion(self.detectores, self.usar_hamming)
        color = "red" if prot == "Sin protección" else "green"
        tabla.add_row("Protección", f"[{color}]{prot}[/{color}]  (opciones: ninguna, hamming, "
                                    f"{', '.join(DETECTORES)} y combinaciones con +)")
        console.print(tabla)

    def _ayuda(self) -> None:
        console.print(
            Panel(
                "[bold]msg <texto>[/bold]          enviar texto\n"
                "[bold]img <ruta>[/bold]           enviar imagen/archivo (Base64)\n"
                "[bold]peer <ip> \\[puerto][/bold]   cambiar destino (cable <-> Wi-Fi)\n"
                "[bold]ventana <n>[/bold]          tamaño de ventana ARQ (1 = parada y espera)\n"
                "[bold]timeout <seg>[/bold]        tiempo de espera de ACK\n"
                "[bold]proteccion <modo>[/bold]    ninguna | crc | hamming | crc+hamming\n"
                "[bold]hamming on|off[/bold]       activar/desactivar corrección Hamming\n"
                "[bold]det <clave> on|off[/bold]   activar/desactivar un detector (crc, vrc, lrc)\n"
                "[bold]estado[/bold]  [bold]ayuda[/bold]  [bold]salir[/bold]",
                title=f"Consola de {self.nombre} (Bloque B)",
            )
        )

    def _comando(self, linea: str) -> None:
        cmd, _, resto = linea.partition(" ")
        cmd, resto = cmd.lower(), resto.strip()
        partes = resto.split()

        if cmd == "msg" and resto:
            self.enviar_texto(resto)
        elif cmd == "img" and resto:
            ruta = Path(resto.strip('"'))
            if ruta.is_file():
                self.enviar_archivo(ruta)
            else:
                console.print(f"[red]Archivo no encontrado: {ruta}[/red]")
        elif cmd == "peer" and partes:
            puerto = int(partes[1]) if len(partes) > 1 else self.peer_addr[1]
            self.peer_addr = (partes[0], puerto)
            self.mostrar_estado()
        elif cmd == "ventana" and partes:
            self.ventana = max(1, int(partes[0]))
            self.mostrar_estado()
        elif cmd == "timeout" and partes:
            self.timeout_seg = max(0.1, float(partes[0]))
            self.mostrar_estado()
        elif cmd == "hamming" and partes and partes[0] in ("on", "off"):
            self.usar_hamming = partes[0] == "on"
            self.mostrar_estado()
        elif cmd == "det" and len(partes) == 2 and partes[1] in ("on", "off"):
            clave = partes[0].lower()
            if clave not in DETECTORES:
                console.print(f"[red]'{clave}' no está disponible en errores.py "
                              f"(disponibles: {', '.join(DETECTORES)})[/red]")
            elif partes[1] == "on" and clave not in self.detectores:
                self.detectores.append(clave)
            elif partes[1] == "off" and clave in self.detectores:
                self.detectores.remove(clave)
            self.mostrar_estado()
        elif cmd == "proteccion" and partes:
            try:
                self.detectores, self.usar_hamming = parsear_proteccion(partes[0])
            except ValueError as exc:
                console.print(f"[red]{exc}[/red]")
            self.mostrar_estado()
        elif cmd == "estado":
            self.mostrar_estado()
        elif cmd == "ayuda":
            self._ayuda()
        else:
            console.print("[red]Comando no reconocido. Escribe 'ayuda'.[/red]")

    def consola(self) -> None:
        self._ayuda()
        self.mostrar_estado()
        while not self._stop.is_set():
            try:
                linea = input(f"{self.nombre}> ").strip()
            except (EOFError, KeyboardInterrupt):
                linea = "salir"
            if not linea:
                continue
            if linea.lower() == "salir":
                self._stop.set()
                break
            try:
                self._comando(linea)
            except ValueError:
                console.print("[red]Valor numérico inválido.[/red]")

    def iniciar(self) -> None:
        threading.Thread(target=self.bucle_recepcion, daemon=True).start()
        self.consola()
        self.sock.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Nodo UDP bidireccional con ARQ y rich (Bloque B)")
    parser.add_argument("--rol", choices=list(ROLES), help="atajo: a = puerto 9002, b = puerto 9001")
    parser.add_argument("--nombre")
    parser.add_argument("--bind-host", default="0.0.0.0")
    parser.add_argument("--bind-port", type=int)
    parser.add_argument("--peer-host", default="127.0.0.1", help="IP del proxy")
    parser.add_argument("--peer-port", type=int, default=9000, help="puerto del proxy")
    parser.add_argument("--ventana", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=1.0)
    parser.add_argument("--proteccion", default="ninguna",
                        help="ninguna (por defecto) | crc | hamming | crc+hamming (también vrc/lrc cuando existan)")
    args = parser.parse_args()

    try:
        detectores, usar_hamming = parsear_proteccion(args.proteccion)
    except ValueError as exc:
        parser.error(str(exc))
    rol = ROLES[args.rol or "b"]
    nodo = NodoUDP(
        nombre=args.nombre or rol["nombre"],
        bind=(args.bind_host, args.bind_port or rol["bind_port"]),
        peer=(args.peer_host, args.peer_port),
        ventana=args.ventana,
        timeout_seg=args.timeout,
        usar_hamming=usar_hamming,
        detectores=detectores,
    )
    nodo.iniciar()


if __name__ == "__main__":
    main()
