"""Leitura de pressão arterial Omron pela câmera USB para o ARIH.

Usa camera.py, detector.py, seven_seg.py e config.json originais.
Não cria janelas, não reproduz áudio e não altera a interface Tkinter.

Uso em thread separada (não executar ler() no thread do Tkinter):
    leitor = LeitorOmron()
    resultado = leitor.ler(progresso=lambda texto: print(texto))
    # resultado: {"SYS": 107, "DIA": 67, "PULSE": 60} ou None

Antes de aceitar um resultado, a leitura precisa ver a fase de medição (o visor
sem os três números). Assim um resultado antigo no visor não é aceito por engano.

No resultado, cada campo (SYS, DIA, PULSE) é confirmado SEPARADAMENTE: vale o
valor que mais se repete nas últimas leituras daquele campo. Depois de
confirmado, o campo fica gravado, mesmo que a leitura dos outros continue
variando. Se algum campo não firmar em TEMPO_MAX_RESULTADO segundos, usa o
valor mais lido dele.
"""

import argparse
import threading
import time
from collections import Counter, deque
from pathlib import Path

import camera
import detector
import seven_seg


CONFIG_PADRAO = Path(__file__).resolve().parent / "config.json"
CAMPOS = ("SYS", "DIA", "PULSE")
NOMES = {"SYS": "Systolic", "DIA": "Diastolic", "PULSE": "Pulse"}
JANELA_LEITURAS = 15        # últimas leituras de cada campo usadas na votação
ARQUIVO_LOG = Path(__file__).resolve().parent / "pressao_log.txt"
TEMPO_MAX_RESULTADO = 20    # s: depois disso usa o valor mais lido do que faltar
TEMPO_APOS_SYS = 6          # s depois de firmar o SYS: grava DIA e PULSE pelo mais lido
MIN_REPETICOES = 3          # quantas vezes um número precisa aparecer para firmar
# Valores impossíveis são descartados antes da votação (leitura errada do visor)
FAIXA_VALIDA = {"SYS": (60, 250), "DIA": (30, 150), "PULSE": (35, 180)}


class LeitorOmron:
    def __init__(self, caminho_config=None):
        self.caminho_config = Path(caminho_config or CONFIG_PADRAO)
        self.cancelar = threading.Event()

    def parar(self):
        """Solicita o fim da leitura; a câmera será liberada em ler()."""
        self.cancelar.set()

    def visor_aceso(self, segundos=2.0, minimo_quadros=3):
        """Olha o visor do Omron pela câmera por alguns segundos.

        True  -> aparece algum número no visor (aparelho LIGADO)
        False -> visor vazio, ou visor apagado que o detector não acha (DESLIGADO)
        None  -> não deu para saber (câmera não abriu / não leu imagens)
        """
        cap = None
        imagens = 0        # quadros que a câmera entregou
        quadros = 0        # quadros em que o visor foi encontrado e lido
        com_numero = 0
        try:
            cfg = seven_seg.carregar_config(str(self.caminho_config))
            proporcao = cfg["tamanho"][1] / cfg["tamanho"][0]
            automatico = cfg.get("visor_automatico", False)
            rastreador = detector.RastreadorVisor(proporcao) if automatico else None
            cap = camera.abrir(cfg)
            fim = time.monotonic() + segundos
            while time.monotonic() < fim and not self.cancelar.is_set():
                ok, frame = cap.read()
                if not ok:
                    time.sleep(0.05)
                    continue
                imagens += 1
                cantos = rastreador.atualizar(frame) if rastreador else cfg.get("cantos")
                if cantos is None:
                    continue
                valores, _ = seven_seg.ler_display(frame, cfg, cantos)
                quadros += 1
                if any(valores.get(c) is not None for c in CAMPOS):
                    com_numero += 1
        except BaseException as erro:      # camera.py usa SystemExit sem câmera
            print("[pressão] não consegui olhar o visor:", repr(erro), flush=True)
            return None
        finally:
            if cap is not None:
                cap.release()

        if imagens < minimo_quadros:
            print(f"[pressão] câmera entregou só {imagens} imagens: estado desconhecido",
                  flush=True)
            return None
        if quadros < minimo_quadros:
            # A câmera funciona, mas o detector não achou o visor: com o visor
            # automático isso acontece com o visor APAGADO.
            if automatico:
                print("[pressão] visor não encontrado (apagado): DESLIGADO", flush=True)
                return False
            return None
        aceso = com_numero >= 2
        print(f"[pressão] visor {'LIGADO' if aceso else 'DESLIGADO'} "
              f"({com_numero}/{quadros} quadros com número)", flush=True)
        return aceso

    def ler(self, progresso=None, timeout=180, debug=False):
        """Retorna valores confirmados ou None se cancelado/esgotado o tempo.

        `progresso` recebe mensagens e é chamado na thread de leitura.
        Se usado com Tkinter, encaminhe mensagens por queue.Queue e atualize
        os widgets somente pela thread principal com root.after().
        """
        self.cancelar.clear()

        def avisar(msg):
            print(msg, flush=True)
            if progresso is not None:
                progresso(msg)

        if not self.caminho_config.exists():
            raise FileNotFoundError(f"Configuração ausente: {self.caminho_config}")

        cfg = seven_seg.carregar_config(str(self.caminho_config))
        if not all(c in cfg.get("linhas", {}) for c in CAMPOS):
            raise ValueError("Calibração incompleta: SYS, DIA e PULSE são obrigatórios")

        proporcao = cfg["tamanho"][1] / cfg["tamanho"][0]
        rastreador = (
            detector.RastreadorVisor(proporcao)
            if cfg.get("visor_automatico", False) else None
        )
        cap = None
        inicio = time.monotonic()
        viu_medicao_sem_resultado = False
        ultimo_aviso = None
        inicio_resultado = None
        historico = {c: deque(maxlen=JANELA_LEITURAS) for c in CAMPOS}
        travados = {}
        sys_firmou = None
        ultimos_sys = deque(maxlen=12)  # SYS parado em 10 de 12 leituras (~1 s) = resultado
        ultimo_visor = time.monotonic()   # última vez que o visor foi encontrado
        sem_visor_avisado = False
        ultimo_debug = 0.0
        ultima_leitura = None          # último texto "Lendo no visor" enviado

        # Registro de cada quadro lido (para descobrir problemas de leitura)
        try:
            log = open(ARQUIVO_LOG, "w", encoding="utf-8")
        except OSError:
            log = None
        try:
            avisar("Looking for the USB camera...")
            cap = camera.abrir(cfg)
            avisar("Camera connected. Start the measurement on the Omron.")

            while not self.cancelar.is_set():
                if time.monotonic() - inicio >= timeout:
                    avisar("Timed out waiting for the measurement.")
                    return None

                ok, frame = cap.read()
                if not ok:
                    time.sleep(0.1)
                    continue

                cantos = rastreador.atualizar(frame) if rastreador else cfg.get("cantos")
                if cantos is None:
                    # Avisa (uma vez) se passar 5 s sem achar o visor na imagem
                    if not sem_visor_avisado and time.monotonic() - ultimo_visor > 5:
                        avisar("I cannot see the device display. Check that the camera "
                               "is pointed at the display and that it is on.")
                        sem_visor_avisado = True
                    continue
                if sem_visor_avisado:
                    avisar("Display found. Waiting for the measurement...")
                    sem_visor_avisado = False
                ultimo_visor = time.monotonic()

                valores, _ = seven_seg.ler_display(frame, cfg, cantos)
                if log is not None:
                    log.write(f"{time.monotonic() - inicio:7.2f}  "
                              + "  ".join(f"{c}={valores.get(c)}" for c in CAMPOS) + "\n")

                # Mostra os números que está lendo (só quando mudam),
                # no terminal e na tela da interface
                lido = "  ".join(
                    f"{nome}: {'--' if valores.get(c) is None else valores.get(c)}"
                    for c, nome in (("SYS", "SYS"), ("DIA", "DIA"), ("PULSE", "PULSO"))
                )
                if lido != ultima_leitura:
                    ultima_leitura = lido
                    avisar(f"Reading the display:  {lido}")

                if debug and time.monotonic() - ultimo_debug > 1:
                    print("Lido no visor:", {c: valores.get(c) for c in CAMPOS}, flush=True)
                    ultimo_debug = time.monotonic()
                completos = all(valores.get(c) is not None for c in CAMPOS)

                # 1) Fase de medição: enquanto o Omron mede, o visor não mostra os
                #    três números. Basta ver isso uma vez para saber que uma
                #    medição nova começou (igual à versão que funcionava).
                if not viu_medicao_sem_resultado:
                    if not completos:
                        viu_medicao_sem_resultado = True
                        avisar("Waiting for the final Omron result...")
                    elif ultimo_aviso != "antigo":
                        avisar("Display shows a previous result. Start a new measurement.")
                        ultimo_aviso = "antigo"
                    continue

                # 2) O resultado começa quando o SYS PARA de mudar. Durante a
                #    medição o SYS é a pressão da braçadeira, que muda o tempo
                #    todo; no resultado ele fica parado. Só as leituras feitas a
                #    partir daí entram na votação (o "lixo" da medição fica fora).
                if inicio_resultado is None:
                    if valores.get("SYS") is not None:
                        ultimos_sys.append(valores["SYS"])
                    if valores.get("DIA") is None and valores.get("PULSE") is None:
                        continue
                    if len(ultimos_sys) < ultimos_sys.maxlen:
                        continue
                    valor_sys, qtd_sys = Counter(ultimos_sys).most_common(1)[0]
                    if qtd_sys < ultimos_sys.maxlen - 2:
                        continue
                    inicio_resultado = time.monotonic()
                    for c in CAMPOS:
                        historico[c].clear()
                    avisar("Result on the display, confirming the values...")

                # 3) Cada campo é confirmado SOZINHO: o valor que mais se repete
                #    nas últimas leituras daquele campo. Depois de confirmado, fica
                #    gravado, mesmo que a leitura continue variando.
                for c in CAMPOS:
                    v = valores.get(c)
                    if c in travados or v is None:
                        continue
                    lo, hi = FAIXA_VALIDA[c]
                    if not lo <= v <= hi:
                        continue                      # número impossível: leitura errada
                    if c == "DIA" and "SYS" in travados and v >= travados["SYS"]:
                        continue                      # diastólica nunca é maior que a sistólica
                    historico[c].append(v)
                    valor, qtd = Counter(historico[c]).most_common(1)[0]
                    if qtd >= max(MIN_REPETICOES, 1) and qtd >= 0.5 * len(historico[c]):
                        travados[c] = valor
                        avisar(f"{NOMES[c]} confirmed: {valor}")
                        if c == "SYS":
                            sys_firmou = time.monotonic()

                # Depois que o SYS firmou, DIA e PULSE não precisam firmar sozinhos:
                # passado TEMPO_APOS_SYS, vale o número que mais apareceu de cada um
                agora = time.monotonic()
                prazo = ((sys_firmou is not None and agora - sys_firmou > TEMPO_APOS_SYS)
                         or agora - inicio_resultado > TEMPO_MAX_RESULTADO)
                if len(travados) < len(CAMPOS) and prazo:
                    for c in CAMPOS:
                        if c not in travados and historico[c]:
                            travados[c] = Counter(historico[c]).most_common(1)[0][0]
                            avisar(f"{NOMES[c]} by most frequent reading: {travados[c]}")

                if len(travados) < len(CAMPOS):
                    continue

                resultado = {c: int(travados[c]) for c in CAMPOS}
                avisar(
                    "Measurement confirmed: "
                    f"{resultado['SYS']}/{resultado['DIA']} mmHg, "
                    f"pulse {resultado['PULSE']} bpm"
                )
                return resultado

            avisar("Reading cancelled.")
            return None
        finally:
            if cap is not None:
                cap.release()
            if log is not None:
                log.close()


def main():
    parser = argparse.ArgumentParser(description="Teste isolado do leitor Omron")
    parser.add_argument("--config", default=str(CONFIG_PADRAO))
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--debug", action="store_true",
                        help="mostra a cada segundo os números lidos no visor")
    parser.add_argument("--estado", action="store_true",
                        help="só diz se o Omron está ligado ou desligado")
    args = parser.parse_args()
    leitor = LeitorOmron(args.config)
    if args.estado:
        print("ESTADO:", {True: "LIGADO", False: "DESLIGADO", None: "DESCONHECIDO"}[
            leitor.visor_aceso()])
        return
    try:
        resultado = leitor.ler(timeout=args.timeout, debug=args.debug)
        print("RESULTADO:", resultado)
    except KeyboardInterrupt:
        leitor.parar()
        print("Interrompido.")


if __name__ == "__main__":
    main()
