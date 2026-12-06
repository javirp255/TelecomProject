"""
proxy.py - Proxy de Canal Ruidoso UDP (Chami - Bloque B)

Se coloca entre dos nodos (A y B). Todo lo que llega desde A se reenvía a B y
viceversa, aplicando en el camino los efectos del canal:

  * Ruido       -> voltea N bits de la palabra transmitida (código Hamming o payload)
  * Atenuación  -> descarta paquetes con cierta probabilidad
  * Distorsión  -> retardo fijo, jitter y reordenamiento
  * Perfiles    -> medio (guiado / no guiado), sentido (Simplex / Half / Full-Duplex)
                   y sincronía (Asíncrono / Síncrono / Isócrono), que modifican
                   latencia, velocidad, ritmo y pérdida.

Topología por defecto (todo en localhost):
    Nodo A (9002)  <-->  Proxy (9000)  <-->  Nodo B (9001)
"""
import argparse
import json
import random
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from errores import voltear_bit

console = Console()

Direccion = Tuple[str, int]

# Características de cada medio de transmisión:
#   latencia_base (s) -> retardo de propagación
#   perdida_base      -> tasa de pérdida propia del medio
#   velocidad (bit/s) -> define el tiempo de transmisión de cada trama
MEDIOS: Dict[str, Dict[str, Any]] = {
    "par_trenzado": {"guiado": True, "latencia_base": 0.015, "perdida_base": 0.02, "velocidad": 10_000_000},
    "coaxial": {"guiado": True, "latencia_base": 0.010, "perdida_base": 0.01, "velocidad": 10_000_000},
    "fibra_optica": {"guiado": True, "latencia_base": 0.003, "perdida_base": 0.001, "velocidad": 100_000_000},
    "satelite": {"guiado": False, "latencia_base": 0.250, "perdida_base": 0.08, "velocidad": 2_000_000},
    "estacion_terrena": {"guiado": False, "latencia_base": 0.060, "perdida_base": 0.05, "velocidad": 2_000_000},
    "infrarrojo": {"guiado": False, "latencia_base": 0.025, "perdida_base": 0.06, "velocidad": 115_200},
}

SENTIDOS = {"s": "Simplex", "h": "Half-Duplex", "f": "Full-Duplex"}
SINCRONIAS = {"a": "Asíncrono", "s": "Síncrono", "i": "Isócrono"}

TIPOS_CON_DATOS = ("DATA", "EOF")


@dataclass
class ConfigCanal:
    bits_error: int = 0          # 0 = sin ruido, 1 = 1 bit, >=2 = varios bits
    prob_ruido: float = 0.5      # probabilidad de que una trama con datos reciba el ruido
    prob_perdida: float = 0.0    # 0.0 a 1.0 (se suma a la pérdida base del medio)
    retardo_fijo: float = 0.0    # segundos extra
    jitter_max: float = 0.0      # variación aleatoria en segundos
    reordenar_prob: float = 0.0  # probabilidad de retener 1 paquete para invertir el orden
    medio: str = "par_trenzado"
    sentido: str = "Full-Duplex"
    sincronia: str = "Asíncrono"
    activo: bool = True          # False = canal ideal (reenvía sin tocar nada)
    stats: Dict[str, int] = field(
        default_factory=lambda: {
            "recibidos": 0,
            "reenviados": 0,
            "descartados": 0,
            "alterados": 0,
            "reordenados": 0,
            "bloqueados": 0,
        }
    )

    def etiqueta_perfil(self) -> str:
        info = MEDIOS[self.medio]
        tipo_medio = "guiado" if info["guiado"] else "no guiado"
        return f"{tipo_medio} ({self.medio}) / {self.sentido} / {self.sincronia}"


def enviar_datagrama(sock: socket.socket, data: bytes, addr: Direccion) -> None:
    sock.sendto(data, addr)


def recibir_datagrama(sock: socket.socket, bufsize: int = 65535) -> Tuple[bytes, Direccion]:
    return sock.recvfrom(bufsize)


def parsear_direccion(texto: str) -> Direccion:
    """'192.168.50.1:9002' -> ('192.168.50.1', 9002)"""
    host, _, puerto = texto.rpartition(":")
    return (host or "127.0.0.1", int(puerto))


def _voltear_bits_str(bits: str, num_bits: int) -> Tuple[str, list]:
    posiciones = random.sample(range(len(bits)), k=min(num_bits, len(bits)))
    for pos in posiciones:
        bits = voltear_bit(bits, pos)
    return bits, sorted(posiciones)


def corromper_trama(obj: Dict[str, Any], num_bits: int) -> str:
    """
    Aplica ruido a la palabra que realmente viaja por el canal:
      - Si la trama lleva código Hamming (control["hamming"]), se voltean bits ahí.
        Con 1 bit el receptor lo corrige; con 2+ bits el CRC lo detecta.
      - Si no, se voltean bits del payload (bytes ASCII) y el CRC lo detecta.
    Devuelve una descripción del daño para el log.
    """
    control = obj.get("control") or {}
    ham = control.get("hamming")
    if isinstance(ham, str) and ham:
        nuevo, pos = _voltear_bits_str(ham, num_bits)
        control["hamming"] = nuevo
        return f"Hamming bits {[p + 1 for p in pos]}"

    payload = obj.get("payload")
    if isinstance(payload, str) and payload:
        arr = bytearray(payload.encode("latin1", errors="replace"))
        bits = "".join(f"{b:08b}" for b in arr)
        nuevo, pos = _voltear_bits_str(bits, num_bits)
        arr = bytearray(int(nuevo[i : i + 8], 2) for i in range(0, len(nuevo), 8))
        obj["payload"] = arr.decode("latin1")
        return f"payload bits {pos}"

    return "sin datos que alterar"


class ProxyRuidoso:
    def __init__(self, listen: Direccion, nodo_a: Direccion, nodo_b: Direccion, cfg: ConfigCanal) -> None:
        self.listen_addr = listen
        self.nodo_a = nodo_a
        self.nodo_b = nodo_b
        self.cfg = cfg
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(self.listen_addr)
        self.sock.settimeout(0.5)
        self._stop = threading.Event()
        self._lock = threading.Lock()            # protege cfg / stats / buffer
        self._canal_half = threading.Lock()      # en Half-Duplex solo un sentido a la vez
        self._buffer_reorden: Optional[Tuple[bytes, Direccion]] = None
        # Gancho opcional para interfaces externas (web.py)
        self.on_evento: Optional[Callable[[Dict[str, Any]], None]] = None

    def _emitir(self, evento: str, **datos: Any) -> None:
        if self.on_evento is None:
            return
        try:
            self.on_evento({"t": time.time(), "nodo": "Proxy", "evento": evento, **datos})
        except Exception:
            pass

    # ------------------------------------------------------------------ ruteo
    def _ruta(self, src: Direccion) -> Optional[Tuple[str, Direccion]]:
        """Devuelve ('A->B', destino) o ('B->A', destino) según quién envía."""
        if src == self.nodo_a:
            return "A->B", self.nodo_b
        if src == self.nodo_b:
            return "B->A", self.nodo_a
        # Respaldo: coincidir solo por puerto (útil si la IP de origen cambia por NAT/hotspot)
        if src[1] == self.nodo_a[1]:
            return "A->B", self.nodo_b
        if src[1] == self.nodo_b[1]:
            return "B->A", self.nodo_a
        return None

    # ---------------------------------------------------- tiempos del canal
    def _tiempo_transmision(self, num_bytes: int) -> float:
        bits = num_bytes * 8
        if self.cfg.sincronia == "Asíncrono":
            bits = int(bits * 10 / 8)  # bit de arranque + bit de parada por cada byte
        return bits / MEDIOS[self.cfg.medio]["velocidad"]

    def _retardo(self, num_bytes: int) -> float:
        delay = MEDIOS[self.cfg.medio]["latencia_base"] + self.cfg.retardo_fijo
        if self.cfg.sincronia == "Isócrono":
            # Isócrono: intervalos constantes -> sin jitter
            return delay + self._tiempo_transmision(num_bytes)
        if self.cfg.jitter_max > 0:
            delay += random.uniform(0.0, self.cfg.jitter_max)
        return delay + self._tiempo_transmision(num_bytes)

    # ------------------------------------------------------- procesamiento
    def _procesar(self, raw: bytes, src: Direccion) -> None:
        ruta = self._ruta(src)
        if ruta is None:
            console.print(f"[red][PROXY][/red] Origen desconocido {src}, se ignora")
            return
        sentido, destino = ruta

        try:
            obj = json.loads(raw.decode("utf-8"))
            tipo = obj.get("tipo", "?")
            seq = obj.get("seq", "?")
        except Exception:
            obj, tipo, seq = None, "?", "?"
        etiqueta = f"{sentido} {tipo}({seq})"
        evt = {"sentido": sentido, "tipo": tipo, "seq": seq, "bytes": len(raw)}

        with self._lock:
            self.cfg.stats["recibidos"] += 1
            cfg = self.cfg

            if not cfg.activo:
                enviar_datagrama(self.sock, raw, destino)
                cfg.stats["reenviados"] += 1
                return

            # Simplex: solo existe el sentido A->B; todo lo de vuelta se pierde.
            if cfg.sentido == "Simplex" and sentido == "B->A":
                cfg.stats["bloqueados"] += 1
                console.print(f"[magenta][SIMPLEX][/magenta] {etiqueta} bloqueado: no hay canal de retorno")
                self._emitir("BLOQUEO", detalle="Simplex: no hay canal de retorno", **evt)
                return

            # Atenuación / pérdida
            prob = min(1.0, cfg.prob_perdida + MEDIOS[cfg.medio]["perdida_base"] * 0.25)
            if random.random() < prob:
                cfg.stats["descartados"] += 1
                console.print(f"[red][PÉRDIDA][/red] {etiqueta} descartado (p={prob:.2f})")
                self._emitir("PERDIDA", detalle=f"descartado (p={prob:.2f})", **evt)
                return

            # Ruido: solo a tramas con datos (los ACK/NACK se pueden perder, no corromper)
            lleva_datos = obj is not None and bool((obj.get("control") or {}).get("hamming") or obj.get("payload"))
            if (lleva_datos and tipo in TIPOS_CON_DATOS and cfg.bits_error > 0
                    and random.random() < cfg.prob_ruido):
                detalle = corromper_trama(obj, cfg.bits_error)
                cfg.stats["alterados"] += 1
                console.print(f"[yellow][RUIDO][/yellow] {etiqueta}: {cfg.bits_error} bit(s) -> {detalle}")
                self._emitir("RUIDO", bits=cfg.bits_error, detalle=f"{cfg.bits_error} bit(s) -> {detalle}", **evt)

            if obj is not None and tipo in TIPOS_CON_DATOS:
                obj["perfil"] = cfg.etiqueta_perfil()
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")

            delay = self._retardo(len(raw))

            # Distorsión: reordenamiento (retiene un paquete y lo suelta después del siguiente)
            soltar_retenido: Optional[Tuple[bytes, Direccion]] = None
            if self._buffer_reorden is not None:
                soltar_retenido = self._buffer_reorden
                self._buffer_reorden = None
            elif cfg.reordenar_prob > 0 and random.random() < cfg.reordenar_prob:
                self._buffer_reorden = (raw, destino)
                cfg.stats["reordenados"] += 1
                console.print(f"[cyan][REORDEN][/cyan] {etiqueta} retenido, saldrá después del siguiente")
                self._emitir("REORDEN", detalle="retenido, saldrá después del siguiente", **evt)
                return
            half = cfg.sentido == "Half-Duplex"

        # Fuera del lock principal: esperar el retardo sin bloquear a otros paquetes
        if half:
            with self._canal_half:  # el canal se ocupa: el otro sentido debe esperar
                time.sleep(delay)
                enviar_datagrama(self.sock, raw, destino)
        else:
            time.sleep(delay)
            enviar_datagrama(self.sock, raw, destino)
        enviados = 1
        if soltar_retenido is not None:
            enviar_datagrama(self.sock, soltar_retenido[0], soltar_retenido[1])
            enviados += 1
        with self._lock:
            self.cfg.stats["reenviados"] += enviados

    def bucle_red(self) -> None:
        while not self._stop.is_set():
            try:
                raw, src = recibir_datagrama(self.sock)
            except socket.timeout:
                # Si quedó un paquete retenido y no llega nada más, se libera
                with self._lock:
                    retenido, self._buffer_reorden = self._buffer_reorden, None
                if retenido is not None:
                    enviar_datagrama(self.sock, retenido[0], retenido[1])
                continue
            except ConnectionResetError:
                # Windows: ICMP "puerto inalcanzable" de un envío anterior; se ignora
                continue
            except OSError:
                break
            threading.Thread(target=self._procesar, args=(raw, src), daemon=True).start()

    # ------------------------------------------------------------- consola
    def mostrar_estado(self) -> None:
        c = self.cfg
        medio = MEDIOS[c.medio]
        tabla = Table(title="Estado del Canal", header_style="bold magenta")
        tabla.add_column("Parámetro")
        tabla.add_column("Valor")
        tabla.add_row("Escucha", f"{self.listen_addr[0]}:{self.listen_addr[1]}")
        tabla.add_row("Nodo A <-> Nodo B", f"{self.nodo_a[0]}:{self.nodo_a[1]}  <->  {self.nodo_b[0]}:{self.nodo_b[1]}")
        tabla.add_row("Canal", "[green]RUIDOSO[/green]" if c.activo else "[cyan]IDEAL (bypass)[/cyan]")
        tabla.add_row("Perfil", c.etiqueta_perfil())
        tabla.add_row(
            "Medio",
            f"latencia {medio['latencia_base'] * 1000:.0f} ms / pérdida base {medio['perdida_base'] * 25:.1f}% "
            f"/ {medio['velocidad']:,} bit/s",
        )
        tabla.add_row("Ruido", f"{c.bits_error} bit(s) en el {c.prob_ruido:.0%} de las tramas")
        tabla.add_row("Pérdida extra", f"{c.prob_perdida:.2f}")
        tabla.add_row("Retardo / Jitter", f"{c.retardo_fijo:.3f} s / {c.jitter_max:.3f} s")
        tabla.add_row("Prob. reordenar", f"{c.reordenar_prob:.2f}")
        tabla.add_row("Estadísticas", "  ".join(f"{k}={v}" for k, v in c.stats.items()))
        console.print(tabla)

    def _ayuda(self) -> None:
        console.print(
            Panel(
                "[bold]b<N>[/bold]             ruido de N bits por trama (b0, b1, b2, b3...)\n"
                "[bold]pruido <0..1>[/bold]    fracción de tramas con ruido      (pruido 1)\n"
                "[bold]loss <0..1>[/bold]      probabilidad extra de pérdida     (loss 0.3)\n"
                "[bold]delay <seg>[/bold]      retardo fijo extra                (delay 0.2)\n"
                "[bold]jitter <seg>[/bold]     jitter máximo                     (jitter 0.05)\n"
                "[bold]reord <0..1>[/bold]     probabilidad de reordenar         (reord 0.3)\n"
                f"[bold]medio <nombre>[/bold]    {' | '.join(MEDIOS)}\n"
                "[bold]modo <s|h|f>[/bold]     Simplex | Half-Duplex | Full-Duplex\n"
                "[bold]sync <a|s|i>[/bold]     Asíncrono | Síncrono | Isócrono\n"
                "[bold]on / off[/bold]         canal ruidoso / canal ideal (bypass)\n"
                "[bold]limpio[/bold]           quitar ruido, pérdida, retardo y reorden\n"
                "[bold]estado[/bold]  [bold]ayuda[/bold]  [bold]salir[/bold]",
                title="Control del Canal Ruidoso (Bloque B)",
            )
        )

    def _comando(self, linea: str) -> None:
        partes = linea.split()
        cmd = partes[0].lower()
        arg = partes[1] if len(partes) > 1 else ""
        c = self.cfg
        with self._lock:
            if cmd == "estado":
                pass
            elif cmd == "ayuda":
                self._ayuda()
                return
            elif cmd in ("on", "off"):
                c.activo = cmd == "on"
            elif cmd == "limpio":
                c.bits_error, c.prob_perdida, c.retardo_fijo, c.jitter_max, c.reordenar_prob = 0, 0.0, 0.0, 0.0, 0.0
            elif len(cmd) > 1 and cmd[0] == "b" and cmd[1:].isdigit():
                c.bits_error = int(cmd[1:])
            elif cmd == "pruido" and arg:
                c.prob_ruido = max(0.0, min(1.0, float(arg)))
            elif cmd == "loss" and arg:
                c.prob_perdida = max(0.0, min(1.0, float(arg)))
            elif cmd == "delay" and arg:
                c.retardo_fijo = max(0.0, float(arg))
            elif cmd == "jitter" and arg:
                c.jitter_max = max(0.0, float(arg))
            elif cmd == "reord" and arg:
                c.reordenar_prob = max(0.0, min(1.0, float(arg)))
            elif cmd == "medio" and arg.lower() in MEDIOS:
                c.medio = arg.lower()
            elif cmd == "modo" and arg.lower() in SENTIDOS:
                c.sentido = SENTIDOS[arg.lower()]
            elif cmd == "sync" and arg.lower() in SINCRONIAS:
                c.sincronia = SINCRONIAS[arg.lower()]
            else:
                console.print("[red]Comando no reconocido. Escribe 'ayuda'.[/red]")
                return
        self.mostrar_estado()

    def consola_interactiva(self) -> None:
        self._ayuda()
        self.mostrar_estado()
        while not self._stop.is_set():
            try:
                linea = input("proxy> ").strip()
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
        threading.Thread(target=self.bucle_red, daemon=True).start()
        self.consola_interactiva()
        self.sock.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Proxy de Canal Ruidoso UDP (Bloque B)")
    parser.add_argument("--listen", default="0.0.0.0:9000", help="IP:puerto donde escucha el proxy")
    parser.add_argument("--nodo-a", default="127.0.0.1:9002", help="IP:puerto del nodo A")
    parser.add_argument("--nodo-b", default="127.0.0.1:9001", help="IP:puerto del nodo B")
    parser.add_argument("--ruido", type=int, default=0, help="bits alterados por trama")
    parser.add_argument("--prob-ruido", type=float, default=0.5, help="fracción de tramas con ruido")
    parser.add_argument("--perdida", type=float, default=0.0)
    parser.add_argument("--retardo", type=float, default=0.0)
    parser.add_argument("--jitter", type=float, default=0.0)
    parser.add_argument("--reordenar", type=float, default=0.0)
    parser.add_argument("--medio", choices=list(MEDIOS), default="par_trenzado")
    parser.add_argument("--sentido", choices=list(SENTIDOS.values()), default="Full-Duplex")
    parser.add_argument("--sincronia", choices=list(SINCRONIAS.values()), default="Asíncrono")
    args = parser.parse_args()

    cfg = ConfigCanal(
        bits_error=args.ruido,
        prob_ruido=args.prob_ruido,
        prob_perdida=args.perdida,
        retardo_fijo=args.retardo,
        jitter_max=args.jitter,
        reordenar_prob=args.reordenar,
        medio=args.medio,
        sentido=args.sentido,
        sincronia=args.sincronia,
    )
    proxy = ProxyRuidoso(
        parsear_direccion(args.listen),
        parsear_direccion(args.nodo_a),
        parsear_direccion(args.nodo_b),
        cfg,
    )
    proxy.iniciar()


if __name__ == "__main__":
    main()
