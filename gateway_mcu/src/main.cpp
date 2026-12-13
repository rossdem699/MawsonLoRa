/*
 * Mawson MX921 LoRa Repeater Bridge — Gateway MCU Firmware
 * Target: Duinotech XC-4394 (ATmega328P + SX1276 LoRa Shield)
 * Serial Port: Connected to OpenWrt AR9331 (/dev/ttyATH0) at 115200 baud.
 *
 * Description:
 * Minimal, transparent LoRa-to-UART bridge.
 * Passes framed packets between SX1276 SPI and OpenWrt AR9331.
 * Supports dynamic Spreading Factor switching (+SF:9 / +SF:11) via serial commands.
 * Keeps SRAM consumption minimal (< 700 bytes) to guarantee rock-solid stability on ATmega328P (2KB SRAM).
 */

#include <Arduino.h>
#include <SPI.h>
#include <LoRa.h>
#include <avr/wdt.h>

// Duinotech XC-4394 / Dragino LoRa Shield pinout on ATmega328P
#define LORA_CS_PIN      10
#define LORA_RST_PIN     9
#define LORA_IRQ_PIN     2

// Default LoRa RF Parameters
#define LORA_FREQUENCY   916800000L // 916.8 MHz (AU915 ISM)
#define LORA_DEFAULT_SF  9          // SF9 Default (~120ms airtime)
#define LORA_BW          125E3      // 125 kHz
#define LORA_CR          5          // 4/5
#define LORA_SYNC_WORD   0x12       // Private Sync Word 0x12
#define LORA_PREAMBLE    8
#define LORA_WAKE_PREAMBLE 300      // 300 symbols (~1.23s at SF9) for SX1262 RxDutyCycle Wake-on-LoRa

#define SERIAL_BAUD      115200
#define TURNAROUND_MS    25UL       // 25 ms RX-to-TX turnaround guard (20-30 ms)

// Max packet size = 189 bytes (7 header + 180 payload + 2 CRC)
// 189 bytes * 2 = 378 hex characters.
// Buffer: "+TX:" (4) + 378 hex + "\r\n\0" (3) = 385 bytes.
#define RX_BUFFER_MAX    400

static char serialBuf[RX_BUFFER_MAX];
static uint16_t serialBufIdx = 0;
static uint8_t currentSF = LORA_DEFAULT_SF;
static unsigned long lastRxMs = 0;

uint8_t hexNibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  return 0xFF;
}

void processIncomingLoRa() {
  int packetSize = LoRa.parsePacket();
  if (packetSize > 0) {
    int rssi = LoRa.packetRssi();
    float snr = LoRa.packetSnr();

    Serial.print(F("+RX:"));
    Serial.print(rssi);
    Serial.print(F(","));
    Serial.print(snr, 1);
    Serial.print(F(","));
    Serial.print(packetSize);
    Serial.print(F(","));

    while (LoRa.available()) {
      uint8_t b = LoRa.read();
      if (b < 0x10) Serial.print('0');
      Serial.print(b, HEX);
    }
    Serial.println();
    lastRxMs = millis();
  }
}

void handleTxCommand(const char* hexStr, uint16_t hexLen, bool longWakePreamble) {
  if (hexLen % 2 != 0 || hexLen == 0) {
    Serial.println(F("+ERR:INVALID_HEX_LEN"));
    return;
  }

  // Enforce 25 ms RX-to-TX turnaround guard so peer radio switches cleanly to RX
  unsigned long sinceRx = millis() - lastRxMs;
  if (lastRxMs != 0 && sinceRx < TURNAROUND_MS) {
    delay(TURNAROUND_MS - sinceRx);
  }

  if (longWakePreamble) {
    LoRa.setPreambleLength(LORA_WAKE_PREAMBLE);
  }

  uint16_t byteCount = hexLen / 2;
  LoRa.beginPacket();
  for (uint16_t i = 0; i < byteCount; i++) {
    uint8_t hi = hexNibble(hexStr[i * 2]);
    uint8_t lo = hexNibble(hexStr[i * 2 + 1]);
    if (hi == 0xFF || lo == 0xFF) {
      if (longWakePreamble) LoRa.setPreambleLength(LORA_PREAMBLE);
      Serial.println(F("+ERR:INVALID_HEX_CHAR"));
      return;
    }
    LoRa.write((hi << 4) | lo);
  }
  wdt_reset();
  LoRa.endPacket();
  wdt_reset();

  if (longWakePreamble) {
    LoRa.setPreambleLength(LORA_PREAMBLE);
    Serial.print(F("+OK:WAKE_DONE,"));
  } else {
    Serial.print(F("+OK:TX_DONE,"));
  }
  Serial.println(byteCount);
}

void handleSetSf(uint8_t newSf) {
  if (newSf < 6 || newSf > 12) {
    Serial.println(F("+ERR:INVALID_SF"));
    return;
  }
  LoRa.setSpreadingFactor(newSf);
  currentSF = newSf;
  Serial.print(F("+OK:SF="));
  Serial.println(currentSF);
}

void processSerialInput() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r' || c == '\n') {
      if (serialBufIdx > 0) {
        serialBuf[serialBufIdx] = '\0';
        if (strncmp(serialBuf, "+TX:", 4) == 0) {
          handleTxCommand(serialBuf + 4, serialBufIdx - 4, false);
        } else if (strncmp(serialBuf, "+WAKE:", 6) == 0) {
          handleTxCommand(serialBuf + 6, serialBufIdx - 6, true);
        } else if (strncmp(serialBuf, "+SF:", 4) == 0) {
          uint8_t sf = (uint8_t)atoi(serialBuf + 4);
          handleSetSf(sf);
        } else if (strcmp(serialBuf, "+PING") == 0) {
          Serial.print(F("+PONG,SF="));
          Serial.println(currentSF);
        } else {
          Serial.println(F("+ERR:UNKNOWN_CMD"));
        }
        serialBufIdx = 0;
      }
    } else {
      if (serialBufIdx < (RX_BUFFER_MAX - 1)) {
        serialBuf[serialBufIdx++] = c;
      }
    }
  }
}

void setup() {
  wdt_disable();
  Serial.begin(SERIAL_BAUD);
  delay(100);
  Serial.println(F("+INIT:Mawson_XC4394_Bridge_v2.0"));

  LoRa.setPins(LORA_CS_PIN, LORA_RST_PIN, LORA_IRQ_PIN);

  if (!LoRa.begin(LORA_FREQUENCY)) {
    Serial.println(F("+ERR:LORA_INIT_FAILED"));
    while (1) {
      delay(1000);
      Serial.println(F("+ERR:LORA_INIT_RETRY"));
      if (LoRa.begin(LORA_FREQUENCY)) break;
    }
  }

  LoRa.setSpreadingFactor(currentSF);
  LoRa.setSignalBandwidth(LORA_BW);
  LoRa.setCodingRate4(LORA_CR);
  LoRa.setSyncWord(LORA_SYNC_WORD);
  LoRa.setPreambleLength(LORA_PREAMBLE);
  LoRa.enableCrc();

  Serial.print(F("+OK:LORA_READY,SF="));
  Serial.println(currentSF);

  // Enable 8-second hardware watchdog timer (covers SF11 +WAKE ~5.2s airtime; auto-reboots on SPI hang)
  wdt_enable(WDTO_8S);
}

void loop() {
  wdt_reset();
  processIncomingLoRa();
  processSerialInput();
}
