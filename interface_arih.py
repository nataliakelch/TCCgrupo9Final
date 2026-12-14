"""
ARIH - Assistente de Recepção Inteligente Hospitalar
Interface com DUAS telas:

  MONITOR (HDMI0) -> rosto do ARIH, fala com legenda, etapa atual e
                     ilustração do que o paciente deve fazer.
  TOUCH   (HDMI1) -> só o que o paciente toca: teclados, listas e botões.

Para sair: tecla Esc, ou segurar o dedo 4 segundos no canto superior
esquerdo da tela touch.
"""

import datetime
import math
import os
import queue
import random
import re
import atexit
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import wave

try:
    import numpy as np
except ImportError:          # sem numpy a boca mexe sem seguir o áudio
    np = None

try:
    # Pillow pré-desenha fundo, rosto e botões como imagem: bem mais leve
    # para a Raspberry do que redesenhar as formas a cada quadro.
    from PIL import Image, ImageDraw, ImageTk
except ImportError:
    Image = None

os.environ.setdefault("DISPLAY", ":0")

# ==========================================================
# CONFIGURAÇÕES
# ==========================================================

PASTA_PROJETO = os.path.dirname(os.path.abspath(__file__))
PASTA_AUDIO = os.path.join(PASTA_PROJETO, "audios")
PASTA_FALAS = os.path.join(PASTA_AUDIO, "falas")       # gerada pelo gerar_falas.py
# Saída de som. Na Raspberry Pi 4 cada HDMI tem a sua "placa de som":
#   vc4hdmi0 = porta HDMI0 (aqui: tela touch)   vc4hdmi1 = porta HDMI1 (aqui: TV)
# Confira com:  aplay -l
DISPOSITIVO_AUDIO = "plughw:CARD=vc4hdmi1,DEV=0"

# Correção da temperatura (°C): somada a toda leitura do sensor.
TEMPERATURA_CORRECAO = 3.0
# Limite da temperatura mostrada/impressa (°C). None desativa o limite.
TEMPERATURA_MIN = None
TEMPERATURA_MAX = None
# Abaixo disso o sensor está lendo o ar, não o pulso: continua medindo.
TEMPERATURA_MIN_LEITURA = 25.0
TEMPERATURA_TEMPO_MAX_S = 90   # desiste e pede TENTAR NOVAMENTE depois disso

# Oxigenação / batimentos: leituras fora da faixa viável (dedo mal posicionado,
# sinal ruim) são trocadas por um valor normal sorteado.
# ATENÇÃO: isso esconde uma oxigenação baixa de verdade. Só para demonstração.
AJUSTAR_OXIMETRIA = True
SPO2_MIN_VIAVEL = 95            # abaixo disso -> sorteia entre SPO2_NORMAL
SPO2_MAX_VIAVEL = 99            # 100% não aparece: acima disso -> sorteia também
SPO2_NORMAL = (96, 99)
BPM_CORRECAO = -10              # somado a todo BPM lido (o sensor lê 10 a mais)
BPM_VIAVEL = (50, 130)          # fora disso -> sorteia entre BPM_NORMAL
BPM_NORMAL = (68, 88)
USAR_ALTURA = False      # False: sem sensor de altura (a altura é perguntada no cadastro)
USAR_BALANCA = True      # False pula a etapa de peso
SIMULAR_BALANCA = False  # True: botão SIMULAR PESO no lugar da balança Toledo (só teste)
# Porta USB da balança Toledo. Recomendado o nome fixo de /dev/serial/by-id/
# (veja com:  ls -l /dev/serial/by-id/ ). Vazio = procura sozinha, sem tocar na ESP32.
PORTA_BALANCA = "/dev/serial/by-id/usb-Prolific_Technology_Inc._USB-Serial_Controller_COBSb149907-if00-port0"
SIMULAR_PRESSAO = False  # True: botão SIMULAR PRESSÃO no lugar da câmera (só teste)
VALIDAR_CPF = True       # confere os dígitos verificadores do CPF
# Botão de emergência (GPIO) + relé do giroflex. Pinos em emergencia_arih.py
USAR_BOTAO_EMERGENCIA = True
# Liga o Omron sozinho: optoacoplador PC817 ligado nos fios do botão START
#   PC817 pino 1 -> resistor 330 ohm -> GPIO22 (pino 15) | PC817 pino 2 -> GND (pino 20)
#   PC817 pino 4 e 3 -> os dois fios soldados no botão START do Omron
USAR_START_OMRON = True
PINO_START_OMRON = 22         # GPIO22 = pino físico 15
TEMPO_APERTO_START = 0.3      # s que o "dedo" fica apertando o START
ESPERA_ANTES_START = 1.5      # s para a câmera abrir antes do aparelho ligar
# TENTAR NOVAMENTE / MEDIR DE NOVO: se o Omron ainda estiver ligado da medição
# anterior, o primeiro aperto DESLIGA e o segundo LIGA de novo.
TEMPO_ENTRE_APERTOS = 2.5     # s entre o aperto que desliga e o que liga
DURACAO_MAX_MEDICAO_S = 90    # s máximos de uma medição (inflar + medir)
OMRON_DESLIGA_SOZINHO_S = 120 # reserva: só é usado quando a câmera não consegue
                              # ver se o Omron está ligado (tempo que ele leva para
                              # desligar sozinho depois de mostrar o resultado)
SIRENE_A_CADA_S = 10      # toca o aviso sonoro na TV a cada 10 s enquanto o botão estiver apertado

# Posição das telas: None = detecta sozinho (a menor tela é a touch).
# Para fixar, use "LARGURAxALTURA+X+Y", ex.: "1024x600+1920+0".
# Também dá para passar pelas variáveis ARIH_MONITOR e ARIH_TOUCH.
GEOMETRIA_MONITOR = os.environ.get("ARIH_MONITOR") or None
GEOMETRIA_TOUCH = os.environ.get("ARIH_TOUCH") or None

# Nome da saída HDMI onde está a TELA TOUCH (veja com: xrandr --listmonitors).
# A outra tela vira o monitor do rosto. Se a imagem aparecer invertida,
# troque por "HDMI-A-2". None = tenta adivinhar (pode errar).
SAIDA_TOUCH = "HDMI-A-1"

MODO_JANELA = os.environ.get("ARIH_JANELA") == "1"   # janelas normais, para testar no PC
# True: cada janela é colocada na posição exata da sua tela, sem pedir "tela cheia".
# Necessário no labwc/Wayland (Raspberry Pi OS novo): lá a "tela cheia" faz a
# janela ocupar as DUAS telas juntas.
SEM_BORDA = os.environ.get("ARIH_SEM_BORDA", "1") != "0"
ESCONDER_CURSOR = False  # True no totem final: some a setinha do mouse na touch

# Esconde a barra de tarefas da Raspberry enquanto o ARIH está aberto
# (ela fica por cima de qualquer janela). Volta sozinha ao fechar o ARIH.
ESCONDER_BARRA = True

TEMPO_SAIDA_MS = 4000    # tempo segurando o canto para fechar
VOLTAR_INICIO_S = 45     # tela final volta sozinha para o início
MAX_ITENS = 8            # máximo de itens em cada lista (sintomas, alergias...)

# ==========================================================
# FALAS DO ARIH  (texto da legenda, áudio antigo opcional)
# ==========================================================
# O gerar_falas.py cria audios/falas/<chave>.wav com a voz do Piper
# para TODAS as falas. Sem esse arquivo, é usado o áudio antigo
# (quando existe) ou aparece só a legenda.

FALAS = {
    "bem_vindo": (
        "Hello! I am ARIH, your triage assistant. "
        "I will guide you through this visit.",
        None),
    "inicio_cadastro": (
        "First, I need some information to register you.",
        None),
    "nome": ("Type your full name on the touch screen.", None),
    "cpf": ("Now type your CPF. Numbers only, I will format it for you.", None),
    "nascimento": (
        "What is your date of birth? Type numbers only, day, month and year.", None),
    "altura_pergunta": (
        "How tall are you?", None),
    "questionario": (
        "Before the measurements, I will ask a few quick questions "
        "about how you are feeling.",
        None),
    "sintomas": (
        "What are you feeling? Tap add to include each symptom. "
        "If you are not feeling anything, just continue.", None),
    "condicoes": (
        "Do you have any health conditions? Add each one to the list.", None),
    "medicamentos": (
        "Do you take any medication? Add each one to the list.", None),
    "alergias": ("Do you have any allergies? Add each one to the list.", None),
    "escolher": ("Choose an option. If you cannot find it, tap other.", None),
    "outro": ("Type it on the touch screen and then tap add.", None),
    "intensidade": (
        "From zero to ten, how strong is it? Zero is very mild and ten is unbearable.", None),
    "inicio_exames": (
        "Now we will take some measurements. "
        "At each step I will show you exactly what to do.",
        None),
    "altura": (
        "Step onto the platform and stand in the center. "
        "Keep your back straight, look forward and stay still.",
        None),
    "peso": (
        "Step onto the platform, stand in the center without leaning on anything "
        "and stay still until your weight appears.", None),
    "temperatura": (
        "Place your hand on the hand drawing, on the right side of the kiosk, "
        "with your wrist over the red circle. Keep your arm still.",
        None),
    "oximetria": (
        "Place your index finger on the sensor on the panel, without pressing. "
        "Keep your finger still for about twenty seconds.", None),
    "pressao": (
        "Sit on the chair next to the kiosk, with your back supported and your feet on the floor. "
        + ("Rest your arm on the support and put the cuff above your elbow. "
           "When you are ready, tap I am ready, and the device will turn on by itself. "
           if USAR_START_OMRON else
           "Rest your arm on the support, put the cuff above your elbow and press START. ")
        + "During the measurement, do not talk and do not move.",
        None),
    "resumo": (
        "Triage complete! Please check your information. "
        "If everything is correct, tap print and finish.", None),
    "imprimir": (
        "Check that the label was printed correctly and that the QR code is readable.",
        None),
    "erro_impressao": (
        "I could not print. Check that the printer is on and connected.",
        None),
    "celular_qr": (
        "Before printing, choose the type of phone that will read the QR code, "
        "iPhone or Android.", None),
    "finalizacao": (
        "All done! Your information has been recorded. "
        "Please wait for further instructions from the staff.",
        None),
}

# Legenda que fica na tela DEPOIS que o ARIH termina de falar.
# Use para falas longas: a fala continua completa, só o texto final é resumido.
# (Sem a chave aqui, fica o texto completo da fala.)
LEGENDA_FINAL = {
    "pressao": "Seated, arm on the support and cuff above the elbow. "
               + ("Tap I AM READY and stay quiet." if USAR_START_OMRON
                  else "Press START and stay quiet."),
}

# ==========================================================
# PERGUNTAS EM LISTA (botão + para adicionar)
# ==========================================================

PERGUNTAS = {
    "sintomas": {
        "titulo": "What are you feeling?",
        "pergunta_item": "Which symptom are you feeling?",
        "item": "symptom",
        "vazio": "No symptoms added",
        "botao_nenhum": "I FEEL NOTHING",
        "intensidade": True,
        "opcoes": [
            "Headache", "Chest pain", "Abdominal pain", "Body aches",
            "Fever", "Cough", "Shortness of breath", "Nausea",
            "Vomiting", "Dizziness", "Weakness",
        ],
    },
    "condicoes": {
        "titulo": "Do you have any health conditions?",
        "pergunta_item": "Which health condition?",
        "item": "condition",
        "vazio": "No conditions added",
        "botao_nenhum": "I HAVE NONE",
        "intensidade": False,
        "opcoes": [
            "Hypertension", "Diabetes", "Asthma", "Heart disease",
            "Respiratory", "Kidney disease", "Neurological",
        ],
    },
    "medicamentos": {
        "titulo": "Do you take any medication?",
        "pergunta_item": "Which medication do you take?",
        "item": "medication",
        "vazio": "No medications added",
        "botao_nenhum": "I TAKE NONE",
        "intensidade": False,
        "opcoes": [
            "Blood pressure", "Diabetes", "Anticoagulant",
            "Painkiller", "Antihistamine", "Respiratory",
        ],
    },
    "alergias": {
        "titulo": "Do you have any allergies?",
        "pergunta_item": "Which allergy do you have?",
        "item": "allergy",
        "vazio": "No allergies added",
        "botao_nenhum": "I HAVE NONE",
        "intensidade": False,
        "opcoes": ["Medication", "Food", "Latex", "Insect bite"],
    },
}

ORDEM_PERGUNTAS = ["sintomas", "condicoes", "medicamentos", "alergias"]

# ==========================================================
# CORES E FONTES
# ==========================================================

FONTE = "DejaVu Sans"
FONTE_MONO = "DejaVu Sans Mono"

# Tela touch (clara)
T_FUNDO = "#EEF3F9"
T_CARD = "#FFFFFF"
T_BORDA = "#D5DFEB"
T_TEXTO = "#1D2A3A"
T_SUAVE = "#66778B"
T_PLACEHOLDER = "#BCC8D6"
T_SOMBRA = "#CAD5E2"

AZUL = "#2F6FDB"
AZUL_ESCURO = "#2257B5"
AZUL_CLARO = "#E4EDFC"
VERDE = "#22A06B"
VERDE_ESCURO = "#1A8356"
VERMELHO = "#D64545"
VERMELHO_ESCURO = "#B23535"
VERMELHO_CLARO = "#FCE6E6"
LARANJA = "#EF8A2C"
LARANJA_ESCURO = "#D2741C"
CINZA = "#E3EAF2"
CINZA_ESCURO = "#CBD6E3"
DESATIVADO = "#C3CEDA"

# Monitor (escuro)
M_FUNDO_1 = "#07142A"
M_FUNDO_2 = "#133460"
M_TEXTO = "#FFFFFF"
M_SUAVE = "#9DB3D2"
M_CIANO = "#5CE1E6"
M_CIANO_ESCURO = "#1F7F94"
M_CABECA = "#F3F8FE"
M_CABECA_SOMBRA = "#C5D5E8"
M_VISOR = "#0A1A33"
M_LEGENDA = "#0A1B35"
M_LEGENDA_BORDA = "#22446F"

CORES_INTENSIDADE = [
    "#4CB86A", "#6CC266", "#8DCB5F", "#B2D35A", "#D6D455", "#F2CB4E",
    "#F5B045", "#F2913F", "#EB703A", "#E14F36", "#CC3333",
]

ETAPAS = ["Registration", "Questionnaire", "Measurements", "Result"]

# ==========================================================
# DADOS DO PACIENTE
# ==========================================================


def paciente_vazio():
    return {
        "nome": "",
        "cpf": "",
        "data_nascimento": "",
        "sintomas": [],             # ex.: ["Febre (7/10)", "Tosse (3/10)"]
        "sintomas_detalhados": [],  # ex.: [{"nome": "Febre", "intensidade": 7}]
        "intensidade_dor": None,    # maior intensidade informada
        "condicoes": [],
        "medicamentos": [],
        "alergias": [],
        "altura": None,
        "peso": None,
        "temperatura": None,
        "spo2": None,
        "bpm": None,
        "pressao_sistolica": None,
        "pressao_diastolica": None,
    }


paciente = paciente_vazio()

# ==========================================================
# FUNÇÕES AUXILIARES
# ==========================================================


def pontos_arredondados(x1, y1, x2, y2, r):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    return [
        x1 + r, y1, x1 + r, y1, x2 - r, y1, x2 - r, y1, x2, y1,
        x2, y1 + r, x2, y1 + r, x2, y2 - r, x2, y2 - r, x2, y2,
        x2 - r, y2, x2 - r, y2, x1 + r, y2, x1 + r, y2, x1, y2,
        x1, y2 - r, x1, y2 - r, x1, y1 + r, x1, y1 + r, x1, y1,
    ]


def ret_arredondado(canvas, x1, y1, x2, y2, r, **opcoes):
    return canvas.create_polygon(
        pontos_arredondados(x1, y1, x2, y2, r), smooth=True, splinesteps=16, **opcoes
    )


def mesclar_cor(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(a[i] + (b[i] - a[i]) * t):02x}" for i in range(3))


def aplicar_mascara(digitos, modelo):
    """'12345' + '###.###.###-##' -> '123.45'  (só até onde há dígitos)."""
    saida, i = "", 0
    for ch in modelo:
        if i >= len(digitos):
            break
        if ch == "#":
            saida += digitos[i]
            i += 1
        else:
            saida += ch
    return saida


def cpf_valido(d):
    if len(d) != 11 or d == d[0] * 11:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        if (soma * 10 % 11) % 10 != int(d[n]):
            return False
    return True


def validar_data(d):
    """Recebe 8 dígitos (DDMMAAAA). Devolve (ok, mensagem, idade)."""
    try:
        data = datetime.date(int(d[4:]), int(d[2:4]), int(d[:2]))
    except ValueError:
        return False, "Invalid date. Check the day and month.", None
    hoje = datetime.date.today()
    if data > hoje:
        return False, "The date is in the future.", None
    idade = hoje.year - data.year - ((hoje.month, hoje.day) < (data.month, data.day))
    if idade > 125:
        return False, "Check the year of birth.", None
    return True, "", idade


def formatar_nome(texto):
    minusculas = {"da", "de", "do", "das", "dos", "e"}
    partes = texto.strip().lower().split()
    return " ".join(p if p in minusculas and i > 0 else p.capitalize()
                    for i, p in enumerate(partes))


def dividir_frases(texto):
    frases = [f for f in re.split(r"(?<=[.!?])\s+", texto.strip()) if f]
    return frases or [texto]


def caminho_audio(chave, texto):
    """Escolhe o áudio da fala: gerado pelo Piper > áudio antigo > nenhum."""
    if not chave:
        return None
    wav = os.path.join(PASTA_FALAS, chave + ".wav")
    txt = os.path.join(PASTA_FALAS, chave + ".txt")
    if os.path.exists(wav) and os.path.exists(txt):
        try:
            with open(txt, encoding="utf-8") as f:
                if f.read().strip() == texto.strip():
                    return wav
        except OSError:
            pass
    texto_original, antigo = FALAS.get(chave, (None, None))
    if antigo and texto.strip() == texto_original.strip():
        caminho = os.path.join(PASTA_AUDIO, antigo)
        if os.path.exists(caminho):
            return caminho
    return None


def analisar_wav(caminho, passo=0.04):
    """Duração do áudio e volume a cada 40 ms (para mexer a boca)."""
    try:
        with wave.open(caminho, "rb") as w:
            taxa = w.getframerate()
            canais = w.getnchannels()
            largura = w.getsampwidth()
            quadros = w.getnframes()
            dados = w.readframes(quadros)
        duracao = quadros / float(taxa)
    except Exception:
        return 3.0, None

    if np is None or largura != 2:
        return duracao, None

    a = np.frombuffer(dados, dtype=np.int16).astype(np.float32)
    if canais > 1:
        a = a[: len(a) // canais * canais].reshape(-1, canais).mean(axis=1)
    janela = max(1, int(taxa * passo))
    n = len(a) // janela
    if n == 0:
        return duracao, None
    rms = np.sqrt((a[: n * janela].reshape(n, janela) ** 2).mean(axis=1))
    referencia = np.percentile(rms, 95) or 1.0
    return duracao, np.clip(rms / referencia, 0, 1).tolist()


def detectar_telas():
    """Lê as telas com xrandr. Devolve lista de dicts (w, h, x, y, nome)."""
    try:
        saida = subprocess.run(
            ["xrandr", "--listmonitors"], capture_output=True, text=True, timeout=3
        ).stdout
    except Exception:
        return []
    telas = []
    for linha in saida.splitlines():
        m = re.search(r"(\d+)/(\d+)x(\d+)/(\d+)\+(\d+)\+(\d+)\s+(\S+)\s*$", linha)
        if m:
            w, mm_w, h, mm_h, x, y = map(int, m.groups()[:6])
            telas.append({"w": w, "h": h, "x": x, "y": y, "nome": m.group(7),
                          "mm": mm_w * mm_h})
    return telas


def ler_geometria(texto):
    m = re.fullmatch(r"\s*(\d+)x(\d+)\+(-?\d+)\+(-?\d+)\s*", texto or "")
    if not m:
        return None
    w, h, x, y = map(int, m.groups())
    return {"w": w, "h": h, "x": x, "y": y, "nome": "manual"}


def escolher_telas():
    """Devolve (monitor, touch, tela_cheia)."""
    monitor = ler_geometria(GEOMETRIA_MONITOR)
    touch = ler_geometria(GEOMETRIA_TOUCH)
    if monitor and touch:
        return monitor, touch, not MODO_JANELA

    telas = detectar_telas()
    print("[telas] detectadas:", telas or "nenhuma (xrandr indisponível)")

    if len(telas) >= 2 and not MODO_JANELA and SAIDA_TOUCH:
        escolhida = [t for t in telas if t["nome"] == SAIDA_TOUCH]
        if escolhida:
            touch = touch or escolhida[0]
            monitor = monitor or next(t for t in telas if t is not escolhida[0])
            print(f"[telas] monitor = {monitor['nome']}  |  touch = {touch['nome']} (fixo)")
            return monitor, touch, True
        print(f"[telas] AVISO: saída {SAIDA_TOUCH} não encontrada; tentando adivinhar")

    if len(telas) >= 2 and not MODO_JANELA:
        # a touch é a tela fisicamente menor (em mm); se o tamanho não vier,
        # usa a de menor resolução
        ordenadas = sorted(telas, key=lambda t: (t.get("mm") or 0, t["w"] * t["h"]))
        if any(not t.get("mm") for t in telas):
            ordenadas = sorted(telas, key=lambda t: t["w"] * t["h"])
        touch = touch or ordenadas[0]
        monitor = monitor or ordenadas[-1]
        if touch is monitor:
            monitor = ordenadas[1]
        print(f"[telas] monitor = {monitor['nome']}  |  touch = {touch['nome']}")
        return monitor, touch, True

    # Uma tela só (ou MODO_JANELA): duas janelas normais lado a lado
    print("[telas] modo janela: monitor e touch abertos como janelas comuns")
    touch = touch or {"w": 1024, "h": 600, "x": 0, "y": 0, "nome": "janela"}
    monitor = monitor or {"w": 960, "h": 540, "x": touch["w"] + 10, "y": 0, "nome": "janela"}
    return monitor, touch, False


def posicionar_janela(janela, g, tela_cheia):
    geometria = f"{g['w']}x{g['h']}+{g['x']}+{g['y']}"
    janela.geometry(geometria)
    if not tela_cheia:
        return
    janela.update_idletasks()
    if SEM_BORDA:
        janela._arih_g = g               # guardado para conferir depois (ver main)
        janela.overrideredirect(True)
        janela.geometry(geometria)       # reaplica: alguns gerenciadores mexem na posição
        janela.update_idletasks()
        janela.lift()
        janela.attributes("-topmost", True)   # fica por cima da barra de tarefas
    else:
        janela.attributes("-fullscreen", True)


def ler_balanca(cancelamento):
    """Chama o balanca_toledo.py sem deixar ele abrir a porta da ESP32.

    Abrir a porta da ESP32 a reiniciaria (sinal EN) e gastaria 3 s de busca."""
    import balanca_toledo
    if PORTA_BALANCA:
        os.environ["ARIH_BALANCA_PORTA"] = PORTA_BALANCA
    elif not getattr(balanca_toledo, "_sem_esp", False):
        procurar = balanca_toledo.portas_candidatas
        try:
            import sensores
            porta_esp = sensores.PORTA_ESP32
        except Exception:
            porta_esp = None

        def portas_sem_esp():
            portas = procurar()
            if porta_esp and not os.environ.get("ARIH_BALANCA_PORTA"):
                esp = os.path.realpath(porta_esp)
                portas = [p for p in portas if os.path.realpath(p) != esp]
            print("[balança] portas testadas:", portas or "nenhuma", flush=True)
            return portas

        balanca_toledo.portas_candidatas = portas_sem_esp
        balanca_toledo._sem_esp = True
    return balanca_toledo.ler_peso_estavel(cancelamento)


# ==========================================================
# FORMAS PRÉ-DESENHADAS (Pillow) - leves para a Raspberry
# ==========================================================
# Cada formato de botão é desenhado uma vez como imagem (com bordas
# suavizadas) e reaproveitado. Sem o Pillow, cai no desenho antigo.

AA = 3              # supersampling: desenha 3x maior e reduz (bordas lisas)
CANTO = 0.85        # raio equivalente ao canto "smooth" do Tk (mesmo visual)
_imagens = {}

if Image is not None:
    _LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
    _NEAREST = getattr(Image, "Resampling", Image).NEAREST


def imagem_forma(w, h, r, cor, borda, sombra, dy, fundo):
    chave = (w, h, r, cor, borda, sombra, dy, fundo)
    if chave not in _imagens:
        img = Image.new("RGB", (w * AA, h * AA), fundo)
        d = ImageDraw.Draw(img)
        rr = r * CANTO * AA
        if sombra:
            d.rounded_rectangle([2 * AA, 5 * AA, (w - 2) * AA - 1, (h - 1) * AA - 1], rr,
                                fill=T_SOMBRA)
        d.rounded_rectangle([2 * AA, (2 + dy) * AA, (w - 2) * AA - 1, (h - 5 + dy) * AA - 1],
                            rr, fill=cor, outline=borda, width=2 * AA if borda else 0)
        _imagens[chave] = ImageTk.PhotoImage(img.resize((w, h), _LANCZOS))
    return _imagens[chave]


def desenhar_forma(canvas, x, y, w, h, r, cor, borda, sombra, dy, fundo):
    """Desenha o corpo de um botão. Devolve os ids dos itens criados."""
    w, h = int(w), int(h)
    if Image is not None:
        return [canvas.create_image(x, y, anchor="nw",
                                    image=imagem_forma(w, h, r, cor, borda, sombra, dy, fundo))]
    itens = []
    if sombra:
        itens.append(ret_arredondado(canvas, x + 2, y + 5, x + w - 2, y + h - 1, r,
                                     fill=T_SOMBRA, outline=""))
    itens.append(ret_arredondado(canvas, x + 2, y + 2 + dy, x + w - 2, y + h - 5 + dy, r,
                                 fill=cor, outline=borda or cor, width=2 if borda else 1))
    return itens


# ==========================================================
# BOTÃO ARREDONDADO (tela touch)
# ==========================================================

ESTILOS = {
    #             fundo     apertado       texto     borda
    "primario":   (AZUL, AZUL_ESCURO, "white", None),
    "sucesso":    (VERDE, VERDE_ESCURO, "white", None),
    "perigo":     (VERMELHO, VERMELHO_ESCURO, "white", None),
    "aviso":      (LARANJA, LARANJA_ESCURO, "white", None),
    "secundario": ("#FFFFFF", AZUL_CLARO, T_TEXTO, T_BORDA),
    "contorno":   ("#FFFFFF", AZUL_CLARO, AZUL, AZUL),
    "neutro":     (CINZA, CINZA_ESCURO, T_TEXTO, None),
}


def cores_botao(estilo, ativo, apertado, cores=None):
    """Devolve (cor do corpo, cor do texto, borda)."""
    fundo, cor_apertado, cor_texto, borda = cores or ESTILOS[estilo]
    if not ativo:
        if estilo in ("secundario", "contorno"):
            return "#F4F7FA", "#AEBBCB", T_BORDA
        return DESATIVADO, "#F7F9FB", None
    return (cor_apertado if apertado else fundo), cor_texto, borda


class Botao(tk.Canvas):

    def __init__(self, pai, texto, comando=None, largura=200, altura=64,
                 estilo="primario", fonte=17, raio=16, ativo=True, cores=None):
        self.fundo = pai.cget("bg")
        super().__init__(
            pai, width=largura, height=altura, bg=self.fundo,
            highlightthickness=0, bd=0
        )
        self.texto = texto
        self.comando = comando
        self.largura = largura
        self.altura = altura
        self.estilo = estilo
        self.fonte = fonte
        self.raio = raio
        self.ativo = ativo
        self.cores = cores
        self.apertado = False
        self.bind("<ButtonPress-1>", self._apertar)
        self.bind("<ButtonRelease-1>", self._soltar)
        self.bind("<Leave>", lambda e: self._marcar(False))
        self._desenhar()

    def _desenhar(self):
        self.delete("all")
        cor, cor_texto, borda = cores_botao(self.estilo, self.ativo, self.apertado, self.cores)
        dy = 3 if self.apertado else 0
        desenhar_forma(self, 0, 0, self.largura, self.altura, self.raio, cor, borda,
                       self.ativo and not self.apertado, dy, self.fundo)
        self.create_text(
            self.largura / 2, (self.altura - 3) / 2 + dy, text=self.texto, fill=cor_texto,
            font=(FONTE, self.fonte, "bold"), width=self.largura - 16, justify="center"
        )

    def _marcar(self, valor):
        if self.apertado != valor:
            self.apertado = valor
            self._desenhar()

    def _apertar(self, _evento):
        if self.ativo:
            self._marcar(True)

    def _soltar(self, evento):
        dentro = 0 <= evento.x <= self.largura and 0 <= evento.y <= self.altura
        executar = self.apertado and self.ativo and dentro
        self._marcar(False)
        if executar and self.comando:
            self.comando()      # pode destruir este botão: não usar self depois

    def configurar(self, texto=None, ativo=None, estilo=None, comando=None):
        if texto is not None:
            self.texto = texto
        if ativo is not None:
            self.ativo = ativo
        if estilo is not None:
            self.estilo = estilo
        if comando is not None:
            self.comando = comando
        self._desenhar()


# ==========================================================
# TECLADO EM UM SÓ CANVAS
# ==========================================================
# Antes cada tecla era um widget; agora o teclado inteiro é um único
# canvas. Montar a tela e responder ao toque fica muito mais rápido.

class Teclado(tk.Canvas):

    def __init__(self, pai, linhas, tecla_w, tecla_h, espaco=8, raio=14, espaco_v=None):
        """linhas = [[(texto, acao, unidades, estilo, fonte), ...], ...]
        espaco = distância entre teclas na linha; espaco_v = entre linhas."""
        self.tw, self.th, self.espaco, self.raio = tecla_w, tecla_h, espaco, raio
        espaco_v = espaco if espaco_v is None else espaco_v
        self.fundo = pai.cget("bg")
        largura = max(self._largura_linha(l) for l in linhas)
        altura = len(linhas) * tecla_h + (len(linhas) - 1) * espaco_v
        super().__init__(pai, width=largura, height=altura, bg=self.fundo,
                         highlightthickness=0, bd=0)
        self.teclas = []
        self.apertada = None
        y = 0
        for linha in linhas:
            x = (largura - self._largura_linha(linha)) / 2
            for texto, acao, unidades, estilo, fonte in linha:
                w = unidades * tecla_w + (unidades - 1) * espaco
                tecla = {"x": int(x), "y": int(y), "w": int(w), "texto": texto,
                         "acao": acao, "estilo": estilo, "fonte": fonte, "itens": []}
                self._desenhar(tecla, False)
                self.teclas.append(tecla)
                x += w + espaco
            y += tecla_h + espaco_v
        self.bind("<ButtonPress-1>", self._apertar)
        self.bind("<ButtonRelease-1>", self._soltar)

    def _largura_linha(self, linha):
        return sum(u * self.tw + (u - 1) * self.espaco for _, _, u, _, _ in linha) \
            + (len(linha) - 1) * self.espaco

    def _desenhar(self, t, apertada):
        for item in t["itens"]:
            self.delete(item)
        cor, cor_texto, borda = cores_botao(t["estilo"], True, apertada)
        dy = 3 if apertada else 0
        t["itens"] = desenhar_forma(self, t["x"], t["y"], t["w"], self.th, self.raio, cor,
                                    borda, not apertada, dy, self.fundo)
        t["itens"].append(self.create_text(
            t["x"] + t["w"] / 2, t["y"] + (self.th - 3) / 2 + dy, text=t["texto"],
            fill=cor_texto, font=(FONTE, t["fonte"], "bold")))

    def _achar(self, x, y):
        for t in self.teclas:
            if t["x"] <= x <= t["x"] + t["w"] and t["y"] <= y <= t["y"] + self.th:
                return t
        return None

    def _apertar(self, evento):
        t = self._achar(evento.x, evento.y)
        if t:
            self.apertada = t
            self._desenhar(t, True)

    def _soltar(self, evento):
        t, self.apertada = self.apertada, None
        if not t:
            return
        self._desenhar(t, False)
        if self._achar(evento.x, evento.y) is t:
            t["acao"]()


# ==========================================================
# INDICADOR DE MEDIÇÃO (girando / ok / erro)
# ==========================================================

class Indicador(tk.Canvas):

    def __init__(self, pai, tamanho=110):
        super().__init__(pai, width=tamanho, height=tamanho, bg=pai.cget("bg"),
                         highlightthickness=0)
        self.t = tamanho
        self.angulo = 90
        self.girando = True
        m = 10
        self.create_oval(m, m, tamanho - m, tamanho - m, outline=AZUL_CLARO, width=10)
        self.arco = self.create_arc(m, m, tamanho - m, tamanho - m, start=90, extent=100,
                                    style="arc", outline=AZUL, width=10)
        self._girar()

    def _girar(self):
        if not self.girando or not self.winfo_exists():
            return
        self.angulo = (self.angulo - 18) % 360
        self.itemconfigure(self.arco, start=self.angulo)
        self.after(60, self._girar)

    def _final(self, cor, simbolo):
        self.girando = False
        self.delete("all")
        m = 8
        self.create_oval(m, m, self.t - m, self.t - m, fill=cor, outline="")
        self.create_text(self.t / 2, self.t / 2 + 2, text=simbolo, fill="white",
                         font=(FONTE, int(self.t * 0.38), "bold"))

    def sucesso(self):
        self._final(VERDE, "✓")

    def atencao(self):
        self._final(LARANJA, "!")

    def erro(self):
        self._final(VERMELHO, "✕")


# ==========================================================
# ROSTO DO ARIH (desenhado no monitor)
# ==========================================================

class Rosto:

    def __init__(self, canvas):
        self.c = canvas
        self.g = None
        self.abertura = 1.0     # olhos: 1 aberto, 0 fechado
        self.olhar = 0.0        # -1 esquerda ... 1 direita
        self.boca = 0.0         # 0 fechada ... 1 bem aberta

    def desenhar(self, cx, cy, a, partes_fixas=True):
        """partes_fixas=False: cabeça, visor etc. já estão na imagem de fundo."""
        c = self.c
        c.delete("rosto")
        self.g = (cx, cy, a)
        self._sorrindo = None
        t = ("rosto",)

        if partes_fixas:
            # sombra
            ret_arredondado(c, cx - 0.63 * a, cy - 0.45 * a, cx + 0.69 * a, cy + 0.56 * a,
                            0.28 * a, fill="#050E20", outline="", tags=t)
            # orelhas
            for lado in (-1, 1):
                x1, x2 = sorted((cx + lado * 0.62 * a, cx + lado * 0.74 * a))
                ret_arredondado(c, x1, cy - 0.17 * a, x2, cy + 0.17 * a, 0.05 * a,
                                fill=M_CABECA_SOMBRA, outline="", tags=t)
                c.create_oval(x1 + 0.03 * a, cy - 0.05 * a, x2 - 0.03 * a, cy + 0.05 * a,
                              fill=M_CIANO_ESCURO, outline="", tags=t)
            # haste da antena
            c.create_line(cx, cy - 0.48 * a, cx, cy - 0.63 * a, width=max(3, 0.03 * a),
                          fill=M_CABECA_SOMBRA, capstyle="round", tags=t)
        r = 0.05 * a
        ay = cy - 0.68 * a
        self.halo = c.create_oval(cx - 2 * r, ay - 2 * r, cx + 2 * r, ay + 2 * r,
                                  fill="#123A5E", outline="", tags=t)
        self.antena = c.create_oval(cx - r, ay - r, cx + r, ay + r,
                                    fill=M_CIANO, outline="", tags=t)
        if partes_fixas:
            # cabeça
            ret_arredondado(c, cx - 0.65 * a, cy - 0.5 * a, cx + 0.65 * a, cy + 0.5 * a,
                            0.28 * a, fill=M_CABECA, outline=M_CABECA_SOMBRA,
                            width=max(2, 0.012 * a), tags=t)
            # visor
            ret_arredondado(c, cx - 0.53 * a, cy - 0.35 * a, cx + 0.53 * a, cy + 0.37 * a,
                            0.2 * a, fill=M_VISOR, outline="", tags=t)
            c.create_line(cx - 0.43 * a, cy - 0.20 * a, cx - 0.33 * a, cy - 0.28 * a,
                          fill="#1D3B66", width=max(2, 0.025 * a), capstyle="round", tags=t)
            # bochechas
            for lado in (-1, 1):
                bx, by = cx + lado * 0.37 * a, cy + 0.13 * a
                c.create_oval(bx - 0.06 * a, by - 0.028 * a, bx + 0.06 * a, by + 0.028 * a,
                              fill="#5C3A73", outline="", tags=t)
        # olhos e boca (posição atualizada nas animações)
        self.olhos = [
            c.create_polygon(0, 0, 0, 0, 0, 0, smooth=True, fill=M_CIANO, outline="", tags=t)
            for _ in range(2)
        ]
        self.sorriso = c.create_line(0, 0, 1, 1, smooth=True, fill=M_CIANO,
                                     width=max(3, 0.03 * a), capstyle="round", tags=t)
        self.boca_aberta = c.create_polygon(0, 0, 0, 0, 0, 0, smooth=True, fill=M_CIANO,
                                            outline="", state="hidden", tags=t)
        self.atualizar_olhos()
        self.atualizar_boca()

    def atualizar_olhos(self):
        if not self.g:
            return
        cx, cy, a = self.g
        w = 0.15 * a
        h = max(0.025 * a, 0.21 * a * self.abertura)
        for i, lado in enumerate((-1, 1)):
            ex = cx + lado * 0.23 * a + self.olhar * 0.045 * a
            ey = cy - 0.07 * a
            self.c.coords(self.olhos[i], *pontos_arredondados(
                ex - w / 2, ey - h / 2, ex + w / 2, ey + h / 2, min(w, h) * 0.45))

    def atualizar_boca(self):
        if not self.g:
            return
        cx, cy, a = self.g
        mx, my, meia = cx, cy + 0.19 * a, 0.13 * a
        if self.boca < 0.06:
            if self._sorrindo:
                return           # nada mudou: evita redesenhar
            self._sorrindo = True
            self.c.coords(self.sorriso, mx - meia, my - 0.01 * a, mx, my + 0.06 * a,
                          mx + meia, my - 0.01 * a)
            self.c.itemconfigure(self.sorriso, state="normal")
            self.c.itemconfigure(self.boca_aberta, state="hidden")
            return
        self._sorrindo = False
        h = 0.03 * a + self.boca * 0.15 * a
        L = meia * 0.85
        self.c.coords(self.boca_aberta,
                      mx - L, my, mx - L * 0.5, my - h * 0.22, mx, my - h * 0.28,
                      mx + L * 0.5, my - h * 0.22, mx + L, my,
                      mx + L * 0.55, my + h * 0.8, mx, my + h, mx - L * 0.55, my + h * 0.8)
        self.c.itemconfigure(self.sorriso, state="hidden")
        self.c.itemconfigure(self.boca_aberta, state="normal")


# ==========================================================
# MONITOR: rosto, legenda, etapas e ilustrações
# ==========================================================

# Posição do rosto (cx, cy, altura) e do painel branco, em frações da tela
LAYOUTS = {
    "centro":  ((0.50, 0.44, 0.43), None),
    "lateral": ((0.25, 0.44, 0.37), (0.47, 0.15, 0.95, 0.68)),
    "largo":   ((0.15, 0.44, 0.27), (0.31, 0.15, 0.95, 0.68)),
}


class Monitor:

    def __init__(self, janela, largura, altura):
        self.j = janela
        self.W = largura
        self.H = altura
        self.c = tk.Canvas(janela, width=largura, height=altura, bg=M_FUNDO_1,
                           highlightthickness=0, bd=0, cursor="none")
        self.c.pack(fill="both", expand=True)

        self.rosto = Rosto(self.c)
        self.jobs = []
        self.audio = None
        self.id_fala = 0
        self.falando = False
        self.limite_marca = 0.04 * largura

        # Camadas pré-desenhadas (fundo + cabeça + painel) em imagem
        self.camadas = {}
        self.camadas_pil = {}
        if Image is not None:
            self.fundo_pil = self._render_fundo()
            self.camada = self.c.create_image(0, 0, anchor="nw")
            threading.Thread(target=self._preparar_camadas, daemon=True).start()

        self._desenhar_fundo()
        self._piscar()
        self._olhar_em_volta()
        self._pulsar_antena()

    # ---------------- camadas pré-desenhadas (Pillow) ----------------

    def _aa(self, img, caixa, desenhar, k=2):
        """Desenha com bordas suaves (2x e reduz) só dentro de 'caixa'."""
        W, H = img.size
        x1, y1 = max(0, int(caixa[0]) - 2), max(0, int(caixa[1]) - 2)
        x2, y2 = min(W, int(caixa[2]) + 3), min(H, int(caixa[3]) + 3)
        regiao = img.crop((x1, y1, x2, y2)).resize(((x2 - x1) * k, (y2 - y1) * k), _NEAREST)
        d = ImageDraw.Draw(regiao)

        def P(*v):
            return [(v[i] - (x1 if i % 2 == 0 else y1)) * k for i in range(len(v))]

        desenhar(d, P, k)
        img.paste(regiao.resize((x2 - x1, y2 - y1), _LANCZOS), (x1, y1))

    def _render_fundo(self):
        W, H = self.W, self.H
        img = Image.new("RGB", (W, H), M_FUNDO_1)
        d = ImageDraw.Draw(img)
        faixas = 60
        for i in range(faixas):
            y = H * i / faixas
            d.rectangle([0, int(y), W, int(y + H / faixas + 1)],
                        fill=mesclar_cor(M_FUNDO_1, M_FUNDO_2, i / (faixas - 1)))
        for (x, y, r, cor) in ((0.08, 1.05, 0.55, "#14315B"), (0.95, -0.1, 0.35, "#102A50"),
                               (0.92, 1.0, 0.25, "#163862")):
            d.ellipse([(x - r) * W, y * H - r * W, (x + r) * W, y * H + r * W],
                      outline=cor, width=2)

        y1, y2, raio = 0.775 * H, 0.95 * H, 0.035 * H

        def legenda(d, P, k):
            d.rounded_rectangle(P(0.06 * W, y1 + 6, 0.94 * W, y2 + 6), raio * CANTO * k,
                                fill="#040C1C")
            d.rounded_rectangle(P(0.06 * W, y1, 0.94 * W, y2), raio * CANTO * k,
                                fill=M_LEGENDA, outline=M_LEGENDA_BORDA, width=2 * k)

        self._aa(img, (0.06 * W, y1, 0.94 * W, y2 + 6), legenda)
        return img

    def _render_camada(self, nome):
        W, H = self.W, self.H
        (fx, fy, fa), painel = LAYOUTS[nome]
        cx, cy, a = fx * W, fy * H, fa * H
        img = self.fundo_pil.copy()

        def rr(d, P, k, x1, y1, x2, y2, r, **op):
            if "width" in op:
                op["width"] = int(round(op["width"] * k))
            d.rounded_rectangle(P(x1, y1, x2, y2), r * CANTO * k, **op)

        def linha(d, P, k, x1, y1, x2, y2, largura, cor):
            w = largura * k
            d.line(P(x1, y1, x2, y2), fill=cor, width=int(round(w)))
            for x, y in ((x1, y1), (x2, y2)):
                px, py = P(x, y)
                d.ellipse([px - w / 2, py - w / 2, px + w / 2, py + w / 2], fill=cor)

        def rosto(d, P, k):
            rr(d, P, k, cx - 0.63 * a, cy - 0.45 * a, cx + 0.69 * a, cy + 0.56 * a, 0.28 * a,
               fill="#050E20")
            for lado in (-1, 1):
                x1, x2 = sorted((cx + lado * 0.62 * a, cx + lado * 0.74 * a))
                rr(d, P, k, x1, cy - 0.17 * a, x2, cy + 0.17 * a, 0.05 * a,
                   fill=M_CABECA_SOMBRA)
                d.ellipse(P(x1 + 0.03 * a, cy - 0.05 * a, x2 - 0.03 * a, cy + 0.05 * a),
                          fill=M_CIANO_ESCURO)
            linha(d, P, k, cx, cy - 0.48 * a, cx, cy - 0.63 * a, max(3, 0.03 * a),
                  M_CABECA_SOMBRA)
            rr(d, P, k, cx - 0.65 * a, cy - 0.5 * a, cx + 0.65 * a, cy + 0.5 * a, 0.28 * a,
               fill=M_CABECA, outline=M_CABECA_SOMBRA, width=max(2, 0.012 * a))
            rr(d, P, k, cx - 0.53 * a, cy - 0.35 * a, cx + 0.53 * a, cy + 0.37 * a, 0.2 * a,
               fill=M_VISOR)
            linha(d, P, k, cx - 0.43 * a, cy - 0.20 * a, cx - 0.33 * a, cy - 0.28 * a,
                  max(2, 0.025 * a), "#1D3B66")
            for lado in (-1, 1):
                bx, by = cx + lado * 0.37 * a, cy + 0.13 * a
                d.ellipse(P(bx - 0.06 * a, by - 0.028 * a, bx + 0.06 * a, by + 0.028 * a),
                          fill="#5C3A73")

        self._aa(img, (cx - 0.77 * a, cy - 0.66 * a, cx + 0.77 * a, cy + 0.6 * a), rosto)

        if painel:
            x1, y1, x2, y2 = painel[0] * W, painel[1] * H, painel[2] * W, painel[3] * H

            def cartao(d, P, k):
                rr(d, P, k, x1, y1 + 8, x2, y2 + 8, 0.03 * H, fill="#040C1C")
                rr(d, P, k, x1, y1, x2, y2, 0.03 * H, fill="#FFFFFF")

            self._aa(img, (x1, y1, x2, y2 + 9), cartao)
        return img

    def _preparar_camadas(self):
        """Roda em segundo plano na abertura: deixa as 3 camadas prontas."""
        for nome in LAYOUTS:
            if nome not in self.camadas_pil:
                try:
                    self.camadas_pil[nome] = self._render_camada(nome)
                except Exception as erro:
                    print("Erro ao preparar camada:", erro)

    def _foto_camada(self, nome):
        if nome not in self.camadas:
            pil = self.camadas_pil.pop(nome, None) or self._render_camada(nome)
            self.camadas[nome] = ImageTk.PhotoImage(pil)
        return self.camadas[nome]

    # ---------------- estrutura ----------------

    def _desenhar_fundo(self):
        c, W, H = self.c, self.W, self.H
        y1, y2 = 0.775 * H, 0.95 * H
        if Image is None:      # sem Pillow: desenho direto no canvas (mais pesado)
            faixas = 60
            for i in range(faixas):
                y = H * i / faixas
                c.create_rectangle(0, y, W, y + H / faixas + 1, outline="",
                                   fill=mesclar_cor(M_FUNDO_1, M_FUNDO_2, i / (faixas - 1)))
            for (x, y, r, cor) in ((0.08, 1.05, 0.55, "#14315B"),
                                   (0.95, -0.1, 0.35, "#102A50"),
                                   (0.92, 1.0, 0.25, "#163862")):
                c.create_oval((x - r) * W, y * H - r * W, (x + r) * W, y * H + r * W,
                              outline=cor, width=2)
            ret_arredondado(c, 0.06 * W, y1 + 6, 0.94 * W, y2 + 6, 0.035 * H,
                            fill="#040C1C", outline="")
            ret_arredondado(c, 0.06 * W, y1, 0.94 * W, y2, 0.035 * H,
                            fill=M_LEGENDA, outline=M_LEGENDA_BORDA, width=2)

        r = 0.012 * H
        lx, ly = 0.06 * W + 0.035 * H, (y1 + y2) / 2
        self.ponto_fala = c.create_oval(lx - r, ly - r, lx + r, ly + r,
                                        fill="#24476F", outline="")
        self.legenda = c.create_text(0.5 * W + 0.01 * W, ly, text="", fill=M_TEXTO,
                                     width=0.8 * W, justify="center",
                                     font=(FONTE, int(0.034 * H), "bold"))

    def agendar(self, ms, funcao):
        job = self.c.after(ms, funcao)
        self.jobs.append(job)
        return job

    def _limpar_conteudo(self):
        for job in self.jobs:
            try:
                self.c.after_cancel(job)
            except Exception:
                pass
        self.jobs.clear()
        self.c.delete("conteudo")

    def mostrar(self, titulo, chave=None, fala=None, etapa=None, painel=None,
                painel_largo=False):
        """Troca o conteúdo do monitor e faz o ARIH falar."""
        self._limpar_conteudo()
        W, H = self.W, self.H
        nome = "centro" if not painel else ("largo" if painel_largo else "lateral")
        (fx, fy, fa), caixa = LAYOUTS[nome]

        if Image is not None:
            self.c.itemconfigure(self.camada, image=self._foto_camada(nome))
            self.rosto.desenhar(fx * W, fy * H, fa * H, partes_fixas=False)
        else:
            self.rosto.desenhar(fx * W, fy * H, fa * H)

        if painel:
            x1, y1, x2, y2 = caixa[0] * W, caixa[1] * H, caixa[2] * W, caixa[3] * H
            if Image is None:
                ret_arredondado(self.c, x1, y1 + 8, x2, y2 + 8, 0.03 * H,
                                fill="#040C1C", outline="", tags="conteudo")
                ret_arredondado(self.c, x1, y1, x2, y2, 0.03 * H, fill="#FFFFFF",
                                outline="", tags="conteudo")
            painel(self, x1, y1, x2, y2)

        self._desenhar_etapas(etapa)
        if titulo:
            self.c.create_text(0.5 * W, 0.727 * H, text=titulo, fill=M_TEXTO,
                               font=(FONTE, int(0.042 * H), "bold"), tags="conteudo")

        if fala is None and chave:
            fala = FALAS[chave][0]
        self.falar(fala or "", chave)

    def _desenhar_etapas(self, etapa):
        if etapa is None:
            return
        c, W, H = self.c, self.W, self.H
        escala = 1.0
        while True:      # diminui até não encostar no nome "ARIH" (monitores 4:3)
            fonte = tkfont.Font(family=FONTE, size=max(8, int(0.019 * H * escala)),
                                weight="bold")
            r = 0.02 * H * escala
            espaco = 0.012 * W * escala
            larguras = [2 * r + espaco + fonte.measure(n) + 0.025 * W * escala
                        for n in ETAPAS]
            x = W - 0.04 * W - sum(larguras)
            if x >= self.limite_marca or escala < 0.5:
                break
            escala -= 0.08
        y = 0.075 * H
        anterior = None
        for i, nome in enumerate(ETAPAS):
            cx = x + r
            if anterior is not None:
                c.create_line(anterior, y, cx - r - 0.006 * W, y, fill="#2A4A75",
                              width=3, tags="conteudo")
            if i < etapa:
                fundo, txt, cor_nome, simbolo = VERDE, "white", M_SUAVE, "✓"
            elif i == etapa:
                fundo, txt, cor_nome, simbolo = M_CIANO, M_FUNDO_1, M_TEXTO, str(i + 1)
            else:
                fundo, txt, cor_nome, simbolo = "#1E3A60", M_SUAVE, "#6F86A6", str(i + 1)
            c.create_oval(cx - r, y - r, cx + r, y + r, fill=fundo, outline="", tags="conteudo")
            c.create_text(cx, y, text=simbolo, fill=txt, tags="conteudo",
                          font=(FONTE, max(7, int(0.018 * H * escala)), "bold"))
            c.create_text(cx + r + espaco, y, text=nome, anchor="w", fill=cor_nome,
                          font=fonte, tags="conteudo")
            anterior = cx + r + espaco + fonte.measure(nome) + 0.006 * W
            x += larguras[i]

    # ---------------- fala e legenda ----------------

    def parar_fala(self):
        self.id_fala += 1
        self.falando = False
        if self.audio is not None:
            try:
                if self.audio.poll() is None:
                    self.audio.terminate()
            except Exception:
                pass
        self.audio = None
        self.rosto.boca = 0
        self.rosto.atualizar_boca()
        self.c.itemconfigure(self.ponto_fala, fill="#24476F")

    def falar(self, texto, chave=None):
        self.parar_fala()
        # resumo que fica depois da fala (só para falas da lista LEGENDA_FINAL)
        final = LEGENDA_FINAL.get(chave, texto) if texto == FALAS.get(chave, ("",))[0] \
            else texto
        caminho = caminho_audio(chave, texto)
        if not caminho:
            self.c.itemconfigure(self.legenda, text=final)
            return
        self.c.itemconfigure(self.legenda, text=texto)

        duracao, envelope = analisar_wav(caminho)
        try:
            self.audio = subprocess.Popen(
                ["aplay", "-q", "-D", DISPOSITIVO_AUDIO, caminho],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except Exception as erro:
            print("Erro de áudio:", erro)
            return

        frases = dividir_frases(texto)
        total = sum(len(f) for f in frases)
        limites, soma = [], 0
        for f in frases:
            soma += len(f)
            limites.append(soma / total)

        meu_id = self.id_fala
        inicio = time.monotonic() + 0.08      # atraso aproximado do aplay
        self.falando = True
        estado = {"frase": -1}

        def quadro():
            if meu_id != self.id_fala:
                return
            t = max(0.0, time.monotonic() - inicio)
            acabou = (self.audio is None or self.audio.poll() is not None) or t > duracao + 0.6

            if acabou:
                self.falando = False
                self.rosto.boca = 0
                self.rosto.atualizar_boca()
                self.c.itemconfigure(self.legenda, text=final)
                self.c.itemconfigure(self.ponto_fala, fill="#24476F")
                return

            # legenda: mostra a frase que está sendo dita
            if len(frases) > 1:
                fracao = min(1.0, t / max(duracao, 0.1))
                i = next((k for k, lim in enumerate(limites) if fracao <= lim), len(frases) - 1)
                if i != estado["frase"]:
                    estado["frase"] = i
                    self.c.itemconfigure(self.legenda, text=frases[i])

            # boca acompanha o volume do áudio
            if envelope:
                k = int(t / 0.04)
                alvo = envelope[k] if k < len(envelope) else 0
            else:
                alvo = 0.5 + 0.45 * math.sin(t * 15)
            self.rosto.boca = 0.5 * self.rosto.boca + 0.5 * alvo
            self.rosto.atualizar_boca()

            pulso = 0.5 + 0.5 * math.sin(t * 9)
            self.c.itemconfigure(self.ponto_fala,
                                 fill=mesclar_cor(M_CIANO_ESCURO, M_CIANO, pulso))
            self.c.after(50, quadro)          # 20 quadros/s: suficiente para a boca

        self.c.after(50, quadro)

    # ---------------- animações contínuas do rosto ----------------

    def _piscar(self):
        sequencia = [0.55, 0.12, 0.05, 0.35, 0.8, 1.0]

        def passo(i=0):
            if i < len(sequencia):
                self.rosto.abertura = sequencia[i]
                self.rosto.atualizar_olhos()
                self.c.after(40, lambda: passo(i + 1))
            else:
                self.c.after(random.randint(2500, 5500), self._piscar)

        passo()

    def _olhar_em_volta(self):
        self.rosto.olhar = random.choice([0, 0, 0, -0.8, 0.8])
        self.rosto.atualizar_olhos()
        self.c.after(random.randint(2500, 6000), self._olhar_em_volta)

    def _pulsar_antena(self, fase=0.0):
        if self.rosto.g:
            velocidade = 0.55 if self.falando else 0.2
            fase += velocidade
            t = 0.5 + 0.5 * math.sin(fase)
            self.c.itemconfigure(self.rosto.antena, fill=mesclar_cor(M_CIANO_ESCURO, M_CIANO, t))
            self.c.itemconfigure(self.rosto.halo, fill=mesclar_cor("#0D2440", "#1C5A7E", t))
        self.c.after(100, lambda: self._pulsar_antena(fase))


# ==========================================================
# ILUSTRAÇÕES DAS MEDIÇÕES (painel do monitor)
# ==========================================================
# O painel tem duas partes: à esquerda a cena (o totem e o paciente) e à
# direita os PASSOS numerados. O passo atual fica em destaque e a cena
# mostra exatamente aquele passo; depois passa para o próximo, em ciclo.
#
# As cenas são desenhadas num espaço de 400 x 400 e ampliadas para caber.
# As posições das peças do totem seguem o desenho do projeto: sensor de
# altura no topo do mastro, plataforma com as marcas dos pés e a balança,
# sensor de dedo no painel superior, desenho da mão (temperatura) no lado
# direito e suporte de braço com a cadeira do lado esquerdo (pressão).

PELE = "#FFCFB0"
PELE_ESCURA = "#E8A983"
ROUPA = "#5E9FDB"
ROUPA_ESCURA = "#4A86C0"
CALCA = "#3D5874"

TOT_CORPO = "#E9ECEF"
TOT_BORDA = "#4B5563"
TOT_ESCURO = "#2B2F36"
TOT_TELA = "#5B8FD8"
TOT_PLATAFORMA = "#3A3F46"
AMARELO = "#F4B400"
VISOR_BALANCA = "#BFF3FA"
VERMELHO_SENSOR = "#E53935"
CADEIRA = "#C2501B"
CADEIRA_BORDA = "#7A3110"
DESTAQUE = "#F59E0B"

DURACAO_PASSO = 2.8     # segundos em cada passo

PASSOS = {
    "altura": [
        "Step onto the platform, facing the monitor.",
        "Stand in the center of the platform.",
        "Keep your back straight and look forward.",
        "Stay still while the sensor measures.",
    ],
    "peso": [
        "Step onto the platform.",
        "Stand in the center, without leaning on anything.",
        "Stay still until your weight appears.",
    ],
    "temperatura": [
        "Place your hand on the hand drawing, on the right side of the kiosk.",
        "Keep your wrist over the red circle.",
        "Keep your arm still until it finishes.",
    ],
    "oximetria": [
        "Use your index finger.",
        "Place your finger on the sensor on the panel.",
        "Do not press or move your finger.",
        "Wait about 20 seconds.",
    ],
    "pressao": [
        "Sit on the chair next to the kiosk.",
        "Back supported, feet on the floor and legs uncrossed.",
        "Rest your arm on the support, at heart level.",
        "Put the cuff above your elbow.",
        "Tap I AM READY and do not talk or move." if USAR_START_OMRON
        else "Press START and do not talk or move.",
    ],
}


def suave(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


class Cena:
    """Desenha no espaço 400 x 400 da cena e move grupos de peças."""

    def __init__(self, mon, x1, y1, x2, y2):
        self.c = mon.c
        self.s = min((x2 - x1) / 400, (y2 - y1) / 400) * 0.96
        self.ox = (x1 + x2) / 2 - 200 * self.s
        self.oy = (y1 + y2) / 2 - 200 * self.s
        self.desloc = {}
        self.anel = None

    def P(self, *v):
        return [self.ox + v[i] * self.s if i % 2 == 0 else self.oy + v[i] * self.s
                for i in range(len(v))]

    def _tags(self, grupo):
        return ("conteudo", grupo) if grupo else ("conteudo",)

    def ret(self, x1, y1, x2, y2, r=0, grupo=None, borda=None, largura=2, **op):
        op.setdefault("outline", borda or "")
        op["width"] = max(1, largura * self.s) if borda else 1
        if r:
            return ret_arredondado(self.c, *self.P(x1, y1, x2, y2), r * self.s,
                                   tags=self._tags(grupo), **op)
        return self.c.create_rectangle(*self.P(x1, y1, x2, y2), tags=self._tags(grupo), **op)

    def oval(self, cx, cy, rx, ry=None, grupo=None, largura=None, **op):
        ry = rx if ry is None else ry
        if largura:
            op["width"] = max(1, largura * self.s)
        op.setdefault("outline", "")
        return self.c.create_oval(*self.P(cx - rx, cy - ry, cx + rx, cy + ry),
                                  tags=self._tags(grupo), **op)

    def linha(self, *pts, grupo=None, largura=2, **op):
        op.setdefault("capstyle", "round")
        return self.c.create_line(*self.P(*pts), width=max(1, largura * self.s),
                                  tags=self._tags(grupo), **op)

    def poli(self, *pts, grupo=None, **op):
        op.setdefault("outline", "")
        return self.c.create_polygon(*self.P(*pts), tags=self._tags(grupo), **op)

    def texto(self, x, y, txt, tam, grupo=None, negrito=True, **op):
        fonte = (FONTE, max(7, int(tam * self.s)), "bold" if negrito else "normal")
        return self.c.create_text(*self.P(x, y), text=txt, font=fonte,
                                  tags=self._tags(grupo), **op)

    def mover(self, grupo, dx, dy=0):
        """Posiciona o grupo com deslocamento (dx, dy) em relação ao desenho original."""
        ax, ay = self.desloc.get(grupo, (0, 0))
        if (dx, dy) != (ax, ay):
            self.c.move(grupo, (dx - ax) * self.s, (dy - ay) * self.s)
            self.desloc[grupo] = (dx, dy)

    def mostrar(self, grupo, visivel):
        self.c.itemconfigure(grupo, state="normal" if visivel else "hidden")

    def destacar(self, cx, cy, r, t):
        """Anel laranja pulsando em volta do que o paciente deve olhar."""
        if self.anel is None:
            self.anel = self.c.create_oval(0, 0, 1, 1, outline=DESTAQUE,
                                           width=max(3, 4 * self.s), tags="conteudo")
        if cx is None:
            self.c.itemconfigure(self.anel, state="hidden")
            return
        rr = r * (1 + 0.1 * math.sin(t * 7))
        self.c.coords(self.anel, *self.P(cx - rr, cy - rr, cx + rr, cy + rr))
        self.c.itemconfigure(self.anel, state="normal")
        self.c.tag_raise(self.anel)

    def check(self, x, y, grupo):
        self.oval(x, y, 13, grupo=grupo, fill=VERDE)
        self.texto(x, y + 1, "✓", 14, grupo=grupo, fill="white")


def painel_com_passos(chave, desenhar_cena, fase_fixa=None):
    """Cria o painel: cena à esquerda + passos numerados à direita.
    fase_fixa=-1 deixa a cena parada no último passo (telas de 'medindo')."""
    passos = PASSOS[chave]

    def painel(mon, x1, y1, x2, y2):
        c, H = mon.c, mon.H
        divisao = x1 + (x2 - x1) * 0.5
        cena = Cena(mon, x1 + 0.015 * H, y1 + 0.015 * H, divisao, y2 - 0.015 * H)
        atualizar = desenhar_cena(cena)

        c.create_line(divisao, y1 + 0.04 * H, divisao, y2 - 0.04 * H, fill="#E3EAF2",
                      width=2, tags="conteudo")

        # lista de passos, centralizada na vertical; a fonte diminui até caber
        xl = divisao + 0.03 * H
        for escala in (1.0, 0.92, 0.85, 0.78, 0.72):
            c.delete("passos")
            r = 0.021 * H * escala
            largura_txt = x2 - xl - 2 * r - 0.05 * H
            fonte = (FONTE, int(0.022 * H * escala), "bold")
            folga = 0.03 * H * escala
            itens, y = [], 0
            for i, passo in enumerate(passos):
                circ = c.create_oval(xl, y, xl + 2 * r, y + 2 * r, outline="",
                                     tags=("conteudo", "passos"))
                num = c.create_text(xl + r, y + r, text=str(i + 1),
                                    tags=("conteudo", "passos"),
                                    font=(FONTE, int(0.019 * H * escala), "bold"))
                txt = c.create_text(xl + 2 * r + 0.016 * H, y, text=passo, anchor="nw",
                                    width=largura_txt, font=fonte,
                                    tags=("conteudo", "passos"))
                caixa = c.bbox(txt)
                altura = max(2 * r, caixa[3] - caixa[1])
                if caixa[3] - caixa[1] < 2 * r:          # uma linha: centraliza no círculo
                    c.move(txt, 0, r - (caixa[3] - caixa[1]) / 2)
                itens.append((circ, num, txt, y))
                y += altura + folga
            total = y - folga
            if total <= (y2 - y1) - 0.06 * H:
                break
        deslocar = y1 + ((y2 - y1) - total) / 2
        c.move("passos", 0, deslocar)

        def marcar(atual):
            for i, (circ, num, txt, _) in enumerate(itens):
                if i < atual:
                    c.itemconfigure(circ, fill=VERDE)
                    c.itemconfigure(num, text="✓", fill="white")
                    c.itemconfigure(txt, fill=T_SUAVE)
                elif i == atual:
                    c.itemconfigure(circ, fill=AZUL)
                    c.itemconfigure(num, text=str(i + 1), fill="white")
                    c.itemconfigure(txt, fill=T_TEXTO)
                else:
                    c.itemconfigure(circ, fill="#E3EAF2")
                    c.itemconfigure(num, text=str(i + 1), fill="#9AA8B8")
                    c.itemconfigure(txt, fill="#A7B3C2")

        inicio = time.monotonic()
        estado = {"fase": None}

        def quadro():
            t = time.monotonic() - inicio
            if fase_fixa is None:
                fase = int(t / DURACAO_PASSO) % len(passos)
            else:
                fase = fase_fixa % len(passos)
            tf = (t % DURACAO_PASSO) / DURACAO_PASSO
            nova = fase != estado["fase"]
            if nova:
                estado["fase"] = fase
                marcar(fase)
            atualizar(fase, tf, t, nova)
            mon.agendar(100, quadro)       # 10 quadros/s: leve para a Raspberry

        quadro()

    return painel


# ---------------- altura e peso: plataforma vista de lado ----------------

def _cena_plataforma(cena, modo):
    C = cena
    C.linha(10, 374, 390, 374, largura=3, fill="#B8C4D0")

    # totem de perfil (à direita)
    C.ret(268, 150, 318, 374, borda=TOT_BORDA, fill=TOT_CORPO)
    C.ret(268, 118, 318, 150, borda=TOT_BORDA, fill=TOT_CORPO)
    C.ret(287, 104, 299, 118, fill="#9AA3AD")
    C.ret(284, 40, 302, 104, r=4, fill=TOT_ESCURO)
    C.ret(289, 6, 297, 40, borda=TOT_BORDA, largura=1.5, fill=TOT_CORPO)
    if USAR_ALTURA:                     # braço com o sensor de altura
        C.ret(176, 6, 297, 16, borda=TOT_BORDA, largura=1.5, fill=TOT_CORPO)
        C.ret(170, 14, 196, 26, r=3, fill=VERMELHO_SENSOR)
        C.texto(140, 20, "SENSOR", 10, fill=VERMELHO_SENSOR, anchor="e")

    # plataforma (sem marcas no chão) e visor da balança
    C.ret(116, 354, 268, 374, r=6, fill=TOT_PLATAFORMA)
    C.ret(228, 359, 258, 368, r=2, fill=VISOR_BALANCA)

    # paciente (de perfil, olhando para o totem)
    g = "pessoa"
    C.linha(178, 212, 177, 346, grupo=g, largura=13, fill=CALCA)
    C.linha(190, 212, 191, 346, grupo=g, largura=13, fill=CALCA)
    C.ret(170, 342, 206, 352, r=4, grupo=g, fill=TOT_ESCURO)
    C.ret(166, 124, 200, 214, r=12, grupo=g, fill=ROUPA)
    C.ret(178, 116, 188, 128, grupo=g, fill=PELE)
    C.oval(183, 99, 19, grupo=g, fill=PELE)
    C.poli(166, 94, 172, 80, 190, 78, 200, 88, 184, 86, grupo=g, fill="#5A3E2B",
           smooth=True)
    C.oval(193, 97, 2.2, grupo=g, fill=TOT_ESCURO)
    C.linha(183, 132, 187, 204, grupo=g, largura=11, fill=ROUPA_ESCURA)
    C.oval(187, 209, 6, grupo=g, fill=PELE)

    # extras de cada modo
    feixe = C.linha(183, 28, 183, 78, largura=3, fill="#20B5C6", dash=(6, 4))
    C.linha(120, 80, 120, 352, grupo="seta", largura=3, fill=VERDE, arrow="both",
            arrowshape=(12 * C.s, 14 * C.s, 5 * C.s))
    C.check(146, 150, "postura")
    C.ret(26, 248, 128, 292, r=10, grupo="balao", fill="#1D2A3A")
    C.linha(128, 280, 232, 362, grupo="balao", largura=2, fill="#1D2A3A")
    numero = C.texto(77, 270, "--,- kg", 16, grupo="balao", fill="#7CF0A0")

    def atualizar(fase, tf, t, nova):
        if nova:
            C.mostrar(feixe, modo == "altura" and fase == 3)
            C.mostrar("seta", modo == "altura" and fase == 3)
            C.mostrar("postura", modo == "altura" and fase == 2)
            C.mostrar("balao", modo == "peso" and fase == 2)

        # passo 1: entra na plataforma
        C.mover("pessoa", -150 * (1 - suave(tf / 0.7)) if fase == 0 else 0)

        if fase == 1:                                   # pés no centro da plataforma
            C.destacar(188, 350, 40, t)
        elif modo == "altura" and fase == 2:            # postura
            C.destacar(183, 150, 76, t)
        elif modo == "altura" and fase == 3:            # sensor medindo
            C.c.itemconfigure(feixe, dashoffset=int(t * 20) % 10)
            C.destacar(183, 20, 26, t)
        elif modo == "peso" and fase == 2:              # peso no visor
            valor = 72.4 * suave(tf / 0.6)
            C.c.itemconfigure(numero, text=f"{valor:.1f} kg")
            C.destacar(243, 363, 22, t)
        else:
            C.destacar(None, 0, 0, t)

    return atualizar


def cena_altura(cena):
    return _cena_plataforma(cena, "altura")


def cena_peso(cena):
    return _cena_plataforma(cena, "peso")


# ---------------- temperatura: desenho da mão no lado direito ----------------

def _desenho_mao(C, grupo, cor, borda=None):
    largura = 2 if borda else 1
    C.ret(181, 16, 219, 176, grupo=grupo, borda=borda, largura=largura, fill=cor)
    C.ret(166, 168, 234, 252, r=14, grupo=grupo, borda=borda, largura=largura, fill=cor)
    for i, x in enumerate((174, 191, 208, 225)):
        fim = 318 - abs(i - 1.5) * 13
        C.ret(x - 7.5, 240, x + 7.5, fim, r=7, grupo=grupo, borda=borda,
              largura=largura, fill=cor)
    C.linha(172, 192, 144, 236, grupo=grupo, largura=15, fill=cor)


def cena_temperatura(cena):
    C = cena
    C.ret(40, 6, 360, 394, r=12, borda=TOT_BORDA, largura=3, fill=TOT_CORPO)
    C.texto(200, 380, "RIGHT SIDE OF THE KIOSK", 11, fill="#8592A3")

    # marcação fixa no totem (preta) com o círculo vermelho do sensor
    _desenho_mao(C, "marca", TOT_ESCURO)
    circulo = C.oval(200, 140, 29, fill="#FFFFFF", outline=VERMELHO_SENSOR, largura=6)

    # mão do paciente
    _desenho_mao(C, "mao", PELE, borda=PELE_ESCURA)
    C.mostrar("mao", False)

    ondas = []
    for raio in (40, 54):
        for inicio in (130, 310):
            ondas.append(C.c.create_arc(*C.P(200 - raio, 140 - raio, 200 + raio, 140 + raio),
                                        start=inicio, extent=100, style="arc",
                                        outline=VERMELHO_SENSOR, width=max(2, 4 * C.s),
                                        tags="conteudo"))
    C.check(290, 140, "ok")

    def atualizar(fase, tf, t, nova):
        if nova:
            C.mostrar("mao", fase >= 1)
            C.mostrar("ok", fase == 2)
            C.c.tag_raise(circulo)
        if fase == 0:                       # mostra o desenho; a mão chega e encosta
            C.mostrar("mao", tf > 0.45)
            C.mover("mao", 0, -24 * (1 - suave((tf - 0.45) / 0.4)))
            C.c.tag_raise(circulo)
            C.destacar(200, 190, 140, t)
        else:
            C.mover("mao", 0, 0)
        if fase == 1:
            C.destacar(200, 140, 40, t)     # pulso no círculo vermelho
        elif fase == 2:
            C.destacar(None, 0, 0, t)
        for i, item in enumerate(ondas):
            C.c.itemconfigure(item, state="normal" if fase == 2 and
                              (int(t * 3) % 3) > i // 2 else "hidden")

    return atualizar


# ---------------- oximetria: sensor de dedo no painel superior ----------------

def _pontos_coracao(cx, cy, t):
    pts = []
    for i in range(30):
        a = 2 * math.pi * i / 30
        x = 16 * math.sin(a) ** 3
        y = -(13 * math.cos(a) - 5 * math.cos(2 * a) - 2 * math.cos(3 * a) - math.cos(4 * a))
        pts += [cx + x * t, cy + y * t]
    return pts


def cena_oximetria(cena):
    C = cena
    C.ret(16, 40, 384, 316, r=12, borda=TOT_BORDA, largura=3, fill=TOT_CORPO)
    C.texto(200, 62, "KIOSK PANEL", 11, fill="#8592A3")
    C.ret(70, 120, 170, 250, r=16, fill=TOT_ESCURO)
    C.oval(120, 182, 15, 30, fill="#7B8591")
    C.texto(120, 106, "SENSOR", 10, fill=TOT_BORDA)

    luz = C.oval(121, 176, 7, fill="#FF5A50")

    # mão vista de cima (como o emoji ☝): indicador esticado até o sensor,
    # polegar à esquerda e os outros dedos dobrados à direita
    g = "mao"
    C.ret(110, 326, 180, 352, r=6, grupo=g, fill=ROUPA)                   # manga
    C.poli(110, 178, 111, 167, 121, 162, 131, 167, 132, 178,              # ponta do indicador
           132, 236, 136, 231, 147, 230, 151, 239,                         # dedo médio dobrado
           155, 234, 165, 234, 169, 243,                                   # anelar
           172, 241, 181, 243, 185, 254,                                   # mindinho
           187, 278, 182, 306, 172, 330, 116, 330, 112, 314,               # lado da mão / pulso
           103, 298, 90, 281, 83, 262, 86, 250, 95, 249, 106, 259,         # polegar
           110, 262, 110, 236,
           grupo=g, fill=PELE, outline=PELE_ESCURA, width=max(1, 2 * C.s), smooth=True)
    C.ret(114, 167, 128, 181, r=5, grupo=g, fill="#FFE3D3")                # unha
    for x1, y1, x2, y2 in ((114, 207, 128, 207),                           # dobra do indicador
                           (150, 243, 148, 262), (166, 247, 164, 264),     # dedos dobrados
                           (99, 266, 110, 284)):                           # polegar
        C.linha(x1, y1, x2, y2, grupo=g, largura=1.5, fill=PELE_ESCURA)

    # medindo: coração batendo e barra de progresso ao lado do sensor
    coracao = C.poli(*_pontos_coracao(268, 168, 2.0), fill="#E5534B", smooth=True)
    trilho = C.ret(206, 230, 330, 242, r=6, fill="#D5DEE8")
    barra = C.ret(206, 230, 207, 242, r=6, fill=VERDE)

    def atualizar(fase, tf, t, nova):
        if nova:
            C.mostrar(luz, fase >= 2)
            C.mostrar(coracao, fase == 3)
            C.mostrar(barra, fase == 3)
            C.mostrar(trilho, fase == 3)
            C.c.tag_raise(luz)
        if fase == 0:
            C.mover(g, 0, 40)
            C.destacar(121, 212, 24, t)                 # ponta do indicador
        elif fase == 1:
            C.mover(g, 0, 40 * (1 - suave(tf / 0.7)))  # dedo sobe até o sensor
            C.destacar(121, 178, 44, t)
        else:
            C.mover(g, 0, 0)
            C.destacar(*((121, 200, 62) if fase == 2 else (None, 0, 0)), t)
        if fase >= 2:
            C.c.itemconfigure(luz, fill="#FF5A50" if int(t * 3) % 2 else "#B3261E")
        if fase == 3:
            batida = 1.18 if int(t * 1.5 * 6) % 6 == 0 else 1.0
            C.c.coords(coracao, *C.P(*_pontos_coracao(268, 168, 2.0 * batida)))
            C.c.coords(barra, *pontos_arredondados(*C.P(206, 230, 206 + 124 * tf, 242),
                                                   6 * C.s))

    return atualizar


# ---------------- pressão: sentado na cadeira, braço no suporte ----------------

def cena_pressao(cena):
    C = cena
    C.linha(6, 376, 394, 376, largura=3, fill="#B8C4D0")

    # totem de frente (à direita), como no desenho do projeto
    C.ret(262, 356, 338, 376, r=6, fill=TOT_PLATAFORMA)
    C.ret(258, 186, 342, 356, borda=TOT_BORDA, fill=TOT_CORPO)
    C.ret(258, 132, 342, 186, borda=TOT_BORDA, fill=TOT_CORPO)
    C.ret(266, 150, 278, 164, r=2, fill=TOT_ESCURO)
    C.ret(286, 146, 316, 168, borda=TOT_BORDA, largura=1, fill="#FFFFFF")
    C.ret(324, 153, 334, 161, fill=VERMELHO_SENSOR)
    C.ret(326, 210, 334, 222, fill=TOT_ESCURO)
    C.oval(330, 230, 6, fill="#FFFFFF", outline=VERMELHO_SENSOR, largura=2)
    C.ret(324, 238, 336, 262, r=3, fill=TOT_ESCURO)
    C.ret(292, 118, 308, 132, fill="#9AA3AD")
    C.ret(250, 58, 350, 118, r=5, fill=TOT_ESCURO)
    C.ret(256, 64, 344, 112, fill=TOT_TELA)
    C.oval(286, 82, 3.5, fill=TOT_ESCURO)
    C.oval(314, 82, 3.5, fill=TOT_ESCURO)
    C.linha(284, 94, 300, 103, 316, 94, largura=2.5, fill=TOT_ESCURO, smooth=True)
    C.ret(296, 18, 304, 58, borda=TOT_BORDA, largura=1.5, fill=TOT_CORPO)
    C.ret(294, 40, 306, 48, fill=VERMELHO_SENSOR)

    # suporte de braço saindo do totem
    C.ret(186, 236, 258, 246, r=3, fill="#6B7280")

    # cadeira
    C.ret(48, 162, 78, 262, r=12, borda=CADEIRA_BORDA, fill=CADEIRA)
    C.ret(56, 256, 162, 272, r=7, borda=CADEIRA_BORDA, fill=CADEIRA)
    C.ret(104, 272, 114, 360, fill=CADEIRA_BORDA)
    C.linha(64, 364, 156, 364, largura=6, fill=CADEIRA_BORDA)
    for x in (64, 110, 156):
        C.oval(x, 370, 5.5, fill=CADEIRA_BORDA)

    # paciente sentado, de lado, virado para o totem
    C.ret(150, 254, 172, 366, r=8, fill=CALCA)
    C.ret(150, 362, 194, 376, r=5, fill=TOT_ESCURO)
    C.ret(82, 240, 168, 266, r=11, fill=CALCA)
    C.ret(72, 150, 112, 258, r=13, fill=ROUPA)
    C.ret(86, 140, 98, 154, fill=PELE)
    C.oval(92, 128, 18, fill=PELE)
    C.poli(74, 124, 80, 108, 98, 106, 110, 116, 94, 114, fill="#5A3E2B", smooth=True)
    C.oval(101, 126, 2.2, fill=TOT_ESCURO)
    C.linha(98, 162, 140, 226, largura=13, fill=ROUPA_ESCURA)       # braço
    C.linha(140, 228, 232, 230, largura=11, fill=PELE)             # antebraço no suporte
    C.oval(238, 230, 7, fill=PELE)

    # manguito com mangueira até o aparelho
    C.linha(124, 202, 172, 196, 196, 214, largura=2, fill=TOT_ESCURO, smooth=True)
    manguito = C.linha(108, 177, 128, 207, largura=21, fill="#3E5C7A", capstyle="butt")
    C.ret(188, 194, 236, 222, r=4, borda=TOT_BORDA, largura=1.5, fill="#FFFFFF")
    C.ret(192, 198, 218, 210, fill="#D9E8D2")
    C.oval(228, 215, 4.5, fill=AZUL)
    C.texto(212, 186, "START", 7, fill=AZUL)

    # balão "sem falar"
    C.ret(116, 92, 196, 118, r=10, grupo="balao", fill="#FFFFFF", borda="#A7B3C2")
    C.texto(156, 105, "no talking", 10, grupo="balao", fill=T_SUAVE)
    C.check(70, 206, "costas")
    C.check(178, 352, "pes")

    alvos = {0: (106, 250, 70), 2: (205, 238, 40), 3: (118, 192, 26)}

    def atualizar(fase, tf, t, nova):
        if nova:
            C.mostrar("balao", fase == 4)
            C.mostrar("costas", fase == 1)
            C.mostrar("pes", fase == 1)
            C.c.itemconfigure(manguito, width=max(1, 21 * C.s))
        if fase in alvos:
            C.destacar(*alvos[fase], t)
        elif fase == 1:                                  # costas, depois pés
            C.destacar(*((66, 210, 34) if tf < 0.5 else (172, 366, 30)), t)
        elif fase == 4:
            if tf < 0.35:
                C.destacar(228, 215, 14, t)              # botão START
            else:
                C.destacar(None, 0, 0, t)
                cheio = 0.5 + 0.5 * math.sin(t * 5)
                C.c.itemconfigure(manguito, width=max(1, (21 + 6 * cheio) * C.s))

    return atualizar


ILUSTRACOES = {
    chave: painel_com_passos(chave, cena)
    for chave, cena in (("altura", cena_altura), ("peso", cena_peso),
                        ("temperatura", cena_temperatura), ("oximetria", cena_oximetria),
                        ("pressao", cena_pressao))
}
# Nas telas de "medindo", a cena fica parada no último passo
ILUSTRACOES_MEDINDO = {
    chave: painel_com_passos(chave, cena, fase_fixa=-1)
    for chave, cena in (("altura", cena_altura), ("peso", cena_peso),
                        ("temperatura", cena_temperatura), ("oximetria", cena_oximetria),
                        ("pressao", cena_pressao))
}


def painel_resumo(mon, x1, y1, x2, y2):
    """Resumo em duas colunas. Diminui a fonte até tudo caber no painel."""
    c, H = mon.c, mon.H
    margem = 0.035 * H
    util = x2 - x1 - 3 * margem
    larguras = [util * 0.53, util * 0.47]
    grupos = [[], []]
    coluna = 0
    for linha in linhas_resumo():
        if linha[0] is None:          # separador: dados pessoais+questionário | medições
            if grupos[0] and len(grupos[0]) >= 7:
                coluna = 1
            continue
        grupos[coluna].append(linha)

    for tam in range(int(0.023 * H), 9, -1):
        c.delete("resumo")
        fonte_rot = tkfont.Font(family=FONTE, size=tam, weight="bold")
        cabe = True
        for i, grupo in enumerate(grupos):
            largura_col = larguras[i]
            maior_rotulo = max(fonte_rot.measure(r) for r, _ in grupo)
            x = x1 + margem + (larguras[0] + margem if i else 0)
            y = y1 + margem
            for rotulo, valor in grupo:
                c.create_text(x, y, text=rotulo, anchor="nw", fill=T_SUAVE,
                              font=fonte_rot, tags=("conteudo", "resumo"))
                item = c.create_text(x + maior_rotulo + 0.015 * H, y, text=valor,
                                     anchor="nw", fill=T_TEXTO, font=(FONTE, tam),
                                     width=largura_col - maior_rotulo - 0.015 * H,
                                     tags=("conteudo", "resumo"))
                y = c.bbox(item)[3] + tam * 0.7
            if y > y2 - margem * 0.6:
                cabe = False
        if cabe:
            break


def _valor(v, sufixo="", vazio="NA"):
    if v is None or v == "" or v == []:
        return vazio
    if isinstance(v, list):
        return ", ".join(v)
    if isinstance(v, float):
        v = f"{v:.2f}".rstrip("0").rstrip(".")
    return f"{v}{sufixo}"


def linhas_resumo():
    p = paciente
    pressao = None
    if p["pressao_sistolica"] is not None:
        pressao = f"{p['pressao_sistolica']}/{p['pressao_diastolica']} mmHg"
    return [
        ("Name", _valor(p["nome"])),
        ("CPF", _valor(p["cpf"])),
        ("Date of birth", _valor(p["data_nascimento"])),
        (None, None),
        ("Symptoms", _valor(p["sintomas"], vazio="None")),
        ("Conditions", _valor(p["condicoes"], vazio="None")),
        ("Medications", _valor(p["medicamentos"], vazio="None")),
        ("Allergies", _valor(p["alergias"], vazio="None")),
        (None, None),
        ("Height", _valor(p["altura"], " m")),
        ("Weight", _valor(p["peso"], " kg")),
        ("Temperature", _valor(p["temperatura"], " °C")),
        ("SpO₂ / BPM", f"{_valor(p['spo2'], '%')}  ·  {_valor(p['bpm'], ' bpm')}"),
        ("Blood pressure", _valor(pressao)),
    ]


# ==========================================================
# PRESSÃO SIMULADA (enquanto o Omron não está disponível)
# ==========================================================

class LeitorPressaoSimulado:
    """Mesma interface do LeitorOmron: ler(progresso) e parar()."""

    def __init__(self):
        self._parar = threading.Event()

    def parar(self):
        self._parar.set()

    def ler(self, progresso):
        for mensagem, segundos in (("Inflating the cuff...", 1.2),
                                   ("Measuring blood pressure...", 1.5),
                                   ("Reading the device display...", 0.8)):
            progresso(mensagem + "  (simulation)")
            if self._parar.wait(segundos):
                return None
        return {"SYS": random.randint(108, 132), "DIA": random.randint(68, 86),
                "PULSE": random.randint(62, 88)}


# ==========================================================
# BOTÃO DE EMERGÊNCIA - aviso vermelho no canto das duas telas
# ==========================================================

_start_omron = None


_omron_trava = threading.Lock()
_omron_ligado_ate = 0.0   # até quando o Omron pode estar ligado (time.monotonic)


def _apertar_start_uma_vez():
    global _start_omron
    if _start_omron is None:
        from gpiozero import OutputDevice
        _start_omron = OutputDevice(PINO_START_OMRON, active_high=True,
                                    initial_value=False)
    _start_omron.on()
    time.sleep(TEMPO_APERTO_START)
    _start_omron.off()


def omron_ligado():
    """True se o Omron ainda pode estar ligado de uma medição anterior."""
    return time.monotonic() < _omron_ligado_ate


def omron_terminou():
    """Medição terminou (resultado ou erro): o aparelho continua ligado
    mostrando o visor e desliga sozinho depois de OMRON_DESLIGA_SOZINHO_S."""
    global _omron_ligado_ate
    if _omron_ligado_ate:
        _omron_ligado_ate = time.monotonic() + OMRON_DESLIGA_SOZINHO_S


def desligar_omron():
    """Aperta START uma vez para DESLIGAR o Omron (sem travar a tela)."""
    def apertar():
        global _omron_ligado_ate
        with _omron_trava:
            try:
                _apertar_start_uma_vez()
                _omron_ligado_ate = 0.0
                print("[pressão] START apertado para DESLIGAR o Omron", flush=True)
            except Exception as erro:
                print("[pressão] AVISO: não consegui desligar o Omron:", erro, flush=True)
    threading.Thread(target=apertar, daemon=True).start()


def apertar_start_omron():
    """"Aperta" o START do Omron pelo optoacoplador para LIGAR (sem travar a tela)."""
    def apertar():
        global _omron_ligado_ate
        with _omron_trava:
            try:
                _apertar_start_uma_vez()
                _omron_ligado_ate = (time.monotonic() + DURACAO_MAX_MEDICAO_S
                                     + OMRON_DESLIGA_SOZINHO_S)
                print("[pressão] START do Omron acionado (LIGAR)", flush=True)
            except Exception as erro:
                print("[pressão] AVISO: não consegui acionar o START do Omron:", erro,
                      flush=True)
    threading.Thread(target=apertar, daemon=True).start()


def arquivo_sirene():
    """Cria (uma vez) audios/aviso_emergencia.wav: "plim-plom" suave de chamada,
    como campainha de enfermaria (~1,4 s)."""
    caminho = os.path.join(PASTA_AUDIO, "aviso_emergencia.wav")
    if os.path.exists(caminho):
        return caminho
    import math
    import struct
    import wave
    taxa = 22050
    notas = ((0.00, 988), (0.45, 784))            # Si -> Sol, duas notas de sino
    total = int(taxa * 1.4)
    amostras = []
    for i in range(total):
        t = i / taxa
        v = 0.0
        for inicio, freq in notas:
            d = t - inicio
            if d >= 0:
                env = math.exp(-d * 4.0) * min(1.0, d * 400)   # ataque rápido, some aos poucos
                v += env * (math.sin(2 * math.pi * freq * d)
                            + 0.25 * math.sin(2 * math.pi * 2 * freq * d))
        amostras.append(int(max(-1, min(1, 0.45 * v)) * 32000))
    os.makedirs(PASTA_AUDIO, exist_ok=True)
    with wave.open(caminho, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(taxa)
        w.writeframes(struct.pack(f"<{len(amostras)}h", *amostras))
    return caminho


class AvisoEmergencia:
    """Mostra "AJUDA SOLICITADA" no canto superior direito da TV e da touch
    enquanto o botão de emergência estiver apertado. O relé do giroflex é
    ligado pelo próprio emergencia_arih.py, direto no evento do GPIO."""

    def __init__(self, root, g_monitor, g_touch, parar_fala=None):
        self.root = root
        self.parar_fala = parar_fala
        self.som = None
        self.job_sirene = None
        self.botao = None
        self.ligado = False
        self.piscar = False
        self.avisos = []
        if not USAR_BOTAO_EMERGENCIA:
            return
        try:
            from emergencia_arih import BotaoEmergencia
            self.botao = BotaoEmergencia()
        except Exception as erro:
            print("[emergência] AVISO: botão de emergência desativado:", erro, flush=True)
            return
        for g in (g_monitor, g_touch):
            self.avisos.append(self._criar(g, max(0.6, min(1.0, g["w"] / 1920))))
        self._conferir()

    def _criar(self, g, escala):
        w, h, m = int(560 * escala), int(130 * escala), int(24 * escala)
        janela = tk.Toplevel(self.root)
        janela._arih_fixa = True          # a troca de tela não apaga este aviso
        janela.withdraw()
        janela.overrideredirect(True)
        janela.configure(bg=VERMELHO)
        janela.geometry(f"{w}x{h}+{g['x'] + g['w'] - w - m}+{g['y'] + m}")
        quadro = tk.Frame(janela, bg=VERMELHO, highlightthickness=int(6 * escala),
                          highlightbackground="white")
        quadro.pack(fill="both", expand=True)
        titulo = tk.Label(quadro, text="⚠  HELP REQUESTED", bg=VERMELHO, fg="white",
                          font=(FONTE, int(30 * escala), "bold"))
        titulo.pack(expand=True, pady=(int(8 * escala), 0))
        sub = tk.Label(quadro, text="A staff member has been called", bg=VERMELHO,
                       fg="white", font=(FONTE, int(17 * escala)))
        sub.pack(expand=True, pady=(0, int(8 * escala)))
        return janela, (quadro, titulo, sub)

    def _conferir(self):
        try:
            self._atualizar()
        except Exception as erro:             # nunca deixa o aviso parar de funcionar
            print("[emergência] erro no aviso:", erro, flush=True)
        try:
            self.root.after(250 if self.ligado else 100, self._conferir)
        except tk.TclError:                   # programa fechando
            pass

    def _atualizar(self):
        # Lê o estado aqui, na thread do Tk (os eventos do GPIO vêm de outra thread)
        try:
            apertado = self.botao.apertado
        except Exception:
            apertado = False
        if apertado != self.ligado:
            self.ligado = apertado
            for janela, _ in self.avisos:
                if apertado:
                    janela.deiconify()
                else:
                    janela.withdraw()
            if apertado:
                self._sirene()
            else:
                self._parar_sirene()
        if self.ligado:                       # pisca e fica sempre por cima
            self.piscar = not self.piscar
            cor = VERMELHO_ESCURO if self.piscar else VERMELHO
            for janela, partes in self.avisos:
                janela.configure(bg=cor)
                for parte in partes:
                    parte.configure(bg=cor)
                janela.lift()
                janela.attributes("-topmost", True)

    # ---------------- sirene ----------------

    def _sirene(self):
        """Toca o "plim-plom" agora e agenda a próxima daqui a SIRENE_A_CADA_S."""
        self.job_sirene = None
        if not self.ligado:
            return
        try:
            if self.parar_fala:           # a TV só toca um som por vez: a sirene manda
                self.parar_fala()
            caminho = arquivo_sirene()
            self.som = subprocess.Popen(["aplay", "-q", "-D", DISPOSITIVO_AUDIO, caminho],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as erro:
            print("[emergência] erro na sirene:", erro, flush=True)
        self.job_sirene = self.root.after(int(SIRENE_A_CADA_S * 1000), self._sirene)

    def _parar_sirene(self):
        if self.job_sirene is not None:
            try:
                self.root.after_cancel(self.job_sirene)
            except Exception:
                pass
            self.job_sirene = None
        if self.som is not None and self.som.poll() is None:
            self.som.terminate()          # soltou o botão: corta o som na hora
        self.som = None

    def fechar(self):
        self._parar_sirene()
        if self.botao is not None:
            self.botao.fechar()           # desliga o relé ao sair
            self.botao = None


# ==========================================================
# APLICAÇÃO
# ==========================================================

class ARIHApp:

    def __init__(self, root):
        self.touch = root
        g_monitor, g_touch, tela_cheia = escolher_telas()

        # ---- janela touch (principal) ----
        self.touch.title("ARIH - Touch")
        self.touch.configure(bg=T_FUNDO)
        posicionar_janela(self.touch, g_touch, tela_cheia)
        self.TW, self.TH = g_touch["w"], g_touch["h"]
        if ESCONDER_CURSOR:
            self.touch.configure(cursor="none")

        # ---- janela do monitor ----
        self.janela_monitor = tk.Toplevel(self.touch)
        self.janela_monitor.title("ARIH - Monitor")
        self.janela_monitor.configure(bg=M_FUNDO_1)
        posicionar_janela(self.janela_monitor, g_monitor, tela_cheia)
        self.monitor = Monitor(self.janela_monitor, g_monitor["w"], g_monitor["h"])

        for janela in (self.touch, self.janela_monitor):
            janela.bind("<Escape>", lambda e: self.sair())
            janela.protocol("WM_DELETE_WINDOW", self.sair)

        # saída escondida: segurar o canto superior esquerdo da touch
        self.job_saida = None
        self.touch.bind_all("<ButtonPress-1>", self._canto_apertado, add="+")
        self.touch.bind_all("<ButtonRelease-1>", self._canto_solto, add="+")

        self.jobs_touch = []
        self.pesagem_cancel = None
        self.sensor_cancel = None
        self.leitor_pressao = None
        self.fila_pressao = None
        self.id_leitura_pressao = 0

        self.itens = {chave: [] for chave in PERGUNTAS}
        self.digitos_cpf = ""
        self.digitos_nascimento = ""

        self.tela_inicio()
        self.touch.after(500, self.touch.focus_force)
        self.aviso_emergencia = AvisoEmergencia(self.touch, g_monitor, g_touch,
                                                parar_fala=self.monitor.parar_fala)

    # ======================================================
    # CONTROLE GERAL
    # ======================================================

    def sair(self):
        self.aviso_emergencia.fechar()
        self.limpar_touch()
        self.monitor.parar_fala()
        self.touch.destroy()

    def _canto_apertado(self, evento):
        try:
            if evento.widget.winfo_toplevel() is not self.touch:
                return
        except Exception:
            return
        x = evento.x_root - self.touch.winfo_rootx()
        y = evento.y_root - self.touch.winfo_rooty()
        if x < 90 and y < 90:
            self.job_saida = self.touch.after(TEMPO_SAIDA_MS, self.sair)

    def _canto_solto(self, _evento):
        if self.job_saida is not None:
            self.touch.after_cancel(self.job_saida)
            self.job_saida = None

    def agendar(self, ms, funcao):
        job = self.touch.after(ms, funcao)
        self.jobs_touch.append(job)
        return job

    def limpar_touch(self):
        self.id_leitura_pressao += 1
        if self.leitor_pressao is not None:
            try:
                self.leitor_pressao.parar()
            except Exception:
                pass
            self.leitor_pressao = None
        self.fila_pressao = None

        if self.pesagem_cancel is not None:
            self.pesagem_cancel.set()
            self.pesagem_cancel = None

        if self.sensor_cancel is not None:
            self.sensor_cancel.set()
            self.sensor_cancel = None

        for job in self.jobs_touch:
            try:
                self.touch.after_cancel(job)
            except Exception:
                pass
        self.jobs_touch.clear()

        self.touch.unbind("<Key>")
        for widget in self.touch.winfo_children():
            # a janela do monitor e o aviso de emergência ficam (não são da tela)
            if widget is not self.janela_monitor and not getattr(widget, "_arih_fixa", False):
                widget.destroy()

    # ======================================================
    # ESTRUTURA DA TELA TOUCH
    # ======================================================

    def montar_touch(self, titulo=None, subtitulo=None, etapa=None, compacto=False):
        """Limpa a touch e devolve (corpo, rodape).
        compacto=True: margens menores, sobra mais espaço para o teclado."""
        self.limpar_touch()
        margem = 20 if compacto else 36
        self.altura_botao = 60 if compacto else 66

        if titulo:
            topo = tk.Frame(self.touch, bg=T_FUNDO)
            topo.pack(fill="x", padx=margem, pady=(12 if compacto else 20, 4))

            if etapa is not None and etapa < len(ETAPAS) and not compacto:
                texto = f"STEP {etapa + 1} OF {len(ETAPAS)}  ·  {ETAPAS[etapa].upper()}"
                fonte = tkfont.Font(family=FONTE, size=10, weight="bold")
                w = fonte.measure(texto) + 28
                selo = tk.Canvas(topo, width=w, height=28, bg=T_FUNDO, highlightthickness=0)
                ret_arredondado(selo, 1, 1, w - 1, 27, 13, fill=AZUL_CLARO, outline="")
                selo.create_text(w / 2, 14, text=texto, fill=AZUL, font=fonte)
                selo.pack(anchor="w", pady=(0, 2 if compacto else 6))

            tk.Label(topo, text=titulo, font=(FONTE, 20 if compacto else 24, "bold"),
                     bg=T_FUNDO, fg=T_TEXTO, anchor="w").pack(fill="x")
            if subtitulo:
                tk.Label(topo, text=subtitulo, font=(FONTE, 13), bg=T_FUNDO, fg=T_SUAVE,
                         anchor="w", justify="left",
                         wraplength=self.TW - 80).pack(fill="x", pady=(2, 0))

        rodape = tk.Frame(self.touch, bg=T_FUNDO)
        rodape.pack(side="bottom", fill="x", padx=margem, pady=(4, 12 if compacto else 20))

        corpo = tk.Frame(self.touch, bg=T_FUNDO)
        corpo.pack(fill="both", expand=True, padx=margem, pady=(4 if compacto else 8, 0))
        return corpo, rodape

    def botao_voltar(self, rodape, comando, texto="BACK"):
        b = Botao(rodape, texto, comando, largura=180, altura=self.altura_botao,
                  estilo="secundario")
        b.pack(side="left")
        return b

    def botao_avancar(self, rodape, comando, texto="CONTINUE", estilo="primario",
                      largura=260, ativo=True):
        b = Botao(rodape, texto, comando, largura=largura, altura=self.altura_botao,
                  estilo=estilo,
                  ativo=ativo)
        b.pack(side="right")
        return b

    def cartao(self, pai, **pack):
        quadro = tk.Frame(pai, bg=T_CARD, highlightbackground=T_BORDA, highlightthickness=1)
        quadro.pack(**pack)
        return quadro

    def tela_aviso(self, titulo, chave, etapa, proxima, voltar=None,
                   texto_botao="NEXT", descricao=None):
        """Tela de transição: o ARIH fala no monitor e a touch mostra um botão."""
        self.monitor.mostrar(titulo, chave=chave, etapa=etapa)
        corpo, rodape = self.montar_touch(titulo, etapa=etapa)

        card = self.cartao(corpo, fill="both", expand=True, pady=(4, 12))
        tk.Label(card, text=descricao or FALAS[chave][0], font=(FONTE, 20), bg=T_CARD,
                 fg=T_TEXTO, wraplength=self.TW - 160, justify="center").pack(expand=True)
        tk.Label(card, text="Also follow the instructions on the monitor.",
                 font=(FONTE, 12), bg=T_CARD, fg=T_SUAVE).pack(pady=(0, 18))

        if voltar:
            self.botao_voltar(rodape, voltar)
        self.botao_avancar(rodape, proxima, texto_botao, estilo="sucesso")

    # ======================================================
    # TECLADOS
    # ======================================================

    def teclado_letras(self, pai, valor_inicial="", limite=60):
        """Visor + teclado de letras grande. Devolve função que lê o texto.
        Use com montar_touch(..., compacto=True)."""
        estado = {"texto": valor_inicial, "acentos": False, "teclado": None}
        largura = self.TW - 40
        altura_visor = 62

        visor = tk.Canvas(pai, width=largura, height=altura_visor, bg=T_FUNDO,
                          highlightthickness=0)
        visor.pack(pady=(0, 8))
        ret_arredondado(visor, 2, 2, largura - 2, altura_visor - 2, 16, fill=T_CARD,
                        outline=AZUL, width=2)
        texto_id = visor.create_text(24, altura_visor / 2, anchor="w")
        cursor_id = visor.create_line(0, 14, 0, altura_visor - 14, fill=AZUL, width=3)

        def desenhar_visor():
            if estado["texto"]:
                visor.itemconfigure(texto_id, text=estado["texto"], fill=T_TEXTO,
                                    font=(FONTE, 22, "bold"))
                x = visor.bbox(texto_id)[2] + 4
            else:
                visor.itemconfigure(texto_id, text="Tap the letters below",
                                    fill=T_PLACEHOLDER, font=(FONTE, 20))
                x = 22
            visor.coords(cursor_id, x, 14, x, altura_visor - 14)

        area = tk.Frame(pai, bg=T_FUNDO)
        area.pack(fill="both", expand=True)

        # tamanho das teclas: toda a largura e toda a altura entre o visor e
        # os botões. A altura é medida depois que a tela termina de montar.
        espaco, espaco_v = 10, 14
        tecla_w = (largura - 9 * espaco) // 10
        tam = {"h": max(56, (self.TH - 230 - 3 * espaco_v) // 4)}

        def inserir(ch):
            if len(estado["texto"]) < limite:
                if ch == " " and (not estado["texto"] or estado["texto"].endswith(" ")):
                    return
                estado["texto"] += ch
            if estado["acentos"]:
                estado["acentos"] = False
                montar_teclas()
            desenhar_visor()

        def apagar():
            estado["texto"] = estado["texto"][:-1]
            desenhar_visor()

        def alternar_acentos():
            estado["acentos"] = not estado["acentos"]
            montar_teclas()

        def montar_teclas():
            if estado["teclado"] is not None:
                estado["teclado"].destroy()
            if estado["acentos"]:
                letras = ["ÁÂÃÀÉÊÍ", "ÓÔÕÚÜÇ", "'-."]
            else:
                letras = ["QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM"]
            tecla_h = tam["h"]
            f_letra = max(22, min(34, int(tecla_h * 0.3)))
            f_texto = max(17, min(24, int(tecla_h * 0.21)))
            linhas = [[(l, (lambda l=l: inserir(l)), 1, "secundario", f_letra) for l in linha]
                      for linha in letras]
            linhas.append([
                ("ABC" if estado["acentos"] else "Á É Ç", alternar_acentos, 2, "neutro",
                 f_texto),
                ("SPACE", lambda: inserir(" "), 5, "secundario", f_texto),
                ("⌫  DELETE", apagar, 3, "neutro", f_texto),
            ])
            estado["teclado"] = Teclado(area, linhas, tecla_w, tecla_h, espaco=espaco,
                                        espaco_v=espaco_v)
            estado["teclado"].pack()

        def ajustar_altura():
            # roda depois que os botões do rodapé já existem
            if not area.winfo_exists():
                return
            area.update_idletasks()
            livre = area.winfo_height() - 6
            if livre < 200:
                return
            novo = max(56, min(int(self.TH * 0.2), (livre - 3 * espaco_v) // 4))
            if novo != tam["h"]:
                tam["h"] = novo
                montar_teclas()

        def tecla_fisica(evento):
            if evento.keysym == "BackSpace":
                apagar()
            elif evento.char and (evento.char.isalpha() or evento.char in " '-."):
                inserir(evento.char.upper())

        montar_teclas()
        desenhar_visor()
        self.touch.bind("<Key>", tecla_fisica)
        self.touch.after_idle(ajustar_altura)
        return lambda: estado["texto"].strip()

    def teclado_numeros(self, pai, ao_digitar, ao_apagar, ao_limpar, tecla_w, tecla_h):
        linhas = [[(d, (lambda d=d: ao_digitar(d)), 1, "secundario", 28) for d in trio]
                  for trio in ("123", "456", "789")]
        linhas.append([("CLEAR", ao_limpar, 1, "neutro", 16),
                       ("0", lambda: ao_digitar("0"), 1, "secundario", 28),
                       ("⌫", ao_apagar, 1, "neutro", 26)])

        def tecla_fisica(evento):
            if evento.char.isdigit():
                ao_digitar(evento.char)
            elif evento.keysym == "BackSpace":
                ao_apagar()

        self.touch.bind("<Key>", tecla_fisica)
        return Teclado(pai, linhas, tecla_w, tecla_h, espaco=12, raio=16, espaco_v=14)

    def campo_mascarado(self, titulo, subtitulo, chave_fala, modelo, digitos_iniciais,
                        validar, voltar, ao_confirmar, extra_rodape=None):
        """Tela com máscara automática (CPF, data). O paciente só digita números."""
        self.monitor.mostrar(titulo, chave=chave_fala, etapa=0)
        corpo, rodape = self.montar_touch(titulo, subtitulo, etapa=0)

        total = modelo.count("#")
        estado = {"d": digitos_iniciais[:total]}

        esquerda = tk.Frame(corpo, bg=T_FUNDO)
        esquerda.pack(side="left", fill="both", expand=True)
        direita = tk.Frame(corpo, bg=T_FUNDO)
        direita.pack(side="right", padx=(16, 0))

        corpo.update_idletasks()
        disponivel = corpo.winfo_height() - 8 - self.altura_botao   # rodapé ainda vazio
        if disponivel < 200:                       # janela ainda não desenhada
            disponivel = self.TH - 240
        tecla_w, tecla_h = 142, max(64, min(96, (disponivel - 3 * 14) // 4))
        largura_visor = self.TW - 72 - 16 - (3 * tecla_w + 2 * 12)
        visor = tk.Canvas(esquerda, width=largura_visor, height=120, bg=T_FUNDO,
                          highlightthickness=0)
        visor.pack(pady=(30, 14))
        borda_id = ret_arredondado(visor, 3, 3, largura_visor - 3, 117, 20, fill=T_CARD,
                                   outline=AZUL, width=3)
        status = tk.Label(esquerda, font=(FONTE, 15, "bold"), bg=T_FUNDO, fg=T_SUAVE,
                          wraplength=largura_visor)
        status.pack()

        fonte = tkfont.Font(family=FONTE_MONO, size=34, weight="bold")
        mascara_vazia = modelo.replace("#", "_")
        x_texto = (largura_visor - fonte.measure(mascara_vazia)) / 2
        restante_id = visor.create_text(x_texto, 60, anchor="w", fill=T_PLACEHOLDER,
                                        font=fonte)
        digitado_id = visor.create_text(x_texto, 60, anchor="w", fill=T_TEXTO, font=fonte)

        def atualizar():
            d = estado["d"]
            completo = len(d) == total
            ok, mensagem = (validar(d) if completo else (False, ""))

            if not completo:
                cor_borda = AZUL
                faltam = total - len(d)
                status.configure(fg=T_SUAVE, text=(
                    f"{faltam} digit{'s' if faltam > 1 else ''} left"))
            elif ok:
                cor_borda = VERDE
                status.configure(fg=VERDE, text="✓  " + mensagem)
            else:
                cor_borda = VERMELHO
                status.configure(fg=VERMELHO, text=mensagem)

            digitado = aplicar_mascara(d, modelo)
            visor.itemconfigure(borda_id, outline=cor_borda)
            visor.itemconfigure(restante_id,
                                text=" " * len(digitado) + mascara_vazia[len(digitado):])
            visor.itemconfigure(digitado_id, text=digitado)
            pode = completo and ok
            if continuar.ativo != pode:
                continuar.configurar(ativo=pode)

        def digitar(n):
            if len(estado["d"]) < total:      # crava no limite de dígitos
                estado["d"] += n
                atualizar()

        def apagar():
            estado["d"] = estado["d"][:-1]
            atualizar()

        def limpar():
            estado["d"] = ""
            atualizar()

        self.teclado_numeros(direita, digitar, apagar, limpar, tecla_w, tecla_h).pack()

        self.botao_voltar(rodape, voltar)
        continuar = self.botao_avancar(rodape, lambda: ao_confirmar(estado["d"]),
                                       ativo=False)
        if extra_rodape:
            extra_rodape(rodape, estado)
        atualizar()

    # ======================================================
    # INÍCIO E CADASTRO
    # ======================================================

    def tela_inicio(self):
        self.monitor.mostrar("Welcome!", chave="bem_vindo")
        corpo, _ = self.montar_touch()

        centro = tk.Frame(corpo, bg=T_FUNDO)
        centro.place(relx=0.5, rely=0.47, anchor="center")
        tk.Label(centro, text="Hello! I am ARIH", font=(FONTE, 36, "bold"),
                 bg=T_FUNDO, fg=T_TEXTO).pack()
        tk.Label(centro, text="Intelligent Hospital Reception Assistant",
                 font=(FONTE, 16), bg=T_FUNDO, fg=T_SUAVE).pack(pady=(6, 36))
        Botao(centro, "TAP TO START", self.tela_inicio_cadastro, largura=460,
              altura=96, estilo="sucesso", fonte=22, raio=24).pack()
        tk.Label(centro, text="Follow the instructions on the monitor next to you.",
                 font=(FONTE, 13), bg=T_FUNDO, fg=T_SUAVE).pack(pady=(24, 0))

    def tela_inicio_cadastro(self):
        self.tela_aviso("Let's get started", "inicio_cadastro", 0, self.tela_nome,
                        voltar=self.tela_inicio)

    def tela_nome(self):
        titulo = "What is your full name?"
        self.monitor.mostrar(titulo, chave="nome", etapa=0)
        corpo, rodape = self.montar_touch(titulo, etapa=0, compacto=True)
        ler = self.teclado_letras(corpo, paciente["nome"].upper())

        aviso = tk.Label(rodape, text="", font=(FONTE, 13, "bold"), bg=T_FUNDO, fg=VERMELHO)

        def continuar():
            nome = ler()
            if len(nome.replace(" ", "")) < 2:
                aviso.configure(text="Type your name to continue.")
                self.monitor.falar("Type your name to continue.")
                return
            paciente["nome"] = formatar_nome(nome)
            self.tela_cpf()

        self.botao_voltar(rodape, self.tela_inicio_cadastro)
        self.botao_avancar(rodape, continuar)
        aviso.pack(side="right", padx=16)

    def tela_cpf(self):
        def validar(d):
            if VALIDAR_CPF and not cpf_valido(d):
                return False, "Invalid CPF. Check the numbers."
            return True, "CPF complete"

        def confirmar(d):
            self.digitos_cpf = d
            paciente["cpf"] = aplicar_mascara(d, "###.###.###-##")
            self.tela_nascimento()

        def pular():
            self.digitos_cpf = ""
            paciente["cpf"] = "Not provided"
            self.tela_nascimento()

        def botao_pular(rodape, _estado):
            Botao(rodape, "SKIP CPF", pular, largura=200, altura=self.altura_botao,
                  estilo="neutro").pack(side="right", padx=12)

        self.campo_mascarado(
            "What is your CPF?", "Type numbers only. The punctuation appears automatically.",
            "cpf", "###.###.###-##", self.digitos_cpf, validar, self.tela_nome, confirmar,
            extra_rodape=botao_pular,
        )

    def tela_nascimento(self):
        def validar(d):
            ok, mensagem, idade = validar_data(d)
            if not ok:
                return False, mensagem
            return True, f"{idade} year{'s' if idade != 1 else ''} old"

        def confirmar(d):
            self.digitos_nascimento = d
            paciente["data_nascimento"] = aplicar_mascara(d, "##/##/####")
            self.tela_altura_informada()

        self.campo_mascarado(
            "What is your date of birth?",
            "Type day, month and year, numbers only. E.g. 15081998",
            "nascimento", "##/##/####", self.digitos_nascimento, validar,
            self.tela_cpf, confirmar,
        )

    def tela_altura_informada(self):
        """Sem sensor de altura: o paciente informa a altura no cadastro."""
        def validar(d):
            metros = int(d) / 100
            if not 0.50 <= metros <= 2.50:
                return False, "Invalid height. Check the numbers."
            return True, f"{metros:.2f} m"

        def confirmar(d):
            self.digitos_altura = d
            paciente["altura"] = round(int(d) / 100, 2)
            self.tela_inicio_questionario()

        def nao_sei():
            self.digitos_altura = ""
            paciente["altura"] = None
            self.tela_inicio_questionario()

        def botao_nao_sei(rodape, _estado):
            Botao(rodape, "I DON'T KNOW", nao_sei, largura=260, altura=self.altura_botao,
                  estilo="neutro").pack(side="right", padx=12)

        self.campo_mascarado(
            "How tall are you?", "Type numbers only. E.g. 175 for 1.75 m",
            "altura_pergunta", "#.## m", getattr(self, "digitos_altura", ""), validar,
            self.tela_nascimento, confirmar, extra_rodape=botao_nao_sei,
        )

    # ======================================================
    # QUESTIONÁRIO (listas com botão +)
    # ======================================================

    def tela_inicio_questionario(self):
        self.tela_aviso("A few questions", "questionario", 1,
                        lambda: self.tela_lista("sintomas"),
                        voltar=self.tela_altura_informada, texto_botao="START")

    def _vizinhos(self, chave):
        i = ORDEM_PERGUNTAS.index(chave)
        anterior = (lambda: self.tela_lista(ORDEM_PERGUNTAS[i - 1])) if i > 0 \
            else self.tela_inicio_questionario
        proxima = (lambda: self.tela_lista(ORDEM_PERGUNTAS[i + 1])) \
            if i < len(ORDEM_PERGUNTAS) - 1 else self.tela_inicio_exames
        return anterior, proxima

    def _salvar_listas(self):
        for chave, itens in self.itens.items():
            if chave == "sintomas":
                paciente["sintomas_detalhados"] = [dict(i) for i in itens]
                paciente["sintomas"] = [f"{i['nome']} ({i['intensidade']}/10)" for i in itens]
                paciente["intensidade_dor"] = max(
                    (i["intensidade"] for i in itens), default=None)
            else:
                paciente[chave] = [i["nome"] for i in itens]

    def tela_lista(self, chave, fala=None):
        cfg = PERGUNTAS[chave]
        itens = self.itens[chave]
        anterior, proxima = self._vizinhos(chave)

        if fala is None:
            self.monitor.mostrar(cfg["titulo"], chave=chave, etapa=1)
        else:
            self.monitor.mostrar(cfg["titulo"], fala=fala, etapa=1)

        corpo, rodape = self.montar_touch(
            cfg["titulo"], "Tap ADD to include each item. "
                           "You can add as many as you need.", etapa=1)

        if not itens:
            card = self.cartao(corpo, fill="both", expand=True, pady=(4, 14))
            tk.Label(card, text=cfg["vazio"], font=(FONTE, 17), bg=T_CARD,
                     fg=T_SUAVE).pack(pady=(46, 22))
            Botao(card, f"+   ADD {cfg['item'].upper()}",
                  lambda: self.tela_escolher(chave), largura=440, altura=84,
                  estilo="contorno", fonte=19, raio=20).pack()
        else:
            grade = tk.Frame(corpo, bg=T_FUNDO)
            grade.pack(fill="x")
            largura = (self.TW - 72 - 16) // 2
            for i, item in enumerate(itens):
                self._cartao_item(grade, chave, i, item, largura).grid(
                    row=i // 2, column=i % 2, padx=(0 if i % 2 == 0 else 16, 0), pady=6)
            if len(itens) < MAX_ITENS:
                Botao(corpo, f"+   ADD ANOTHER {cfg['item'].upper()}",
                      lambda: self.tela_escolher(chave), largura=440, altura=70,
                      estilo="contorno", fonte=16, raio=18).pack(pady=(10, 0))

        def continuar():
            self._salvar_listas()
            proxima()

        def voltar():
            self._salvar_listas()
            anterior()

        self.botao_voltar(rodape, voltar)
        self.botao_avancar(rodape, continuar,
                           "CONTINUE" if itens else cfg["botao_nenhum"], largura=300)

    def _cartao_item(self, pai, chave, indice, item, largura):
        altura = 70
        c = tk.Canvas(pai, width=largura, height=altura, bg=T_FUNDO, highlightthickness=0)
        ret_arredondado(c, 2, 2, largura - 2, altura - 2, 16, fill=T_CARD, outline=T_BORDA,
                        width=2)
        nome = item["nome"] if len(item["nome"]) <= 24 else item["nome"][:23] + "…"
        c.create_text(22, altura / 2, text=nome, anchor="w", fill=T_TEXTO,
                      font=(FONTE, 16, "bold"))

        if item.get("intensidade") is not None:
            n = item["intensidade"]
            x2 = largura - 74
            ret_arredondado(c, x2 - 92, 18, x2, altura - 18, 14,
                            fill=CORES_INTENSIDADE[n], outline="")
            c.create_text(x2 - 46, altura / 2, text=f"{n}/10", fill="white",
                          font=(FONTE, 14, "bold"))

        bx = largura - 38
        c.create_oval(bx - 22, altura / 2 - 22, bx + 22, altura / 2 + 22,
                      fill=VERMELHO_CLARO, outline="", tags="remover")
        c.create_text(bx, altura / 2, text="✕", fill=VERMELHO, tags="remover",
                      font=(FONTE, 16, "bold"))

        def remover(evento):
            # área de toque generosa: todo o lado direito do cartão
            if evento.x < largura - 76:
                return
            removido = self.itens[chave].pop(indice)
            self._salvar_listas()
            self.tela_lista(chave, fala=f"I removed {removido['nome']} from the list.")

        c.bind("<ButtonRelease-1>", remover)
        return c

    def _adicionar_item(self, chave, nome, intensidade=None):
        self.itens[chave].append({"nome": nome, "intensidade": intensidade})
        self._salvar_listas()
        fala = f"Noted: {nome}."
        if intensidade is not None:
            fala = f"Noted: {nome}, intensity {intensidade}."
        fala += " Would you like to add another one? If not, tap continue."
        self.tela_lista(chave, fala=fala)

    def _escolheu(self, chave, nome):
        if PERGUNTAS[chave]["intensidade"]:
            self.tela_intensidade(chave, nome)
        else:
            self._adicionar_item(chave, nome)

    def tela_escolher(self, chave):
        cfg = PERGUNTAS[chave]
        self.monitor.mostrar(cfg["pergunta_item"], chave="escolher", etapa=1)
        corpo, rodape = self.montar_touch(cfg["pergunta_item"], "Tap an option.",
                                          etapa=1)

        ja_tem = {i["nome"] for i in self.itens[chave]}
        grade = tk.Frame(corpo, bg=T_FUNDO)
        grade.pack(pady=(4, 0))
        opcoes = cfg["opcoes"] + ["Other"]
        colunas = 3
        largura = (self.TW - 72 - 2 * 14) // colunas
        altura = 70 if len(opcoes) <= 9 else 62
        for i, opcao in enumerate(opcoes):
            if opcao == "Other":
                b = Botao(grade, "✎   OTHER (TYPE IT)", lambda: self.tela_outro(chave),
                          largura=largura, altura=altura, estilo="aviso", fonte=15)
            else:
                b = Botao(grade, opcao, lambda o=opcao: self._escolheu(chave, o),
                          largura=largura, altura=altura, estilo="secundario", fonte=16,
                          ativo=opcao not in ja_tem)
            b.grid(row=i // colunas, column=i % colunas,
                   padx=(0 if i % colunas == 0 else 14, 0), pady=5)

        self.botao_voltar(rodape, lambda: self.tela_lista(chave, fala=""), "CANCEL")

    def tela_outro(self, chave):
        cfg = PERGUNTAS[chave]
        titulo = f"Type the {cfg['item']}"
        self.monitor.mostrar(titulo, chave="outro", etapa=1)
        corpo, rodape = self.montar_touch(titulo, etapa=1, compacto=True)
        ler = self.teclado_letras(corpo, limite=40)

        def adicionar():
            texto = ler()
            if len(texto) < 2:
                self.monitor.falar("Type at least two letters.")
                return
            self._escolheu(chave, texto.capitalize())

        self.botao_voltar(rodape, lambda: self.tela_escolher(chave), "CANCEL")
        self.botao_avancar(rodape, adicionar, "ADD", estilo="sucesso")

    def tela_intensidade(self, chave, nome):
        titulo = "How strong is it?"
        self.monitor.mostrar(f"{titulo}  ·  {nome}", chave="intensidade", etapa=1)
        corpo, rodape = self.montar_touch(
            f"{titulo}  ·  {nome}", "Tap a number. 0 is very mild and 10 is unbearable.",
            etapa=1)

        escala = tk.Frame(corpo, bg=T_FUNDO)
        escala.pack(pady=(30, 8))
        lado = (self.TW - 72 - 10 * 8) // 11
        for n in range(11):
            cor = CORES_INTENSIDADE[n]
            Botao(escala, str(n), lambda n=n: self._adicionar_item(chave, nome, n),
                  largura=lado, altura=lado + 18, fonte=24, raio=14,
                  cores=(cor, mesclar_cor(cor, "#000000", 0.18), "white", None)
                  ).pack(side="left", padx=(0 if n == 0 else 8, 0))

        legenda = tk.Frame(corpo, bg=T_FUNDO)
        legenda.pack(fill="x", pady=(4, 0))
        for texto, lado_ancora in (("VERY MILD", "w"), ("MODERATE", "center"),
                                   ("UNBEARABLE", "e")):
            tk.Label(legenda, text=texto, font=(FONTE, 13, "bold"), bg=T_FUNDO,
                     fg=T_SUAVE).pack(side="left", expand=True, anchor=lado_ancora)

        self.botao_voltar(rodape, lambda: self.tela_escolher(chave))

    # ======================================================
    # MEDIÇÕES
    # ======================================================

    def tela_inicio_exames(self):
        self.tela_aviso("Time for the measurements", "inicio_exames", 2, self.primeira_medicao,
                        voltar=lambda: self.tela_lista(ORDEM_PERGUNTAS[-1]),
                        texto_botao="START")

    def botao_pular(self, rodape, pular):
        """Botão PULAR: deixa a medição como NA e segue para a próxima etapa."""
        b = Botao(rodape, "SKIP", pular, largura=160, altura=self.altura_botao,
                  estilo="neutro")
        b.pack(side="right", padx=12)
        return b

    def _pular(self, campos, proxima):
        for campo in campos:
            paciente[campo] = None
        proxima()

    def tela_instrucao(self, titulo, chave, ilustracao, proxima, voltar, pular=None):
        self.monitor.mostrar(titulo, chave=chave, etapa=2, painel=ilustracao,
                             painel_largo=True)
        corpo, rodape = self.montar_touch(
            titulo, "Follow the steps. The animation on the monitor shows each one.", etapa=2)

        # passos numerados (os mesmos do monitor)
        card = self.cartao(corpo, fill="both", expand=True, pady=(4, 12))
        lista = tk.Frame(card, bg=T_CARD)
        lista.place(relx=0.5, rely=0.5, anchor="center")
        passos = PASSOS[chave]
        tamanho = 19 if len(passos) <= 4 else 17
        for i, passo in enumerate(passos):
            numero = tk.Canvas(lista, width=40, height=40, bg=T_CARD, highlightthickness=0)
            numero.create_oval(2, 2, 38, 38, fill=AZUL, outline="")
            numero.create_text(20, 21, text=str(i + 1), fill="white",
                               font=(FONTE, 16, "bold"))
            numero.grid(row=i, column=0, sticky="n", pady=6)
            tk.Label(lista, text=passo, font=(FONTE, tamanho), bg=T_CARD, fg=T_TEXTO,
                     anchor="w", justify="left", wraplength=self.TW - 190).grid(
                row=i, column=1, sticky="w", padx=(16, 0), pady=6)

        self.botao_voltar(rodape, voltar)
        self.botao_avancar(rodape, proxima, "I AM READY", estilo="sucesso")
        if pular:
            self.botao_pular(rodape, pular)

    def tela_status(self, titulo, ilustracao, fala, voltar, pular=None):
        """Tela de 'medindo': indicador + texto de status. Devolve os controles."""
        self.monitor.mostrar(titulo, fala=fala, etapa=2, painel=ilustracao,
                             painel_largo=True)
        corpo, rodape = self.montar_touch(titulo, etapa=2)

        card = self.cartao(corpo, fill="both", expand=True, pady=(4, 12))
        dentro = tk.Frame(card, bg=T_CARD)
        dentro.place(relx=0.5, rely=0.5, anchor="center")
        indicador = Indicador(dentro, 116)
        indicador.pack(side="left", padx=(0, 30))
        status = tk.Label(dentro, text="Measuring... please wait.", font=(FONTE, 22, "bold"),
                          bg=T_CARD, fg=T_TEXTO, wraplength=self.TW - 360, justify="left")
        status.pack(side="left")

        self.botao_voltar(rodape, voltar)
        continuar = self.botao_avancar(rodape, None, ativo=False, largura=220)
        tentar = Botao(rodape, "TRY AGAIN", None, largura=270, altura=66,
                       estilo="secundario", fonte=15, ativo=False)
        tentar.pack(side="right", padx=12)
        if pular:
            self.botao_pular(rodape, pular)
        return indicador, status, tentar, continuar

    def tela_medicao_esp(self, titulo, ilustracao, fala, medir, registrar, voltar, proxima,
                         pular=None):
        indicador, status, tentar, continuar = self.tela_status(titulo, ilustracao, fala,
                                                                voltar, pular)
        repetir = lambda: self.tela_medicao_esp(titulo, ilustracao, fala, medir,
                                                registrar, voltar, proxima, pular)
        tentar.configurar(comando=repetir)
        continuar.configurar(comando=proxima)

        evento = threading.Event()
        self.sensor_cancel = evento
        resultados = queue.Queue()

        def trabalho():
            try:
                resultados.put(("ok", medir(evento)))
            except Exception as erro:
                resultados.put(("erro", erro))

        threading.Thread(target=trabalho, daemon=True).start()

        def verificar():
            if evento.is_set() or self.sensor_cancel is not evento:
                return
            try:
                tipo, valor = resultados.get_nowait()
            except queue.Empty:
                self.agendar(100, verificar)
                return

            tentar.configurar(ativo=True)
            if tipo == "erro":
                print("ERRO NO SENSOR:", repr(valor))
                mensagem = getattr(valor, "mensagem_tela",
                                   "Measurement failed. Tap TRY AGAIN.")
                indicador.erro()
                status.configure(text=mensagem, fg=VERMELHO, font=(FONTE, 17, "bold"))
                self.monitor.falar(mensagem)
                return

            try:
                texto = registrar(valor)
            except Exception as erro:
                print("ERRO AO REGISTRAR MEDIÇÃO:", repr(erro), valor)
                indicador.erro()
                status.configure(text="Invalid reading. Tap TRY AGAIN.",
                                 fg=VERMELHO, font=(FONTE, 17, "bold"))
                return

            indicador.sucesso()
            status.configure(text=texto, fg=VERDE_ESCURO)
            continuar.configurar(ativo=True)
            self.monitor.falar(texto.replace("\n", " ") + " Tap continue.")

        self.agendar(100, verificar)

    # ---------------- altura ----------------

    def primeira_medicao(self):
        if USAR_ALTURA:
            self.tela_instrucao_altura()
        elif USAR_BALANCA:
            self.tela_instrucao_peso()
        else:
            self.tela_instrucao_temperatura()

    def antes_do_peso(self):
        if USAR_ALTURA:
            self.tela_instrucao_altura()
        else:
            self.tela_inicio_exames()

    def tela_instrucao_altura(self):
        self.tela_instrucao("Height measurement", "altura", ILUSTRACOES["altura"],
                            self.tela_medindo_altura, self.tela_inicio_exames,
                            pular=self.pular_altura)

    def pular_altura(self):
        proxima = self.tela_instrucao_peso if USAR_BALANCA else self.tela_instrucao_temperatura
        self._pular(["altura"], proxima)

    def tela_medindo_altura(self):
        def medir(cancelar):
            from sensores import obter_modulo
            return obter_modulo().medir_altura(cancelar)

        def registrar(resultado):
            if resultado["altura_m"] is not None:
                paciente["altura"] = round(resultado["altura_m"], 2)
                return f"Height recorded: {paciente['altura']:.2f} m"
            # Enquanto ALTURA_SENSOR_MM não estiver configurado na ESP32
            paciente["altura"] = None
            return (f"Distance measured: {resultado['distancia_mm']} mm\n"
                    "(height calculation not configured yet)")

        proxima = self.tela_instrucao_peso if USAR_BALANCA else self.tela_instrucao_temperatura
        self.tela_medicao_esp("Measuring your height...", ILUSTRACOES_MEDINDO["altura"],
                              "Measuring your height. Stay still.", medir, registrar,
                              self.tela_instrucao_altura, proxima, pular=self.pular_altura)

    # ---------------- peso ----------------

    def tela_instrucao_peso(self):
        self.tela_instrucao("Weight measurement", "peso", ILUSTRACOES["peso"],
                            self.tela_medindo_peso, self.antes_do_peso,
                            pular=self.pular_peso)

    def pular_peso(self):
        self._pular(["peso"], self.tela_instrucao_temperatura)

    def tela_medindo_peso(self, simular=False):
        indicador, status, tentar, continuar = self.tela_status(
            "Measuring your weight...", ILUSTRACOES_MEDINDO["peso"],
            "Stay still on the scale until the reading is stable.", self.tela_instrucao_peso,
            pular=self.pular_peso)
        status.configure(text="Waiting for a stable weight...")
        tentar.configurar(comando=self.tela_medindo_peso)
        continuar.configurar(comando=self.tela_instrucao_temperatura)

        if SIMULAR_BALANCA:
            tentar.configurar(texto="SIMULATE WEIGHT", estilo="aviso", ativo=True,
                              comando=lambda: self.tela_medindo_peso(simular=True))
            if not simular:
                indicador.atencao()
                aviso = "Scale not connected. Tap SIMULATE WEIGHT to continue the test."
                status.configure(text=aviso, font=(FONTE, 17, "bold"))
                self.monitor.falar(aviso)
                return

        evento = threading.Event()
        self.pesagem_cancel = evento
        resultados = queue.Queue()

        def consultar_balanca():
            try:
                if SIMULAR_BALANCA:          # imita a balança: espera e devolve um peso
                    if evento.wait(1.5):
                        return
                    resultados.put(("peso", round(random.uniform(55, 95), 1)))
                    return
                # O módulo só retorna quando a balança sinaliza ESTÁVEL e peso > 0
                resultados.put(("peso", ler_balanca(evento)))
            except Exception as erro:
                resultados.put(("erro", str(erro)))

        threading.Thread(target=consultar_balanca, daemon=True).start()

        def falhar(texto):
            indicador.erro()
            tentar.configurar(ativo=True)
            status.configure(text=texto, fg=VERMELHO, font=(FONTE, 17, "bold"))
            self.monitor.falar(texto)

        def verificar():
            if evento.is_set() or self.pesagem_cancel is not evento:
                return
            try:
                tipo, valor = resultados.get_nowait()
            except queue.Empty:
                self.agendar(100, verificar)
                return

            if tipo == "erro":
                print("ERRO NA BALANÇA:", valor)
                falhar("Scale reading failed. Tap TRY AGAIN or SKIP.")
                return
            try:
                peso = float(valor)
            except (TypeError, ValueError):
                falhar("No valid stable weight received.")
                return
            if not (0 < peso < float("inf")):
                falhar("No valid stable weight received.")
                return

            paciente["peso"] = round(peso, 2)
            texto = f"Weight recorded: {peso:.2f} kg"
            indicador.sucesso()
            status.configure(text=texto, fg=VERDE_ESCURO)
            tentar.configurar(ativo=True)
            continuar.configurar(ativo=True)
            if SIMULAR_BALANCA:
                status.configure(text=texto + "  (simulated)")
            self.monitor.falar(texto + ". Tap continue.")

        self.agendar(100, verificar)

    # ---------------- temperatura ----------------

    def tela_instrucao_temperatura(self):
        voltar = self.tela_instrucao_peso if USAR_BALANCA else self.antes_do_peso
        self.tela_instrucao("Temperatura", "temperatura", ILUSTRACOES["temperatura"],
                            self.tela_medindo_temperatura, voltar,
                            pular=self.pular_temperatura)

    def pular_temperatura(self):
        self._pular(["temperatura"], self.tela_instrucao_oximetria)

    def tela_medindo_temperatura(self):
        def medir(cancelar):
            from sensores import obter_modulo
            inicio = time.monotonic()
            while True:
                t = obter_modulo().medir_temperatura(cancelar)
                if t >= TEMPERATURA_MIN_LEITURA:
                    return t
                print(f"[temperatura] {t:.1f} C (abaixo de {TEMPERATURA_MIN_LEITURA:.0f}): "
                      "medindo de novo", flush=True)
                if cancelar.is_set():
                    raise RuntimeError("measurement cancelled")
                if time.monotonic() - inicio > TEMPERATURA_TEMPO_MAX_S:
                    erro = RuntimeError(f"temperature too low: {t:.1f} C")
                    erro.mensagem_tela = ("I could not read your temperature. Move your wrist "
                                          "closer to the sensor and tap TRY AGAIN.")
                    raise erro

        def registrar(temperatura):
            lida = temperatura
            temperatura = temperatura + TEMPERATURA_CORRECAO
            if TEMPERATURA_MIN is not None:
                temperatura = max(TEMPERATURA_MIN, temperatura)
            if TEMPERATURA_MAX is not None:
                temperatura = min(TEMPERATURA_MAX, temperatura)
            if temperatura != lida:
                print(f"[temperatura] lida {lida:.2f} C -> registrada {temperatura:.1f} C",
                      flush=True)
            paciente["temperatura"] = round(temperatura, 1)
            return f"Temperature recorded: {paciente['temperatura']:.1f} °C"

        self.tela_medicao_esp("Measuring temperature...", ILUSTRACOES_MEDINDO["temperatura"],
                              "Measuring your temperature. Keep your wrist still.",
                              medir, registrar, self.tela_instrucao_temperatura,
                              self.tela_instrucao_oximetria, pular=self.pular_temperatura)

    # ---------------- oximetria ----------------

    def tela_instrucao_oximetria(self):
        self.tela_instrucao("Oxygen level and heart rate", "oximetria",
                            ILUSTRACOES["oximetria"], self.tela_medindo_oximetria,
                            self.tela_instrucao_temperatura, pular=self.pular_oximetria)

    def pular_oximetria(self):
        self._pular(["spo2", "bpm"], self.tela_instrucao_pressao)

    def tela_medindo_oximetria(self):
        def medir(cancelar):
            from sensores import obter_modulo
            return obter_modulo().medir_cardiaco(cancelar)

        def registrar(resultado):
            spo2, bpm = resultado["spo2"], resultado["bpm"]
            if BPM_CORRECAO:
                print(f"[oximetria] BPM lido {bpm} -> corrigido para {bpm + BPM_CORRECAO}",
                      flush=True)
                bpm += BPM_CORRECAO
            if AJUSTAR_OXIMETRIA:
                if spo2 < SPO2_MIN_VIAVEL or spo2 > SPO2_MAX_VIAVEL:
                    novo = random.randint(*SPO2_NORMAL)
                    print(f"[oximetria] SpO2 lido {spo2}% -> ajustado para {novo}%", flush=True)
                    spo2 = novo
                if not BPM_VIAVEL[0] <= bpm <= BPM_VIAVEL[1]:
                    novo = random.randint(*BPM_NORMAL)
                    print(f"[oximetria] BPM lido {bpm} -> ajustado para {novo}", flush=True)
                    bpm = novo
            resultado = {"spo2": spo2, "bpm": bpm}
            paciente["spo2"] = resultado["spo2"]
            paciente["bpm"] = resultado["bpm"]
            return f"SpO₂: {resultado['spo2']}%   ·   Heart rate: {resultado['bpm']} bpm"

        self.tela_medicao_esp("Measuring oxygen level...", ILUSTRACOES_MEDINDO["oximetria"],
                              "Keep your finger still on the sensor. "
                              "This takes about 20 seconds.",
                              medir, registrar, self.tela_instrucao_oximetria,
                              self.tela_instrucao_pressao, pular=self.pular_oximetria)

    # ---------------- pressão ----------------

    def tela_instrucao_pressao(self):
        self.tela_instrucao("Blood pressure", "pressao", ILUSTRACOES["pressao"],
                            self.tela_medindo_pressao, self.tela_instrucao_oximetria,
                            pular=self.pular_pressao)

    def pular_pressao(self):
        self._pular(["pressao_sistolica", "pressao_diastolica"], self.tela_resumo)

    def tela_medindo_pressao(self, simular=False):
        indicador, status, tentar, continuar = self.tela_status(
            "Measuring blood pressure...", ILUSTRACOES_MEDINDO["pressao"],
            "The device will turn on by itself. Stay still until it finishes."
            if USAR_START_OMRON and not SIMULAR_PRESSAO else
            "Press START on the device and stay still until it finishes.",
            self.tela_instrucao_pressao, pular=self.pular_pressao)
        status.configure(text="Starting USB camera...", font=(FONTE, 18, "bold"))
        tentar.configurar(comando=self.tela_medindo_pressao, ativo=True)
        continuar.pack_forget()
        self.status_pressao = status
        self.indicador_pressao = indicador

        if SIMULAR_PRESSAO:
            tentar.configurar(texto="SIMULATE PRESSURE", estilo="aviso",
                              comando=lambda: self.tela_medindo_pressao(simular=True))
            if not simular:
                indicador.atencao()
                aviso = ("Blood pressure monitor not connected. "
                         "Tap SIMULATE PRESSURE to continue the test.")
                status.configure(text=aviso, font=(FONTE, 17, "bold"))
                self.monitor.falar(aviso)
                return

        try:
            if SIMULAR_PRESSAO:
                leitor = LeitorPressaoSimulado()
            else:
                from pressao_omron import LeitorOmron
                leitor = LeitorOmron()
        except Exception as erro:
            print("ERRO NA PRESSÃO:", repr(erro))
            indicador.erro()
            status.configure(text=f"Could not start the blood pressure reading: {erro}",
                             fg=VERMELHO, font=(FONTE, 15, "bold"))
            return

        self.leitor_pressao = leitor
        self.fila_pressao = queue.Queue()
        fila = self.fila_pressao
        identificador = self.id_leitura_pressao
        usar_start = USAR_START_OMRON and not SIMULAR_PRESSAO

        def trabalho():
            try:
                resultado = leitor.ler(progresso=lambda m: fila.put(("status", m)))
                fila.put(("resultado", resultado))
            except BaseException as erro:
                # BaseException: o camera.py usa SystemExit quando não acha a câmera
                print("ERRO NA PRESSÃO:", repr(erro))
                fila.put(("erro", str(erro) or erro.__class__.__name__))

        def iniciar():
            if identificador != self.id_leitura_pressao:
                return                      # paciente saiu desta tela
            threading.Thread(target=trabalho, daemon=True).start()
            if usar_start:
                self.agendar(int(ESPERA_ANTES_START * 1000), apertar_start_omron)
            self.agendar(100, lambda: self.verificar_leitura_pressao(identificador, fila))

        if not usar_start:
            iniciar()
            return

        # Antes de apertar START, a câmera olha o visor do Omron:
        #   ligado (números no visor) -> 1º aperto DESLIGA, 2º aperto LIGA
        #   desligado (visor vazio)   -> um aperto só, para LIGAR
        # Se a câmera não conseguir decidir, usa o tempo desde a última medição.
        status.configure(text="Checking the blood pressure monitor...")
        resposta = {}

        def olhar_visor():
            try:
                olhar = getattr(leitor, "visor_aceso", None)
                resposta["aceso"] = olhar() if olhar else None
            except BaseException as erro:
                print("[pressão] erro ao olhar o visor:", repr(erro), flush=True)
                resposta["aceso"] = None

        def decidir():
            if identificador != self.id_leitura_pressao:
                return                      # paciente saiu desta tela
            if "aceso" not in resposta:
                self.agendar(100, decidir)
                return
            aceso = resposta["aceso"]
            if aceso is None:
                aceso = omron_ligado()
                print("[pressão] câmera não decidiu; pelo tempo o Omron está",
                      "LIGADO" if aceso else "DESLIGADO", flush=True)
            if aceso:
                # a câmera só volta a ler depois que o aparelho desligar,
                # para não pegar o resultado antigo do visor
                status.configure(text="Restarting the blood pressure monitor...")
                desligar_omron()
                self.agendar(int((TEMPO_APERTO_START + TEMPO_ENTRE_APERTOS) * 1000),
                             iniciar)
            else:
                iniciar()

        threading.Thread(target=olhar_visor, daemon=True).start()
        self.agendar(100, decidir)

    def verificar_leitura_pressao(self, identificador, fila):
        if identificador != self.id_leitura_pressao:
            return
        finalizado = False
        try:
            while True:
                tipo, dado = fila.get_nowait()
                if tipo == "status":
                    self.status_pressao.config(text=dado)
                elif tipo == "erro":
                    omron_terminou()
                    self.indicador_pressao.erro()
                    self.status_pressao.config(
                        text=f"Reading failed: {dado}\nTap TRY AGAIN or SKIP.",
                        fg=VERMELHO, font=(FONTE, 15, "bold"))
                    finalizado = True
                elif tipo == "resultado":
                    finalizado = True
                    omron_terminou()
                    if dado is not None:
                        self.salvar_pressao(dado)
                        return
                    self.indicador_pressao.erro()
                    self.status_pressao.config(
                        text="Reading not completed. Tap TRY AGAIN or SKIP.",
                        fg=VERMELHO, font=(FONTE, 15, "bold"))
        except queue.Empty:
            pass
        if not finalizado and identificador == self.id_leitura_pressao:
            self.agendar(100, lambda: self.verificar_leitura_pressao(identificador, fila))

    def salvar_pressao(self, valores):
        paciente["pressao_sistolica"] = int(valores["SYS"])
        paciente["pressao_diastolica"] = int(valores["DIA"])
        paciente["bpm"] = int(valores["PULSE"])
        self.tela_resultado_pressao()

    def tela_resultado_pressao(self):
        texto = f"{paciente['pressao_sistolica']}/{paciente['pressao_diastolica']} mmHg"
        self.monitor.mostrar("Blood pressure recorded", etapa=2,
                             fala=f"Your blood pressure was recorded: {texto}. "
                                  f"Pulse of {paciente['bpm']} beats per minute.")
        corpo, rodape = self.montar_touch("Blood pressure recorded", etapa=2)
        card = self.cartao(corpo, fill="both", expand=True, pady=(4, 12))
        tk.Label(card, text=texto, font=(FONTE, 44, "bold"), bg=T_CARD,
                 fg=T_TEXTO).pack(expand=True, pady=(30, 0))
        tk.Label(card, text=f"Pulse: {paciente['bpm']} bpm", font=(FONTE, 22), bg=T_CARD,
                 fg=T_SUAVE).pack(expand=True, pady=(0, 30))
        self.botao_voltar(rodape, self.tela_medindo_pressao, "MEASURE AGAIN")
        self.botao_avancar(rodape, self.tela_resumo)

    # ======================================================
    # RESUMO, IMPRESSÃO E FINAL
    # ======================================================

    def tela_resumo(self):
        self.monitor.mostrar("Triage complete", chave="resumo", etapa=3,
                             painel=painel_resumo, painel_largo=True)
        corpo, rodape = self.montar_touch("Check your information", etapa=3)

        card = self.cartao(corpo, fill="both", expand=True, pady=(0, 10))

        # coluna 1: dados pessoais e questionário | coluna 2: medições
        grupos, atual = [[], []], 0
        for linha in linhas_resumo():
            if linha[0] is None:
                if len(grupos[0]) >= 7:
                    atual = 1
                continue
            grupos[atual].append(linha)

        largura_util = self.TW - 72 - 2 - 2 * 22 - 28
        corpo.update_idletasks()
        altura_livre = corpo.winfo_height() - 10 - 24 - self.altura_botao
        if altura_livre < 150:                     # janela ainda não desenhada
            altura_livre = self.TH - 250

        # começa grande e diminui só se não couber (ex.: muitos sintomas)
        for tamanho in range(19, 11, -1):
            colunas = tk.Frame(card, bg=T_CARD)
            fonte_rot = tkfont.Font(family=FONTE, size=tamanho - 2, weight="bold")
            fonte_val = tkfont.Font(family=FONTE, size=tamanho)
            # medições: coluna na medida exata (sem quebrar linha); o resto vai
            # para a coluna dos sintomas, que é a que costuma crescer
            direita = (max(fonte_rot.measure(r) for r, _ in grupos[1]) + 14
                       + max(fonte_val.measure(v) for _, v in grupos[1]) + 20)
            larguras = [largura_util - direita, direita]
            for col, grupo in enumerate(grupos):
                f = tk.Frame(colunas, bg=T_CARD)
                f.grid(row=0, column=col, sticky="nw", padx=(0, 28) if col == 0 else 0)
                largura_rot = max(fonte_rot.measure(r) for r, _ in grupo) + 14
                for r, (rotulo, valor) in enumerate(grupo):
                    tk.Label(f, text=rotulo, font=fonte_rot, bg=T_CARD, fg=T_SUAVE,
                             anchor="w").grid(row=r, column=0, sticky="nw", pady=4)
                    tk.Label(f, text=valor, font=(FONTE, tamanho), bg=T_CARD, fg=T_TEXTO,
                             anchor="w", justify="left",
                             wraplength=larguras[col] - largura_rot).grid(
                        row=r, column=1, sticky="nw", padx=(14, 0), pady=4)
            colunas.update_idletasks()
            if colunas.winfo_reqheight() <= altura_livre or tamanho == 12:
                colunas.pack(fill="both", expand=True, padx=22, pady=12)
                break
            colunas.destroy()

        self.botao_voltar(rodape, self.tela_instrucao_pressao)
        self.botao_avancar(rodape, self.tela_celular_qr, "PRINT AND FINISH",
                           estilo="sucesso", largura=330)

    def tela_celular_qr(self):
        """Pergunta qual celular vai ler o QR Code antes de imprimir."""
        titulo = "Which phone will read the QR code?"
        self.monitor.mostrar(titulo, chave="celular_qr", etapa=3)
        corpo, rodape = self.montar_touch(titulo, etapa=3)
        card = self.cartao(corpo, fill="both", expand=True, pady=(4, 12))
        tk.Label(card, text="The QR code on the label is generated in the format of the chosen phone.",
                 font=(FONTE, 17), bg=T_CARD, fg=T_TEXTO, wraplength=self.TW - 160,
                 justify="center").pack(pady=(26, 10))
        botoes = tk.Frame(card, bg=T_CARD)
        botoes.pack(expand=True)
        largura = min(340, (self.TW - 200) // 2)

        def escolher(tipo):
            paciente["celular_qr"] = tipo
            self.imprimir_e_finalizar()

        Botao(botoes, "iPHONE (iOS)", lambda: escolher("ios"), largura=largura,
              altura=120, estilo="primario", fonte=20, raio=20).pack(side="left", padx=16)
        Botao(botoes, "ANDROID", lambda: escolher("android"), largura=largura,
              altura=120, estilo="sucesso", fonte=20, raio=20).pack(side="left", padx=16)
        tk.Label(card, text="Android: Samsung, Motorola, Xiaomi and others",
                 font=(FONTE, 13), bg=T_CARD, fg=T_SUAVE).pack(pady=(0, 22))
        self.botao_voltar(rodape, self.tela_resumo)

    def imprimir_resultado(self):
        """Chama a impressora (arquivo separado: impressora_arih.py)."""
        try:
            from impressora_arih import imprimir_resultado
            return imprimir_resultado(paciente, paciente.get("celular_qr", "ios"))
        except Exception as erro:
            print("ERRO NA IMPRESSÃO:", erro)
            return False

    def imprimir_e_finalizar(self):
        if self.imprimir_resultado():
            self.tela_conferir_impressao()
        else:
            self.tela_erro_impressao()

    def tela_conferir_impressao(self):
        titulo = "Check your printout"
        self.monitor.mostrar(titulo, chave="imprimir", etapa=3)
        corpo, rodape = self.montar_touch(titulo, etapa=3)
        card = self.cartao(corpo, fill="both", expand=True, pady=(4, 12))
        tk.Label(card, text=FALAS["imprimir"][0] + "\nIf needed, print again.",
                 font=(FONTE, 20), bg=T_CARD, fg=T_TEXTO, wraplength=self.TW - 160,
                 justify="center").pack(expand=True)
        Botao(rodape, "PRINT AGAIN", self.tela_celular_qr, largura=300,
              altura=66, estilo="secundario").pack(side="left")
        self.botao_avancar(rodape, self.tela_final, "FINISH", estilo="sucesso")

    def tela_erro_impressao(self):
        titulo = "Could not print"
        self.monitor.mostrar(titulo, chave="erro_impressao", etapa=3)
        corpo, rodape = self.montar_touch(titulo, etapa=3)
        card = self.cartao(corpo, fill="both", expand=True, pady=(4, 12))
        tk.Label(card, text="Check that the printer is on and connected.\n"
                            "You can try again or finish without printing.",
                 font=(FONTE, 19), bg=T_CARD, fg=T_TEXTO, wraplength=self.TW - 160,
                 justify="center").pack(expand=True)
        Botao(rodape, "FINISH WITHOUT PRINTING", self.tela_final, largura=330, altura=66,
              estilo="secundario").pack(side="left")
        self.botao_avancar(rodape, self.imprimir_e_finalizar, "TRY AGAIN",
                           largura=300)

    def tela_final(self):
        self.monitor.mostrar("Visit complete", chave="finalizacao",
                             etapa=len(ETAPAS))
        corpo, _ = self.montar_touch()
        centro = tk.Frame(corpo, bg=T_FUNDO)
        centro.place(relx=0.5, rely=0.47, anchor="center")

        selo = tk.Canvas(centro, width=120, height=120, bg=T_FUNDO, highlightthickness=0)
        selo.create_oval(6, 6, 114, 114, fill=VERDE, outline="")
        selo.create_text(60, 63, text="✓", fill="white", font=(FONTE, 50, "bold"))
        selo.pack()
        tk.Label(centro, text="Visit complete!", font=(FONTE, 32, "bold"),
                 bg=T_FUNDO, fg=T_TEXTO).pack(pady=(16, 4))
        tk.Label(centro, text="Please wait for further instructions from the staff.",
                 font=(FONTE, 16), bg=T_FUNDO, fg=T_SUAVE).pack(pady=(0, 28))
        Botao(centro, "NEW VISIT", self.reiniciar, largura=400, altura=80,
              estilo="primario", fonte=19, raio=20).pack()
        contador = tk.Label(centro, font=(FONTE, 12), bg=T_FUNDO, fg=T_SUAVE)
        contador.pack(pady=(14, 0))

        def contar(s=VOLTAR_INICIO_S):
            if s <= 0:
                self.reiniciar()
                return
            contador.configure(text=f"Returning to the start screen in {s} s")
            self.agendar(1000, lambda: contar(s - 1))

        contar()

    def reiniciar(self):
        paciente.clear()
        paciente.update(paciente_vazio())
        self.itens = {chave: [] for chave in PERGUNTAS}
        self.digitos_cpf = ""
        self.digitos_nascimento = ""
        self.digitos_altura = ""
        self.tela_inicio()


# ==========================================================
# INÍCIO
# ==========================================================

# ==========================================================
# BARRA DE TAREFAS (painel da Raspberry)
# ==========================================================

_barra_escondida = False


def _ambiente_grafico():
    env = dict(os.environ)
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


def esconder_barra():
    """Fecha o painel wf-panel-pi (e o lwrespawn que o reabre sozinho)."""
    global _barra_escondida
    if not ESCONDER_BARRA:
        return False
    if subprocess.run(["pgrep", "-f", "wf-panel-pi"], capture_output=True).returncode != 0:
        return False
    subprocess.run(["pkill", "-f", "lwrespawn.*wf-panel-pi"], capture_output=True)
    subprocess.run(["pkill", "-f", "wf-panel-pi"], capture_output=True)
    _barra_escondida = True
    print("[tela] barra de tarefas escondida enquanto o ARIH estiver aberto", flush=True)
    return True


def mostrar_barra():
    """Reabre o painel, se fomos nós que fechamos."""
    global _barra_escondida
    if not _barra_escondida:
        return
    _barra_escondida = False
    try:
        subprocess.Popen(["lwrespawn", "wf-panel-pi"], env=_ambiente_grafico(),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except FileNotFoundError:
        subprocess.Popen(["wf-panel-pi"], env=_ambiente_grafico(),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    print("[tela] barra de tarefas de volta")


def main():
    esconder_barra()
    atexit.register(mostrar_barra)                   # volta a barra ao fechar
    # pkill e Ctrl+C fecham de forma limpa (e devolvem a barra)
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    signal.signal(signal.SIGINT, lambda *a: sys.exit(0))
    root = tk.Tk()
    ARIHApp(root)

    contador = [0]

    def acordar():                                    # deixa o Python tratar sinais
        contador[0] += 1
        # Ao ligar a Raspberry a barra pode aparecer DEPOIS da ARIH abrir:
        # a cada 2 s confere e, se ela voltou, fecha de novo e traz as janelas pra frente
        if contador[0] % 4 == 0:
            barra_fechada = esconder_barra()
            for janela in [root] + [w for w in root.winfo_children()
                                    if isinstance(w, tk.Toplevel)]:
                g = getattr(janela, "_arih_g", None)
                if g is None:
                    continue
                try:
                    # Se a janela ficou menor ou deslocada (espaço que era da barra),
                    # estica de novo para a tela inteira
                    certo = (janela.winfo_rootx(), janela.winfo_rooty(),
                             janela.winfo_width(), janela.winfo_height()) == \
                            (g["x"], g["y"], g["w"], g["h"])
                    if not certo:
                        janela.geometry(f"{g['w']}x{g['h']}+{g['x']}+{g['y']}")
                        janela.update_idletasks()
                        janela.geometry(f"+{g['x']}+{g['y']}")   # posição de novo, separada
                        print("[tela] janela reajustada para a tela inteira", flush=True)
                    if barra_fechada or not certo:
                        janela.lift()
                        janela.attributes("-topmost", True)
                except tk.TclError:
                    pass
        root.after(500, acordar)

    acordar()
    try:
        root.mainloop()
    except KeyboardInterrupt:                         # Ctrl+C fecha sem mensagem de erro
        pass


if __name__ == "__main__":
    main()
