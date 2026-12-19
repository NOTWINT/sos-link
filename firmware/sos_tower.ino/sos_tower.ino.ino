#include <WiFi.h>
#include <DNSServer.h>
#include <WebServer.h>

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

void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_AP);
  WiFi.softAPConfig(apIP, apIP, IPAddress(255, 255, 255, 0));

  // Open Wi-Fi, channel 1, visible, up to 8 simultaneous clients
  WiFi.softAP(AP_SSID, NULL, 1, 0, 8);

  // Captive DNS: resolve EVERY domain name directly to your laptop
  dnsServer.start(DNS_PORT, "*", laptopIP);

  // Fallback if someone types 192.168.4.1 directly
  server.onNotFound(redirectToLaptop);
  server.begin();

  Serial.println("SOS-Link Tower Active: EMERGENCY-SOS-HUB");
}

void loop() {
  dnsServer.processNextRequest();
  server.handleClient();
}
