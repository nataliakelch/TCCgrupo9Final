
import os
import time
from pathlib import Path

import serial
from serial.tools import list_ports

VELOCIDADE = 4800
BITS = serial.SEVENBITS
PARIDADE = serial.PARITY_NONE
STOP_BITS = serial.STOPBITS_ONE
TEMPO_LEITURA = 0.2
TEMPO_DETECCAO = 3.0


class ErroBalanca(RuntimeError):
    pass


def interpretar_p03(frame):
    """Decodifica quadro STX + status(3) + dados(12) + CR (17 bytes)."""
    if len(frame) != 17 or frame[0] != 0x02 or frame[-1] != 0x0D:
        return None

    a, b, c = frame[1:4]
    dados = frame[4:16]

    # Marcadores observados na 2096PP testada; mascaram bits de estado.
    if a != 0x3C or c != 0x20 or (b & 0x70) != 0x70:
        return None
    if not dados.isdigit():
        return None

    # 005590 correspondeu a 55,90 kg, confirmado pelo visor.
    peso = int(dados[:6]) / 100.0
    if b & 0x02:
        peso = -peso

    sobrecarga = bool(b & 0x04)
    estavel = not bool(b & 0x08)
    return peso, estavel, sobrecarga


class ReceptorP03:
    def __init__(self):
        self.buffer = bytearray()
        self.aguardando_extra = False

    def receber(self, dados):
        """Emite leituras válidas. O último byte de verificação é descartado."""
        for recebido in dados:
            byte = recebido & 0x7F
            if self.aguardando_extra:
                self.aguardando_extra = False
                if byte != 0x02:
                    continue

            if byte == 0x02:
                self.buffer = bytearray([byte])
                continue
            if not self.buffer:
                continue

            self.buffer.append(byte)
            if len(self.buffer) > 17:
                self.buffer.clear()
                continue

            if byte == 0x0D:
                frame = bytes(self.buffer)
                self.buffer.clear()
                self.aguardando_extra = True
                resultado = interpretar_p03(frame)
                if resultado is not None:
                    yield resultado


def portas_candidatas():
    # Opcional: porta persistente conhecida, ex.: /dev/serial/by-id/usb-... .
    configurada = os.environ.get("ARIH_BALANCA_PORTA", "").strip()
    if configurada:
        return [configurada]

    dispositivos = [p.device for p in list_ports.comports()]
    candidatos = []
    for diretorio in ("/dev/serial/by-id", "/dev/serial/by-path"):
        caminho = Path(diretorio)
        if caminho.is_dir():
            for item in sorted(caminho.iterdir()):
                if item.exists() and str(item.resolve()) in dispositivos:
                    candidatos.append(str(item))

    # Considera apenas adaptadores/portas seriais USB. Nao tenta acessar
    # dispositivos de entrada, camera ou impressora.
    usb = [p.device for p in list_ports.comports()
           if p.device.startswith(("/dev/ttyUSB", "/dev/ttyACM"))]
    return list(dict.fromkeys(candidatos + usb))


def _esperar_em_porta(porta, cancelamento, limite_deteccao):
    receptor = ReceptorP03()
    with serial.Serial(
        port=porta,
        baudrate=VELOCIDADE,
        bytesize=BITS,
        parity=PARIDADE,
        stopbits=STOP_BITS,
        timeout=TEMPO_LEITURA,
    ) as conexao:
        conexao.reset_input_buffer()
        inicio = time.monotonic()
        identificado = False
        while not cancelamento.is_set():
            dados = conexao.read(conexao.in_waiting or 1)
            for peso, estavel, sobrecarga in receptor.receber(dados):
                identificado = True
                if estavel and not sobrecarga and peso > 0:
                    return peso, True
            if not identificado and time.monotonic() - inicio >= limite_deteccao:
                return None, False
    return None, identificado


def ler_peso_estavel(cancelamento=None):
    """Retorna o peso estável (kg) ou None se a operação for cancelada.

    Se houver mais de uma interface serial USB, procura primeiro respostas
    P03 válidas. Nunca assume que ttyUSB0 pertence necessariamente à balança.
    """
    if cancelamento is None:
        import threading
        cancelamento = threading.Event()

    portas = portas_candidatas()
    if not portas:
        raise ErroBalanca("Nenhuma porta serial USB encontrada na Raspberry Pi.")

    erros = []
    for porta in portas:
        if cancelamento.is_set():
            return None
        try:
            resultado, reconhecido = _esperar_em_porta(
                porta, cancelamento, TEMPO_DETECCAO
            )
            if resultado is not None:
                return resultado
            if reconhecido:
                # Uma balanca pode estar vazia: mantenha-se aguardando o peso.
                resultado, _ = _esperar_em_porta(
                    porta, cancelamento, float("inf")
                )
                return resultado
        except (serial.SerialException, OSError) as erro:
            erros.append(f"{porta}: {erro}")

    if cancelamento.is_set():
        return None
    detalhes = "; ".join(erros)
    raise ErroBalanca(
        "Nenhuma porta transmitiu pacotes P03 validos em 4800/7N1. " + detalhes
    )


if __name__ == "__main__":
    print("Aguardando peso estavel da Toledo 2096PP. Ctrl+C para sair.")
    try:
        print("Peso estabilizado:", ler_peso_estavel(), "kg")
    except KeyboardInterrupt:
        print("Teste encerrado.")
    except ErroBalanca as erro:
        print("ERRO:", erro)
