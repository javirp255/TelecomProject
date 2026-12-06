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
        partes.append("sin detectores verificables")

    if ham:
        trama.payload = bits_a_texto(bits)
    return True, corregida, ", ".join(partes)


# ===================================================================== nodo
class NodoUDP:
    def __init__(
        self,
        nombre: str,
        bind: Direccion,
        peer: Direccion,
        ventana: int = 2,
        timeout_seg: float = 1.0,
        max_reintentos: int = 8,
        usar_hamming: bool = True,
        detectores: Optional[List[str]] = None,
    ) -> None:
        self.nombre = nombre
        self.detectores: List[str] = [d for d in (detectores or list(DETECTORES)) if d in DETECTORES] or ["crc"]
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

    # ---------------------------------------------------------- utilidades
    def _log(self, color: str, etiqueta: str, texto: str) -> None:
        console.print(f"[{color}][{self.nombre} {etiqueta}][/{color}] {texto}")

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

    def _manejar_trama_datos(self, trama: Trama) -> None:
        id_tx = str(trama.control.get("id_tx", ""))

        # Duplicado de una transferencia ya terminada (se perdió nuestro ACK): re-confirmar
        if id_tx and id_tx == self._rx_id_terminado:
            self._responder("ACK", trama.seq, id_tx)
            return

        if id_tx != self._rx_id:
            if trama.seq != 0:
                return  # trama huérfana de una transferencia que no vimos empezar
            self._nueva_recepcion(id_tx)
            self._log("bold magenta", "RX", f"Nueva transferencia id={id_tx} | perfil: {trama.perfil}")

        st = self._rx_stats
        valida, corregida, detalle = verificar_trama(trama)
        esperado = self.receptor.esperado_seq

        if not valida:
            st["rechazadas"] += 1
            self._responder("NACK", esperado, id_tx)
            self._log("red", "RX", f"{trama.tipo}({trama.seq}) -> NACK({esperado}) | {detalle}")
            return

        if trama.seq < esperado:
            st["duplicadas"] += 1
            self._responder("ACK", esperado - 1, id_tx)
            self._log("dim", "RX", f"{trama.tipo}({trama.seq}) duplicada -> ACK({esperado - 1})")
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
                salida = reconstruir_archivo(tramas, CARPETA_RECIBIDOS / f"rx_{nombre}")
                contenido = f"Archivo guardado en [bold]{salida}[/bold] ({salida.stat().st_size} bytes)"
            else:
                salida = None
                contenido = f"[bold]{reconstruir_texto(tramas)}[/bold]"
        except Exception as exc:
            console.print(Panel(f"[red]No se pudo reconstruir: {exc}[/red]", title="Recepción fallida"))
            return

        console.print(Panel(contenido, title=f"{self.nombre}: recepción completa", border_style="green"))
        console.print(Panel(resumen, title="Estadísticas RX", expand=False))
        self.recepcion_completa.set()
        if salida is not None and salida.suffix.lower() in EXT_IMAGEN:
            abrir_archivo_visual(salida)

    # ============================================================ hilo RX
    def _manejar_datagrama(self, raw: bytes, src: Direccion) -> None:
        try:
            trama = Trama.desde_bytes(raw)
        except Exception:
            self._log("red", "RX", f"Datagrama ilegible de {src[0]}:{src[1]}, se descarta (lo cubre el timeout)")
            return

        if trama.tipo in ("ACK", "NACK"):
            self._respuestas.put((trama.tipo, trama.seq, str(trama.control.get("id_tx", ""))))
            return

        with self._lock:
            self._manejar_trama_datos(trama)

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
        enviar_datagrama(self.sock, trama.a_bytes(), self.peer_addr)
        self._log(color, etiqueta, f"{trama.tipo}({trama.seq})")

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
            ultimo_rtx: Dict[int, float] = {}
            inicio = time.time()
            self._log(
                "bold blue", "TX",
                f"id={id_tx} | {total} tramas -> {self.peer_addr[0]}:{self.peer_addr[1]} "
                f"| ventana={self.ventana} | detección={'+'.join(d.upper() for d in self.detectores)} "
                f"| Hamming={'sí' if self.usar_hamming else 'no'}",
            )

            def retransmitir(desde: int, motivo: str) -> None:
                for rt in control.manejar_nack_o_timeout(desde, tramas, motivo=motivo):
                    self._tx(rt, f"RTX-{motivo}", "yellow")
                    st["retransmitidas"] += 1
                ultimo_rtx[desde] = time.time()

            exito = True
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
                    retransmitir(control.base, "TIMEOUT")
                else:
                    if rid != id_tx:
                        continue
                    st[tipo] += 1
                    if tipo == "ACK":
                        control.recibir_ack(seq)
                        self._log("cyan", "TX", f"ACK({seq}) -> base={control.base}")
                    else:
                        self._log("red", "TX", f"NACK({seq})")
                        if seq - 1 >= control.base:          # NACK(n) confirma todo lo anterior a n
                            control.recibir_ack(seq - 1)
                        # Go-Back-N manda varios NACK por el mismo error: solo reaccionamos al primero
                        if seq >= control.base and time.time() - ultimo_rtx.get(seq, 0) > self.timeout_seg / 2:
                            retransmitir(seq, "NACK")

                if control.reintentos_por_seq.get(control.base, 0) > self.max_reintentos:
                    exito = False
                    break

            segundos = time.time() - inicio
            tabla = Table.grid(padding=(0, 2))
            for k, v in st.items():
                tabla.add_row(k, str(v))
            tabla.add_row("tiempo", f"{segundos:.2f} s")
            if exito:
                console.print(Panel(tabla, title=f"{self.nombre}: transmisión confirmada ({total} tramas)",
                                    border_style="green", expand=False))
            else:
                console.print(Panel(tabla, title=f"{self.nombre}: ABORTADA, trama {control.base} superó "
                                                 f"{self.max_reintentos} reintentos", border_style="red", expand=False))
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
        activos = ", ".join("CRC-16" if d == "crc" else d.upper() for d in self.detectores)
        disponibles = ", ".join(d.upper() for d in DETECTORES)
        tabla.add_row("Detección activa", f"{activos}  (disponibles: {disponibles})")
        tabla.add_row("Corrección", "Hamming (1 bit)" if self.usar_hamming else "desactivada")
        console.print(tabla)

    def _ayuda(self) -> None:
        console.print(
            Panel(
                "[bold]msg <texto>[/bold]          enviar texto\n"
                "[bold]img <ruta>[/bold]           enviar imagen/archivo (Base64)\n"
                "[bold]peer <ip> \\[puerto][/bold]   cambiar destino (cable <-> Wi-Fi)\n"
                "[bold]ventana <n>[/bold]          tamaño de ventana ARQ (1 = parada y espera)\n"
                "[bold]timeout <seg>[/bold]        tiempo de espera de ACK\n"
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
                if len(self.detectores) == 1:
                    console.print("[red]Debe quedar al menos un detector activo.[/red]")
                else:
                    self.detectores.remove(clave)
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
    parser.add_argument("--sin-hamming", action="store_true")
    parser.add_argument("--detectores", help="lista separada por comas, ej. crc,vrc,lrc (por defecto: todos los disponibles)")
    args = parser.parse_args()

    rol = ROLES[args.rol or "b"]
    nodo = NodoUDP(
        nombre=args.nombre or rol["nombre"],
        bind=(args.bind_host, args.bind_port or rol["bind_port"]),
        peer=(args.peer_host, args.peer_port),
        ventana=args.ventana,
        timeout_seg=args.timeout,
        usar_hamming=not args.sin_hamming,
        detectores=[d.strip().lower() for d in args.detectores.split(",")] if args.detectores else None,
    )
    nodo.iniciar()


if __name__ == "__main__":
    main()
