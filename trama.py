import base64
import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List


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


def fragmentar_texto(texto: str, tamano_bloque: int = 8) -> List[str]:
    """Divide un texto o cadena Base64 en bloques de tamaño fijo."""
    if tamano_bloque <= 0:
        raise ValueError("tamano_bloque debe ser mayor que 0")
    return [texto[i : i + tamano_bloque] for i in range(0, len(texto), tamano_bloque)]


def crear_tramas_de_texto(
    texto: str,
    tamano_bloque: int = 8,
    perfil: str = "guiado / RS-232C / full-duplex / asincrono",
) -> List[Trama]:
    """Genera una lista de tramas DATA numeradas y una trama EOF al final."""
    trozos = fragmentar_texto(texto, tamano_bloque=tamano_bloque)
    tramas = [
        Trama(
            seq=idx,
            tipo="DATA",
            payload=trozo,
            perfil=perfil,
            control={"modo": "texto"},
        )
        for idx, trozo in enumerate(trozos)
    ]
    tramas.append(
        Trama(
            seq=len(tramas),
            tipo="EOF",
            payload="",
            perfil=perfil,
            control={"modo": "texto", "total_data": len(trozos)},
        )
    )
    return tramas


def reconstruir_texto(tramas: List[Trama]) -> str:
    """Une el payload de las tramas DATA ordenadas por secuencia."""
    tramas_ordenadas = sorted(
        (t for t in tramas if t.tipo == "DATA"),
        key=lambda t: t.seq,
    )
    return "".join(t.payload for t in tramas_ordenadas)


def crear_tramas_de_archivo(
    ruta_archivo: str | Path,
    tamano_bloque: int = 512,
    perfil: str = "guiado / RS-232C / full-duplex / asincrono",
) -> List[Trama]:
    """Lee un archivo (como una imagen), lo codifica en Base64 y genera tramas DATA + EOF."""
    path = Path(ruta_archivo)
    if not path.is_file():
        raise FileNotFoundError(f"No se encontró el archivo: {path}")

    contenido_bytes = path.read_bytes()
    b64_texto = base64.b64encode(contenido_bytes).decode("ascii")
    trozos = fragmentar_texto(b64_texto, tamano_bloque=tamano_bloque)

    tramas = [
        Trama(
            seq=idx,
            tipo="DATA",
            payload=trozo,
            perfil=perfil,
            control={"modo": "archivo", "archivo": path.name},
        )
        for idx, trozo in enumerate(trozos)
    ]
    tramas.append(
        Trama(
            seq=len(tramas),
            tipo="EOF",
            payload="",
            perfil=perfil,
            control={
                "modo": "archivo",
                "archivo": path.name,
                "total_data": len(trozos),
                "bytes_originales": len(contenido_bytes),
            },
        )
    )
    return tramas


def reconstruir_archivo(tramas: List[Trama], ruta_salida: str | Path) -> Path:
    """Reconstruye un archivo binario desde tramas DATA con payload en Base64."""
    tramas_data = sorted(
        (t for t in tramas if t.tipo == "DATA"),
        key=lambda t: t.seq,
    )
    b64_completo = "".join(t.payload for t in tramas_data)
    datos_binarios = base64.b64decode(b64_completo.encode("ascii"))

    salida = Path(ruta_salida)
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_bytes(datos_binarios)
    return salida


if __name__ == "__main__":
    mensaje = "HOLA MUNDO UDP"
    tramas = crear_tramas_de_texto(mensaje, tamano_bloque=4)

    print(f"Mensaje original: {mensaje}")
    print(f"Total de tramas generadas (incluyendo EOF): {len(tramas)}\n")

    paquetes_enviados = [t.a_bytes() for t in tramas]
    for t, raw in zip(tramas, paquetes_enviados):
        print(f"Trama seq={t.seq} tipo={t.tipo} payload={t.payload!r} -> {len(raw)} bytes")

    tramas_recibidas = [Trama.desde_bytes(raw) for raw in paquetes_enviados]
    print(f"\nTexto reconstruido: {reconstruir_texto(tramas_recibidas)}")

    # Prueba con imagen si existe en muestras/prueba.png
    imagen_prueba = Path("muestras/prueba.png")
    if imagen_prueba.is_file():
        tramas_img = crear_tramas_de_archivo(imagen_prueba, tamano_bloque=512)
        recibidas_img = [Trama.desde_bytes(t.a_bytes()) for t in tramas_img]
        salida_img = reconstruir_archivo(recibidas_img, "muestras/recibida_prueba.png")
        print(f"\nImagen reconstruida en: {salida_img} ({salida_img.stat().st_size} bytes)")
    else:
        print("\nTip: pon una imagen en muestras/prueba.png para probar el envío por tramas.")