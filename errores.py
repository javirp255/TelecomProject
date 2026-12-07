def texto_a_bits(texto: str) -> str:
    """Convierte un texto UTF-8 a una cadena de bits ('0' y '1')."""
    return "".join(f"{byte:08b}" for byte in texto.encode("utf-8"))


def bits_a_texto(bits: str) -> str:
    """Convierte una cadena de bits (múltiplo de 8) a texto UTF-8."""
    if len(bits) % 8 != 0:
        raise ValueError("La longitud de la cadena de bits debe ser múltiplo de 8")
    bytes_lista = [int(bits[i : i + 8], 2) for i in range(0, len(bits), 8)]
    return bytes(bytes_lista).decode("utf-8", errors="replace")


def voltear_bit(bits: str, posicion: int) -> str:
    """Invierte el bit en `posicion` (0 es el primero). Útil para simular ruido."""
    if posicion < 0 or posicion >= len(bits):
        raise IndexError("Posición de bit fuera de rango")
    bit_cambiado = "1" if bits[posicion] == "0" else "0"
    return bits[:posicion] + bit_cambiado + bits[posicion + 1 :]


# ---------------- DISTANCIA HAMMING ----------------

def distancia_hamming(bits_a: str, bits_b: str) -> int:
    """Calcula cuántos bits son distintos entre dos cadenas binarias de igual largo."""
    if len(bits_a) != len(bits_b):
        raise ValueError("Las cadenas de bits deben tener la misma longitud")
    return sum(1 for a, b in zip(bits_a, bits_b) if a != b)


# ---------------- CRC (DIVISIÓN MODULO 2) ----------------

def _xor_bits(a: str, b: str) -> str:
    return "".join("0" if x == y else "1" for x, y in zip(a, b))


def calcular_crc(bits: str, generador: str = "10011") -> str:
    """
    Calcula el residuo CRC dado un mensaje en bits y un polinomio generador.
    Por defecto usa '10011' (x^4 + x + 1, residuo de 4 bits).
    """
    grado = len(generador) - 1
    if grado <= 0:
        raise ValueError("El generador debe tener al menos 2 bits")

    dividendo = list(bits + ("0" * grado))
    for i in range(len(bits)):
        if dividendo[i] == "1":
            for j in range(len(generador)):
                dividendo[i + j] = "0" if dividendo[i + j] == generador[j] else "1"

    return "".join(dividendo[-grado:])


def verificar_crc(bits: str, crc_recibido: str, generador: str = "10011") -> bool:
    """Devuelve True si el CRC coincide con lo calculado para `bits`."""
    return calcular_crc(bits, generador=generador) == crc_recibido


# ---------------- VRC Y LRC (PARIDAD) ----------------

def _bloques_de_8(bits: str) -> list:
    """Parte la cadena en bloques de 8 bits; el último se rellena con ceros a la derecha."""
    return [bits[i:i + 8].ljust(8, "0") for i in range(0, len(bits), 8)]


def calcular_vrc(bits: str) -> str:
    """
    VRC (paridad vertical, por carácter): un bit de paridad par por cada byte.
    Devuelve una cadena con un bit por bloque de 8 bits.
    """
    return "".join(str(bloque.count("1") % 2) for bloque in _bloques_de_8(bits))


def verificar_vrc(bits: str, valor) -> bool:
    """True si la paridad de cada byte coincide con la recibida."""
    return calcular_vrc(bits) == valor


def calcular_lrc(bits: str) -> str:
    """
    LRC (paridad longitudinal, por columna): XOR de todos los bytes.
    Devuelve un byte de 8 bits (paridad par de cada columna).
    """
    acumulado = "0" * 8
    for bloque in _bloques_de_8(bits):
        acumulado = _xor_bits(acumulado, bloque)
    return acumulado


def verificar_lrc(bits: str, valor) -> bool:
    """True si el byte LRC coincide con el calculado."""
    return calcular_lrc(bits) == valor


# ---------------- CÓDIGO HAMMING (CORRECCIÓN DE 1 BIT) ----------------

def codificar_hamming(bits_datos: str) -> str:
    """
    Codifica una cadena de bits usando código Hamming (paridad par).
    Las posiciones de paridad son potencias de 2 (1, 2, 4, 8, ... en base 1).
    """
    if not bits_datos or any(c not in "01" for c in bits_datos):
        raise ValueError("bits_datos debe contener solo '0' y '1'")

    m = len(bits_datos)
    r = 0
    while (2**r) < (m + r + 1):
        r += 1

    total_len = m + r
    # Usamos índice base 1 en una lista de tamaño total_len + 1
    code = ["0"] * (total_len + 1)
    paridad_pos = {2**i for i in range(r)}

    idx_datos = 0
    for pos in range(1, total_len + 1):
        if pos not in paridad_pos:
            code[pos] = bits_datos[idx_datos]
            idx_datos += 1

    # Calcular cada bit de paridad (paridad par)
    for p in range(r):
        pos_p = 2**p
        unos = 0
        for pos in range(1, total_len + 1):
            if pos & pos_p:  # pos tiene encendido el bit correspondiente a pos_p
                if code[pos] == "1":
                    unos += 1
        code[pos_p] = "0" if unos % 2 == 0 else "1"

    return "".join(code[1:])


def decodificar_hamming(bits_recibidos: str) -> dict:
    """
    Verifica y corrige (si es posible) un error de 1 bit en una palabra Hamming.
    Devuelve un diccionario con:
      - corregido: bool
      - posicion_error: int (0 si no hay error, o posición en base 1)
      - bits_corregidos: str
      - datos: str (bits originales de datos recuperados)
    """
    if not bits_recibidos or any(c not in "01" for c in bits_recibidos):
        raise ValueError("bits_recibidos debe contener solo '0' y '1'")

    n = len(bits_recibidos)
    code = ["0"] + list(bits_recibidos)  # base 1

    # Determinar cuántos bits de paridad existen
    r = 0
    while (2**r) <= n:
        r += 1

    sindrome = 0
    for p in range(r):
        pos_p = 2**p
        if pos_p > n:
            break
        unos = 0
        for pos in range(1, n + 1):
            if pos & pos_p and code[pos] == "1":
                unos += 1
        if unos % 2 != 0:
            sindrome += pos_p

    corregido = False
    if sindrome != 0:
        if 1 <= sindrome <= n:
            code[sindrome] = "1" if code[sindrome] == "0" else "0"
            corregido = True

    paridad_pos = {2**i for i in range(r)}
    datos_recuperados = "".join(
        code[pos] for pos in range(1, n + 1) if pos not in paridad_pos
    )

    return {
        "corregido": corregido,
        "posicion_error": sindrome,
        "bits_corregidos": "".join(code[1:]),
        "datos": datos_recuperados,
    }


if __name__ == "__main__":
    texto = "HOLA"
    bits_orig = texto_a_bits(texto)
    crc_orig = calcular_crc(bits_orig)
    ham_cod = codificar_hamming(bits_orig)

    print(f"Texto: {texto}")
    print(f"Bits originales ({len(bits_orig)} bits): {bits_orig}")
    print(f"CRC: {crc_orig}")
    print(f"Hamming codificado ({len(ham_cod)} bits): {ham_cod}\n")

    # Simular error de 1 bit en Hamming
    ham_con_error = voltear_bit(ham_cod, 5)
    dist = distancia_hamming(ham_cod, ham_con_error)
    resultado = decodificar_hamming(ham_con_error)

    print("--- Prueba con 1 bit alterado en Hamming ---")
    print(f"Distancia Hamming respecto al original: {dist}")
    print(f"Posición de error detectada (base 1): {resultado['posicion_error']}")
    print(f"¿Corregido?: {resultado['corregido']}")
    print(f"Texto recuperado: {bits_a_texto(resultado['datos'])}")

    # Simular error en CRC
    bits_danados = voltear_bit(bits_orig, 3)
    print("\n--- Prueba con 1 bit alterado en CRC ---")
    print(f"Distancia Hamming en datos: {distancia_hamming(bits_orig, bits_danados)}")
    print(f"CRC válido en datos dañados?: {verificar_crc(bits_danados, crc_orig)}")