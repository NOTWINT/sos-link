#include <WiFi.h>
#include <DNSServer.h>
#include <WebServer.h>
#include "esp_wifi.h"

const char* AP_SSID = "EMERGENCY-SOS-HUB";
const byte DNS_PORT = 53;

IPAddress apIP(192, 168, 4, 1);
// Use .50 for the laptop so it never collides with DHCP phones (.2, .3, .4...)
IPAddress laptopIP(192, 168, 4, 50);

DNSServer dnsServer;
WebServer server(80);

void redirectToLaptop() {
  server.sendHeader("Location", "http://192.168.4.50/", true);
  server.send(302, "text/plain", "Redirecting to SOS-Link...");
}

void handleStations() {
  wifi_sta_list_t sta_list;
  memset(&sta_list, 0, sizeof(sta_list));
  esp_wifi_ap_get_sta_list(&sta_list);

  String json = "{\"uptime_s\":";
  json += String(millis() / 1000);
  json += ",\"count\":";
  json += String(sta_list.num);
  json += ",\"stations\":[";

  for (int i = 0; i < sta_list.num; i++) {
    if (i > 0) json += ",";
    const uint8_t* mac = sta_list.sta[i].mac;
    char macStr[18];
    snprintf(
      macStr,
      sizeof(macStr),
      "%02X:%02X:%02X:%02X:%02X:%02X",
      mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]
    );
    json += "{\"mac\":\"";
    json += macStr;
    json += "\",\"rssi\":";
    json += String(sta_list.sta[i].rssi);
    json += "}";
  }

  json += "]}";
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.send(200, "application/json", json);
}

void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_AP);
  WiFi.softAPConfig(apIP, apIP, IPAddress(255, 255, 255, 0));

  // Open Wi-Fi, channel 1, visible, up to 8 simultaneous clients
  WiFi.softAP(AP_SSID, NULL, 1, 0, 8);

  // Captive DNS: resolve EVERY domain name directly to your laptop
  dnsServer.start(DNS_PORT, "*", laptopIP);

  // Live RF station telemetry for SOS-Link Mission Control
  server.on("/stations", HTTP_GET, handleStations);

  // Fallback if someone types 192.168.4.1 directly
  server.onNotFound(redirectToLaptop);
  server.begin();

  Serial.println("SOS-Link Tower v4 Active: EMERGENCY-SOS-HUB");
}

void loop() {
  dnsServer.processNextRequest();
  server.handleClient();
}

