"""Generate printable QR codes and a 2-step table tent card for SOS-Link."""

from pathlib import Path
import sys

try:
    import qrcode
except ImportError:
    print('Missing dependency: qrcode. Install it with:')
    print('  pip install "qrcode[pil]"')
    sys.exit(1)

BASE_DIR = Path(__file__).parent
OUT_DIR = BASE_DIR / "printables"
OUT_DIR.mkdir(exist_ok=True)

WIFI_QR_PAYLOAD = "WIFI:T:nopass;S:EMERGENCY-SOS-HUB;;"
PORTAL_QR_PAYLOAD = "http://192.168.4.50/"


def save_qr(payload: str, filename: str) -> Path:
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=3,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0b1220", back_color="#ffffff")
    out_path = OUT_DIR / filename
    img.save(out_path)
    return out_path


TENT_CARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>SOS-Link | Printable Table Tent Card</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #e2e8f0;
      color: #0f172a;
      padding: 24px;
      display: flex;
      justify-content: center;
    }
    .sheet {
      width: 100%;
      max-width: 820px;
      background: #ffffff;
      border: 2px solid #0f172a;
      border-radius: 14px;
      padding: 28px;
      box-shadow: 0 12px 32px rgba(15, 23, 42, 0.14);
    }
    .header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 3px solid #dc2626;
      padding-bottom: 14px;
      margin-bottom: 22px;
    }
    .title { font-size: 2rem; font-weight: 900; letter-spacing: 0.06em; color: #dc2626; }
    .subtitle { font-size: 0.95rem; font-weight: 700; color: #334155; text-transform: uppercase; letter-spacing: 0.05em; }
    .badge {
      background: #0f172a;
      color: #ffffff;
      font-weight: 800;
      font-size: 0.8rem;
      padding: 6px 12px;
      border-radius: 999px;
      letter-spacing: 0.05em;
    }
    .steps {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 22px;
    }
    .step-card {
      border: 2px solid #cbd5e1;
      border-radius: 12px;
      padding: 20px;
      text-align: center;
      background: #f8fafc;
    }
    .step-num {
      display: inline-block;
      background: #dc2626;
      color: #ffffff;
      font-weight: 800;
      font-size: 0.82rem;
      padding: 4px 12px;
      border-radius: 999px;
      margin-bottom: 10px;
      letter-spacing: 0.05em;
    }
    .step-card h2 { font-size: 1.25rem; margin-bottom: 6px; color: #0f172a; }
    .step-card p { font-size: 0.92rem; color: #475569; margin-bottom: 14px; }
    .qr-img {
      width: 220px;
      height: 220px;
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      background: #ffffff;
      padding: 6px;
    }
    .mono-box {
      margin-top: 12px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.95rem;
      font-weight: 800;
      background: #0f172a;
      color: #f8fafc;
      padding: 8px 12px;
      border-radius: 8px;
      display: inline-block;
    }
    .footer {
      margin-top: 20px;
      padding-top: 12px;
      border-top: 1px dashed #94a3b8;
      display: flex;
      justify-content: space-between;
      font-size: 0.85rem;
      color: #475569;
      font-weight: 600;
    }
    @media print {
      body { background: #ffffff; padding: 0; }
      .sheet { box-shadow: none; border-width: 2px; max-width: 100%; }
      .no-print { display: none; }
    }
  </style>
</head>
<body>
  <div class="sheet">
    <div class="header">
      <div>
        <div class="title">SOS-LINK</div>
        <div class="subtitle">Zero-Internet Emergency Mesh &amp; Offline First-Aid AI</div>
      </div>
      <span class="badge">NO SIM / NO INTERNET NEEDED</span>
    </div>

    <div class="steps">
      <div class="step-card">
        <span class="step-num">STEP 1</span>
        <h2>Join Offline Wi-Fi</h2>
        <p>Scan with your phone camera to connect to the local emergency hub.</p>
        <img class="qr-img" src="qr_wifi.png" alt="Wi-Fi QR Code">
        <div><span class="mono-box">EMERGENCY-SOS-HUB</span></div>
      </div>

      <div class="step-card">
        <span class="step-num">STEP 2</span>
        <h2>Open SOS Portal</h2>
        <p>If the portal does not pop up automatically, scan this QR or open the URL.</p>
        <img class="qr-img" src="qr_portal.png" alt="Portal QR Code">
        <div><span class="mono-box">http://192.168.4.50</span></div>
      </div>
    </div>

    <div class="footer">
      <span>Send SOS Distress Alerts &bull; Live Rescue Tracking</span>
      <span>Verified NDMA First-Aid Protocols + Local AI</span>
    </div>
  </div>
</body>
</html>
"""


def main():
    wifi_path = save_qr(WIFI_QR_PAYLOAD, "qr_wifi.png")
    portal_path = save_qr(PORTAL_QR_PAYLOAD, "qr_portal.png")
    tent_path = OUT_DIR / "tent_card.html"
    tent_path.write_text(TENT_CARD_HTML, encoding="utf-8")
    print(f"Generated: {wifi_path}")
    print(f"Generated: {portal_path}")
    print(f"Generated: {tent_path}")


if __name__ == "__main__":
    main()

