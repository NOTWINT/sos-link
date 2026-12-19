const int BUZZER_PIN = 8;   // Optional 5V active buzzer (+ to D8, - to GND)
const int PANIC_PIN  = 2;   // Optional foil/button switch between D2 and GND

// Morse SOS timing in ms: S (3 short), O (3 long), S (3 short), pause
const unsigned long morsePattern[] = {
  150, 150, 150, 150, 150, 400,
  450, 150, 450, 150, 450, 400,
  150, 150, 150, 150, 150, 1000
};
const int PATTERN_LEN = sizeof(morsePattern) / sizeof(morsePattern[0]);

bool alertActive = false;
int stepIndex = 0;
unsigned long lastStepTime = 0;
unsigned long lastPanicTime = 0;
String serialBuf = "";

void setOutputs(bool on) {
  digitalWrite(LED_BUILTIN, on ? HIGH : LOW);
  digitalWrite(BUZZER_PIN, on ? HIGH : LOW);
}

void setup() {
  Serial.begin(9600);
  pinMode(LED_BUILTIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(PANIC_PIN, INPUT_PULLUP);
  setOutputs(false);
}

void loop() {
  // 1. Listen for ALERT / CLEAR commands from Python
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      serialBuf.trim();
      if (serialBuf == "ALERT") {
        alertActive = true;
        stepIndex = 0;
        lastStepTime = millis();
        setOutputs(true);
      } else if (serialBuf == "CLEAR") {
        alertActive = false;
        setOutputs(false);
      }
      serialBuf = "";
    } else {
      serialBuf += c;
    }
  }

  // 2. Non-blocking Morse SOS blinker
  if (alertActive) {
    unsigned long now = millis();
    if (now - lastStepTime >= morsePattern[stepIndex]) {
      lastStepTime = now;
      stepIndex = (stepIndex + 1) % PATTERN_LEN;
      setOutputs(stepIndex % 2 == 0);
    }
  }

  // 3. Physical panic button (D2 shorted to GND, 3-second cooldown)
  if (digitalRead(PANIC_PIN) == LOW && (millis() - lastPanicTime > 3000)) {
    lastPanicTime = millis();
    Serial.println("PANIC");
  }
}
