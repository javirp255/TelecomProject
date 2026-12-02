import argparse
import os
import platform
import socket
import subprocess
import threading
from pathlib import Path
from typing import List, Optional, Tuple

from rich.console import Console
from rich.panel import Panel

from arq import ControlARQ, ReceptorARQ
from errores import (
    calcular_crc,
    codificar_hamming,
    decodificar_hamming,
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


def enviar_datagrama(sock: socket.socket, data: bytes, addr: Tuple[str, int]) -> None:
    sock.sendto(data, addr)


def recibir_datagrama(sock: socket.socket, bufsize: int = 65535) -> Tuple[bytes, Tuple[str, int]]:
    return sock.recvfrom(bufsize)


def abrir_archivo_visual(ruta: Path) -> None:
    try:
        sistema = platform.system().lower()
        if "windows" in sistema:
            os.startfile(str(ruta))  # type: ignore[attr-defined]
        elif "darwin" in sistema:
            subprocess.run(["open", str(ruta)], check=False)
        else:
            subprocess.run(["xdg-open", str(ruta)], check=False)
    except Exception as exc:
        console.print(f"[yellow]No se pudo abrir automáticamente {ruta}: {exc}[/yellow]")


class NodoUDP:
    def __init__(
        self,
        nombre: str,
        bind_host: str,
        bind_port: int,
        peer_host: str,
        peer_port: int,
        ventana: int = 2,
        timeout_seg: float = 0.6,
        usar_hamming: bool = True,
    ) -> None:
        self.nombre = nombre
        self.bind_addr = (bind_host, bind_port)
        self.peer_addr = (peer_host, peer_port)
        self.ventana = ventana
        self.timeout_seg = timeout_seg
        self.usar_hamming = usar_hamming

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(self.bind_addr)
        self.sock.settimeout(0.2)

        self.receptor = ReceptorARQ()
        self._ack_evento = threading.Event()
        self._ultimo_ack: Optional[Tuple[str, int]] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._modo_actual: str = "texto"
        self._nombre_archivo: str = "recibida.png"
        self._completado_evento = threading.Event()

    def _preparar_tramas_con_control(self, tramas: List[Trama]) -> List[Trama]:
        for t in tramas:
            bits_payload = texto_a_bits(t.payload) if t.payload else texto_a_bits(t.tipo)
            crc_val = calcular_crc(bits_payload)
            t.control["crc"] = crc_val
            if self.usar_hamming:
                t.control["hamming"] = codificar_hamming(bits_payload)
        return tramas

    def _verificar_y_corregir_trama(self, trama: Trama) -> Tuple[Trama, bool, str]:
        bits_base = texto_a_bits(trama.payload) if trama.payload else texto_a_bits(trama.tipo)
        crc_esperado = trama.control.get("crc")
        ham_recibido = trama.control.get("hamming")

        if self.usar_hamming and ham_recibido:
            res_ham = decodificar_hamming(ham_recibido)
            if crc_esperado and verificar_crc(bits_base, crc_esperado):
                if res_ham["corregido"]:
                    return trama, False, f"Hamming corrigió bit pos={res_ham['posicion_error']}"
                return trama, False, "CRC y Hamming OK"

            if crc_esperado and not verificar_crc(bits_base, crc_esperado):
                return trama, True, f"Error detectado por CRC (pos_ham={res_ham['posicion_error']})"

        if crc_esperado and not verificar_crc(bits_base, crc_esperado):
            return trama, True, "Error detectado por CRC"

        return trama, False, "OK"

    def _enviar_respuesta_arq(self, accion: str, seq_ref: int) -> None:
        resp = Trama(seq=seq_ref, tipo=accion, payload="", control={"origen": self.nombre})
        enviar_datagrama(self.sock, resp.a_bytes(), self.peer_addr)

    def _manejar_datagrama_entrante(self, raw: bytes, src_addr: Tuple[str, int]) -> None:
        try:
            trama = Trama.desde_bytes(raw)
        except Exception as exc:
            console.print(f"[red][{self.nombre}][/red] Datagrama corrupto no deserializable de {src_addr}: {exc}")
            self._enviar_respuesta_arq("NACK", self.receptor.esperado_seq)
            return

        if trama.tipo in ("ACK", "NACK"):
            with self._lock:
                self._ultimo_ack = (trama.tipo, trama.seq)
                self._ack_evento.set()
            console.print(f"[cyan][{self.nombre}][/cyan] Recibido {trama.tipo} seq={trama.seq} desde {src_addr}")
            return

        trama_proc, error_no_resuelto, detalle = self._verificar_y_corregir_trama(trama)
        accion, seq_ref = self.receptor.procesar_trama(trama_proc, error_detectado=error_no_resuelto)
        self._enviar_respuesta_arq(accion, seq_ref)

        color = "green" if accion == "ACK" else "red"
        console.print(
            f"[{color}][{self.nombre}][/{color}] Trama seq={trama.seq} tipo={trama.tipo} -> {accion}({seq_ref}) | {detalle}"
        )

        if trama.tipo == "EOF" and not error_no_resuelto and trama.seq == (self.receptor.esperado_seq - 1):
            modo = trama.control.get("modo", "texto")
            with self._lock:
                self._modo_actual = modo
                if modo == "archivo":
                    self._nombre_archivo = trama.control.get("archivo", "recibida.png")
            self._finalizar_recepcion()

    def _finalizar_recepcion(self) -> None:
        with self._lock:
            tramas_ok = list(self.receptor.recibidas_en_orden)
            modo = self._modo_actual
            nombre_arch = self._nombre_archivo

        if modo == "archivo":
            salida = Path("recibidos") / f"rx_{nombre_arch}"
            reconstruir_archivo(tramas_ok, salida)
            console.print(Panel(f"Imagen reconstruida en: [bold]{salida}[/bold]", title="Recepción Completa"))
            if salida.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".gif"):
                abrir_archivo_visual(salida)
        else:
            texto_rec = reconstruir_texto(tramas_ok)
            console.print(Panel(texto_rec, title="Texto Reconstruido"))

        self._completado_evento.set()

    def bucle_recepcion(self) -> None:
        while not self._stop.is_set():
            try:
                raw, src_addr = recibir_datagrama(self.sock)
                self._manejar_datagrama_entrante(raw, src_addr)
            except socket.timeout:
                continue
            except OSError:
                break

    def enviar_tramas_confiable(self, tramas: List[Trama], ventana: Optional[int] = None) -> None:
        tam_ventana = ventana if ventana is not None else self.ventana
        tramas = self._preparar_tramas_con_control(tramas)
        control = ControlARQ(tamano_ventana=tam_ventana, max_reintentos=6)
        total = len(tramas)

        console.print(f"[bold][{self.nombre}][/bold] Enviando {total} trama(s) a {self.peer_addr} (ventana={tam_ventana})...")

        while control.base < total and not self._stop.is_set():
            while control.puede_enviar(total):
                t = tramas[control.siguiente_seq]
                control.registrar_envio(t.seq)
                enviar_datagrama(self.sock, t.a_bytes(), self.peer_addr)
                console.print(f"[blue][{self.nombre}][/blue] TX seq={t.seq} tipo={t.tipo}")

            self._ack_evento.clear()
            llego = self._ack_evento.wait(timeout=self.timeout_seg)

            if not llego:
                retrans = control.manejar_nack_o_timeout(control.base, tramas, motivo="TIMEOUT")
                for rt in retrans:
                    enviar_datagrama(self.sock, rt.a_bytes(), self.peer_addr)
                    console.print(f"[yellow][{self.nombre}][/yellow] RTX(timeout) seq={rt.seq}")
                continue

            with self._lock:
                ultimo = self._ultimo_ack
                self._ultimo_ack = None

            if ultimo is None:
                continue

            tipo_resp, seq_resp = ultimo
            if tipo_resp == "ACK":
                control.recibir_ack(seq_resp)
            else:
                retrans = control.manejar_nack_o_timeout(seq_resp, tramas, motivo="NACK")
                for rt in retrans:
                    enviar_datagrama(self.sock, rt.a_bytes(), self.peer_addr)
                    console.print(f"[yellow][{self.nombre}][/yellow] RTX(NACK) seq={rt.seq}")

        console.print(f"[bold green][{self.nombre}][/bold green] Transmisión confirmada ({total} tramas).")

    def reiniciar_receptor(self) -> None:
        with self._lock:
            self.receptor = ReceptorARQ()
            self._completado_evento.clear()

    def consola(self) -> None:
        console.print(
            Panel(
                f"Nodo [bold]{self.nombre}[/bold] escuchando en {self.bind_addr} -> destino {self.peer_addr}\n"
                "Comandos:\n"
                "  [bold]msg <texto>[/bold]        -> enviar mensaje de texto\n"
                "  [bold]img <ruta_archivo>[/bold] -> enviar imagen/archivo en Base64\n"
                "  [bold]reset[/bold]              -> reiniciar estado del receptor ARQ\n"
                "  [bold]salir[/bold]              -> cerrar nodo",
                title="Consola de Nodo UDP (Chami - Bloque B)",
            )
        )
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
            elif linea.lower() == "reset":
                self.reiniciar_receptor()
                console.print("Receptor ARQ reiniciado.")
            elif linea.lower().startswith("msg "):
                texto = linea[4:].strip()
                if texto:
                    tramas = crear_tramas_de_texto(texto, tamano_bloque=8)
                    self.enviar_tramas_confiable(tramas)
            elif linea.lower().startswith("img "):
                ruta_str = linea[4:].strip()
                ruta = Path(ruta_str)
                if ruta.is_file():
                    tramas = crear_tramas_de_archivo(ruta, tamano_bloque=256)
                    self.enviar_tramas_confiable(tramas)
                else:
                    console.print(f"[red]Archivo no encontrado: {ruta}[/red]")
            else:
                console.print("[red]Usa: msg <texto> | img <ruta> | reset | salir[/red]")

    def iniciar(self) -> None:
        hilo_rx = threading.Thread(target=self.bucle_recepcion, daemon=True)
        hilo_rx.start()
        self.consola()
        self.sock.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Nodo UDP Bidireccional con rich y ARQ")
    parser.add_argument("--nombre", default="Nodo-Chami")
    parser.add_argument("--bind-host", default="0.0.0.0")
    parser.add_argument("--bind-port", type=int, default=9001)
    parser.add_argument("--peer-host", default="127.0.0.1")
    parser.add_argument("--peer-port", type=int, default=9000)
    parser.add_argument("--ventana", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=0.6)
    args = parser.parse_args()

    nodo = NodoUDP(
        nombre=args.nombre,
        bind_host=args.bind_host,
        bind_port=args.bind_port,
        peer_host=args.peer_host,
        peer_port=args.peer_port,
        ventana=args.ventana,
        timeout_seg=args.timeout,
    )
    nodo.iniciar()


if __name__ == "__main__":
    main()