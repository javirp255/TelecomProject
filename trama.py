import json
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Optional


@dataclass
class Trama:
    seq: int
    tipo: str  # "DATA", "ACK", "NACK", "EOF"
    payload: str = ""
    perfil: str = "guiado / RS-232C / full-duplex / asincrono"
    control: Dict[str, Any] = field(default_factory=dict)

    def a_json(self) -> str:
        """Convierte la trama a texto JSON."""
        return json.dumps(asdict(self), ensure_ascii=False)

    def a_bytes(self) -> bytes:
        """Convierte la trama a bytes lista para mandar por UDP."""
        return self.a_json().encode("utf-8")

    @classmethod
    def desde_json(cls, texto_json: str) -> "Trama":
        """Reconstruye una Trama a partir de un string JSON."""
        data = json.loads(texto_json)
        return cls(
            seq=int(data["seq"]),
            tipo=str(data["tipo"]),
            payload=str(data.get("payload", "")),
            perfil=str(data.get("perfil", "")),
            control=dict(data.get("control", {})),
        )

    @classmethod
    def desde_bytes(cls, raw_bytes: bytes) -> "Trama":
        """Reconstruye una Trama a partir de bytes recibidos por UDP."""
        return cls.desde_json(raw_bytes.decode("utf-8"))


def fragmentar_texto(texto: str, tamano_bloque: int = 8) -> list[str]:
    """Divide un texto en pedazos pequeños para meterlos en tramas."""
    if tamano_bloque <= 0:
        raise ValueError("tamano_bloque debe ser mayor que 0")
    return [texto[i : i + tamano_bloque] for i in range(0, len(texto), tamano_bloque)]


def crear_tramas_de_texto(
    texto: str,
    tamano_bloque: int = 8,
    perfil: str = "guiado / RS-232C / full-duplex / asincrono",
) -> list[Trama]:
    """Genera una lista de tramas DATA numeradas y una trama EOF al final."""
    trozos = fragmentar_texto(texto, tamano_bloque=tamano_bloque)
    tramas = [
        Trama(seq=idx, tipo="DATA", payload=trozo, perfil=perfil)
        for idx, trozo in enumerate(trozos)
    ]
    tramas.append(
        Trama(seq=len(tramas), tipo="EOF", payload="", perfil=perfil)
    )
    return tramas


def reconstruir_texto(tramas: list[Trama]) -> str:
    """Une el payload de las tramas DATA ordenadas por secuencia."""
    tramas_ordenadas = sorted(
        (t for t in tramas if t.tipo == "DATA"),
        key=lambda t: t.seq,
    )
    return "".join(t.payload for t in tramas_ordenadas)


if __name__ == "__main__":
    mensaje = "HOLA MUNDO UDP"
    tramas = crear_tramas_de_texto(mensaje, tamano_bloque=4)

    print(f"Mensaje original: {mensaje}")
    print(f"Total de tramas generadas (incluyendo EOF): {len(tramas)}\n")

    paquetes_enviados = []
    for t in tramas:
        raw = t.a_bytes()
        paquetes_enviados.append(raw)
        print(f"Trama seq={t.seq} tipo={t.tipo} payload={t.payload!r} -> {len(raw)} bytes")

    print("\n--- Simulando recepción y reconstrucción ---")
    tramas_recibidas = [Trama.desde_bytes(raw) for raw in paquetes_enviados]
    texto_final = reconstruir_texto(tramas_recibidas)
    print(f"Texto reconstruido: {texto_final}")