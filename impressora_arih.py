"""Impressão da etiqueta do ARIH (impressora térmica USB).

Chamado pelo interface_arih.py:  imprimir_resultado(paciente, celular)
  celular = "ios"     -> QR Code em vCard (abre como contato no iPhone)
  celular = "android" -> QR Code no formato que o Android/Samsung lê
Todos os valores vêm do dicionário `paciente`. O que não foi medido
(ou foi pulado) sai como "NA".
"""

from escpos.printer import Usb
from PIL import Image, ImageDraw, ImageFont
import qrcode

NA = "NA"

# Altura informada pelo paciente no cadastro (não há mais sensor).
# False tira a altura da etiqueta e do QR Code.
MOSTRAR_ALTURA = True

# Formato do QR Code para Android:
#   "mecard" -> contato (nome + dados nas notas), formato nativo do Android
#   "texto"  -> texto simples: qualquer câmera mostra os dados na hora
# Se algum Samsung ainda não abrir o contato, troque para "texto".
FORMATO_ANDROID = "texto"

# Área do QR Code ao lado do texto (pixels). A impressora de 58 mm imprime 384 px.
QR_X, QR_Y, QR_LADO = 205, 8, 176
LARGURA_PAPEL = 384
# Cada "quadradinho" do QR precisa de pelo menos 3 px (0,375 mm) para a
# câmera do Android ler. Se os dados não couberem assim ao lado do texto,
# o QR vai para BAIXO do texto, maior, e a etiqueta fica mais comprida.
PX_MODULO_MIN = 3
PX_MODULO_MAX = 3   # tamanho máximo do quadradinho (mantém o QR pequeno)

FONTE_NEGRITO = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONTE_NORMAL = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def valor(v, sufixo=""):
    """Formata um valor do paciente. None ou vazio vira NA (sem unidade)."""
    if v is None or v == "":
        return NA
    if isinstance(v, float):
        v = f"{v:.2f}".rstrip("0").rstrip(".")
    return f"{v}{sufixo}"


def lista(itens, vazio):
    return ", ".join(itens) if itens else vazio


def pressao(p):
    if p.get("pressao_sistolica") is None or p.get("pressao_diastolica") is None:
        return NA
    return f"{p['pressao_sistolica']}/{p['pressao_diastolica']}"


def _limpar_mecard(texto):
    """No MECARD ; , : e \\ são separadores: troca por equivalentes seguros."""
    texto = str(texto).replace("\\", "/").replace(";", " /").replace(":", " -")
    return texto.replace(",", " /")


def _imagem_qr(dados, lado_max):
    """Gera o QR com módulos de tamanho INTEIRO (sem borrar ao reduzir).
    O Android/Samsung é bem mais exigente que o iPhone com QR pequeno ou borrado.
    Devolve (imagem, px_por_modulo)."""
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_L,
                       box_size=1, border=0)       # a margem branca vem da etiqueta
    qr.add_data(dados.encode("utf-8"))
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("L")
    escala = max(1, min(PX_MODULO_MAX, lado_max // img.width))
    img = img.resize((img.width * escala, img.height * escala), Image.NEAREST)
    print(f"QR Code: versão {qr.version}, {escala} px por módulo", flush=True)
    return img, escala


def imprimir_resultado(paciente, celular="ios"):

    try:

        print("Preparando impressão...")

        p = paciente

        sintomas = lista(p.get("sintomas"), "Nenhum")
        condicoes = lista(p.get("condicoes"), "Nenhuma")
        medicamentos = lista(p.get("medicamentos"), "Nenhum")
        alergias = lista(p.get("alergias"), "Nenhuma")

        # Sem sintomas informados, a dor é 0; com sintomas, a maior intensidade
        dor = p.get("intensidade_dor")
        dor = f"{dor}/10" if dor is not None else ("0/10" if not p.get("sintomas") else NA)

        nome = p.get("nome") or NA

        altura = valor(p.get("altura"), " m")
        peso = valor(p.get("peso"), " kg")
        temperatura = valor(p.get("temperatura"), " C")
        spo2 = valor(p.get("spo2"), "%")
        bpm = valor(p.get("bpm"))
        pa = pressao(p)

        # ==================================================
        # QR CODE - VCARD (dados completos)
        # ==================================================

        nota = (
            f"CPF: {valor(p.get('cpf'))}\n"
            f"Nascimento: {valor(p.get('data_nascimento'))}\n"
            f"Sintomas: {sintomas}\n"
            f"Dor: {dor}\n"
            f"Condicoes: {condicoes}\n"
            f"Medicamentos: {medicamentos}\n"
            f"Alergias: {alergias}\n"
            + (f"Altura: {altura}\n" if MOSTRAR_ALTURA else "") +
            f"Peso: {peso}\n"
            f"Temperatura: {temperatura}\n"
            f"SpO2: {spo2}\n"
            f"BPM: {bpm}\n"
            f"Pressao: {pa}"
        )

        if celular == "android":
            # Texto curto e sem acentos especiais de formatação: QR menos denso
            nota_android = (
                f"CPF {valor(p.get('cpf'))}\n"
                f"Nasc. {valor(p.get('data_nascimento'))}\n"
                f"Sintomas {_limpar_mecard(sintomas)}\n"
                f"Dor {dor}\n"
                f"Condicoes {_limpar_mecard(condicoes)}\n"
                f"Medicamentos {_limpar_mecard(medicamentos)}\n"
                f"Alergias {_limpar_mecard(alergias)}\n"
                + (f"Altura {altura} / " if MOSTRAR_ALTURA else "") +
                f"Peso {peso}\n"
                f"Temp {temperatura} / SpO2 {spo2}\n"
                f"BPM {bpm} / PA {pa}"
            )
            if FORMATO_ANDROID == "texto":
                dados_qr = f"ARIH - Triagem\n{nome}\n{nota_android}"
            else:
                dados_qr = f"MECARD:N:{_limpar_mecard(nome)};NOTE:{nota_android};;"
        else:
            dados_qr = (
                "BEGIN:VCARD\n"
                "VERSION:3.0\n"
                f"FN:{nome}\n"
                f"NOTE:{nota.replace(chr(10), chr(92) + chr(10))}\n"
                "END:VCARD"
            )

        qr_embaixo = False
        if celular == "android":
            qr_img, escala = _imagem_qr(dados_qr, QR_LADO)
            qr_embaixo = escala < PX_MODULO_MIN
            if qr_embaixo:
                qr_img, escala = _imagem_qr(dados_qr, LARGURA_PAPEL - 40)
        else:
            # iPhone: igual ao que já funcionava
            qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_L,
                               box_size=5, border=2)
            qr.add_data(dados_qr)
            qr.make(fit=True)
            qr_img = qr.make_image(fill_color="black", back_color="white").convert("L")
            qr_img = qr_img.resize((150, 150))

        # ==================================================
        # ETIQUETA
        # ==================================================

        altura_etiqueta = 320 if not qr_embaixo else 245 + qr_img.height + 50
        label = Image.new("L", (400, altura_etiqueta), 255)
        draw = ImageDraw.Draw(label)

        try:
            fonte_nome = ImageFont.truetype(FONTE_NEGRITO, 23)
            fonte = ImageFont.truetype(FONTE_NORMAL, 16)
            fonte_pequena = ImageFont.truetype(FONTE_NORMAL, 14)
        except Exception:
            fonte_nome = ImageFont.load_default()
            fonte = ImageFont.load_default()
            fonte_pequena = ImageFont.load_default()

        x, y = 10, 10

        # nome: corta para não passar por baixo do QR Code (que começa em x = 215)
        nome_impresso = nome
        while nome_impresso and draw.textlength(nome_impresso, font=fonte_nome) > 200:
            nome_impresso = nome_impresso[:-1]
        draw.text((x, y), nome_impresso, font=fonte_nome, fill=0)
        y += 38

        for linha in (
            *([f"Altura: {altura}"] if MOSTRAR_ALTURA else []),
            f"Peso: {peso}",
            f"Temp: {temperatura}",
            f"SpO2: {spo2}",
            f"BPM: {bpm}",
            f"PA: {pa}",
            f"Dor: {dor}",
        ):
            draw.text((x, y), linha, font=fonte, fill=0)
            y += 25

        # ==================================================
        # QR CODE
        # ==================================================

        rotulo = "iPhone" if celular != "android" else "Android"
        if celular != "android":
            label.paste(qr_img, (215, 25))
            draw.text((245, 185), "Dados completos", font=fonte_pequena, fill=0)
            draw.text((258, 205), "no QR Code", font=fonte_pequena, fill=0)
        elif qr_embaixo:
            qx, qy = (LARGURA_PAPEL - qr_img.width) // 2, 240
            label.paste(qr_img, (qx, qy))
            draw.text((qx, qy + qr_img.height + 8),
                      f"Dados completos no QR Code ({rotulo})", font=fonte_pequena, fill=0)
        else:
            label.paste(qr_img, (QR_X + (QR_LADO - qr_img.width) // 2,
                                 QR_Y + (QR_LADO - qr_img.height) // 2))
            draw.text((240, QR_Y + QR_LADO + 8), "Dados completos", font=fonte_pequena,
                      fill=0)
            draw.text((240, QR_Y + QR_LADO + 26), f"no QR ({rotulo})",
                      font=fonte_pequena, fill=0)

        # ==================================================
        # IMPRESSORA USB
        # ==================================================

        impressora = Usb(
            0x28e9,
            0x0289,
            interface=0,
            out_ep=0x01,
            in_ep=0x81,
        )

        impressora.image(label)

        # Sem feed automático, porque o avanço será manual.
        try:
            impressora.close()
        except Exception:
            pass

        print("Impressão concluída.")
        return True

    except Exception as erro:
        print("ERRO NA IMPRESSÃO:")
        print(erro)
        return False
