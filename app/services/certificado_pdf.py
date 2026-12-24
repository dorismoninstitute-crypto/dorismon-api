"""Certificado de finalización de Dorismon en PDF (carta horizontal, 11 x 8.5 in).

Diseño aprobado por Luis el 24 de diciembre de 2026: logo completo, marco azul
marino y dorado, fondo marfil, sello oficial festoneado con cintas, firma de
Dirección Académica y código QR real que apunta a
https://dorismon.com/certificate/{código}.

Se genera en memoria con reportlab + qrcode (sin navegador) y lo sirve
GET /certificate/{code}/pdf.
"""
import datetime as _dt
import io
import math
import os

import qrcode
from qrcode.constants import ERROR_CORRECT_M
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(os.path.dirname(HERE), "assets", "certificado")

SITIO_PUBLICO = "https://dorismon.com"
FIRMANTE = "Luis Dorismon"
CARGO_FIRMANTE = "Dirección Académica"

MESES_ES = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]

# ---------------------------------------------------------------- marca
NAVY = HexColor("#16224A")
NAVY_DEEP = HexColor("#0F1836")
BLUE = HexColor("#2563EB")
GOLD = HexColor("#C59B27")
GOLD_LIGHT = HexColor("#E3C46A")
GOLD_PALE = HexColor("#F1E3B8")
ORANGE = HexColor("#F97316")
IVORY = HexColor("#FDFBF6")
INK_SOFT = HexColor("#4B5568")
PILL_BG = HexColor("#F6F1E4")
PILL_LINE = HexColor("#E4D6AE")

PAGE_W, PAGE_H = landscape(letter)  # 792 x 612


def register_fonts():
    fonts = {
        "Cinzel-Bold": "Cinzel-Bold.ttf",
        "Cinzel-SemiBold": "Cinzel-SemiBold.ttf",
        "Cormorant-SemiBold": "Cormorant-SemiBold.ttf",
        "Cormorant-Italic": "Cormorant-Italic.ttf",
        "GreatVibes": "GreatVibes-Regular.ttf",
        "Inter": "Inter-Regular.ttf",
        "Inter-Medium": "Inter-Medium.ttf",
        "Inter-SemiBold": "Inter-SemiBold.ttf",
    }
    for name, fn in fonts.items():
        pdfmetrics.registerFont(TTFont(name, os.path.join(ASSETS, fn)))


# ---------------------------------------------------------------- utilidades de texto
def text_width(text, font, size, tracking=0):
    w = pdfmetrics.stringWidth(text, font, size)
    if tracking and len(text) > 1:
        w += tracking * (len(text) - 1)
    return w


def draw_centered(c, text, cx, y, font, size, color, tracking=0):
    c.setFont(font, size)
    c.setFillColor(color)
    if not tracking:
        c.drawCentredString(cx, y, text)
        return
    w = text_width(text, font, size, tracking)
    t = c.beginText(cx - w / 2, y)
    t.setFont(font, size)
    t.setFillColor(color)
    t.setCharSpace(tracking)
    t.textOut(text)
    t.setCharSpace(0)
    c.drawText(t)


def fit_size(text, font, size, max_w, tracking=0):
    while size > 8 and text_width(text, font, size, tracking) > max_w:
        size -= 0.5
    return size


# ---------------------------------------------------------------- ornamentos
def diamond(c, cx, cy, r, color):
    p = c.beginPath()
    p.moveTo(cx, cy + r)
    p.lineTo(cx + r, cy)
    p.lineTo(cx, cy - r)
    p.lineTo(cx - r, cy)
    p.close()
    c.setFillColor(color)
    c.drawPath(p, fill=1, stroke=0)


def draw_border(c):
    # Fondo marfil en toda la página
    c.setFillColor(IVORY)
    c.rect(0, 0, PAGE_W, PAGE_H, fill=1, stroke=0)

    # Banda exterior azul marino
    m0 = 9
    c.setFillColor(NAVY)
    c.rect(m0, m0, PAGE_W - 2 * m0, PAGE_H - 2 * m0, fill=1, stroke=0)
    # Filete dorado fino dentro de la banda
    c.setStrokeColor(GOLD)
    c.setLineWidth(1.1)
    g = 15
    c.rect(g, g, PAGE_W - 2 * g, PAGE_H - 2 * g, fill=0, stroke=1)
    # Panel interior marfil
    i = 19
    c.setFillColor(IVORY)
    c.rect(i, i, PAGE_W - 2 * i, PAGE_H - 2 * i, fill=1, stroke=0)
    # Doble marco interior: dorado + marino fino
    c.setStrokeColor(GOLD)
    c.setLineWidth(1.6)
    a = 27
    c.rect(a, a, PAGE_W - 2 * a, PAGE_H - 2 * a, fill=0, stroke=1)
    c.setStrokeColor(NAVY)
    c.setLineWidth(0.7)
    b = 32
    c.rect(b, b, PAGE_W - 2 * b, PAGE_H - 2 * b, fill=0, stroke=1)

    # Ornamentos de esquina
    for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        c.saveState()
        ox = a if sx == 1 else PAGE_W - a
        oy = a if sy == 1 else PAGE_H - a
        c.translate(ox, oy)
        c.scale(sx, sy)
        L = 46
        # líneas doradas en ángulo con remate
        c.setStrokeColor(GOLD)
        c.setLineWidth(1.4)
        c.line(9, 9, 9 + L, 9)
        c.line(9, 9, 9, 9 + L)
        c.setLineWidth(0.6)
        c.line(14, 14, 14 + L - 12, 14)
        c.line(14, 14, 14, 14 + L - 12)
        # curva decorativa
        c.setStrokeColor(GOLD)
        c.setLineWidth(0.9)
        p = c.beginPath()
        p.moveTo(9 + L, 9)
        p.curveTo(9 + L + 8, 9, 9 + L + 8, 17, 9 + L + 2, 17)
        p.curveTo(9 + L - 2, 17, 9 + L - 1, 12, 9 + L + 3, 12.5)
        c.drawPath(p, stroke=1, fill=0)
        p = c.beginPath()
        p.moveTo(9, 9 + L)
        p.curveTo(9, 9 + L + 8, 17, 9 + L + 8, 17, 9 + L + 2)
        p.curveTo(17, 9 + L - 2, 12, 9 + L - 1, 12.5, 9 + L + 3)
        c.drawPath(p, stroke=1, fill=0)
        diamond(c, 9, 9, 4.2, NAVY)
        diamond(c, 9, 9, 2.2, GOLD_LIGHT)
        c.restoreState()


def divider(c, cx, y, half=150, color=GOLD):
    c.setStrokeColor(color)
    c.setLineWidth(0.8)
    c.line(cx - half, y, cx - 12, y)
    c.line(cx + 12, y, cx + half, y)
    diamond(c, cx, y, 4, color)
    diamond(c, cx - half - 5, y, 2, color)
    diamond(c, cx + half + 5, y, 2, color)


# ---------------------------------------------------------------- sello
def arc_text(c, text, cx, cy, radius, font, size, color, center_angle_deg, top=True, tracking=0.6):
    """Texto siguiendo un arco. top=True: centrado arriba leyendo normal."""
    c.setFillColor(color)
    widths = [pdfmetrics.stringWidth(ch, font, size) + tracking for ch in text]
    total = sum(widths) - tracking
    total_ang = total / radius  # radianes
    if top:
        ang = math.radians(center_angle_deg) + total_ang / 2
        for ch, w in zip(text, widths):
            ang -= (w / 2) / radius
            x = cx + radius * math.cos(ang)
            y = cy + radius * math.sin(ang)
            c.saveState()
            c.translate(x, y)
            c.rotate(math.degrees(ang) - 90)
            c.setFont(font, size)
            c.drawCentredString(0, 0, ch)
            c.restoreState()
            ang -= (w / 2) / radius
    else:
        ang = math.radians(center_angle_deg) - total_ang / 2
        for ch, w in zip(text, widths):
            ang += (w / 2) / radius
            x = cx + radius * math.cos(ang)
            y = cy + radius * math.sin(ang)
            c.saveState()
            c.translate(x, y)
            c.rotate(math.degrees(ang) + 90)
            c.setFont(font, size)
            c.drawCentredString(0, 0, ch)
            c.restoreState()
            ang += (w / 2) / radius


def star(c, cx, cy, r, color, points=5):
    p = c.beginPath()
    for i in range(points * 2):
        rr = r if i % 2 == 0 else r * 0.42
        a = math.pi / 2 + i * math.pi / points
        x, y = cx + rr * math.cos(a), cy + rr * math.sin(a)
        (p.moveTo if i == 0 else p.lineTo)(x, y)
    p.close()
    c.setFillColor(color)
    c.drawPath(p, fill=1, stroke=0)


def ribbon_tail(c, cx, cy, side, color_main, color_dark):
    """Cinta que baja desde detrás del sello."""
    c.saveState()
    c.translate(cx, cy)
    c.scale(side, 1)
    w, h, notch = 22, 50, 9
    x0 = 8
    p = c.beginPath()
    p.moveTo(x0, 10)
    p.lineTo(x0 + w, 4)
    p.lineTo(x0 + w + 4, -h)
    p.lineTo(x0 + w / 2 + 2, -h + notch)
    p.lineTo(x0 - 1, -h + 3)
    p.close()
    c.setFillColor(color_main)
    c.drawPath(p, fill=1, stroke=0)
    # pliegue oscuro
    p = c.beginPath()
    p.moveTo(x0, 10)
    p.lineTo(x0 + 5, 8.6)
    p.lineTo(x0 + 3, -2)
    p.lineTo(x0 - 1, -1)
    p.close()
    c.setFillColor(color_dark)
    c.drawPath(p, fill=1, stroke=0)
    c.restoreState()


def draw_seal(c, cx, cy, R=40):
    # cintas detrás
    ribbon_tail(c, cx, cy - R * 0.45, -1, GOLD, HexColor("#9A7618"))
    ribbon_tail(c, cx, cy - R * 0.45, 1, GOLD, HexColor("#9A7618"))

    # borde festoneado (roseta)
    scallops = 36
    c.setFillColor(GOLD)
    p = c.beginPath()
    steps = scallops * 12
    for i in range(steps + 1):
        a = 2 * math.pi * i / steps
        rr = R + 3.2 * math.cos(scallops * a) * 0.5 + 1.6
        x, y = cx + rr * math.cos(a), cy + rr * math.sin(a)
        (p.moveTo if i == 0 else p.lineTo)(x, y)
    p.close()
    c.drawPath(p, fill=1, stroke=0)

    c.setFillColor(NAVY)
    c.circle(cx, cy, R - 2.2, fill=1, stroke=0)
    c.setStrokeColor(GOLD_LIGHT)
    c.setLineWidth(0.9)
    c.circle(cx, cy, R - 5.2, fill=0, stroke=1)
    c.setStrokeColor(GOLD)
    c.setLineWidth(0.5)
    c.circle(cx, cy, R - 15.5, fill=0, stroke=1)

    # puntos decorativos a los lados
    for a_deg in (0, 180):
        a = math.radians(a_deg)
        star(c, cx + (R - 10.3) * math.cos(a), cy + (R - 10.3) * math.sin(a), 2.3, GOLD_LIGHT)

    arc_text(c, "DORISMON LANGUAGE INSTITUTE", cx, cy, R - 12.2, "Cinzel-Bold", 5.3, GOLD_PALE, 90, top=True, tracking=0.5)
    arc_text(c, "SELLO OFICIAL", cx, cy, R - 8.4, "Cinzel-Bold", 5.3, GOLD_PALE, 270, top=False, tracking=1.2)

    # escudo real de Dorismon al centro
    crest = ImageReader(os.path.join(ASSETS, "logo-dorismon-crest-hd.png"))
    iw, ih = crest.getSize()
    ch = (R - 16.5) * 2
    cw = ch * iw / ih
    # disco marfil detrás del escudo para contraste
    c.setFillColor(IVORY)
    c.circle(cx, cy, R - 16.5, fill=1, stroke=0)
    c.drawImage(crest, cx - cw / 2, cy - ch / 2, cw, ch, mask="auto")


# ---------------------------------------------------------------- QR
def draw_qr(c, data, x, y, size):
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_M, box_size=1, border=0)
    qr.add_data(data)
    qr.make(fit=True)
    m = qr.get_matrix()
    n = len(m)
    quiet = 2  # módulos de margen blanco
    cell = size / (n + 2 * quiet)
    c.setFillColor(HexColor("#FFFFFF"))
    c.roundRect(x, y, size, size, 3, fill=1, stroke=0)
    c.setFillColor(NAVY_DEEP)
    for r, row in enumerate(m):
        for col, v in enumerate(row):
            if v:
                px = x + (col + quiet) * cell
                py = y + size - (r + quiet + 1) * cell
                c.rect(px, py, cell + 0.05, cell + 0.05, fill=1, stroke=0)
    return qr.version, n


# ---------------------------------------------------------------- certificado
def build_certificate(destino, data):
    register_fonts()
    c = canvas.Canvas(destino, pagesize=(PAGE_W, PAGE_H))
    c.setTitle(f"Certificado Dorismon — {data['student']}")
    c.setAuthor("Dorismon Language Institute")
    c.setSubject(f"Certificado de finalización · Código {data['code']}")
    c.setCreator("Dorismon Language Institute")

    cx = PAGE_W / 2
    draw_border(c)

    # Marca de agua sutil con el escudo
    c.saveState()
    c.setFillAlpha(0.035)
    crest = ImageReader(os.path.join(ASSETS, "logo-dorismon-crest-hd.png"))
    iw, ih = crest.getSize()
    wh = 330
    ww = wh * iw / ih
    c.drawImage(crest, cx - ww / 2, 300 - wh / 2, ww, wh, mask="auto")
    c.restoreState()

    # Logo completo
    logo = ImageReader(os.path.join(ASSETS, "logo-dorismon-hd.png"))
    iw, ih = logo.getSize()
    lw = 236
    lh = lw * ih / iw
    logo_top = PAGE_H - 46
    c.drawImage(logo, cx - lw / 2, logo_top - lh, lw, lh, mask="auto")

    y = logo_top - lh - 20
    divider(c, cx, y, half=120)

    # Título
    y -= 40
    title = "CERTIFICADO DE FINALIZACIÓN"
    ts = fit_size(title, "Cinzel-Bold", 31, 640, tracking=2.2)
    draw_centered(c, title, cx, y, "Cinzel-Bold", ts, NAVY, tracking=2.2)
    y -= 17
    draw_centered(c, "CERTIFICATE OF COMPLETION", cx, y, "Cinzel-SemiBold", 9.5, GOLD, tracking=3.4)

    # Otorgamiento
    y -= 30
    draw_centered(c, "Se otorga el presente certificado a", cx, y, "Cormorant-Italic", 15.5, INK_SOFT)

    # Nombre
    y -= 50
    name = data["student"]
    ns = fit_size(name, "Cormorant-SemiBold", 52, 600)
    draw_centered(c, name, cx, y, "Cormorant-SemiBold", ns, NAVY)
    # subrayado fino bajo el nombre con detalle naranja de marca
    nw = text_width(name, "Cormorant-SemiBold", ns)
    uy = y - 11
    c.setStrokeColor(GOLD)
    c.setLineWidth(0.9)
    c.line(cx - nw / 2 - 30, uy, cx + nw / 2 + 30, uy)
    c.setStrokeColor(ORANGE)
    c.setLineWidth(2.2)
    c.line(cx - 14, uy, cx + 14, uy)

    # Nivel y curso
    y -= 40
    draw_centered(c, "por haber completado satisfactoriamente", cx, y, "Cormorant-Italic", 15, INK_SOFT)
    y -= 27
    level_line = data["level_line"]
    ls = fit_size(level_line, "Cormorant-SemiBold", 23, 640)
    draw_centered(c, level_line, cx, y, "Cormorant-SemiBold", ls, BLUE)

    # Fila de datos en píldoras
    items = data["info"]
    pill_h = 40
    gap = 14
    pad_x = 18
    widths = []
    for label, value in items:
        wl = text_width(label.upper(), "Inter-SemiBold", 7, 1.1)
        wv = text_width(value, "Cormorant-SemiBold", 16)
        widths.append(max(wl, wv) + 2 * pad_x)
    total = sum(widths) + gap * (len(items) - 1)
    px = cx - total / 2
    py = y - 30 - pill_h
    for (label, value), w in zip(items, widths):
        c.setFillColor(PILL_BG)
        c.setStrokeColor(PILL_LINE)
        c.setLineWidth(0.8)
        c.roundRect(px, py, w, pill_h, pill_h / 2, fill=1, stroke=1)
        draw_centered(c, label.upper(), px + w / 2, py + pill_h - 14, "Inter-SemiBold", 7, HexColor("#8A6D1A"), tracking=1.1)
        draw_centered(c, value, px + w / 2, py + 8.5, "Cormorant-SemiBold", 16, NAVY)
        px += w + gap

    # ---------------- pie: firma | sello | QR
    base_y = 96  # línea de firma

    # Firma (izquierda)
    sig_cx = 196
    c.setFillColor(NAVY)
    c.setFont("GreatVibes", 34)
    c.drawCentredString(sig_cx, base_y + 12, data["signer"])
    c.setStrokeColor(NAVY)
    c.setLineWidth(0.9)
    c.line(sig_cx - 92, base_y + 6, sig_cx + 92, base_y + 6)
    draw_centered(c, data["signer"], sig_cx, base_y - 8, "Inter-SemiBold", 10, NAVY)
    draw_centered(c, data["signer_role"], sig_cx, base_y - 20, "Inter-Medium", 8.5, INK_SOFT)
    draw_centered(c, "Dorismon Language Institute", sig_cx, base_y - 31, "Inter", 8, INK_SOFT)

    # Sello (centro)
    draw_seal(c, cx, base_y + 8, R=41)

    # QR (derecha)
    qr_size = 80
    qr_cx = 596
    qr_x = qr_cx - qr_size / 2
    qr_y = base_y - 22
    # marco dorado fino
    c.setStrokeColor(GOLD)
    c.setLineWidth(1)
    c.roundRect(qr_x - 3, qr_y - 3, qr_size + 6, qr_size + 6, 4, fill=0, stroke=1)
    draw_qr(c, data["verify_url"], qr_x, qr_y, qr_size)
    draw_centered(c, "Escanea para verificar", qr_cx, qr_y + qr_size + 9, "Inter-SemiBold", 7.5, NAVY, tracking=0.6)
    draw_centered(c, f"Verificar en dorismon.com/certificate/{data['code']}", qr_cx, qr_y - 13, "Inter-Medium", 7.2, NAVY)
    draw_centered(c, f"Código: {data['code']}", qr_cx, qr_y - 23, "Inter-SemiBold", 7.5, HexColor("#8A6D1A"), tracking=0.8)

    c.showPage()
    c.save()



def fecha_es(valor) -> str:
    """Fecha en español ("24 de diciembre de 2026") sin corrimiento de zona horaria.

    issued_at es una fecha sin hora (DATE). Si llega como texto ISO se toman
    solo los componentes AAAA-MM-DD; nunca se convierte a otra zona.
    """
    if valor is None:
        return ""
    if isinstance(valor, _dt.datetime):
        valor = valor.date()
    if isinstance(valor, _dt.date):
        y, m, d = valor.year, valor.month, valor.day
    else:
        texto = str(valor).strip()[:10]
        try:
            y, m, d = (int(x) for x in texto.split("-"))
            _dt.date(y, m, d)
        except (ValueError, TypeError):
            return str(valor)
    return f"{d} de {MESES_ES[m - 1]} de {y}"


def _fmt_nota(nota) -> str:
    n = float(nota)
    return f"{int(n)}/100" if n.is_integer() else f"{n:.1f}/100"


def linea_nivel(level_code, level_name, course_name) -> str:
    partes_nivel = " — ".join(x for x in [(level_code or "").strip(), (level_name or "").strip()] if x)
    nivel = f"Nivel {partes_nivel}" if partes_nivel else ""
    curso = (course_name or "").strip()
    if nivel and curso:
        return f"{nivel}  ·  {curso}"
    return nivel or curso or "—"


def url_verificacion(code: str) -> str:
    return f"{SITIO_PUBLICO}/certificate/{code}"


def datos_certificado(*, student_name, level_code, level_name, course_name,
                      hours, final_grade, issued_at, code) -> dict:
    """Arma el diccionario que dibuja build_certificate a partir de la BD."""
    info = []
    if hours is not None:
        info.append(("Duración", f"{int(hours)} horas académicas"))
    if final_grade is not None:
        info.append(("Calificación", _fmt_nota(final_grade)))
    fecha = fecha_es(issued_at)
    if fecha:
        info.append(("Fecha de emisión", fecha))
    return {
        "student": (student_name or "—").strip() or "—",
        "level_line": linea_nivel(level_code, level_name, course_name),
        "info": info,
        "signer": FIRMANTE,
        "signer_role": CARGO_FIRMANTE,
        "code": code,
        "verify_url": url_verificacion(code),
    }


def generar_certificado_pdf(**kwargs) -> bytes:
    """Devuelve el PDF de una página en memoria."""
    buf = io.BytesIO()
    build_certificate(buf, datos_certificado(**kwargs))
    return buf.getvalue()
