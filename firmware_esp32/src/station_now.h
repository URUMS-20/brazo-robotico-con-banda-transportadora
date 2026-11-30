#pragma once
// Wire protocol shared by both stations. No IP connection is used.
#if defined(ARDUINO_ARCH_ESP32)
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <esp_arduino_version.h>

namespace StationNow {
constexpr uint32_t magic = 0x31474c46;
constexpr int peerLimit = 12;
struct Frame {
  uint32_t signature, boot, seq;
  uint8_t type;
  char flag[25];
} __attribute__((packed));
struct Received { uint8_t mac[6]; Frame frame; };
struct Peer {
  uint8_t mac[6];
  uint32_t boot, last, due;
  uint8_t retries;
  Frame pending;
};
static Peer peers[peerLimit]{};
static int count = 0;
static uint32_t boot = 0, seq = 0;
static uint8_t channel = 0;
static bool enabled = false;
static QueueHandle_t incoming = nullptr;

inline void receive(const uint8_t* mac, const uint8_t* bytes, int len) {
  if (len != sizeof(Frame)) return;
  Received r;
  memcpy(r.mac, mac, 6);
  memcpy(&r.frame, bytes, sizeof(Frame));
  if (r.frame.signature == magic && incoming) xQueueSend(incoming, &r, 0);
}

#if ESP_ARDUINO_VERSION_MAJOR >= 3
inline void rx(const esp_now_recv_info_t* info, const uint8_t* bytes, int len) {
  receive(info->src_addr, bytes, len);
}
#else
inline void rx(const uint8_t* mac, const uint8_t* bytes, int len) { receive(mac, bytes, len); }
#endif

inline void printMac(const uint8_t* mac) {
  for (int i=0;i<6;i++) Serial.printf("%02X", mac[i]);
}

inline int index(const uint8_t* mac) {
  for (int i=0;i<count;i++) if (!memcmp(mac, peers[i].mac, 6)) return i;
  return -1;
}

inline bool parseMac(const char* value, uint8_t* mac) {
  if (!value || strlen(value) != 12) return false;
  for (int i=0;i<6;i++) {
    if (!isxdigit(value[i*2]) || !isxdigit(value[i*2+1])) return false;
    char octet[] = { value[i*2], value[i*2+1], 0 };
    mac[i] = strtoul(octet, nullptr, 16);
  }
  return !(mac[0] & 1);
}

inline bool validFlag(const char* flag) {
  if (!flag) return false;
  const size_t len = strnlen(flag, 25);
  if (!len || len > 24) return false;
  for (size_t i=0;i<len;i++) if (!isalnum(flag[i]) && flag[i]!='_' && flag[i]!='-') return false;
  return true;
}

inline void status(const char* kind, const uint8_t* mac, const char* flag) {
  Serial.print("NOW "); Serial.print(kind); Serial.print(" ");
  printMac(mac); Serial.print(" "); Serial.println(flag);
}

inline bool configure(uint8_t ch) {
  if (!incoming) incoming = xQueueCreate(20, sizeof(Received));
  if (!incoming) return false;
  if (enabled) esp_now_deinit();
  enabled = false;
  xQueueReset(incoming);
  count = 0;
  if (!boot) boot = esp_random();
  WiFi.mode(WIFI_STA);
  if (esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE) != ESP_OK || esp_now_init() != ESP_OK) return false;
  if (esp_now_register_recv_cb(rx) != ESP_OK) { esp_now_deinit(); return false; }
  channel = ch;
  enabled = true;
  return true;
}

inline bool command(const char* line) {
  if (strncmp(line, "NOW ", 4)) return false;
  char copy[64];
  snprintf(copy, sizeof(copy), "%s", line+4);
  char* save;
  const char* op = strtok_r(copy, " ", &save);
  const char* arg = strtok_r(nullptr, " ", &save);
  if (!op) return true;
  if (!strcmp(op,"START") && arg) {
    char* end;
    long ch = strtol(arg, &end, 10);
    if (*end || ch < 1 || ch > 13 || !configure(ch)) Serial.println("NOW ERR RADIO");
    else {
      uint8_t local[6];
      esp_wifi_get_mac(WIFI_IF_STA, local);
      Serial.print("NOW READY "); printMac(local); Serial.printf(" %d\n", channel);
    }
    return true;
  }
  uint8_t mac[6];
  if (!enabled || !parseMac(arg, mac)) { Serial.println("NOW ERR PEER"); return true; }
  int i = index(mac);
  if (!strcmp(op,"ADD") && i < 0 && count < peerLimit) {
    esp_now_peer_info_t p{};
    memcpy(p.peer_addr, mac, 6);
    p.channel = channel;
    p.ifidx = WIFI_IF_STA;
    if (esp_now_add_peer(&p) == ESP_OK) {
      peers[count] = Peer{};
      memcpy(peers[count++].mac, mac, 6);
      status("PEER", mac, "ok");
      return true;
    }
  } else if (!strcmp(op,"SEND") && i >= 0) {
    const char* flag = strtok_r(nullptr, " ", &save);
    if (validFlag(flag)) {
      auto& p = peers[i];
      if (p.retries) { status("BUSY", mac, flag); return true; }
      p.pending = Frame{magic, boot, ++seq, 1, {}};
      strcpy(p.pending.flag, flag);
      p.retries = 6;
      p.due = millis();
      return true;
    }
  }
  Serial.println("NOW ERR COMMAND");
  return true;
}

inline void tick() {
  if (!enabled) return;
  Received r;
  for (int n=0;n<4 && xQueueReceive(incoming,&r,0)==pdPASS;n++) {
    int i = index(r.mac);
    if (i < 0 || !validFlag(r.frame.flag)) continue;
    auto& p = peers[i];
    auto& f = r.frame;
    if (f.type == 1) {
      if (p.boot != f.boot || f.seq > p.last) {
        p.boot = f.boot;
        p.last = f.seq;
        status("RX", r.mac, f.flag);
      }
      f.type = 2;
      esp_now_send(r.mac, reinterpret_cast<const uint8_t*>(&f), sizeof(f));
    } else if (f.type == 2 && p.retries && p.pending.boot==f.boot && p.pending.seq==f.seq) {
      p.retries = 0;
      status("ACK", r.mac, p.pending.flag);
    }
  }
  for (int i=0;i<count;i++) {
    auto& p = peers[i];
    if (p.retries && static_cast<int32_t>(millis()-p.due)>=0) {
      if (--p.retries == 0) status("FAIL", p.mac, p.pending.flag);
      else esp_now_send(p.mac, reinterpret_cast<const uint8_t*>(&p.pending), sizeof(Frame));
      p.due = millis()+160;
    }
  }
}
}
#else
namespace StationNow {
inline bool command(const char*) { return false; }
inline void tick() {}
}
#endif
