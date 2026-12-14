"""Mostra ao vivo o que a câmera do Omron está vendo (só para ajustar/testar).

Uso (na pasta TCCgrupo9, com a .venv ativa):
    python ver_camera.py        -> usa a câmera do config.json
    python ver_camera.py 0      -> força a câmera 0 (teste 0, 1, 2...)

Abre DUAS janelas na tela da Raspberry:
  "ARIH - camera": a imagem da câmera
    - contorno VERDE: visor encontrado (posição usada para ler os números)
    - aviso VERMELHO: visor não encontrado
    - os números lidos (SYS / DIA / PULSE) e o TEXTO BRUTO de cada linha
      ("?" = dígito que não foi reconhecido)
  "ARIH - visor": o visor endireitado e binarizado, como o programa enxerga.
      Os números precisam aparecer BRANCOS e inteiros, com uma caixa verde em
      cada dígito. Retângulo vermelho = linha que não foi lida.

Teclas (com uma das janelas selecionada):
    Q / Esc  sair
    1 / 2    diminui / aumenta "c"        (maior = menos ruído, traços mais finos)
    3 / 4    diminui / aumenta "bloco"    (tamanho da área do limiar)
    5 / 6    diminui / aumenta "limiar_segmento"
    F        alterna visor automático / cantos fixos do config.json
    S        SALVA os valores atuais no config.json

  Ajustar a posição das caixas de leitura (janela "ARIH - visor"):
    Y / D / P   escolhe a caixa: SYS / DIA / PULSE (a escolhida fica AMARELA)
    I / K       sobe / desce a caixa
    J / L       move para a esquerda / direita
    U / O       diminui / aumenta a ALTURA
    N / M       diminui / aumenta a LARGURA
    (segure Shift junto para mover de 1 em 1 pixel; sem Shift move de 4 em 4)
    T / G       sobe / desce TODAS as caixas juntas
    Depois aperte S para salvar.
"""

import os
import sys

os.environ.setdefault("DISPLAY", ":0")       # abre a janela na tela da Raspberry

import cv2
import numpy as np

import camera
import detector
import seven_seg

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
CAMPOS = ("SYS", "DIA", "PULSE")


def escrever(img, texto, y, cor, x=12, escala=0.9):
    cv2.putText(img, texto, (x, y), cv2.FONT_HERSHEY_SIMPLEX, escala, (0, 0, 0), 5, cv2.LINE_AA)
    cv2.putText(img, texto, (x, y), cv2.FONT_HERSHEY_SIMPLEX, escala, cor, 2, cv2.LINE_AA)


def texto_bruto(cinza_visor, cfg, nome):
    """O que o programa leu na linha, antes de virar número ("" = nada, "?" = não reconheceu)."""
    try:
        texto, _, caixas = seven_seg.ler_linha(cinza_visor, cfg["linhas"][nome], cfg)
        return texto, len(caixas)
    except Exception as erro:
        return f"erro: {erro}", 0


def main():
    cfg = seven_seg.carregar_config(CONFIG)
    proporcao = cfg["tamanho"][1] / cfg["tamanho"][0]
    rastreador = detector.RastreadorVisor(proporcao)

    if len(sys.argv) > 1:                      # câmera escolhida na linha de comando
        indice = int(sys.argv[1])
        print(f"Abrindo SÓ a câmera {indice} (/dev/video{indice})...")
        cap = cv2.VideoCapture(indice, cv2.CAP_V4L2)
        if not cap.isOpened():
            raise SystemExit(f"A câmera {indice} não abriu. Tente outro número.")
        w, h = cfg["resolucao"]
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
    else:
        indice = cfg.get("camera")
        print("Abrindo câmera do config.json:", indice, "...")
        cap = camera.abrir(cfg)
    print("Janelas abertas na tela da Raspberry. Q ou Esc para sair, S para salvar.")
    cv2.namedWindow("ARIH - camera", cv2.WINDOW_NORMAL)
    cv2.namedWindow("ARIH - visor", cv2.WINDOW_NORMAL)
    escolhida = "DIA"
    tw, th = cfg["tamanho"]

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                continue
            tela = frame.copy()
            automatico = cfg.get("visor_automatico", False)

            cantos = rastreador.atualizar(frame) if automatico else cfg.get("cantos")
            modo = "automatico" if automatico else "fixo (calibrado)"
            media = int(frame.mean())
            escrever(tela, f"camera {indice}   brilho medio {media}"
                           + ("  (IMAGEM PRETA)" if media < 8 else ""),
                     tela.shape[0] - 52, (0, 255, 255))
            escrever(tela, f"c={cfg['c']}  bloco={cfg['bloco']}  "
                           f"limiar={cfg['limiar_segmento']:.2f}   caixa: {escolhida}   [S] salvar",
                     tela.shape[0] - 16, (0, 255, 255))
            if cantos is None:
                escrever(tela, f"Visor NAO encontrado  [modo {modo}]", 34, (0, 0, 255))
                cv2.imshow("ARIH - visor", np.zeros((200, 320, 3), np.uint8))
            else:
                pts = np.array(cantos, dtype=np.int32).reshape(-1, 1, 2)
                cv2.polylines(tela, [pts], True, (0, 255, 0), 3)
                escrever(tela, f"Visor encontrado  [modo {modo}]", 34, (0, 255, 0))
                try:
                    valores, debug = seven_seg.ler_display(frame, cfg, cantos)
                    visor = seven_seg.endireitar_visor(frame, cantos, cfg["tamanho"])
                    cinza = cv2.cvtColor(visor, cv2.COLOR_BGR2GRAY)
                    for i, c in enumerate(CAMPOS):
                        v = valores.get(c)
                        bruto, n = texto_bruto(cinza, cfg, c)
                        escrever(tela, f"{c}: {'--' if v is None else v}"
                                       f"   (lido: '{bruto}', {n} digitos)",
                                 74 + 36 * i, (255, 255, 255) if v is not None else (0, 0, 255))
                    for c in CAMPOS:
                        x, y, w, h = cfg["linhas"][c]
                        cor = (0, 255, 255) if c == escolhida else (255, 160, 0)
                        cv2.rectangle(visor, (x, y), (x + w, y + h), cor, 2 if c == escolhida else 1)
                        cv2.putText(visor, c, (x + 3, y + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                                    cor, 1, cv2.LINE_AA)
                    lado = np.hstack([visor, debug])
                    cv2.imshow("ARIH - visor",
                               cv2.resize(lado, None, fx=1.5, fy=1.5,
                                          interpolation=cv2.INTER_NEAREST))
                except Exception as erro:
                    escrever(tela, f"Erro ao ler: {erro}", 74, (0, 0, 255))

            cv2.imshow("ARIH - camera", tela)
            tecla = cv2.waitKey(1) & 0xFF
            if tecla in (ord("q"), 27):
                break
            elif tecla == ord("1"):
                cfg["c"] = max(1, cfg["c"] - 1)
            elif tecla == ord("2"):
                cfg["c"] += 1
            elif tecla == ord("3"):
                cfg["bloco"] = max(11, cfg["bloco"] - 4)
            elif tecla == ord("4"):
                cfg["bloco"] += 4
            elif tecla == ord("5"):
                cfg["limiar_segmento"] = round(max(0.05, cfg["limiar_segmento"] - 0.02), 2)
            elif tecla == ord("6"):
                cfg["limiar_segmento"] = round(min(0.9, cfg["limiar_segmento"] + 0.02), 2)
            elif tecla in (ord("f"), ord("F")):
                cfg["visor_automatico"] = not automatico
                print("Modo:", "automático" if cfg["visor_automatico"] else "cantos fixos")
            elif chr(tecla).lower() in "tg" and tecla != 0:
                passo = (1 if chr(tecla).isupper() else 4) * (-1 if chr(tecla).lower() == "t" else 1)
                for c in CAMPOS:
                    x, y, w, h = cfg["linhas"][c]
                    cfg["linhas"][c] = [x, max(0, min(y + passo, th - h)), w, h]
                print("Todas as caixas:", {c: cfg["linhas"][c] for c in CAMPOS})
            elif chr(tecla).lower() in "ydp" and tecla != 0:
                escolhida = {"y": "SYS", "d": "DIA", "p": "PULSE"}[chr(tecla).lower()]
                print("Caixa escolhida:", escolhida)
            elif chr(tecla).lower() in "ijklunm" and tecla != 0 or tecla in (ord("o"), ord("O")):
                passo = 1 if chr(tecla).isupper() else 4
                x, y, w, h = cfg["linhas"][escolhida]
                k = chr(tecla).lower()
                if k == "i": y -= passo
                elif k == "k": y += passo
                elif k == "j": x -= passo
                elif k == "l": x += passo
                elif k == "u": h -= passo
                elif k == "o": h += passo
                elif k == "n": w -= passo
                elif k == "m": w += passo
                w, h = max(20, min(w, tw)), max(20, min(h, th))
                x, y = max(0, min(x, tw - w)), max(0, min(y, th - h))
                cfg["linhas"][escolhida] = [x, y, w, h]
                print(f"{escolhida}: [x={x}, y={y}, largura={w}, altura={h}]")
            elif tecla in (ord("s"), ord("S")):
                seven_seg.salvar_config(cfg, CONFIG)
                print(f"SALVO no config.json: c={cfg['c']} bloco={cfg['bloco']} "
                      f"limiar_segmento={cfg['limiar_segmento']} "
                      f"visor_automatico={cfg['visor_automatico']} linhas={cfg['linhas']}")
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
