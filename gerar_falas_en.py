"""Gera os áudios em INGLÊS de todas as falas do ARIH com o Piper.

Uso (na pasta do projeto, com a .venv ativa):
    python gerar_falas_en.py

Antes, baixe a voz em inglês (uma vez só):
    mkdir -p vozes && cd vozes
    wget https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx
    wget https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json
    cd ..

Cria audios/falas/<chave>.wav e <chave>.txt para cada fala de FALAS.
A interface só toca o .wav quando o .txt bate com o texto atual da fala,
então os áudios antigos em português deixam de tocar sozinhos.
"""

import os
import sys
import wave

PASTA = os.path.dirname(os.path.abspath(__file__))
MODELO = os.path.join(PASTA, "vozes", "en_US-lessac-medium.onnx")
if len(sys.argv) > 1:
    MODELO = sys.argv[1]

sys.path.insert(0, PASTA)
from interface_arih import FALAS, PASTA_FALAS  # noqa: E402

try:
    from piper import PiperVoice
except ImportError:
    from piper.voice import PiperVoice


def sintetizar(voz, texto, caminho):
    with wave.open(caminho, "wb") as w:
        if hasattr(voz, "synthesize_wav"):      # piper-tts 1.3 ou mais novo
            voz.synthesize_wav(texto, w)
        else:                                   # piper-tts 1.2
            voz.synthesize(texto, w)


def main():
    if not os.path.exists(MODELO):
        raise SystemExit(f"Voz não encontrada: {MODELO}\nBaixe a voz (veja o topo deste arquivo).")
    os.makedirs(PASTA_FALAS, exist_ok=True)
    print("Carregando a voz:", MODELO)
    voz = PiperVoice.load(MODELO)
    for chave, (texto, _antigo) in FALAS.items():
        wav = os.path.join(PASTA_FALAS, chave + ".wav")
        sintetizar(voz, texto, wav)
        with open(os.path.join(PASTA_FALAS, chave + ".txt"), "w", encoding="utf-8") as f:
            f.write(texto.strip())
        print("ok", chave)
    print(f"Pronto: {len(FALAS)} falas em {PASTA_FALAS}")


if __name__ == "__main__":
    main()
