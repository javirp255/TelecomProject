import argparse
import json
import random
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from errores import voltear_bit

console = Console()

MEDIOS: Dict[str, Dict[str, Any]] = {
    "par_trenzado": {"guiado": True, "latencia_base": 0.015, "perdida_base": 0.02},
    "coaxial": {"guiado": True, "latencia_base": 0.010, "perdida_base": 0.01},
    "fibra_optica": {"guiado": True, "latencia_base": 0.003, "perdida_base": 0.001},
    "satelite": {"guiado": False, "latencia_base": 0.120, "perdida_base": 0.08},
    "estacion_terrena": {"guiado": False, "latencia_base": 0.060, "perdida_base": 0.05},
    "infrarrojo": {"guiado": False, "latencia_base": 0.025, "perdida_base": 0.06},
}

INTERFACES = ["RS-232C", "RS-449", "X.21", "X.22"]
SENTIDOS = ["Simplex", "Half-Duplex", "Full-Duplex"]
SINCRONIAS = ["Asíncrono", "Síncrono", "Isócrono"]


@dataclass
class ConfigCanal:
    bits_error: int = 0          # 0 = sin ruido, 1 = 1 bit, >=2 = múltiples bits
    prob_perdida: float = 0.0    # 0.0 a 1.0
    retardo_fijo: float = 0.0    # segundos extra
    jitter_max: float = 0.0      # variacion aleatoria en segundos
    reordenar_prob: float = 0.0  # probabilidad de retener 1 paquete para reordenar
    medio: str = "par_trenzado"
    interfaz: str = "RS-232C"
    sentido: str = "Full-Duplex"
    sincronia: str = "Asíncrono"
    activo: bool = True
    stats: Dict[str, int] = field(
        default_factory=lambda: {
            "recibidos": 0,
            "reenviados": 0,
            "descartados": 0,
            "alterados": 0,
            "retardados": 0,
            "reordenados": 0,
        }
    )

    def etiqueta_perfil(self) -> str:
        info = MEDIOS.get(self.medio, MEDIOS["par_trenzado"])
        tipo_medio = "guiado" if info["guiado"] else "no guiado"
        return f"{tipo_medio} ({self.medio}) / {self.interfaz} / {self.sentido} / {self.sincronia}"


def enviar_datagrama(sock: socket.socket, data: bytes, addr: Tuple[str, int]) -> None:
    sock.sendto(data, addr)


def recibir_datagrama(sock: socket.socket, bufsize: int = 65535) -> Tuple[bytes, Tuple[str, int]]:
    return sock.recvfrom(bufsize)


def corromper_bytes_json(raw: bytes, num_bits: int) -> bytes:
    """
    Altera `num_bits` en campos de texto dentro del JSON (o en los bytes crudos
    si no es UTF-8/JSON válido) para que la trama siga siendo deserializable
    cuando sea posible y los errores de bit se noten en CRC/Hamming.
    """
    if num_bits <= 0 or not raw:
        return raw

    try:
        texto = raw.decode("utf-8")
        obj = json.loads(texto)
        if isinstance(obj, dict) and isinstance(obj.get("payload"), str) and len(obj["payload"]) > 0:
            payload = obj["payload"]
            bits = "".join(f"{b:08b}" for b in payload.encode("utf-8"))
            if len(bits) > 0:
                posiciones = random.sample(range(len(bits)), k=min(num_bits, len(bits)))
                for pos in posiciones:
                    bits = voltear_bit(bits, pos)
                bloques = [int(bits[i : i + 8], 2) for i in range(0, len(bits) - (len(bits) % 8), 8)]
                obj["payload"] = bytes(bloques).decode("latin1")
                obj["perfil"] = f"{obj.get('perfil', '')} [RUIDO:{num_bits}b]"
                return json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except Exception:
        pass

    # Fallback: alterar bits directamente en bytes crudos
    arr = bytearray(raw)
    total_bits = len(arr) * 8
    for pos in random.sample(range(total_bits), k=min(num_bits, total_bits)):
        byte_idx = pos // 8
        bit_idx = pos % 8
        arr[byte_idx] ^= (1 << bit_idx)
    return bytes(arr)


class ProxyRuidoso:
    def __init__(self, listen_host: str, listen_port: int, target_host: str, target_port: int) -> None:
        self.listen_addr = (listen_host, listen_port)
        self.target_addr = (target_host, target_port)
        self.tx_addr = ("127.0.0.1", 9002)
        self.cfg = ConfigCanal()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(self.listen_addr)
        self.sock.settimeout(0.5)
        self._stop = threading.Event()
        self._buffer_reorden: Optional[Tuple[bytes, Tuple[str, int]]] = None
        self._lock = threading.Lock()
  
    def _es_control_arq(self, raw: bytes) -> bool:
      try:
         obj = json.loads(raw.decode("utf-8"))
         return isinstance(obj, dict) and obj.get("tipo") in ("ACK", "NACK")
      except Exception:
        return False 
  
    def _procesar_y_enviar(self, raw: bytes, src_addr: Tuple[str, int]) -> None:
        with self._lock:
            self.cfg.stats["recibidos"] += 1
            destino = self.tx_addr if self._es_control_arq(raw) else self.target_addr

            if not self.cfg.activo:
                enviar_datagrama(self.sock, raw, destino)
                self.cfg.stats["reenviados"] += 1
                return

            medio_info = MEDIOS.get(self.cfg.medio, MEDIOS["par_trenzado"])
            prob_drop = min(1.0, max(0.0, self.cfg.prob_perdida + medio_info["perdida_base"] * 0.25))

            if random.random() < prob_drop:
                self.cfg.stats["descartados"] += 1
                console.print(f"[red][PROXY DROP][/red] Paquete descartado desde {src_addr} ({len(raw)} B)")
                return

            out_raw = raw
            if self.cfg.bits_error > 0:
                out_raw = corromper_bytes_json(out_raw, self.cfg.bits_error)
                self.cfg.stats["alterados"] += 1
                console.print(
                    f"[yellow][PROXY RUIDO][/yellow] Alterados {self.cfg.bits_error} bit(s) en paquete de {src_addr}"
                )

            delay = medio_info["latencia_base"] + self.cfg.retardo_fijo
            if self.cfg.jitter_max > 0:
                delay += random.uniform(0.0, self.cfg.jitter_max)
            if self.cfg.sincronia == "Isócrono":
                delay = max(delay, 0.02)

            if self.cfg.reordenar_prob > 0 and random.random() < self.cfg.reordenar_prob:
                if self._buffer_reorden is None:
                    self._buffer_reorden = (out_raw, src_addr)
                    self.cfg.stats["reordenados"] += 1
                    console.print("[cyan][PROXY REORDEN][/cyan] Paquete retenido para invertir orden")
                    return
                else:
                    retenido_raw, _ = self._buffer_reorden
                    self._buffer_reorden = None
                    if delay > 0:
                        time.sleep(delay)
                    enviar_datagrama(self.sock, out_raw, destino)
                    self.cfg.stats["reenviados"] += 1
                    enviar_datagrama(self.sock, retenido_raw, destino)
                    self.cfg.stats["reenviados"] += 1
                    return

            if self._buffer_reorden is not None:
                retenido_raw, _ = self._buffer_reorden
                self._buffer_reorden = None
                enviar_datagrama(self.sock, retenido_raw, destino)
                self.cfg.stats["reenviados"] += 1

        if delay > 0:
            with self._lock:
                self.cfg.stats["retardados"] += 1
            time.sleep(delay)

        enviar_datagrama(self.sock, out_raw, destino)
        with self._lock:
            self.cfg.stats["reenviados"] += 1

    def bucle_red(self) -> None:
        while not self._stop.is_set():
            try:
                raw, src_addr = recibir_datagrama(self.sock)
                threading.Thread(target=self._procesar_y_enviar, args=(raw, src_addr), daemon=True).start()
            except socket.timeout:
                continue
            except OSError:
                break

    def mostrar_estado(self) -> None:
        tabla = Table(title="Estado del Proxy UDP", show_header=True, header_style="bold magenta")
        tabla.add_column("Parámetro")
        tabla.add_column("Valor")
        tabla.add_row("Escucha -> Destino", f"{self.listen_addr} -> {self.target_addr}")
        tabla.add_row("Ruido (bits)", str(self.cfg.bits_error))
        tabla.add_row("Prob. Pérdida extra", f"{self.cfg.prob_perdida:.2f}")
        tabla.add_row("Retardo / Jitter", f"{self.cfg.retardo_fijo:.3f}s / {self.cfg.jitter_max:.3f}s")
        tabla.add_row("Prob. Reordenar", f"{self.cfg.reordenar_prob:.2f}")
        tabla.add_row("Perfil activo", self.cfg.etiqueta_perfil())
        tabla.add_row("Estadísticas", str(self.cfg.stats))
        console.print(tabla)

    def consola_interactiva(self) -> None:
        console.print(
            Panel(
                "Comandos en vivo:\n"
                "  [bold]b0 / b1 / b3[/bold]      -> ruido de 0, 1 o 3 bits\n"
                "  [bold]loss <0..1>[/bold]     -> probabilidad extra de pérdida (ej. loss 0.25)\n"
                "  [bold]delay <seg>[/bold]     -> retardo fijo extra (ej. delay 0.1)\n"
                "  [bold]jitter <seg>[/bold]    -> jitter máximo (ej. jitter 0.05)\n"
                "  [bold]reord <0..1>[/bold]    -> prob. reordenar paquetes (ej. reord 0.3)\n"
                "  [bold]medio <nombre>[/bold]  -> par_trenzado | coaxial | fibra_optica | satelite | estacion_terrena | infrarrojo\n"
                "  [bold]iface <nombre>[/bold]  -> RS-232C | RS-449 | X.21 | X.22\n"
                "  [bold]modo <s/h/f>[/bold]    -> Simplex | Half-Duplex | Full-Duplex\n"
                "  [bold]sync <a/s/i>[/bold]    -> Asíncrono | Síncrono | Isócrono\n"
                "  [bold]limpio[/bold]          -> resetear fallas a 0\n"
                "  [bold]estado[/bold]          -> ver tabla de estado\n"
                "  [bold]salir[/bold]           -> detener proxy",
                title="Control de Canal Ruidoso (Chami - Bloque B)",
            )
        )
        while not self._stop.is_set():
            try:
                linea = input("proxy> ").strip()
            except (EOFError, KeyboardInterrupt):
                linea = "salir"
            if not linea:
                continue

            partes = linea.split()
            cmd = partes[0].lower()

            with self._lock:
                if cmd == "salir":
                    self._stop.set()
                    break
                elif cmd == "estado":
                    self.mostrar_estado()
                elif cmd == "limpio":
                    self.cfg.bits_error = 0
                    self.cfg.prob_perdida = 0.0
                    self.cfg.retardo_fijo = 0.0
                    self.cfg.jitter_max = 0.0
                    self.cfg.reordenar_prob = 0.0
                    console.print("[green]Canal restablecido a parámetros limpios.[/green]")
                elif cmd in ("b0", "b1", "b3"):
                    self.cfg.bits_error = int(cmd[1:])
                    console.print(f"Ruido configurado a {self.cfg.bits_error} bit(s).")
                elif cmd == "loss" and len(partes) > 1:
                    self.cfg.prob_perdida = max(0.0, min(1.0, float(partes[1])))
                    console.print(f"Probabilidad extra de pérdida: {self.cfg.prob_perdida:.2f}")
                elif cmd == "delay" and len(partes) > 1:
                    self.cfg.retardo_fijo = max(0.0, float(partes[1]))
                    console.print(f"Retardo fijo extra: {self.cfg.retardo_fijo:.3f}s")
                elif cmd == "jitter" and len(partes) > 1:
                    self.cfg.jitter_max = max(0.0, float(partes[1]))
                    console.print(f"Jitter máximo: {self.cfg.jitter_max:.3f}s")
                elif cmd == "reord" and len(partes) > 1:
                    self.cfg.reordenar_prob = max(0.0, min(1.0, float(partes[1])))
                    console.print(f"Probabilidad de reordenar: {self.cfg.reordenar_prob:.2f}")
                elif cmd == "medio" and len(partes) > 1 and partes[1] in MEDIOS:
                    self.cfg.medio = partes[1]
                    console.print(f"Medio: {self.cfg.etiqueta_perfil()}")
                elif cmd == "iface" and len(partes) > 1 and partes[1].upper() in INTERFACES:
                    self.cfg.interfaz = partes[1].upper()
                    console.print(f"Interfaz: {self.cfg.etiqueta_perfil()}")
                elif cmd == "modo" and len(partes) > 1:
                    mapa = {"s": "Simplex", "h": "Half-Duplex", "f": "Full-Duplex"}
                    if partes[1].lower() in mapa:
                        self.cfg.sentido = mapa[partes[1].lower()]
                        console.print(f"Sentido: {self.cfg.etiqueta_perfil()}")
                elif cmd == "sync" and len(partes) > 1:
                    mapa = {"a": "Asíncrono", "s": "Síncrono", "i": "Isócrono"}
                    if partes[1].lower() in mapa:
                        self.cfg.sincronia = mapa[partes[1].lower()]
                        console.print(f"Sincronía: {self.cfg.etiqueta_perfil()}")
                else:
                    console.print("[red]Comando no reconocido.[/red]")

    def iniciar(self) -> None:
        hilo = threading.Thread(target=self.bucle_red, daemon=True)
        hilo.start()
        self.consola_interactiva()
        self.sock.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Proxy de Canal Ruidoso UDP")
    parser.add_argument("--listen-host", default="0.0.0.0")
    parser.add_argument("--listen-port", type=int, default=9000)
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, default=9001)
    args = parser.parse_args()

    proxy = ProxyRuidoso(args.listen_host, args.listen_port, args.target_host, args.target_port)
    proxy.iniciar()


if __name__ == "__main__":
    main()