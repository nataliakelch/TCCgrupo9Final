/*
 * ==========================================================================
 *  ARIH - Assistente de Recepção Inteligente Hospitalar
 *  Firmware de aquisição de sensores - ESP32-WROOM-32D
 * ==========================================================================
 *
 *  A ESP32 fica PARADA esperando comandos da Raspberry Pi (USB/Serial,
 *  115200 baud). Cada comando executa UM bloco de medição. A ESP32 faz
 *  todos os cálculos e devolve apenas o resultado final.
 *
 *  Sensores (todos no mesmo barramento I2C, SDA = 21 / SCL = 22):
 *    - MAX30102  (0x57) -> frequência cardíaca e SpO2
 *    - VL53L0X   (0x29) -> distância (altura)
 *    - MLX90614  (0x5A) -> temperatura sem contato
 *
 *  O barramento roda em 100 kHz porque o MLX90614 (SMBus) não é
 *  confiável em 400 kHz.
 *
 * --------------------------------------------------------------------------
 *  PROTOCOLO
 * --------------------------------------------------------------------------
 *  Raspberry -> ESP32: um comando por linha, terminado em '\n'
 *
 *    PING       -> testa a comunicação
 *    STATUS     -> informa quais sensores foram encontrados
 *    ALTURA     -> mede a distância até a cabeça do paciente
 *    TEMP       -> mede a temperatura
 *    CARDIACO   -> mede BPM e SpO2
 *    CANCELAR   -> interrompe a medição em andamento
 *
 *  ESP32 -> Raspberry: SEMPRE uma linha JSON por resposta
 *
 *    {"cmd":"TEMP","status":"ok","temperatura_c":36.4}
 *    {"cmd":"CARDIACO","status":"ok","bpm":74,"spo2":98}
 *    {"cmd":"ALTURA","status":"ok","distancia_mm":412}
 *    {"cmd":"TEMP","status":"erro","erro":"timeout","msg":"..."}
 *    {"cmd":"CARDIACO","status":"cancelado"}
 *
 *  Linhas que começam com "# " são apenas LOG (para acompanhar no
 *  Monitor Serial). A Raspberry ignora essas linhas e só lê o JSON.
 *
 *  Ao ligar/reiniciar, a ESP32 envia:
 *    {"cmd":"BOOT","status":"ok","fw":"...","max30102":true,...}
 *
 * --------------------------------------------------------------------------
 *  BIBLIOTECAS (Arduino IDE > Gerenciador de Bibliotecas)
 * --------------------------------------------------------------------------
 *    - SparkFun MAX3010x Pulse and Proximity Sensor Library
 *    - Adafruit_VL53L0X
 *    - Adafruit MLX90614 Library
 *  Placa: "ESP32 Dev Module"
 * ==========================================================================
 */

#include <Wire.h>
#include "MAX30105.h"
#include "heartRate.h"
#include "Adafruit_VL53L0X.h"
#include <Adafruit_MLX90614.h>
// Deve ser o ÚLTIMO include: este arquivo define macros genéricas
// (ex.: BUFFER_SIZE) que podem conflitar com outras bibliotecas.
#include "spo2_algorithm.h"

// ==========================================================================
//  CONFIGURAÇÕES GERAIS
// ==========================================================================

#define FW_VERSAO   "ARIH-ESP32 1.1"
#define BAUD_RATE   115200
#define PINO_SDA    21
#define PINO_SCL    22
#define I2C_CLOCK   100000      // 100 kHz (exigência do MLX90614)
#define I2C_TIMEOUT_MS 50       // não trava se o barramento I2C ficar preso

// O totem não tem mais sensor de altura: 0 = o VL53L0X é ignorado
// (não é procurado no barramento e o comando ALTURA responde sensor_ausente)
#define USAR_VL53   0

// ==========================================================================
//  CONFIGURAÇÕES - ALTURA (VL53L0X)
// ==========================================================================

#define ALTURA_LEITURAS        20     // leituras por medição
#define ALTURA_MIN_VALIDAS     10     // mínimo de leituras válidas
#define ALTURA_TIMEOUT_MS      5000
#define ALTURA_DISPERSAO_MAX   30     // mm - acima disso o paciente se mexeu

// Altura do sensor em relação ao chão (em mm).
// TODO: medir no totem e descomentar.
// #define ALTURA_SENSOR_MM    2100

// ==========================================================================
//  CONFIGURAÇÕES - TEMPERATURA (MLX90614)
// ==========================================================================

#define TEMP_AMOSTRAS          10     // janela de leituras consecutivas
#define TEMP_INTERVALO_MS      100
#define TEMP_TIMEOUT_MS        15000
#define TEMP_MIN_VALIDA        28.0   // abaixo disso: não há pulso no sensor
#define TEMP_MAX_VALIDA        45.0
#define TEMP_DIF_AMBIENTE      1.5    // pele precisa estar X °C acima do ambiente
#define TEMP_VARIACAO_MAX      0.5    // máx - mín dentro da janela (estabilidade)

// Compensação pulso -> temperatura corporal.
// A pele do pulso costuma ler abaixo da temperatura central.
// Calibrar comparando com um termômetro clínico.
#define TEMP_OFFSET_C          0.0

// ==========================================================================
//  CONFIGURAÇÕES - CARDÍACO (MAX30102)
// ==========================================================================

#define DEDO_IR_MIN            50000  // mesmo limiar do código de teste
#define CARD_TIMEOUT_MS        40000
#define AMOSTRAS_HZ            100    // 400 Hz com média de 4 no próprio sensor
#define BATIDAS_DESCARTAR      2      // primeiras batidas após colocar o dedo
#define BATIDAS_NECESSARIAS    10
#define BPM_MIN                40
#define BPM_MAX                200

// O algoritmo de SpO2 da Maxim trabalha a 25 Hz com janela de 4 s.
#define DECIMACAO              4      // 100 Hz / 4 = 25 Hz
#define SPO2_JANELA            100    // 4 s a 25 Hz
#define SPO2_PASSO             25     // recalcula a cada 1 s
#define SPO2_LEITURAS          5      // leituras válidas necessárias
#define SPO2_MIN               70
#define SPO2_MAX               100

// ==========================================================================
//  OBJETOS E ESTADO
// ==========================================================================

MAX30105          particleSensor;
Adafruit_VL53L0X  lox = Adafruit_VL53L0X();
Adafruit_MLX90614 mlx = Adafruit_MLX90614();

bool okMax = false;
bool okLox = false;
bool okMlx = false;

String bufferComando = "";

uint32_t bufIR[SPO2_JANELA];
uint32_t bufRed[SPO2_JANELA];

// ==========================================================================
//  UTILITÁRIOS
// ==========================================================================

// Log para o Monitor Serial (a Raspberry ignora linhas com "# ")
#define LOG(...) do { Serial.print("# "); Serial.printf(__VA_ARGS__); Serial.println(); } while (0)

// Ordenação por inserção (vetores pequenos) - usada para calcular medianas
#define CORPO_ORDENAR(TIPO)              \
  for (int i = 1; i < n; i++) {          \
    TIPO chave = v[i];                   \
    int j = i - 1;                       \
    while (j >= 0 && v[j] > chave) {     \
      v[j + 1] = v[j];                   \
      j--;                               \
    }                                    \
    v[j + 1] = chave;                    \
  }

void ordenar(uint16_t *v, int n) { CORPO_ORDENAR(uint16_t) }
void ordenar(float *v, int n)    { CORPO_ORDENAR(float) }
void ordenar(int32_t *v, int n)  { CORPO_ORDENAR(int32_t) }

void enviarErro(const char *cmd, const char *codigo, const char *msg) {
  Serial.printf("{\"cmd\":\"%s\",\"status\":\"erro\",\"erro\":\"%s\",\"msg\":\"%s\"}\n",
                cmd, codigo, msg);
}

void enviarCancelado(const char *cmd) {
  Serial.printf("{\"cmd\":\"%s\",\"status\":\"cancelado\"}\n", cmd);
}

// Mantém só letras, números e '_' (evita quebrar o JSON com lixo na serial)
String limparTexto(const String &s) {
  String r = "";
  for (unsigned int i = 0; i < s.length() && r.length() < 20; i++) {
    char c = s[i];
    if (isalnum(c) || c == '_') r += c;
  }
  return r;
}

// Lê a serial sem bloquear. Retorna true quando uma linha completa chegou.
bool lerComando(String &cmd) {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (bufferComando.length() > 0) {
        cmd = bufferComando;
        bufferComando = "";
        cmd.trim();
        cmd.toUpperCase();
        return cmd.length() > 0;
      }
    } else if (bufferComando.length() < 32) {
      bufferComando += c;
    }
  }
  return false;
}

// Chamado DENTRO das medições: atende CANCELAR e recusa outros comandos.
bool verificarCancelamento() {
  String cmd;
  while (lerComando(cmd)) {
    if (cmd == "CANCELAR") {
      LOG("Cancelamento recebido");
      return true;
    }
    String limpo = limparTexto(cmd);
    enviarErro(limpo.c_str(), "ocupado", "ESP32 executando outra medicao");
  }
  return false;
}

// ==========================================================================
//  INICIALIZAÇÃO DOS SENSORES
// ==========================================================================

bool iniciarMAX() {
  if (!particleSensor.begin(Wire, I2C_SPEED_STANDARD)) return false;
  // brilho 0x1F (padrão), média 4, LEDs vermelho + IR,
  // 400 Hz, largura de pulso 411 us, faixa ADC 4096 -> 100 amostras/s
  particleSensor.setup(0x1F, 4, 2, 400, 411, 4096);
  particleSensor.shutDown();   // LEDs apagados até uma medição começar
  return true;
}

bool iniciarLOX() {
#if USAR_VL53
  return lox.begin();
#else
  return false;
#endif
}

bool iniciarMLX() {
  if (!mlx.begin()) return false;
  return !isnan(mlx.readAmbientTempC());
}

// Algumas bibliotecas reconfiguram o clock no begin(); força 100 kHz de novo.
void ajustarClockI2C() {
  Wire.setClock(I2C_CLOCK);
}

// Se o sensor falhou no boot, tenta de novo quando for usado.
bool garantirMAX() { if (!okMax) { okMax = iniciarMAX(); ajustarClockI2C(); } return okMax; }
bool garantirLOX() {
  if (!USAR_VL53) return false;
  if (!okLox) { okLox = iniciarLOX(); ajustarClockI2C(); }
  return okLox;
}
bool garantirMLX() { if (!okMlx) { okMlx = iniciarMLX(); ajustarClockI2C(); } return okMlx; }

void enviarStatus(const char *cmd) {
  Serial.printf("{\"cmd\":\"%s\",\"status\":\"ok\",\"fw\":\"%s\","
                "\"max30102\":%s,\"vl53l0x\":%s,\"mlx90614\":%s}\n",
                cmd, FW_VERSAO,
                okMax ? "true" : "false",
                okLox ? "true" : "false",
                okMlx ? "true" : "false");
}

// ==========================================================================
//  BLOCO 1 - ALTURA (VL53L0X)
// ==========================================================================

void medirAltura() {
  const char *CMD = "ALTURA";

  if (!garantirLOX()) {
    enviarErro(CMD, "sensor_ausente", "VL53L0X nao respondeu");
    return;
  }

  LOG("ALTURA: iniciando %d leituras", ALTURA_LEITURAS);

  uint16_t leituras[ALTURA_LEITURAS];
  int n = 0;
  int tentativas = 0;
  unsigned long inicio = millis();

  while (tentativas < ALTURA_LEITURAS * 2 && n < ALTURA_LEITURAS &&
         millis() - inicio < ALTURA_TIMEOUT_MS) {

    if (verificarCancelamento()) { enviarCancelado(CMD); return; }

    VL53L0X_RangingMeasurementData_t medida;
    VL53L0X_Error erro = lox.rangingTest(&medida, false);
    tentativas++;

    // RangeStatus 4 = fora de alcance / sinal fraco
    if (erro == VL53L0X_ERROR_NONE && medida.RangeStatus != 4 &&
        medida.RangeMilliMeter > 0 && medida.RangeMilliMeter < 8000) {
      leituras[n++] = medida.RangeMilliMeter;
      LOG("ALTURA: leitura %d = %u mm", n, medida.RangeMilliMeter);
    } else {
      LOG("ALTURA: leitura invalida (status %d)", medida.RangeStatus);
    }
  }

  if (n < ALTURA_MIN_VALIDAS) {
    enviarErro(CMD, "sem_leitura", "Nenhum paciente detectado sob o sensor");
    return;
  }

  // Mediana descarta leituras isoladas erradas
  ordenar(leituras, n);
  uint16_t distancia = leituras[n / 2];
  uint16_t dispersao = leituras[(n * 3) / 4] - leituras[n / 4];   // intervalo interquartil

  LOG("ALTURA: mediana = %u mm, dispersao = %u mm (%d validas)", distancia, dispersao, n);

  if (dispersao > ALTURA_DISPERSAO_MAX) {
    enviarErro(CMD, "instavel", "Paciente se movimentou durante a medicao");
    return;
  }

  // ---- Cálculo da altura (habilitar quando ALTURA_SENSOR_MM for definido) ----
  // float alturaM = (ALTURA_SENSOR_MM - distancia) / 1000.0;
  // LOG("ALTURA: altura do paciente = %.2f m", alturaM);
  // Serial.printf("{\"cmd\":\"ALTURA\",\"status\":\"ok\",\"distancia_mm\":%u,\"altura_m\":%.2f}\n",
  //               distancia, alturaM);
  // return;
  // ---------------------------------------------------------------------------

  Serial.printf("{\"cmd\":\"ALTURA\",\"status\":\"ok\",\"distancia_mm\":%u}\n", distancia);
}

// ==========================================================================
//  BLOCO 2 - TEMPERATURA (MLX90614)
// ==========================================================================

void medirTemperatura() {
  const char *CMD = "TEMP";

  if (!garantirMLX()) {
    enviarErro(CMD, "sensor_ausente", "MLX90614 nao respondeu");
    return;
  }

  LOG("TEMP: aguardando pulso no sensor");

  float janela[TEMP_AMOSTRAS];
  int n = 0;
  bool viuPulso = false;
  unsigned long inicio = millis();

  while (millis() - inicio < TEMP_TIMEOUT_MS) {

    if (verificarCancelamento()) { enviarCancelado(CMD); return; }

    float objeto = mlx.readObjectTempC();
    float ambiente = mlx.readAmbientTempC();

    bool valido = !isnan(objeto) && !isnan(ambiente) &&
                  objeto >= TEMP_MIN_VALIDA && objeto <= TEMP_MAX_VALIDA &&
                  (objeto - ambiente) >= TEMP_DIF_AMBIENTE;

    if (!valido) {
      if (n > 0) LOG("TEMP: pulso saiu do sensor, reiniciando janela");
      n = 0;
      LOG("TEMP: objeto=%.2f C ambiente=%.2f C (aguardando pulso)", objeto, ambiente);
    } else {
      viuPulso = true;
      janela[n++] = objeto;
      LOG("TEMP: amostra %d/%d = %.2f C (ambiente %.2f C)", n, TEMP_AMOSTRAS, objeto, ambiente);

      if (n == TEMP_AMOSTRAS) {
        float soma = 0, minimo = janela[0], maximo = janela[0];
        for (int i = 0; i < n; i++) {
          soma += janela[i];
          if (janela[i] < minimo) minimo = janela[i];
          if (janela[i] > maximo) maximo = janela[i];
        }

        if (maximo - minimo <= TEMP_VARIACAO_MAX) {
          float resultado = soma / n + TEMP_OFFSET_C;
          LOG("TEMP: estavel, media = %.2f C (variacao %.2f C)", resultado, maximo - minimo);
          Serial.printf("{\"cmd\":\"TEMP\",\"status\":\"ok\",\"temperatura_c\":%.1f}\n", resultado);
          return;
        }

        // Ainda instável: descarta a amostra mais antiga e continua
        LOG("TEMP: variacao %.2f C ainda alta, continuando", maximo - minimo);
        for (int i = 1; i < n; i++) janela[i - 1] = janela[i];
        n--;
      }
    }

    delay(TEMP_INTERVALO_MS);
  }

  if (!viuPulso) enviarErro(CMD, "sem_pulso", "Pulso nao detectado no sensor");
  else           enviarErro(CMD, "timeout", "Leitura nao estabilizou");
}

// ==========================================================================
//  BLOCO 3 - FREQUÊNCIA CARDÍACA + SpO2 (MAX30102)
// ==========================================================================

void medirCardiaco() {
  const char *CMD = "CARDIACO";

  if (!garantirMAX()) {
    enviarErro(CMD, "sensor_ausente", "MAX30102 nao respondeu");
    return;
  }

  particleSensor.wakeUp();
  particleSensor.clearFIFO();
  LOG("CARDIACO: aguardando dedo no sensor");

  // BPM
  float bpms[BATIDAS_NECESSARIAS];
  int nBpm = 0;
  int descartadas = 0;
  uint32_t amostra = 0;
  uint32_t ultimaBatida = 0;
  bool temUltimaBatida = false;

  // SpO2
  int32_t spo2s[SPO2_LEITURAS];
  int nSpo2 = 0;
  uint32_t somaIR = 0, somaRed = 0;
  int contDecimacao = 0;
  int nJanela = 0;
  int novasAmostras = 0;

  bool dedoPresente = false;
  bool viuDedo = false;
  unsigned long inicio = millis();
  unsigned long ultimoAviso = 0;

  while (millis() - inicio < CARD_TIMEOUT_MS) {

    if (verificarCancelamento()) {
      particleSensor.shutDown();
      enviarCancelado(CMD);
      return;
    }

    particleSensor.check();   // lê o FIFO do sensor

    while (particleSensor.available()) {
      uint32_t red = particleSensor.getFIFORed();
      uint32_t ir  = particleSensor.getFIFOIR();
      particleSensor.nextSample();
      amostra++;

      // ---------- Detecção do dedo ----------
      if (ir < DEDO_IR_MIN) {
        if (dedoPresente) LOG("CARDIACO: dedo removido, reiniciando medicao");
        dedoPresente = false;
        nBpm = 0; descartadas = 0; temUltimaBatida = false;
        nSpo2 = 0; nJanela = 0; novasAmostras = 0;
        somaIR = 0; somaRed = 0; contDecimacao = 0;
        continue;
      }
      if (!dedoPresente) {
        dedoPresente = true;
        viuDedo = true;
        LOG("CARDIACO: dedo detectado (IR=%lu)", (unsigned long)ir);
      }

      // ---------- Frequência cardíaca (mesmo algoritmo do teste) ----------
      if (checkForBeat(ir)) {
        if (temUltimaBatida) {
          // Intervalo medido em amostras (10 ms cada): mais preciso que millis()
          float bpm = 60.0f * AMOSTRAS_HZ / (float)(amostra - ultimaBatida);

          if (bpm >= BPM_MIN && bpm <= BPM_MAX) {
            if (descartadas < BATIDAS_DESCARTAR) {
              descartadas++;
              LOG("CARDIACO: batida descartada (estabilizando) %.0f bpm", bpm);
            } else if (nBpm < BATIDAS_NECESSARIAS) {
              bpms[nBpm++] = bpm;
              LOG("CARDIACO: batida %d/%d = %.0f bpm", nBpm, BATIDAS_NECESSARIAS, bpm);
            }
          } else {
            LOG("CARDIACO: batida fora da faixa (%.0f bpm), ignorada", bpm);
          }
        }
        ultimaBatida = amostra;
        temUltimaBatida = true;
      }

      // ---------- SpO2: reduz de 100 Hz para 25 Hz ----------
      somaIR += ir;
      somaRed += red;
      contDecimacao++;

      if (contDecimacao == DECIMACAO) {
        uint32_t irMedio  = somaIR / DECIMACAO;
        uint32_t redMedio = somaRed / DECIMACAO;
        somaIR = 0; somaRed = 0; contDecimacao = 0;

        if (nJanela < SPO2_JANELA) {
          bufIR[nJanela]  = irMedio;
          bufRed[nJanela] = redMedio;
          nJanela++;
        } else {
          // janela deslizante: descarta a amostra mais antiga
          memmove(bufIR,  bufIR + 1,  (SPO2_JANELA - 1) * sizeof(uint32_t));
          memmove(bufRed, bufRed + 1, (SPO2_JANELA - 1) * sizeof(uint32_t));
          bufIR[SPO2_JANELA - 1]  = irMedio;
          bufRed[SPO2_JANELA - 1] = redMedio;
        }
        novasAmostras++;

        if (nJanela == SPO2_JANELA && novasAmostras >= SPO2_PASSO) {
          novasAmostras = 0;
          int32_t spo2, hrAlg;
          int8_t spo2Valido, hrValido;
          maxim_heart_rate_and_oxygen_saturation(bufIR, SPO2_JANELA, bufRed,
                                                 &spo2, &spo2Valido, &hrAlg, &hrValido);

          if (spo2Valido && spo2 >= SPO2_MIN && spo2 <= SPO2_MAX) {
            if (nSpo2 < SPO2_LEITURAS) {
              spo2s[nSpo2++] = spo2;
              LOG("CARDIACO: SpO2 %d/%d = %ld%%", nSpo2, SPO2_LEITURAS, (long)spo2);
            }
          } else {
            LOG("CARDIACO: SpO2 invalido nesta janela");
          }
        }
      }
    }

    if (!dedoPresente && millis() - ultimoAviso > 2000) {
      LOG("CARDIACO: aguardando dedo (IR baixo)");
      ultimoAviso = millis();
    }

    // ---------- Resultado final ----------
    if (nBpm >= BATIDAS_NECESSARIAS && nSpo2 >= SPO2_LEITURAS) {
      particleSensor.shutDown();

      ordenar(bpms, nBpm);
      ordenar(spo2s, nSpo2);
      int bpmFinal  = (int)lroundf(bpms[nBpm / 2]);   // mediana
      int spo2Final = (int)spo2s[nSpo2 / 2];          // mediana

      LOG("CARDIACO: resultado BPM = %d, SpO2 = %d%%", bpmFinal, spo2Final);
      Serial.printf("{\"cmd\":\"CARDIACO\",\"status\":\"ok\",\"bpm\":%d,\"spo2\":%d}\n",
                    bpmFinal, spo2Final);
      return;
    }
  }

  particleSensor.shutDown();
  if (!viuDedo) enviarErro(CMD, "sem_dedo", "Dedo nao detectado no sensor");
  else          enviarErro(CMD, "timeout", "Sinal instavel, leitura nao concluida");
}

// ==========================================================================
//  DESPACHANTE DE COMANDOS
// ==========================================================================

void processarComando(const String &cmd) {
  LOG("Comando recebido: %s", cmd.c_str());

  if (cmd == "PING") {
    Serial.printf("{\"cmd\":\"PING\",\"status\":\"ok\",\"fw\":\"%s\"}\n", FW_VERSAO);
  } else if (cmd == "STATUS") {
    enviarStatus("STATUS");
  } else if (cmd == "ALTURA") {
    medirAltura();
  } else if (cmd == "TEMP") {
    medirTemperatura();
  } else if (cmd == "CARDIACO") {
    medirCardiaco();
  } else if (cmd == "CANCELAR") {
    // Nada em execução: apenas confirma
    Serial.println("{\"cmd\":\"CANCELAR\",\"status\":\"ok\"}");
  } else {
    String limpo = limparTexto(cmd);
    enviarErro(limpo.c_str(), "comando_desconhecido", "Comando nao reconhecido");
  }
}

// ==========================================================================
//  SETUP E LOOP
// ==========================================================================

void setup() {
  Serial.begin(BAUD_RATE);
  delay(300);
  LOG("ARIH - iniciando (%s)", FW_VERSAO);

  Wire.begin(PINO_SDA, PINO_SCL);
  Wire.setTimeOut(I2C_TIMEOUT_MS);
  ajustarClockI2C();

  // Um aviso ANTES de cada sensor: se a ESP32 travar, a última linha
  // mostrada no terminal diz qual sensor (ou fio) está travando o I2C.
  LOG("Procurando MAX30102...");
  okMax = iniciarMAX();  ajustarClockI2C();
  if (USAR_VL53) {
    LOG("Procurando VL53L0X...");
    okLox = iniciarLOX();  ajustarClockI2C();
  }
  LOG("Procurando MLX90614...");
  okMlx = iniciarMLX();  ajustarClockI2C();

  LOG("ARIH - firmware %s", FW_VERSAO);
  LOG("MAX30102: %s", okMax ? "OK" : "NAO ENCONTRADO");
  LOG("VL53L0X : %s", USAR_VL53 ? (okLox ? "OK" : "NAO ENCONTRADO") : "DESATIVADO");
  LOG("MLX90614: %s", okMlx ? "OK" : "NAO ENCONTRADO");
  LOG("Aguardando comandos (PING, STATUS, ALTURA, TEMP, CARDIACO, CANCELAR)");

  enviarStatus("BOOT");
}

void loop() {
  String cmd;
  if (lerComando(cmd)) {
    processarComando(cmd);
  }
}
