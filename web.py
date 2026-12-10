import argparse
import json
import mimetypes
import queue
import socket
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

import errores as E
import nodo as N
import proxy as P

RAIZ = Path(__file__).resolve().parent
CARPETA_WEB = RAIZ / "web"
CARPETAS = {
    "muestras": RAIZ / "muestras",
    "subidas": RAIZ / "subidas",
    "recibidos": RAIZ / "recibidos",
}
N.CARPETA_RECIBIDOS = CARPETAS["recibidos"]  # los nodos guardan aquí lo que reciben
MAX_SUBIDA = 2 * 1024 * 1024
PUERTO_ORIGINAL = 9100  # canal TCP aparte (sin ruido) por el que el emisor entrega el original al receptor, solo para comparar


def config_canal_demo() -> P.ConfigCanal:   
    # El medio (par trenzado) no se muestra en la web, pero sigue siendo parte del proceso
    return P.ConfigCanal(medio="par_trenzado", prob_ruido=0.5)


def timeout_auto(cfg: P.ConfigCanal) -> float:
    ida = P.MEDIOS[cfg.medio]["latencia_base"] + cfg.retardo_fijo + cfg.jitter_max
    return round(max(1.0, 2 * ida + 0.6), 1)


# ================================================================ eventos
class BusEventos:

    def __init__(self, historial: int = 600) -> None:
        self._subs: List["queue.Queue[Dict[str, Any]]"] = []
        self._historial: deque = deque(maxlen=historial)
        self._lock = threading.Lock()

    def publicar(self, evento: Dict[str, Any]) -> None:
        with self._lock:
            self._historial.append(evento)
            for q in self._subs:
                try:
                    q.put_nowait(evento)
                except queue.Full:
                    pass

    def suscribir(self) -> "tuple[queue.Queue, list]":
        q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=5000)
        with self._lock:
            self._subs.append(q)
            return q, list(self._historial)

    def desuscribir(self, q: "queue.Queue") -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)


# ================================================================ sistema
class Sistema:

    def __init__(self, args: argparse.Namespace) -> None:
        self.bus = BusEventos()
        self.modo = "local" if args.rol is None else "red"
        self.nodos: Dict[str, N.NodoUDP] = {}
        self.proxy: Optional[P.ProxyRuidoso] = None
        self.proxy_remoto = ""
        self._ocupados: set = set()
        self._lock_ocupados = threading.Lock()
        self.originales: Dict[str, Dict[str, Any]] = {}  # id_tx -> original (texto o imagen) para comparar al llegar
        self._por_enviar: Dict[str, Dict[str, Any]] = {}  # nodo -> original que está a punto de enviar
        self._puerto_original = args.orig_port

        if self.modo == "local":
            self.proxy = P.ProxyRuidoso(
                ("127.0.0.1", 9000), ("127.0.0.1", 9002), ("127.0.0.1", 9001), config_canal_demo()
            )
            self.nodos["Nodo-A"] = N.NodoUDP("Nodo-A", ("127.0.0.1", 9002), ("127.0.0.1", 9000))
            self.nodos["Nodo-B"] = N.NodoUDP("Nodo-B", ("127.0.0.1", 9001), ("127.0.0.1", 9000))
        else:
            rol = N.ROLES[args.rol]
            nodo = N.NodoUDP(rol["nombre"], ("0.0.0.0", rol["bind_port"]), (args.peer_host, args.peer_port))
            self.nodos[nodo.nombre] = nodo
            if args.proxy:
                self.proxy = P.ProxyRuidoso(
                    P.parsear_direccion(args.listen),
                    P.parsear_direccion(args.nodo_a),
                    P.parsear_direccion(args.nodo_b),
                    config_canal_demo(),
                )
            else:
                self.proxy_remoto = f"{args.peer_host}:{args.peer_port}"

        try:
            detectores, hamming = N.parsear_proteccion(args.proteccion)
        except ValueError as exc:
            raise SystemExit(str(exc))
        for n in self.nodos.values():
            n.detectores, n.usar_hamming = detectores, hamming  # por defecto: sin protección
            n.timeout_seg = args.timeout
            n.on_evento = self._evento_nodo
            n.abrir_imagenes = False  # la imagen se muestra en la web
            threading.Thread(target=n.bucle_recepcion, daemon=True).start()
        if self.modo == "red":
            threading.Thread(target=self._escuchar_originales, daemon=True).start()
        if self.proxy is not None:
            self.proxy.on_evento = self.bus.publicar
            threading.Thread(target=self.proxy.bucle_red, daemon=True).start()

    # ----------------------------------------------- original para comparar
    def _evento_nodo(self, evento: Dict[str, Any]) -> None:
        self.bus.publicar(evento)
        if evento.get("evento") == "TX_INICIO" and evento.get("id_tx"):
            original = self._por_enviar.pop(evento.get("nodo"), None)
            if original is not None:
                self._guardar_original(evento["id_tx"], original)
                if self.modo == "red":
                    threading.Thread(target=self._enviar_original, args=(evento["nodo"], evento["id_tx"], original), daemon=True).start()

    def _guardar_original(self, id_tx: str, original: Dict[str, Any]) -> None:
        self.originales[id_tx] = original
        while len(self.originales) > 20:  # no crece sin límite
            self.originales.pop(next(iter(self.originales)))

    def _equipo_contrario(self, nombre: str) -> str:
        if self.proxy is not None:  # el otro nodo es el que el proxy tiene registrado para el rol contrario
            return (self.proxy.nodo_b if nombre == "Nodo-A" else self.proxy.nodo_a)[0]
        return next(iter(self.nodos.values())).peer_addr[0]  # sin proxy local: el otro equipo es donde corre el proxy

    def _enviar_original(self, nombre: str, id_tx: str, original: Dict[str, Any]) -> None:
        cuerpo = original.get("datos", b"")
        cabecera = {"id": id_tx, "tipo": original["tipo"], "texto": original.get("texto"),
                    "nombre": original.get("nombre"), "n": len(cuerpo)}
        try:
            with socket.create_connection((self._equipo_contrario(nombre), self._puerto_original), timeout=3) as c:
                c.sendall(json.dumps(cabecera).encode("utf-8") + b"\n" + cuerpo)
        except OSError:
            pass  # sin esto la web del receptor solo muestra lo recibido (no afecta al envío)

    def _escuchar_originales(self) -> None:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", self._puerto_original))
            srv.listen(4)
        except OSError:
            return
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=self._recibir_original, args=(conn,), daemon=True).start()

    def _recibir_original(self, conn: socket.socket) -> None:
        try:
            with conn, conn.makefile("rb") as f:
                conn.settimeout(5)
                cab = json.loads(f.readline(65536))
                n = int(cab.get("n") or 0)
                if n > MAX_SUBIDA:
                    return
                datos = f.read(n) if n else b""
                if cab["tipo"] == "texto":
                    orig = {"tipo": "texto", "texto": str(cab.get("texto") or "")}
                else:
                    orig = {"tipo": "imagen", "nombre": Path(str(cab.get("nombre") or "imagen.bmp")).name, "datos": datos}
                self._guardar_original(str(cab["id"]), orig)
        except (OSError, ValueError, KeyError):
            pass

    # ------------------------------------------------------------- estado
    def estado(self) -> Dict[str, Any]:
        nodos = []
        for n in self.nodos.values():
            nodos.append({
                "nombre": n.nombre,
                "escucha": f"{n.bind_addr[0]}:{n.bind_addr[1]}",
                "destino": f"{n.peer_addr[0]}:{n.peer_addr[1]}",
                "ventana": n.ventana,
                "timeout": n.timeout_seg,
                "reintentos": n.max_reintentos,
                "detectores": list(n.detectores),
                "hamming": n.usar_hamming,
                "ocupado": n.nombre in self._ocupados,
            })
        proxy = None
        if self.proxy is not None:
            c = self.proxy.cfg
            with self.proxy._lock:
                proxy = {
                    "escucha": f"{self.proxy.listen_addr[0]}:{self.proxy.listen_addr[1]}",
                    "nodo_a": f"{self.proxy.nodo_a[0]}:{self.proxy.nodo_a[1]}",
                    "nodo_b": f"{self.proxy.nodo_b[0]}:{self.proxy.nodo_b[1]}",
                    "perfil": c.etiqueta_perfil(),
                    "cfg": {
                        "activo": c.activo, "bits_error": c.bits_error, "prob_ruido": c.prob_ruido,
                        "prob_perdida": c.prob_perdida, "retardo_fijo": c.retardo_fijo,
                        "jitter_max": c.jitter_max, "reordenar_prob": c.reordenar_prob,
                        "medio": c.medio, "sentido": c.sentido,
                        "sincronia": c.sincronia,
                    },
                    "stats": dict(c.stats),
                }
        muestras = sorted(
            p.name for p in CARPETAS["muestras"].glob("*")
            if p.is_file() and p.stat().st_size > 0 and p.suffix.lower() in N.EXT_IMAGEN
        ) if CARPETAS["muestras"].is_dir() else []
        return {
            "modo": self.modo,
            "nodos": nodos,
            "proxy": proxy,
            "proxy_remoto": self.proxy_remoto,
            "detectores_disponibles": list(N.DETECTORES),
            "detectores_conocidos": list(N.CLAVES_DETECCION),
            "opciones": {
                "medios": {k: {"guiado": v["guiado"], "latencia_ms": v["latencia_base"] * 1000}
                           for k, v in P.MEDIOS.items()},
                "sentidos": list(P.SENTIDOS.values()),
                "sincronias": list(P.SINCRONIAS.values()),
            },
            "muestras": muestras,
        }

    # -------------------------------------------------------- configuración
    def actualizar_canal(self, d: Dict[str, Any]) -> None:
        if self.proxy is None:
            raise ValueError("El proxy no corre en este equipo")
        c = self.proxy.cfg
        prob = lambda v: max(0.0, min(1.0, float(v)))
        with self.proxy._lock:
            if "activo" in d:
                c.activo = bool(d["activo"])
            if "bits_error" in d:
                c.bits_error = max(0, min(16, int(d["bits_error"])))
            if "prob_ruido" in d:
                c.prob_ruido = prob(d["prob_ruido"])
            if "prob_perdida" in d:
                c.prob_perdida = prob(d["prob_perdida"])
            if "reordenar_prob" in d:
                c.reordenar_prob = prob(d["reordenar_prob"])
            if "retardo_fijo" in d:
                c.retardo_fijo = max(0.0, min(5.0, float(d["retardo_fijo"])))
            if "jitter_max" in d:
                c.jitter_max = max(0.0, min(5.0, float(d["jitter_max"])))
            if d.get("medio") in P.MEDIOS:
                c.medio = d["medio"]
            if d.get("sentido") in P.SENTIDOS.values():
                c.sentido = d["sentido"]
            if d.get("sincronia") in P.SINCRONIAS.values():
                c.sincronia = d["sincronia"]
            if d.get("reiniciar_stats"):  # botón "Limpiar contadores": todo vuelve a 0
                for k in c.stats:
                    c.stats[k] = 0
            timeout = timeout_auto(c)
        for n in self.nodos.values():  # ARQ automático: el timeout acompaña a la latencia del canal
            n.timeout_seg = timeout

    def actualizar_errores(self, d: Dict[str, Any]) -> None:
        for n in self.nodos.values():
            if "detectores" in d:  # lista vacía = sin detección
                n.detectores = [x for x in d["detectores"] if x in N.DETECTORES]
            if "hamming" in d:
                n.usar_hamming = bool(d["hamming"])
            if "ventana" in d:
                n.ventana = max(1, min(16, int(d["ventana"])))
            if "timeout" in d:
                n.timeout_seg = max(0.1, min(10.0, float(d["timeout"])))
            if "reintentos" in d:
                n.max_reintentos = max(1, min(50, int(d["reintentos"])))

    def cambiar_destino(self, d: Dict[str, Any]) -> None:
        n = self._nodo(d.get("desde"))
        n.peer_addr = (str(d["host"]).strip(), int(d.get("puerto") or n.peer_addr[1]))

    # --------------------------------------------------------------- envío
    def _nodo(self, nombre: Optional[str]) -> N.NodoUDP:
        if nombre in self.nodos:
            return self.nodos[nombre]
        if len(self.nodos) == 1:
            return next(iter(self.nodos.values()))
        raise ValueError(f"Nodo desconocido: {nombre}")

    def _lanzar(self, nodo: N.NodoUDP, funcion, *args) -> None:
        # Se marca ocupado aquí (no en el hilo) para que dos clics seguidos no lancen dos envíos
        with self._lock_ocupados:
            if nodo.nombre in self._ocupados:
                raise RuntimeError(f"{nodo.nombre} ya está transmitiendo; espera a que termine")
            self._ocupados.add(nodo.nombre)

        def tarea() -> None:
            try:
                funcion(*args)
            except Exception as exc:
                self.bus.publicar({"t": time.time(), "nodo": nodo.nombre,
                                   "evento": "RX_ERROR", "detalle": f"error al enviar: {exc}"})
            finally:
                with self._lock_ocupados:
                    self._ocupados.discard(nodo.nombre)

        threading.Thread(target=tarea, daemon=True).start()

    def enviar_texto(self, d: Dict[str, Any]) -> None:
        texto = str(d.get("texto", "")).strip()
        if not texto:
            raise ValueError("El mensaje está vacío")
        nodo = self._nodo(d.get("desde"))
        self._por_enviar[nodo.nombre] = {"tipo": "texto", "texto": texto}
        self._lanzar(nodo, nodo.enviar_texto, texto)

    def enviar_muestra(self, d: Dict[str, Any]) -> None:
        ruta = CARPETAS["muestras"] / Path(str(d.get("nombre", ""))).name
        if not ruta.is_file() or ruta.stat().st_size == 0:
            raise ValueError(f"La muestra no existe o está vacía: {ruta.name}")
        nodo = self._nodo(d.get("desde"))
        self._por_enviar[nodo.nombre] = {"tipo": "imagen", "nombre": ruta.name, "datos": ruta.read_bytes()}
        self._lanzar(nodo, nodo.enviar_archivo, ruta)

    def enviar_subida(self, nombre: str, contenido: bytes, desde: Optional[str]) -> str:
        if not contenido:
            raise ValueError("Archivo vacío")
        nombre = Path(nombre).name or "imagen.png"
        CARPETAS["subidas"].mkdir(exist_ok=True)
        ruta = CARPETAS["subidas"] / nombre
        ruta.write_bytes(contenido)
        nodo = self._nodo(desde)
        self._por_enviar[nodo.nombre] = {"tipo": "imagen", "nombre": nombre, "datos": contenido}
        self._lanzar(nodo, nodo.enviar_archivo, ruta)
        return nombre


# ================================================================== HTTP
def demo_vrc(d: Dict[str, Any]) -> Dict[str, Any]:
    """
    Demostración didáctica de VRC (paridad por byte) con el código real de errores.py.
    Entrada: texto y la lista de bits volteados (índice sobre la secuencia transmitida,
    9 bits por byte: 8 de datos + 1 de paridad). Devuelve lo que ve el emisor y el receptor.
    """
    texto = str(d.get("texto", ""))
    if not texto or len(E.texto_a_bits(texto)) > 8 * 16:
        raise ValueError("Escribe entre 1 y 16 caracteres (solo ASCII)")
    bits = E.texto_a_bits(texto)
    paridad = E.calcular_vrc(bits)            # un bit por byte
    n = len(paridad)
    # Secuencia transmitida: byte0 (8 datos + paridad), byte1, ...
    enviado = "".join(bits[8 * i:8 * i + 8] + paridad[i] for i in range(n))
    volteados = sorted({int(i) for i in d.get("volteados", []) if 0 <= int(i) < len(enviado)})
    recibido = enviado
    for i in volteados:
        recibido = E.voltear_bit(recibido, i)
    bytes_rx = []
    datos_rx = ""
    paridad_rx = ""
    for i in range(n):
        bloque = recibido[9 * i:9 * i + 9]
        datos_rx += bloque[:8]
        paridad_rx += bloque[8]
    esperada = E.calcular_vrc(datos_rx)       # lo que el receptor calcula de nuevo
    for i in range(n):
        bloque = recibido[9 * i:9 * i + 9]
        bytes_rx.append({
            "datos": bloque[:8], "paridad_recibida": bloque[8],
            "paridad_calculada": esperada[i], "ok": bloque[8] == esperada[i],
            "unos": bloque[:8].count("1"),
        })
    detectado = not E.verificar_vrc(datos_rx, paridad_rx)
    try:
        texto_rx = E.bits_a_texto(datos_rx)
    except Exception:
        texto_rx = "(bytes no válidos)"
    return {
        "enviado": [{"datos": bits[8 * i:8 * i + 8], "paridad": paridad[i], "char": texto[i] if i < len(texto) else "?"}
                    for i in range(n)],
        "recibido": bytes_rx, "volteados": volteados,
        "texto_original": texto, "texto_recibido": texto_rx,
        "detectado": detectado, "hay_error": recibido != enviado,
    }



def demo_crc(d: Dict[str, Any]) -> Dict[str, Any]:
    """
    Demostración de CRC (división módulo 2) con calcular_crc/verificar_crc de errores.py.
    Secuencia transmitida: los bits de datos y al final el CRC de 4 bits (generador 10011).
    Índice de celda = 8*fila + columna (el CRC es la última fila).
    """
    texto = str(d.get("texto", ""))
    if not texto or len(E.texto_a_bits(texto)) > 8 * 8:
        raise ValueError("Escribe entre 1 y 8 caracteres (solo ASCII)")
    generador = "10011"
    bits = E.texto_a_bits(texto)
    crc = E.calcular_crc(bits, generador)
    n = len(bits) // 8
    enviado = bits + crc
    volteados = sorted({int(i) for i in d.get("volteados", []) if 0 <= int(i) < len(enviado)})
    recibido = enviado
    for i in volteados:
        recibido = E.voltear_bit(recibido, i)
    datos_rx, crc_rx = recibido[:8 * n], recibido[8 * n:]
    try:
        texto_rx = E.bits_a_texto(datos_rx)
    except Exception:
        texto_rx = "(bytes no válidos)"
    return {"generador": generador, "bits_datos": bits, "crc_enviado": crc,
            "filas": [{"datos": datos_rx[8 * i:8 * i + 8], "char": texto[i] if i < len(texto) else "?"} for i in range(n)],
            "crc_recibido": crc_rx, "crc_calculado": E.calcular_crc(datos_rx, generador),
            "volteados": volteados, "detectado": not E.verificar_crc(datos_rx, crc_rx, generador),
            "hay_error": recibido != enviado,
            "texto_original": texto, "texto_recibido": texto_rx}


def demo_lrc(d: Dict[str, Any]) -> Dict[str, Any]:
    """
    Demostración de LRC solo (paridad por columna), con calcular_lrc de errores.py.
    Secuencia transmitida: n bytes de 8 bits y al final la fila LRC de 8 bits.
    Índice de celda = 8*fila + columna (la fila LRC es la última).
    """
    texto = str(d.get("texto", ""))
    if not texto or len(E.texto_a_bits(texto)) > 8 * 8:
        raise ValueError("Escribe entre 1 y 8 caracteres (solo ASCII)")
    bits = E.texto_a_bits(texto)
    lrc = E.calcular_lrc(bits)
    n = len(bits) // 8
    enviado = bits + lrc
    volteados = sorted({int(i) for i in d.get("volteados", []) if 0 <= int(i) < len(enviado)})
    recibido = enviado
    for i in volteados:
        recibido = E.voltear_bit(recibido, i)
    datos_rx, lrc_rx = recibido[:8 * n], recibido[8 * n:]
    lrc_calc = E.calcular_lrc(datos_rx)
    filas = [{"datos": datos_rx[8 * i:8 * i + 8], "char": texto[i] if i < len(texto) else "?"} for i in range(n)]
    columnas = [{"unos": sum(1 for i in range(n) if datos_rx[8 * i + k] == "1"),
                 "lrc": lrc_rx[k], "lrc_calc": lrc_calc[k], "ok": lrc_rx[k] == lrc_calc[k]} for k in range(8)]
    try:
        texto_rx = E.bits_a_texto(datos_rx)
    except Exception:
        texto_rx = "(bytes no válidos)"
    return {"filas": filas, "columnas": columnas, "volteados": volteados,
            "detectado": not E.verificar_lrc(datos_rx, lrc_rx),
            "hay_error": recibido != enviado, "datos_dañados": datos_rx != bits,
            "texto_original": texto, "texto_recibido": texto_rx}



def demo_hamming(d: Dict[str, Any]) -> Dict[str, Any]:
    """
    Demostración de Hamming con un carácter (8 bits de datos -> palabra de 12 bits)
    usando codificar/decodificar_hamming de errores.py. Posiciones en base 1.
    """
    texto = str(d.get("texto", ""))[:1]
    if not texto or len(E.texto_a_bits(texto)) != 8:
        raise ValueError("Escribe 1 carácter ASCII")
    datos = E.texto_a_bits(texto)
    palabra = E.codificar_hamming(datos)
    n = len(palabra)
    volteados = sorted({int(i) for i in d.get("volteados", []) if 1 <= int(i) <= n})
    recibida = palabra
    for pos in volteados:
        recibida = E.voltear_bit(recibida, pos - 1)
    res = E.decodificar_hamming(recibida)
    pot = [p for p in (1, 2, 4, 8, 16) if p <= n]
    grupos = []
    for p in pot:
        cubre = [pos for pos in range(1, n + 1) if pos & p]
        unos = sum(1 for pos in cubre if recibida[pos - 1] == "1")
        grupos.append({"p": p, "cubre": cubre, "unos": unos, "ok": unos % 2 == 0})
    try:
        char_rx = E.bits_a_texto(res["datos"])
    except Exception:
        char_rx = "?"
    return {"datos": datos, "palabra": palabra, "recibida": recibida, "paridad": pot,
            "volteados": volteados, "grupos": grupos, "sindrome": res["posicion_error"],
            "corregida": res["bits_corregidos"], "datos_rx": res["datos"],
            "char_original": texto, "char_recuperado": char_rx,
            "exito": res["datos"] == datos}



class Manejador(BaseHTTPRequestHandler):
    sistema: Sistema  # se asigna en main()

    def log_message(self, formato: str, *args: Any) -> None:  # silencio en consola
        pass

    # ---------------------------------------------------------- respuestas
    def _json(self, datos: Any, codigo: int = 200) -> None:
        cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(cuerpo)

    def _archivo(self, ruta: Path) -> None:
        if not ruta.is_file():
            self._json({"error": "no encontrado"}, 404)
            return
        datos = ruta.read_bytes()
        tipo = mimetypes.guess_type(ruta.name)[0] or "application/octet-stream"
        if tipo.startswith("text/") or tipo == "application/javascript":
            tipo += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(datos)

    def _leer_json(self) -> Dict[str, Any]:
        largo = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(largo) or b"{}")

    # ---------------------------------------------------------------- GET
    def do_GET(self) -> None:
        ruta = urlparse(self.path).path
        if ruta in ("/", "/index.html"):
            self._archivo(CARPETA_WEB / "index.html")
        elif ruta in ("/demo", "/demo-lrc", "/demo-crc", "/demo-hamming"):
            self._archivo(CARPETA_WEB / (ruta[1:] + ".html"))
        elif ruta == "/api/estado":
            self._json(self.sistema.estado())
        elif ruta == "/api/eventos":
            self._eventos()
        elif ruta in ("/api/original", "/api/original/img"):
            self._original(ruta.endswith("/img"), parse_qs(urlparse(self.path).query).get("id", [""])[0])
        elif ruta.startswith("/archivos/"):
            partes = ruta.split("/")  # ['', 'archivos', carpeta, nombre]
            if len(partes) == 4 and partes[2] in CARPETAS:
                # .name evita salir de la carpeta (../../)
                self._archivo(CARPETAS[partes[2]] / Path(unquote(partes[3])).name)
            else:
                self._json({"error": "ruta no permitida"}, 404)
        else:
            self._json({"error": "no encontrado"}, 404)

    def _original(self, imagen: bool, id_tx: str) -> None:
        orig = self.sistema.originales.get(id_tx)
        if orig is None:
            self._json({"error": "original no disponible"}, 404)
        elif not imagen:
            self._json({"tipo": orig["tipo"], "texto": orig.get("texto"), "nombre": orig.get("nombre")})
        elif orig["tipo"] != "imagen":
            self._json({"error": "no es una imagen"}, 404)
        else:
            datos = orig["datos"]
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(orig["nombre"])[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(datos)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(datos)

    def _eventos(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q, historial = self.sistema.bus.suscribir()
        try:
            self.wfile.write(b"event: reinicio\ndata: {}\n\n")
            for evt in historial:
                self.wfile.write(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8"))
            self.wfile.flush()
            while True:
                try:
                    evt = q.get(timeout=10)
                    self.wfile.write(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8"))
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.sistema.bus.desuscribir(q)

    # --------------------------------------------------------------- POST
    def do_POST(self) -> None:
        ruta = urlparse(self.path).path
        s = self.sistema
        try:
            if ruta in ("/api/demo/vrc", "/api/demo/lrc", "/api/demo/crc", "/api/demo/hamming"):
                f = {"vrc": demo_vrc, "lrc": demo_lrc, "crc": demo_crc, "hamming": demo_hamming}[ruta.rsplit("/", 1)[1]]
                self._json(f(self._leer_json()))
                return
            if ruta == "/api/canal":
                s.actualizar_canal(self._leer_json())
            elif ruta == "/api/errores":
                s.actualizar_errores(self._leer_json())
            elif ruta == "/api/destino":
                s.cambiar_destino(self._leer_json())
            elif ruta == "/api/enviar/texto":
                s.enviar_texto(self._leer_json())
            elif ruta == "/api/enviar/muestra":
                s.enviar_muestra(self._leer_json())
            elif ruta == "/api/enviar/archivo":
                largo = int(self.headers.get("Content-Length") or 0)
                if largo > MAX_SUBIDA:
                    raise ValueError("La imagen supera 2 MB; usa una más ligera (10–60 KB es ideal)")
                contenido = self.rfile.read(largo)
                nombre = unquote(self.headers.get("X-Nombre", "imagen.png"))
                s.enviar_subida(nombre, contenido, self.headers.get("X-Desde"))
            else:
                self._json({"error": "no encontrado"}, 404)
                return
        except RuntimeError as exc:
            self._json({"error": str(exc)}, 409)
            return
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            self._json({"error": str(exc)}, 400)
            return
        self._json({"ok": True, "estado": s.estado()})


class ServidorWeb(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        # El navegador cierra conexiones a cada rato (pestaña cerrada, recarga): no es un error real
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main() -> None:
    parser = argparse.ArgumentParser(description="Interfaz web del Túnel UDP confiable")
    parser.add_argument("--rol", choices=list(N.ROLES), help="sin --rol: simulación local (Proxy + A + B)")
    parser.add_argument("--peer-host", default="127.0.0.1", help="IP del proxy (modo red)")
    parser.add_argument("--peer-port", type=int, default=9000)
    parser.add_argument("--proxy", action="store_true", help="modo red: correr también el proxy en este equipo")
    parser.add_argument("--listen", default="0.0.0.0:9000", help="proxy: IP:puerto de escucha")
    parser.add_argument("--nodo-a", default="127.0.0.1:9002", help="proxy: IP:puerto del nodo A")
    parser.add_argument("--nodo-b", default="127.0.0.1:9001", help="proxy: IP:puerto del nodo B")
    parser.add_argument("--timeout", type=float, default=1.0,
                        help="timeout ARQ inicial (en la Mac súbelo si el proxy remoto tiene mucho retraso)")
    parser.add_argument("--proteccion", default="ninguna",
                        help="protección inicial: ninguna | crc | hamming | crc+hamming")
    parser.add_argument("--orig-port", type=int, default=PUERTO_ORIGINAL,
                        help="puerto TCP del canal aparte que lleva el original al receptor para compararlo")
    parser.add_argument("--web-host", default="127.0.0.1")
    parser.add_argument("--web-port", type=int, default=8000)
    parser.add_argument("--no-abrir", action="store_true", help="no abrir el navegador automáticamente")
    args = parser.parse_args()

    try:
        Manejador.sistema = Sistema(args)
    except OSError as exc:
        N.console.print(f"[red]No se pudo abrir un puerto UDP ({exc}). ¿Hay otro proxy.py/nodo.py corriendo?[/red]")
        raise SystemExit(1)

    servidor = ServidorWeb((args.web_host, args.web_port), Manejador)
    servidor.daemon_threads = True
    url = f"http://{'127.0.0.1' if args.web_host == '0.0.0.0' else args.web_host}:{args.web_port}"
    modo = "simulación local (Proxy + Nodo A + Nodo B)" if args.rol is None else f"red, rol {args.rol.upper()}"
    N.console.print(f"[bold green]Interfaz web lista:[/bold green] {url}  [dim]({modo}; Ctrl+C para salir)[/dim]")
    if not args.no_abrir:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.server_close()


if __name__ == "__main__":
    main()
