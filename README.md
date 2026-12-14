# ARIH - Assistente de Recepção Inteligente Hospitalar

Totem de triagem hospitalar (Raspberry Pi 4 + ESP32), TCC em Engenharia de Controle e Automação - FEI.

## Estrutura

- `interface_arih.py` - aplicação principal (Tkinter), fluxo de cadastro, questionário e medições.
- `impressora_arih.py` - impressão da etiqueta com QR Code (POS-5890K). iPhone usa vCard, Android usa texto.
- `pressao_omron.py` - leitura do visor do Omron HEM-7144 pela câmera USB (votação de dígitos de sete segmentos).
- `ver_camera.py` - utilitário para testar a câmera USB.
- `gerar_falas_en.py` - gera os áudios em inglês (Piper TTS) em `audios/falas/`.
- `firmware/arih_sensores_esp32/` - firmware do ESP32 (sensores de temperatura e oxímetro/cardíaco, comandos PING, STATUS, TEMP, CARDIACO, CANCELAR).
- `mock/` - simulações de câmera e leitura de visor para testes sem hardware.
- `stub/` - stub mínimo da biblioteca escpos para testes sem a impressora.
- `tools/capturar_telas.py` - captura automática das telas com Xvfb para conferência visual.
- `assets/` - imagens de teste das etiquetas QR e capturas de tela.

## Observações

- A balança Toledo 2096PP (módulo `balanca_toledo.py`) e o módulo de leitura de peso não estavam no conjunto de arquivos disponível aqui e não foram incluídos.
- Os arquivos de voz (`vozes/*.onnx`) não estão no repositório. Baixe `en_US-lessac-medium` na Raspberry Pi antes de rodar `gerar_falas_en.py`.
- Variáveis de ambiente para execução sem monitor principal: `ARIH_JANELA`, `ARIH_MONITOR`, `ARIH_TOUCH`.
