from dataclasses import dataclass, field
from typing import List, Set
from trama import Trama


@dataclass
class ControlARQ:
    """
    Control de retransmisión estilo Go-Back-N para el emisor.
    Mantiene las tramas enviadas aún no confirmadas (fuera de la ventana confirmada)
    y permite decidir qué retransmitir ante pérdida, timeout o NACK.
    """
    tamano_ventana: int = 2
    max_reintentos: int = 5

    def __post_init__(self) -> None:
        if self.tamano_ventana <= 0:
            raise ValueError("tamano_ventana debe ser mayor que 0")
        self.base: int = 0
        self.siguiente_seq: int = 0
        self.reintentos_por_seq: dict[int, int] = {}
        self.eventos: List[str] = []

    def puede_enviar(self, total_tramas: int) -> bool:
        """Indica si hay espacio en la ventana y quedan tramas por enviar."""
        return (
            self.siguiente_seq < total_tramas
            and (self.siguiente_seq - self.base) < self.tamano_ventana
        )

    def registrar_envio(self, seq: int) -> None:
        """Avanza el puntero de envío y registra el evento."""
        if seq >= self.siguiente_seq:
            self.siguiente_seq = seq + 1
        self.eventos.append(f"ENVIO seq={seq} (ventana [{self.base}..{max(self.base, self.siguiente_seq - 1)}])")

    def recibir_ack(self, ack_seq: int) -> None:
        """
        Procesa un ACK acumulativo: confirma todo hasta ack_seq (inclusive)
        y desliza la ventana.
        """
        if ack_seq >= self.base:
            self.base = ack_seq + 1
            self.eventos.append(f"ACK seq={ack_seq} -> nueva base={self.base}")
        else:
            self.eventos.append(f"ACK duplicado/antiguo seq={ack_seq} (base actual={self.base})")

    def manejar_nack_o_timeout(self, seq_fallida: int, tramas: List[Trama], motivo: str = "NACK") -> List[Trama]:
        """
        En Go-Back-N, si falla la trama `seq_fallida` (o vence su tiempo),
        se retransmite desde `max(self.base, seq_fallida)` hasta `self.siguiente_seq - 1`.
        """
        inicio = max(self.base, seq_fallida)
        fin = max(inicio, self.siguiente_seq - 1)

        a_retransmitir: List[Trama] = []
        for s in range(inicio, fin + 1):
            intentos = self.reintentos_por_seq.get(s, 0) + 1
            self.reintentos_por_seq[s] = intentos
            if intentos > self.max_reintentos:
                self.eventos.append(f"LIMITE REINTENTOS excedido en seq={s}")
                continue
            trama = next((t for t in tramas if t.seq == s), None)
            if trama is not None:
                a_retransmitir.append(trama)

        seqs_lista = [t.seq for t in a_retransmitir]
        self.eventos.append(f"{motivo} en seq={seq_fallida} -> retransmite {seqs_lista}")
        return a_retransmitir


@dataclass
class ReceptorARQ:
    """
    Control en el lado receptor para tramas en orden (Go-Back-N).
    Espera `esperado_seq`; si llega una trama fuera de orden, descarta
    y pide retransmitir desde `esperado_seq`.
    """
    esperado_seq: int = 0
    recibidas_en_orden: List[Trama] = field(default_factory=list)
    seqs_vistas: Set[int] = field(default_factory=set)

    def procesar_trama(self, trama: Trama, error_detectado: bool = False) -> tuple[str, int]:
        """
        Devuelve una tupla (accion, seq_referencia):
          - ("ACK", trama.seq) si es válida y corresponde a `esperado_seq`.
          - ("NACK", self.esperado_seq) si hay error o viene fuera de secuencia.
        """
        if error_detectado:
            return ("NACK", self.esperado_seq)

        if trama.seq == self.esperado_seq:
            if trama.seq not in self.seqs_vistas:
                self.recibidas_en_orden.append(trama)
                self.seqs_vistas.add(trama.seq)
            ack_a_enviar = self.esperado_seq
            self.esperado_seq += 1
            return ("ACK", ack_a_enviar)

        return ("NACK", self.esperado_seq)


if __name__ == "__main__":
    from trama import crear_tramas_de_texto, reconstruir_texto

    tramas = crear_tramas_de_texto("HOLA MUNDO UDP", tamano_bloque=4)
    emisor = ControlARQ(tamano_ventana=2)
    receptor = ReceptorARQ()

    print(f"Total tramas: {len(tramas)}")
    idx = 0
    while receptor.esperado_seq < len(tramas):
        while emisor.puede_enviar(len(tramas)):
            t = tramas[emisor.siguiente_seq]
            emisor.registrar_envio(t.seq)

            # Simular que en el primer intento de seq=1 llega con error
            hay_error = (t.seq == 1 and emisor.reintentos_por_seq.get(1, 0) == 0)
            accion, seq_ref = receptor.procesar_trama(t, error_detectado=hay_error)

            if accion == "ACK":
                emisor.recibir_ack(seq_ref)
            else:
                retrans = emisor.manejar_nack_o_timeout(seq_ref, tramas, motivo="NACK")
                # Simular reenvío inmediato exitoso de las tramas solicitadas
                for rt in retrans:
                    emisor.eventos.append(f"REENVIO seq={rt.seq}")
                    acc2, ref2 = receptor.procesar_trama(rt, error_detectado=False)
                    if acc2 == "ACK":
                        emisor.recibir_ack(ref2)

    print("\n--- Eventos ARQ ---")
    for ev in emisor.eventos:
        print("•", ev)

    print("\nTexto reconstruido:", reconstruir_texto(receptor.recibidas_en_orden))