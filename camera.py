"""Abertura da câmera USB (ou de uma imagem fixa, para testes)."""
import os
import sys

import cv2

import detector


class FonteImagem:
    """Finge ser uma câmera devolvendo sempre a mesma foto (útil para testar sem câmera)."""

    def __init__(self, caminho):
        self.img = cv2.imread(caminho)
        if self.img is None:
            raise SystemExit(f"Não consegui abrir a imagem: {caminho}")

    def read(self):
        return True, self.img.copy()

    def release(self):
        pass


def _tentar(indice, resolucao):
    # No Windows o DirectShow abre a webcam bem mais rápido; no Linux/Raspberry, V4L2
    if sys.platform.startswith("linux") and not os.path.exists(f"/dev/video{indice}"):
        return None
    backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_V4L2
    cap = cv2.VideoCapture(indice, backend)
    if not cap.isOpened():
        cap = cv2.VideoCapture(indice)
    if not cap.isOpened():
        return None
    w, h = resolucao
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
    ok, _ = cap.read()
    if not ok:
        cap.release()
        return None
    return cap


def _ve_o_visor(cap, proporcao, frames=8):
    """True se o visor do aparelho aparece em algum dos primeiros frames."""
    for _ in range(frames):
        ok, frame = cap.read()
        if ok and detector.detectar_visor(frame, proporcao) is not None:
            return True
    return False


def abrir(cfg, imagem=None, procurar=6):
    """Abre a câmera do config. Se ela não existir ou não estiver vendo o visor,
    procura entre as outras câmeras a que está vendo o aparelho."""
    if imagem:
        return FonteImagem(imagem)
    indice = int(cfg["camera"])
    proporcao = cfg["tamanho"][1] / cfg["tamanho"][0]

    cap = _tentar(indice, cfg["resolucao"])
    if cap is not None and _ve_o_visor(cap, proporcao):
        return cap

    reserva = cap  # abre, mas não está vendo o visor (pode estar apagado/fora do quadro)
    for outro in range(procurar):
        if outro == indice:
            continue
        c = _tentar(outro, cfg["resolucao"])
        if c is None:
            continue
        if _ve_o_visor(c, proporcao):
            if reserva is not None:
                reserva.release()
            print(f"Usando a câmera {outro}, que está vendo o aparelho. "
                  f"(Para fixar: --camera {outro} ou \"camera\": {outro} no config.json)", flush=True)
            return c
        if reserva is None:
            reserva, indice = c, outro
        else:
            c.release()

    if reserva is not None:
        if indice != int(cfg["camera"]):
            print(f"Câmera {cfg['camera']} não encontrada; usando a câmera {indice}. "
                  f"Se for a errada, use --camera N.", flush=True)
        return reserva
    raise SystemExit("Nenhuma câmera encontrada. Confira o cabo USB (no Linux: v4l2-ctl --list-devices).")
