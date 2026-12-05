#!/usr/bin/python3
"""
assembly_images.py - colour assembly drawings and a BOM sheet as PNG images,
for soldering the Activity Badge by hand or checking an assembled board.

    /usr/bin/python3 hardware/gen/assembly_images.py

Reads hardware/kicad/activity-badge.kicad_pcb (pcbnew) and the parts list of
gen_kicad.py, writes to hardware/out/:
    assembly-top.png      top side, every part coloured by type, reference + value, pin-1 / cathode marks
    assembly-bottom.png   bottom side as seen from below: battery pads, test pads
    bom-sheet.png         BOM table with the same colours, quantities and soldering notes
    assembly-and-bom.pdf  the three sheets in one PDF, for printing

Needs the Python that ships KiCad's pcbnew module and Pillow (python3-pil).
"""
import collections
import os
import sys

import pcbnew
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gen_kicad as G  # noqa: E402

PCB = os.path.join(G.KICAD_DIR, G.PROJECT + ".kicad_pcb")
OUT = G.OUT_DIR

OUT_SCALE = 2           # output resolution multiplier: 2 = high quality (~120 px per board mm, sharp when zoomed)
SS = 2 * OUT_SCALE      # drawing resolution; reduced by 2 on save for smooth edges
SCALE = 60              # pixels per millimetre at OUT_SCALE = 1
FONT_DIR = "/usr/share/fonts/truetype/dejavu"

# Part types: name shown in the legend, fill colour, border colour.
TYPES = collections.OrderedDict([
    ("module", ("Module ESP32-H2", "#cfe3ff", "#2b6cb0")),
    ("ic", ("IC", "#ffd8a8", "#c05621")),
    ("transistor", ("Transistor MOSFET", "#e9d8fd", "#6b46c1")),
    ("resistor", ("Điện trở", "#fff3a3", "#a07800")),
    ("capacitor", ("Tụ điện", "#b8f0cf", "#2f855a")),
    ("led", ("LED", "#fecaca", "#c53030")),
    ("connector", ("Cổng USB-C", "#d9dde3", "#4a5568")),
    ("button", ("Nút nhấn", "#bde7fb", "#0369a1")),
])

BOARD_FILL, BOARD_EDGE = "#e7efe4", "#3f6b3a"
PAD_FILL = "#c9a14a"
PIN1 = "#e11d48"

NOTES = {
    "U1": "Anten quay ra ngoài mép trên, nhô khỏi board 6 mm. Hàn sau cùng.",
    "U2": "LGA-12 2×2 mm, không có chân lộ: chỉ hàn bằng khò/reflow. Chấm trên vỏ trùng chấm đỏ.",
    "U3": "Đúng mã RT9078-33GJ5 (không lấy bản N). Chân 1 trùng chấm đỏ.",
    "U4": "Chân 1 trùng chấm đỏ.",
    "U5": "6 chân đối xứng: chân 1 phải trùng chấm đỏ.",
    "Q1": "P-MOSFET; Q1 và Q2 cùng vỏ, đừng lắp nhầm chỗ.",
    "Q2": "N-MOSFET; Q1 và Q2 cùng vỏ, đừng lắp nhầm chỗ.",
    "D": "Có cực: vạch đậm trên hình là cực âm (K), trùng vạch xanh/chấm trên LED.",
    "J1": "Hàn đủ 4 chân giữ vỏ để cổng chịu lực cắm rút.",
    "SW": "SW1 = BOOT (cạnh cổng USB, bên trái), SW2 = RESET.",
    "R": "Không phân cực.",
    "C": "Không phân cực.",
}


def font(size, bold=False):
    return ImageFont.truetype(os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), size)


def part_type(ref):
    if ref == "U1":
        return "module"
    if ref == "J1":
        return "connector"
    return {"U": "ic", "Q": "transistor", "R": "resistor", "C": "capacitor", "D": "led",
            "S": "button"}.get(ref[0])          # J2 (battery pads) and TPs: nothing to fit


def nice_value(ref, value):
    if ref[0] == "R":
        return value.replace(" 1%", "").replace("R", "Ω") if value.endswith("R") else value.replace(" 1%", "") + "Ω"
    if ref[0] == "C":
        return value.replace("uF", "µF").split("/")[0]
    return {"GREEN": "xanh lá", "ORANGE": "cam"}.get(value, value)


# ---------------------------------------------------------------------------
# Board data
# ---------------------------------------------------------------------------
def load_parts():
    board = pcbnew.LoadBoard(PCB)
    parts = []
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        flipped = fp.IsFlipped()
        fab = pcbnew.B_Fab if flipped else pcbnew.F_Fab
        xs, ys = [], []
        for item in fp.GraphicalItems():
            if item.GetLayer() == fab and "TEXT" not in item.GetClass():
                box = item.GetBoundingBox()
                xs += [box.GetLeft(), box.GetRight()]
                ys += [box.GetTop(), box.GetBottom()]
        pads = []
        for pad in fp.Pads():
            box = pad.GetBoundingBox()
            pads.append({"num": pad.GetNumber(), "round": pad.GetShape() in (pcbnew.PAD_SHAPE_CIRCLE,
                                                                             pcbnew.PAD_SHAPE_OVAL),
                         "box": tuple(pcbnew.ToMM(v) for v in (box.GetLeft(), box.GetTop(),
                                                               box.GetRight(), box.GetBottom())),
                         "hole": pad.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)})
        if not xs:
            xs = [pcbnew.FromMM(v) for p in pads for v in (p["box"][0], p["box"][2])]
            ys = [pcbnew.FromMM(v) for p in pads for v in (p["box"][1], p["box"][3])]
        parts.append({"ref": ref, "value": fp.GetValue(), "side": "B" if flipped else "F",
                      "body": (pcbnew.ToMM(min(xs)), pcbnew.ToMM(min(ys)), pcbnew.ToMM(max(xs)), pcbnew.ToMM(max(ys))),
                      "pads": pads})
    return parts


# ---------------------------------------------------------------------------
# Drawing helpers
# ---------------------------------------------------------------------------
class Canvas:
    def __init__(self, width, height, view, origin, mirror=False):
        """view = (x0, y0) mm shown at pixel `origin`; sizes in final pixels."""
        self.img = Image.new("RGB", (width * SS, height * SS), "white")
        self.draw = ImageDraw.Draw(self.img, "RGBA")
        self.view, self.origin, self.mirror = view, origin, mirror

    def px(self, x, y):
        if self.mirror:
            x = G_BOARD_W - x
        return ((x - self.view[0]) * SCALE + self.origin[0]) * SS, ((y - self.view[1]) * SCALE + self.origin[1]) * SS

    def rect_mm(self, box, **kw):
        (x0, y0), (x1, y1) = self.px(box[0], box[1]), self.px(box[2], box[3])
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    def text(self, xy, s, size, fill="#111", bold=False, anchor="mm", halo="white", halo_w=3):
        self.draw.text((xy[0] * SS, xy[1] * SS), s, font=font(size * SS, bold), fill=fill, anchor=anchor,
                       stroke_width=halo_w * SS if halo else 0, stroke_fill=halo)

    def text_px(self, xy_ss, s, size, fill="#111", bold=False, anchor="mm", halo="white", halo_w=3):
        self.draw.text(xy_ss, s, font=font(size * SS, bold), fill=fill, anchor=anchor,
                       stroke_width=halo_w * SS if halo else 0, stroke_fill=halo)

    def save(self, path):
        w, h = self.img.size
        out = self.img.resize((w * OUT_SCALE // SS, h * OUT_SCALE // SS), Image.LANCZOS)
        out.save(path, optimize=True, dpi=(300, 300))


G_BOARD_W = 20.0


def draw_board(c):
    r = 0.8 * SCALE * SS
    c.draw.rounded_rectangle(c.rect_mm((0, 0, 20, 36)), radius=r, fill=BOARD_FILL, outline=BOARD_EDGE, width=4 * SS)


def text_fits(lines, sizes, box_px):
    """True if the text lines fit inside the box (pixels, final scale)."""
    w = max(font(s, b).getlength(t) for t, s, b in zip(lines, sizes, (True, False, False)))
    h = sum(sizes) * 1.1
    return w <= box_px[0] * 1.12 and h <= box_px[1] * 1.05


def legend(c, x, y, items, title=None):
    """items: [(kind, label, fill, edge)], kind in box/dot/bar/pad. Returns y below the legend."""
    if title:
        c.text((x, y), title, 22, bold=True, anchor="lm", halo=None)
        y += 38
    col_w = 330
    for i, (kind, label, fill, edge) in enumerate(items):
        cx, cy = x + (i % 3) * col_w, y + (i // 3) * 40
        box = (cx * SS, (cy - 12) * SS, (cx + 34) * SS, (cy + 12) * SS)
        if kind == "box":
            c.draw.rounded_rectangle(box, radius=5 * SS, fill=fill, outline=edge, width=2 * SS)
        elif kind == "pad":
            c.draw.rectangle(box, fill=fill, outline="#7a5d1a", width=SS)
        elif kind == "dot":
            c.draw.ellipse(((cx + 8) * SS, (cy - 9) * SS, (cx + 26) * SS, (cy + 9) * SS), fill=fill,
                           outline="white", width=2 * SS)
        elif kind == "bar":
            c.draw.rounded_rectangle(box, radius=5 * SS, fill="#fecaca", outline="#c53030", width=2 * SS)
            c.draw.rectangle((cx * SS, (cy - 12) * SS, (cx + 9) * SS, (cy + 12) * SS), fill=fill)
        c.text((cx + 46, cy), label, 19, anchor="lm", halo=None)
    return y + ((len(items) + 2) // 3) * 40


# ---------------------------------------------------------------------------
# Top side
# ---------------------------------------------------------------------------
def top_image(parts, path):
    view = (-1.5, -7.0)                       # mm at the drawing origin
    draw_w, draw_h = int(23.0 * SCALE), int(44.5 * SCALE)
    header, footer = 120, 300
    W, H = draw_w + 80, header + draw_h + footer
    c = Canvas(W, H, view, (40, header))

    c.text((40, 44), "SƠ ĐỒ LẮP RÁP — MẶT TRÊN", 40, bold=True, anchor="lm", halo=None)
    c.text((40, 92), "Activity Badge rev %s · board 20 × 36 mm · 38 linh kiện, tất cả ở mặt này · nhìn từ trên xuống"
           % G.REV, 21, fill="#444", anchor="lm", halo=None)

    draw_board(c)
    top = [p for p in parts if p["side"] == "F"]

    # 1. pads
    for p in top:
        for pad in p["pads"]:
            box = c.rect_mm(pad["box"])
            if pad["round"]:
                c.draw.ellipse(box, fill=PAD_FILL)
            else:
                c.draw.rectangle(box, fill=PAD_FILL)
            if pad["hole"]:
                (x0, y0, x1, y1) = box
                k = 0.28 * min(x1 - x0, y1 - y0)
                c.draw.ellipse((x0 + k, y0 + k, x1 - k, y1 - k), fill="white")

    # 2. bodies (semi-transparent over the pads), the module last so small parts stay readable
    order = sorted(top, key=lambda p: (p["ref"] != "U1", p["ref"]))
    for p in order:
        name, fill, edge = TYPES[part_type(p["ref"])]
        box = c.rect_mm(p["body"])
        alpha = "88" if p["ref"] in ("U1", "J1") else "c8"
        c.draw.rounded_rectangle(box, radius=4 * SS, fill=fill + alpha, outline=edge, width=3 * SS)
        if p["ref"] == "U1":                      # antenna part of the module: hatched
            ant = c.rect_mm((p["body"][0], p["body"][1], p["body"][2], 0.0))
            for k in range(int(ant[0]) - int(ant[3] - ant[1]), int(ant[2]), 22 * SS):
                c.draw.line((max(k, ant[0]), ant[3] - max(0, ant[0] - k), min(k + ant[3] - ant[1], ant[2]),
                             ant[1] + max(0, k + ant[3] - ant[1] - ant[2])), fill="#2b6cb066", width=2 * SS)

    # 3. polarity marks
    for p in top:
        ref = p["ref"]
        pad1 = next((pad for pad in p["pads"] if pad["num"] == "1"), None)
        if pad1 is None or ref[0] in "RCJS" or ref.startswith("Q"):
            continue
        bx0, by0, bx1, by1 = p["body"]
        px_, py_ = (pad1["box"][0] + pad1["box"][2]) / 2, (pad1["box"][1] + pad1["box"][3]) / 2
        if ref[0] == "D":                          # cathode bar on the K side
            if bx1 - bx0 >= by1 - by0:
                xk = bx0 if px_ < (bx0 + bx1) / 2 else bx1 - 0.22
                c.draw.rectangle(c.rect_mm((xk, by0, xk + 0.22, by1)), fill="#7f1d1d")
            else:
                yk = by0 if py_ < (by0 + by1) / 2 else by1 - 0.22
                c.draw.rectangle(c.rect_mm((bx0, yk, bx1, yk + 0.22)), fill="#7f1d1d")
            continue
        # red dot just outside the body corner nearest to pin 1
        cx = bx0 - 0.3 if px_ < (bx0 + bx1) / 2 else bx1 + 0.3
        cy = by0 - 0.3 if py_ < (by0 + by1) / 2 else by1 + 0.3
        if ref == "U1":
            cx, cy = px_ + 0.15, py_ - 1.05
        x, y = c.px(cx, cy)
        r = 0.2 * SCALE * SS
        c.draw.ellipse((x - r, y - r, x + r, y + r), fill=PIN1, outline="white", width=2 * SS)

    # 4. labels
    for p in top:
        ref, (bx0, by0, bx1, by1) = p["ref"], p["body"]
        x, y = c.px((bx0 + bx1) / 2, (by0 + by1) / 2)
        wpx, hpx = (bx1 - bx0) * SCALE, (by1 - by0) * SCALE
        val = nice_value(ref, p["value"])
        if ref == "U1":
            c.text_px((x, y + 60 * SS), "U1", 46, bold=True)
            c.text_px((x, y + 110 * SS), "ESP32-H2-WROOM-02C", 24)
            ax, ay = c.px(10, -3.2)
            c.text_px((ax, ay), "ANTEN — không đặt kim loại ở vùng này", 19, fill="#1e40af")
            continue
        if ref == "J1":
            c.text_px((x, y + 25 * SS), "J1  USB-C", 26, bold=True)
            continue
        if ref.startswith("SW"):
            c.text_px((x, y - 14 * SS), ref, 20, bold=True)
            c.text_px((x, y + 12 * SS), "BOOT" if ref == "SW1" else "RESET", 15)
            continue
        size = 18 if min(wpx, hpx) >= 50 else 16
        if text_fits([ref, val], [size, size - 3], (wpx, hpx)):
            c.text_px((x, y - (size * 0.5) * SS), ref, size, bold=True, halo_w=2)
            c.text_px((x, y + (size * 0.55) * SS), val, size - 3, fill="#333", halo_w=2)
        else:
            c.text_px((x, y), ref, size, bold=True, halo_w=2)

    # 5. legend
    items = [("box", TYPES[k][0], TYPES[k][1], TYPES[k][2]) for k in TYPES]
    items += [("dot", "Chân 1 của IC", PIN1, None), ("bar", "Cực âm (K) của LED", "#7f1d1d", None),
              ("pad", "Pad hàn", PAD_FILL, None)]
    legend(c, 40, header + draw_h + 30, items, "Chú thích")
    c.save(path)


# ---------------------------------------------------------------------------
# Bottom side
# ---------------------------------------------------------------------------
def bottom_image(parts, path):
    view = (-1.5, -7.0)
    draw_w, draw_h = int(23.0 * SCALE), int(44.5 * SCALE)
    header, footer = 120, 210
    W, H = draw_w + 80, header + draw_h + footer
    c = Canvas(W, H, view, (40, header), mirror=True)

    c.text((40, 44), "SƠ ĐỒ LẮP RÁP — MẶT DƯỚI", 40, bold=True, anchor="lm", halo=None)
    c.text((40, 92), "Lật board, nhìn từ dưới lên (trái/phải đảo so với mặt trên) · không có linh kiện, chỉ pad",
           21, fill="#444", anchor="lm", halo=None)
    draw_board(c)

    # outline of the top-side module and USB connector, for orientation
    for p in parts:
        if p["ref"] in ("U1", "J1"):
            box = c.rect_mm(p["body"])
            c.draw.rounded_rectangle(box, radius=4 * SS, outline="#94a3b8", width=2 * SS)
            if p["ref"] == "U1":
                x, y = c.px(10.0, 8.0)
                c.text_px((x, y), "(vị trí module U1 ở mặt trên)", 20, fill="#64748b")
            else:
                x, y = c.px(10.0, p["body"][3] + 0.45)
                c.text_px((x, y), "(vị trí cổng USB-C ở mặt trên)", 20, fill="#64748b")

    for p in parts:
        if p["side"] != "B":
            continue
        for pad in p["pads"]:
            box = c.rect_mm(pad["box"])
            x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            if p["ref"] == "J2":
                plus = pad["num"] == "1"
                c.draw.rounded_rectangle(box, radius=8 * SS, fill="#dc2626" if plus else "#1f2937",
                                         outline="#111", width=2 * SS)
                c.text_px((x, y), "+" if plus else "−", 64, fill="white", bold=True, halo=None)
                c.text_px((x, box[1] - 34 * SS), "PIN +  (dây đỏ)" if plus else "PIN −  (dây đen)", 20,
                          bold=True, fill="#dc2626" if plus else "#111")
            else:
                c.draw.ellipse(box, fill=PAD_FILL, outline="#7a5d1a", width=2 * SS)
                label = G.PLACE_LABEL.get(p["ref"]) if hasattr(G, "PLACE_LABEL") else None
                net = {"TP1": "3V3", "TP2": "GND", "TP3": "VBAT", "TP4": "TX", "TP5": "RX", "TP6": "EN",
                       "TP7": "BOOT"}[p["ref"]]
                c.text_px((x, box[3] + 22 * SS), net, 20, bold=True)
                c.text_px((x, box[3] + 46 * SS), p["ref"], 15, fill="#555")

    note_y = header + draw_h + 30
    c.text((40, note_y), "Pin LiPo 1S có mạch bảo vệ: hàn dây đỏ vào pad +, dây đen vào pad −. Mạch KHÔNG có bảo vệ "
           "ngược cực.", 20, anchor="lm", halo=None, fill="#b91c1c", bold=True)
    c.text((40, note_y + 40), "Test pad: nạp/xem log qua TX, RX, GND (UART 115200, 3,3 V); EN và BOOT để đưa chip "
           "vào chế độ nạp bằng đồ gá.", 19, anchor="lm", halo=None)
    c.text((40, note_y + 76), "Cố định pin bằng băng keo xốp, giữ dây để mối hàn không chịu lực.", 19, anchor="lm",
           halo=None)
    c.save(path)


# ---------------------------------------------------------------------------
# BOM sheet
# ---------------------------------------------------------------------------
def bom_rows():
    order = list(TYPES)
    groups = collections.OrderedDict()
    for ref, value, _sym, footprint, mpn, desc, _notes in G.PARTS:
        kind = part_type(ref)
        if kind is None:
            continue                                   # battery pads, test pads: nothing to fit
        pkg = footprint.split(":")[1]
        for short in ("0402", "0603", "0805"):
            if short in pkg:
                pkg = short
        pkg = pkg.replace("_2x2mm_P0.5mm", " 2×2 mm")
        pkg = {"U1": "module 18×20 mm", "J1": "USB-C SMD", "SW": "3 × 2,5 mm SMD"}.get(
            "SW" if ref.startswith("SW") else ref, pkg)
        if kind in ("resistor", "capacitor"):
            spec = desc.split(" (")[0].replace("Resistor ", "").replace("Capacitor ", "").replace(" uF", " µF")
            spec = spec.replace(" k ", " kΩ ").replace(" M ", " MΩ ").replace(" R ", " Ω ")
            spec = spec.replace(" 0402", "").replace(" 0603", "").replace(" 0805", "")
            key = (kind, spec, pkg)
            name = ("Điện trở " if kind == "resistor" else "Tụ ") + spec
            part_no = "tuỳ chọn, đúng thông số"
        elif kind == "led":
            key = (kind, value, pkg)
            name = "LED %s" % nice_value(ref, value)
            part_no = mpn + " (hoặc tương đương)"
        else:
            key = (kind, mpn, pkg)
            name = mpn
            part_no = {"U1": "Module Zigbee/BLE, 4 MB flash", "U2": "Cảm biến gia tốc 3 trục, I2C",
                       "U3": "LDO 3,3 V, Iq 2 µA, 300 mA", "U4": "IC sạc LiPo 4,2 V",
                       "U5": "Chống tĩnh điện USB", "Q1": "P-MOSFET", "Q2": "N-MOSFET",
                       "J1": "Cổng USB Type-C 16 chân", "SW": "Nút nhấn 3 × 2,5 mm"}.get(
                           "SW" if ref.startswith("SW") else ref, desc)
        g = groups.setdefault(key, {"kind": kind, "name": name, "desc": part_no, "pkg": pkg, "refs": []})
        g["refs"].append(ref)
    rows = sorted(groups.values(), key=lambda g: (order.index(g["kind"]), G.natural(g["refs"][0])))
    for g in rows:
        first = g["refs"][0]
        g["note"] = NOTES.get(first, NOTES.get(first[:2], NOTES.get(first[0], "")))
    return rows


def wrap(text, fnt, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if fnt.getlength(trial) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def bom_image(path):
    rows = bom_rows()
    cols = [("", 46), ("#", 46), ("Ký hiệu", 210), ("Linh kiện", 420), ("Mô tả / mã", 360), ("Vỏ", 190),
            ("SL", 60), ("Lưu ý khi hàn", 560)]
    W = sum(w for _, w in cols) + 80
    f_cell, f_bold = font(19), font(19, True)

    # pre-compute row heights
    layout = []
    for i, g in enumerate(rows):
        cells = ["", str(i + 1), ", ".join(g["refs"]), g["name"], g["desc"], g["pkg"], str(len(g["refs"])), g["note"]]
        wrapped = [wrap(t, f_bold if k in (2, 3) else f_cell, cols[k][1] - 20) for k, t in enumerate(cells)]
        layout.append((g, wrapped, max(46, 14 + 26 * max(len(w) for w in wrapped))))
    header_h, table_head = 150, 54
    footer_h = 250
    H = header_h + table_head + sum(h for _, _, h in layout) + footer_h
    c = Canvas(W, H, (0, 0), (0, 0))

    total = sum(len(g["refs"]) for g in rows)
    c.text((40, 50), "DANH SÁCH LINH KIỆN (BOM)", 40, bold=True, anchor="lm", halo=None)
    c.text((40, 100), "Activity Badge rev %s · %d dòng · %d linh kiện, tất cả ở mặt trên · màu trùng với sơ đồ lắp ráp"
           % (G.REV, len(rows), total), 21, fill="#444", anchor="lm", halo=None)

    y = header_h
    x = 40
    c.draw.rectangle((x * SS, y * SS, (W - 40) * SS, (y + table_head) * SS), fill="#1f2937")
    cx = x
    for title, w in cols:
        c.text((cx + 10, y + table_head / 2), title, 20, fill="white", bold=True, anchor="lm", halo=None)
        cx += w
    y += table_head

    for i, (g, wrapped, h) in enumerate(layout):
        _name, fill, edge = TYPES[g["kind"]]
        c.draw.rectangle((x * SS, y * SS, (W - 40) * SS, (y + h) * SS), fill=fill + "55" if i % 2 else fill + "30")
        c.draw.line((x * SS, (y + h) * SS, (W - 40) * SS, (y + h) * SS), fill="#cbd5e1", width=SS)
        sw = (x + 10, y + h / 2 - 14, x + 36, y + h / 2 + 14)
        c.draw.rounded_rectangle(tuple(v * SS for v in sw), radius=5 * SS, fill=fill, outline=edge, width=2 * SS)
        cx = x
        for k, (title, w) in enumerate(cols):
            lines = wrapped[k]
            ty = y + (h - 26 * len(lines)) / 2 + 13
            for line in lines:
                c.text((cx + 10, ty), line, 19, bold=k in (2, 3), anchor="lm", halo=None,
                       fill="#b91c1c" if k == 7 and "chỉ hàn" in g["note"] else "#111")
                ty += 26
            cx += w
        y += h
    c.draw.rectangle((x * SS, header_h * SS, (W - 40) * SS, y * SS), outline="#1f2937", width=2 * SS)

    y += 34
    for line, bold in (("Không lắp linh kiện: J2 (pad hàn dây pin, mặt dưới), TP1–TP7 (test pad, mặt dưới).", False),
                       ("Thứ tự hàn gợi ý (thấp trước, cao sau): U2 → U3, U4, U5, Q1, Q2 → điện trở, tụ → LED → "
                        "nút nhấn, USB-C → module U1.", False),
                       ("U2 (LGA) chỉ hàn bằng khò hoặc reflow; kiểm tra cầu thiếc ở các IC nhỏ bằng kính lúp.", False),
                       ("Sau khi hàn, trước khi lắp module: cấp 3,8 V vào pad pin, đo 3,30 V tại TP 3V3.", True)):
        c.text((40, y), line, 20, anchor="lm", halo=None, bold=bold, fill="#b91c1c" if bold else "#111")
        y += 40
    c.save(path)


def main():
    parts = load_parts()
    for name, fn in (("assembly-top.png", lambda p: top_image(parts, p)),
                     ("assembly-bottom.png", lambda p: bottom_image(parts, p)),
                     ("bom-sheet.png", bom_image)):
        path = os.path.join(OUT, name)
        fn(path)
        w, h = Image.open(path).size
        print("%s  %d x %d px" % (os.path.relpath(path, os.path.dirname(G.HW)), w, h))
    # the three sheets in one PDF for printing (300 dpi)
    pages = [Image.open(os.path.join(OUT, n)).convert("RGB")
             for n in ("assembly-top.png", "assembly-bottom.png", "bom-sheet.png")]
    pdf = os.path.join(OUT, "assembly-and-bom.pdf")
    pages[0].save(pdf, save_all=True, append_images=pages[1:], resolution=300)
    print(os.path.relpath(pdf, os.path.dirname(G.HW)))


if __name__ == "__main__":
    main()
