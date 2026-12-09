"""Module phân tích cú pháp văn bản tự nhiên toàn năng cho hệ thống quản lý kho giày da Kingsman.
Hỗ trợ:
- Nhận diện không phụ thuộc thứ tự các trường: Tên, SĐT, Địa chỉ, Mã giày, Size, Giá, Nền tảng, Kho.
- Tự động chuyển đổi giá 3-4 chữ số (VD: 890 -> 890.000, 1500 -> 1.500.000).
- Nhận diện 3 nghiệp vụ: Xuất bán (OUTBOUND), Nhập hàng (INBOUND), Chuyển kho (TRANSFER).
- Nhận diện Nền tảng bán hàng: Page, Voz, Tiktok, Shopee, Cho tot, Các nhóm, Khác.
- Tự động tra cứu số lần mua của khách hàng (Lần 1, Lần 2, Lần 3...).
"""
import re
import sqlite3
import os
from typing import Dict, Any, Optional, List, Tuple
import database

DB_PATH = os.path.join(os.path.dirname(__file__), "warehouse.db")
SUPPORTED_SIZES = database.SUPPORTED_SIZES

# Danh sách từ khóa nhận diện địa chỉ Việt Nam (tỉnh thành, quận huyện, hành chính)
ADDRESS_KEYWORDS = [
    "đường", "duong", "phố", "pho", "ngõ", "ngo", "ngách", "ngach", "hẻm", "hem",
    "số", "so", "nhà", "nha", "tầng", "tang", "chung cư", "toà", "tòa", "kđt",
    "phường", "phuong", "xã", "xa", "thị trấn", "thi tran", "thôn", "thon", "ấp", "ap",
    "quận", "quan", "huyện", "huyen", "thị xã", "thi xa", "tp", "thành phố", "thanh pho", "tỉnh", "tinh",
    # Các thành phố và tỉnh thành phổ biến
    "hà nội", "ha noi", "hồ chí minh", "ho chi minh", "hcm", "sài gòn", "sai gon",
    "đà nẵng", "da nang", "hải phòng", "hai phong", "cần thơ", "can tho", "huế", "hue",
    "đà lạt", "da lat", "lâm đồng", "lam dong", "nha trang", "khánh hòa", "khanh hoa",
    "bình dương", "binh duong", "đồng nai", "dong nai", "vũng tàu", "vung tau", "bà rịa",
    "quảng nam", "quang nam", "quảng ninh", "quang ninh", "hạ long", "thanh hóa", "thanh hoa",
    "nghệ an", "vinh", "hà tĩnh", "quảng bình", "bình định", "quy nhơn", "phú yên",
    "bắc ninh", "bắc giang", "hải dương", "hưng yên", "hà nam", "nam định", "ninh bình",
    "thái bình", "thái nguyên", "vĩnh phúc", "phú thọ", "hòa bình", "lào cai", "yên bái",
    "an giang", "kiên giang", "tiền giang", "bến tre", "long an", "đồng tháp", "tây ninh",
    "cầu giấy", "đống đa", "ba đình", "hoàn kiếm", "hai bà trưng", "thanh xuân", "hà đông",
    "hoàng mai", "từ liêm", "tây hồ", "thanh khê", "hải châu", "sơn trà", "ngũ hành sơn",
    "quận 1", "quận 2", "quận 3", "quận 7", "bình thạnh", "tân bình", "gò vấp", "thủ đức"
]

PLATFORM_KEYWORDS = [
    ("Tiktok", [r"\btiktok\b", r"\btik\s*tok\b", r"\btt\b"]),
    ("Shopee", [r"\bshopee\b", r"\bshope\b", r"\bshp\b"]),
    ("Voz", [r"\bvoz\b", r"\bvozer\b"]),
    ("Cho tot", [r"\bchợ\s*tốt\b", r"\bcho\s*tot\b", r"\bchotot\b"]),
    ("Các nhóm", [r"\bcác\s*nhóm\b", r"\bcac\s*nhom\b", r"\bnhóm\b", r"\bnhom\b", r"\bgroup\b"]),
    ("Page", [r"\bpage\b", r"\bfanpage\b", r"\bfb\b", r"\bfacebook\b"])
]


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def normalize_vietnamese(text: str) -> str:
    """Chuẩn hóa văn bản tiếng Việt: bỏ dấu, chữ thường."""
    import unicodedata
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize('NFD', text)
    no_diacritics = ''.join(c for c in normalized if unicodedata.category(c) != 'Mn')
    return no_diacritics.lower()


def get_all_products():
    """Lấy danh sách tất cả sản phẩm từ DB kèm giá bán, tên và thuộc tính size/tồn kho."""
    conn = get_db()
    try:
        rows = conn.execute("""
            SELECT id, code, name, category, color, material, retail_price, cost_price,
                   COALESCE(has_size, 1) as has_size,
                   COALESCE(track_inventory, 1) as track_inventory
            FROM products
        """).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def find_variant_with_stock(product_id: int, size: int):
    """Lấy thông tin biến thể và tồn kho của từng kho."""
    conn = get_db()
    try:
        row = conn.execute("""
            SELECT pv.id as variant_id, pv.size, pv.barcode,
                   COALESCE(SUM(CASE WHEN i.warehouse_id = 1 THEN i.quantity ELSE 0 END), 0) as stock_wh1,
                   COALESCE(SUM(CASE WHEN i.warehouse_id = 2 THEN i.quantity ELSE 0 END), 0) as stock_wh2
            FROM product_variants pv
            LEFT JOIN inventory i ON i.variant_id = pv.id
            WHERE pv.product_id = ? AND pv.size = ?
            GROUP BY pv.id, pv.size, pv.barcode
        """, (product_id, size)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def extract_platform(text: str) -> str:
    """Nhận diện nền tảng bán hàng từ nội dung."""
    for platform_name, patterns in PLATFORM_KEYWORDS:
        for p in patterns:
            if re.search(p, text, re.I):
                return platform_name
    return "Khác"


def extract_phone(text: str) -> Tuple[Optional[str], str]:
    """Tìm số điện thoại (hỗ trợ cả sđt/sdt/đt/phone/tel/zalo, dấu chấm/gạch ngang) và loại bỏ sạch khỏi chuỗi."""
    phone = None
    remaining_text = text

    # Mẫu 1: Có tiền tố sđt / sdt / số điện thoại / đt / phone / tel / zalo / lh
    m1 = re.search(
        r'(?:\b(?:sđt|sdt|số\s*đt|so\s*dt|số\s*điện\s*thoại|so\s*dien\s*thoai|điện\s*thoại|dien\s*thoai|đt|dt|phone|tel|hotline|lh|liên\s*hệ)\b)[\s:\.\-]*([0-9\.\-\s]{9,16})',
        remaining_text,
        re.I
    )
    if m1:
        raw_digits = re.sub(r'[^\d]', '', m1.group(1))
        if len(raw_digits) in [10, 11] and (raw_digits.startswith('0') or raw_digits.startswith('84')):
            phone = ('0' + raw_digits[2:]) if raw_digits.startswith('84') and len(raw_digits) == 11 else raw_digits
            remaining_text = remaining_text[:m1.start()] + " | " + remaining_text[m1.end():]
            return phone, remaining_text

    # Mẫu 2: Số điện thoại chuẩn VN có thể có dấu chấm/gạch ngang/khoảng trắng (VD: 0984.839.779, 0984 839 779, 0984-839-779)
    m2 = re.search(r'(?<!\d)(0[35789](?:[\.\-\s]?\d){8})(?!\d)', remaining_text)
    if m2:
        raw_digits = re.sub(r'[^\d]', '', m2.group(1))
        if len(raw_digits) == 10:
            phone = raw_digits
            # Xóa luôn nhãn sđt/sdt đứng ngay trước nếu có
            start_idx = m2.start()
            prefix_m = re.search(r'(?:\b(?:sđt|sdt|số\s*đt|điện\s*thoại|đt|phone|tel|zalo)\b[\s:\.\-]*)$', remaining_text[:start_idx], re.I)
            if prefix_m:
                start_idx = prefix_m.start()
            remaining_text = remaining_text[:start_idx] + " | " + remaining_text[m2.end():]
            return phone, remaining_text

    # Mẫu 3: Bất kỳ chuỗi 10 số bắt đầu bằng 0
    m3 = re.search(r'(?<!\d)(0\d{9})(?!\d)', remaining_text)
    if m3:
        phone = m3.group(1)
        start_idx = m3.start()
        prefix_m = re.search(r'(?:\b(?:sđt|sdt|số\s*đt|điện\s*thoại|đt|phone|tel|zalo)\b[\s:\.\-]*)$', remaining_text[:start_idx], re.I)
        if prefix_m:
            start_idx = prefix_m.start()
        remaining_text = remaining_text[:start_idx] + " | " + remaining_text[m3.end():]
        return phone, remaining_text

    return None, remaining_text


def extract_extra_notes(text: str) -> Tuple[List[str], str]:
    """
    Tách các cụm ghi chú đơn hàng / quảng cáo / thanh toán / URL ra khỏi chuỗi
    trước khi phân tích Tên và Địa chỉ để không bị dính vào địa chỉ hoặc tên khách.
    """
    remaining = text
    extra_notes: List[str] = []

    # 1. Xóa URL (Facebook, link...) và chuỗi #### từ Excel
    remaining = re.sub(r'https?://\S+', ' ', remaining, flags=re.I)
    remaining = re.sub(r'#{3,}', ' ', remaining)

    note_patterns = [
        (r'\bchạy\s*quảng\s*cáo\b|\bchay\s*quang\s*cao\b|\bchạy\s*qc\b|\bchay\s*qc\b|\bchạy\s*ads\b|\bchay\s*ads\b', "Chạy QC"),
        (r'\bfree\s*ship\b|\bfreeship\b|\bmiễn\s*ship\b|\bmien\s*ship\b', "Freeship"),
        (r'\bđã\s*(?:ck|chuyển\s*khoản)\b|\bda\s*(?:ck|chuyen\s*khoan)\b|\bchuyển\s*khoản\b|\bchuyen\s*khoan\b|\bck\b', "Chuyển khoản"),
        (r'\bship\s*cod\b|\bcod\b|\bthu\s*hộ\b|\bthu\s*ho\b', "COD"),
        (r'\b(?:đã\s*)?cọc\s*\d+\s*k?\b|\b(?:da\s*)?coc\s*\d+\s*k?\b', None),
        (r'\bmua\s*(?:lần|lan)\s*\d+\b|\bmua\s*nhiều\s*lần\b|\bkhách\s*(?:quen|cũ|ruột)\b', None),
        (r'\bgiao\s*giờ\s*hành\s*chính\b|\bgiao\s*hc\b|\bgiờ\s*hc\b', "Giao giờ HC"),
        (r'\bkiểm\s*tra\s*hàng\b|\bcho\s*thử\b|\bđược\s*thử\b', None),
    ]

    for pat, canonical in note_patterns:
        for m in list(re.finditer(pat, remaining, re.I)):
            label = canonical if canonical else m.group(0).strip()
            if label not in extra_notes:
                extra_notes.append(label)
        remaining = re.sub(pat, ' ', remaining, flags=re.I)

    return extra_notes, remaining


def extract_product_and_items(text: str, all_products: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, int]], str]:
    """
    Trích xuất mã sản phẩm và danh sách các biến thể (size, số lượng).
    Hỗ trợ cả trường hợp 1 size đơn lẻ lẫn nhiều size trong 1 câu:
    Ví dụ:
    - 'WTN 38 5 đôi. 40 3 đôi 43 2 đôi vào cửa hàng'
    - 'nhập kho WTN size 38 5 đôi'
    - 'WTN 38x5 40x3 43x2'
    - '5 đôi 38, 3 đôi 40, 2 đôi 43'
    - 'CTD 43 890K'
    """
    matched_prod = None
    remaining = text

    # Sắp xếp mã sản phẩm theo độ dài giảm dần
    sorted_prods = sorted(all_products, key=lambda p: len(p['code']), reverse=True)

    # 1. Tìm mã sản phẩm (hỗ trợ cả viết liền size như CT-BT47, CT-BT-47, MTD47)
    prod_pos = None
    for p in sorted_prods:
        code_esc = re.escape(p['code'])
        pattern = rf'(?:\b|đôi\s+|giày\s+|mã\s+)({code_esc})(?=\b|\s+|$|[\-\s]?(?:3[8-9]|4[0-8])\b)'
        m = re.search(pattern, remaining, re.I)
        if m:
            matched_prod = p
            prod_pos = m.start(1)
            # Nếu ngay sau mã là dấu '-' nối trực tiếp với size (VD: CT-BT-47), thay dấu '-' thành khoảng trắng để tách sạch size
            after_str = remaining[m.end(1):]
            if re.match(r'^-(3[8-9]|4[0-8])\b', after_str):
                after_str = " " + after_str[1:]
            remaining = remaining[:m.start(1)] + " " + after_str
            break

    if not matched_prod:
        for p in sorted_prods:
            m2 = re.search(r'\b' + re.escape(p['code']) + r'(?=\b|[\-\s]?(?:3[8-9]|4[0-8])\b)', remaining, re.I)
            if m2:
                matched_prod = p
                prod_pos = m2.start()
                after_str = remaining[m2.end():]
                if re.match(r'^-(3[8-9]|4[0-8])\b', after_str):
                    after_str = " " + after_str[1:]
                remaining = remaining[:m2.start()] + " " + after_str
                break

    # 1B. Hỗ trợ alias không dấu / tên gọi phổ biến cho phụ kiện (VD: day lung, thắt lưng, that lung)
    if not matched_prod:
        m_dl = re.search(r'\b(dây\s*lưng|day\s*lung|thắt\s*lưng|that\s*lung)\b', remaining, re.I)
        if m_dl:
            dl_prod = next((p for p in all_products if p['code'].lower() == 'dây lưng'), None)
            if dl_prod:
                matched_prod = dl_prod
                remaining = remaining[:m_dl.start()] + " " + remaining[m_dl.end():]

    items: List[Dict[str, int]] = []

    # Nếu sản phẩm KHÔNG CÓ SIZE (has_size == 0, VD: Dây Lưng): chỉ lấy số lượng, size = 0
    if matched_prod and int(matched_prod.get("has_size", 1)) == 0:
        qty = 1
        m_q = re.search(r'\b([1-9]\d?)\s*(?:chiếc|chiec|cái|cai|sợi|soi|dây|day|đôi|doi|c)\b', remaining, re.I)
        if m_q:
            qty = int(m_q.group(1))
            remaining = remaining[:m_q.start()] + " " + remaining[m_q.end():]
        else:
            # Số lượng đứng ngay trước vị trí mã (VD: "2 dây lưng", "sl 2")
            m_q2 = re.search(r'(?:sl|số\s*lượng|x)\s*[:\-]?\s*([1-9]\d?)\b', remaining, re.I)
            if m_q2:
                qty = int(m_q2.group(1))
                remaining = remaining[:m_q2.start()] + " " + remaining[m_q2.end():]
            else:
                m_q3 = re.search(r'(?<!\d)\b([1-9])\b(?![/0-9\-])', remaining)
                if m_q3:
                    # Chỉ nhận số đơn 1-9 nếu đứng độc lập và không phải số nhà / quận / phường
                    prefix = remaining[max(0, m_q3.start()-12):m_q3.start()].lower()
                    if not re.search(r'(?:^|\s)(?:số|so|ngõ|ngo|ngách|tổ|to|quận|q\.?|phường|p\.?|lô|tầng|nhà)\s*$', prefix):
                        qty = int(m_q3.group(1))
                        remaining = remaining[:m_q3.start()] + " " + remaining[m_q3.end():]
        items.append({"size": 0, "quantity": qty})
        return matched_prod, items, remaining

    # 2. Mẫu 1: [size] <size> <số> (đôi/cặp/chiếc/c)
    # VD: '38 5 đôi', 'size 38 5 đôi', '40 3 đôi', '43 2 đôi', '38: 5 đôi', '38 x 5 đôi'
    p1 = r'(?:size|sz|cỡ)?\s*(3[8-9]|4[0-8])\s*[:x\-=,\s]?\s*(\d+)\s*(?:đôi|doi|cặp|cap|chiếc|chiec|c)\b'
    matches1 = list(re.finditer(p1, remaining, re.I))
    for m in reversed(matches1):
        sz = int(m.group(1))
        qty = int(m.group(2))
        if qty > 0:
            items.insert(0, {"size": sz, "quantity": qty})
            remaining = remaining[:m.start()] + " " + remaining[m.end():]

    # 3. Mẫu 2: <số> (đôi/cặp/chiếc) [size] <size> (VD: '5 đôi size 38', '3 đôi 40')
    p2 = r'(\d+)\s*(?:đôi|doi|cặp|cap|chiếc|chiec|c)\s*(?:size|sz|cỡ)?\s*[:\-\s]?\s*(3[8-9]|4[0-8])\b'
    matches2 = list(re.finditer(p2, remaining, re.I))
    for m in reversed(matches2):
        qty = int(m.group(1))
        sz = int(m.group(2))
        if qty > 0 and not any(it["size"] == sz for it in items):
            items.insert(0, {"size": sz, "quantity": qty})
            remaining = remaining[:m.start()] + " " + remaining[m.end():]

    # 4. Mẫu 3: Dạng 38x5, 40x3, 43-2, 43: 2, size 38: 5 (giới hạn SL 1-99, không bắt nhầm giá 680k)
    p3 = r'(?:size|sz|cỡ)?\s*(3[8-9]|4[0-8])\s*[:x\-]\s*([1-9]\d?)\b(?!\s*(?:k|nghìn|ngàn|tr|triệu|đ|vnd)\b)'
    matches3 = list(re.finditer(p3, remaining, re.I))
    for m in reversed(matches3):
        sz = int(m.group(1))
        qty = int(m.group(2))
        if qty > 0 and not any(it["size"] == sz for it in items):
            items.insert(0, {"size": sz, "quantity": qty})
            remaining = remaining[:m.start()] + " " + remaining[m.end():]

    # 5. Mẫu 4: Dạng chuỗi không có chữ đôi (VD: '38 5, 40 3, 43 2' hoặc '38 5. 40 3 43 2')
    if not items:
        p4 = r'(?<![/0-9\-])\b(3[8-9]|4[0-8])\s*[:,\-\s]\s*([1-9]\d?)\b(?![/0-9\-])'
        matches4 = list(re.finditer(p4, remaining, re.I))
        if len(matches4) >= 2:
            for m in reversed(matches4):
                sz = int(m.group(1))
                qty = int(m.group(2))
                items.insert(0, {"size": sz, "quantity": qty})
                remaining = remaining[:m.start()] + " " + remaining[m.end():]

    # 6. Mẫu đơn truyền thống: Tìm 1 size duy nhất (38-47)
    if not items:
        m_sz = re.search(r'(?:size|sz|cỡ|kích\s*cỡ)\s*[:\-\s]?\s*(3[8-9]|4[0-8])\b', remaining, re.I)
        if m_sz:
            sz = int(m_sz.group(1))
            remaining = remaining[:m_sz.start()] + " " + remaining[m_sz.end():]
            items.append({"size": sz, "quantity": 1})
        else:
            candidates = list(re.finditer(r'(?<![/0-9\-])\b(3[8-9]|4[0-8])\b(?![/0-9\-])', remaining))
            if candidates:
                # Ưu tiên số size đứng gần mã giày nhất (tránh lấy nhầm số trong tên như 'Châu 41' hay số nhà)
                if prod_pos is not None:
                    cand = min(candidates, key=lambda c: abs(c.start() - prod_pos))
                else:
                    cand = candidates[-1]
                sz = int(cand.group(1))
                remaining = remaining[:cand.start()] + " " + remaining[cand.end():]
                items.append({"size": sz, "quantity": 1})

    # Nếu chỉ có 1 item và số lượng là 1, kiểm tra số lượng chung (vd: 2 đôi, 5 đôi)
    if len(items) == 1 and items[0]["quantity"] == 1:
        m_g = re.search(r'\b(\d+)\s*(?:đôi|doi|cặp|cap|chiếc|chiec)\b', remaining, re.I)
        if m_g:
            items[0]["quantity"] = int(m_g.group(1))
            remaining = remaining[:m_g.start()] + " " + remaining[m_g.end():]

    return matched_prod, items, remaining


def extract_product_and_size(text: str, all_products: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[int], str]:
    """Hàm bọc tương thích ngược với code cũ."""
    matched_prod, items, remaining = extract_product_and_items(text, all_products)
    size = items[0]["size"] if items else None
    return matched_prod, size, remaining


def extract_price(text: str) -> Tuple[Optional[float], str]:
    """
    Trích xuất giá tiền với quy tắc thông minh:
    - 890k, 1500k -> 890.000, 1.500.000
    - 1tr5 -> 1.500.000
    - 3-4 chữ số độc lập hoặc < 10000 (VD: 890, 1500, 450) -> nhân 1000 tự động!
    """
    remaining = text
    price = None

    # Mẫu 1: Dạng 1tr5, 1 triệu 5, 2tr
    m_tr = re.search(r'\b(\d+)\s*(?:tr|triệu)\s*(\d{1,3})?\b', remaining, re.I)
    if m_tr:
        trieu = float(m_tr.group(1)) * 1000000
        tram = float(m_tr.group(2) or 0)
        if tram > 0:
            if tram < 10:
                trieu += tram * 100000
            elif tram < 100:
                trieu += tram * 10000
            else:
                trieu += tram * 1000
        price = trieu
        remaining = remaining[:m_tr.start()] + " " + remaining[m_tr.end():]
        return price, remaining

    # Mẫu 2: Có đơn vị k, nghìn, ngàn, đ, vnđ (VD: 890K, 1500k, 890.000đ)
    m_unit = re.search(r'\b([\d\.,]+)\s*(k|nghìn|ngàn|đ|vnd)\b', remaining, re.I)
    if m_unit:
        raw_val = m_unit.group(1).replace('.', '').replace(',', '')
        if raw_val.isdigit():
            val = float(raw_val)
            unit = m_unit.group(2).lower()
            if unit in ['k', 'nghìn', 'ngàn']:
                val *= 1000
            elif val < 10000:
                val *= 1000
            price = val
            remaining = remaining[:m_unit.start()] + " " + remaining[m_unit.end():]
            return price, remaining

    # Mẫu 3: Có tiền tố giá / giá bán / tiền (VD: giá 1500, giá 890)
    m_prefix = re.search(r'(?:giá|gia|tiền|đơn giá|với giá)[\s:]*([\d\.,]+)', remaining, re.I)
    if m_prefix:
        raw_val = m_prefix.group(1).replace('.', '').replace(',', '')
        if raw_val.isdigit():
            val = float(raw_val)
            if val < 10000:
                val *= 1000
            price = val
            remaining = remaining[:m_prefix.start()] + " " + remaining[m_prefix.end():]
            return price, remaining

    # Mẫu 4: Số độc lập 3-4 chữ số (quy tắc user: 890 -> 890.000, 1500 -> 1.500.000)
    # Tìm các số có 3-4 chữ số không nằm trong số nhà hoặc ngày tháng
    m_nums = list(re.finditer(r'(?<![/0-9\-])\b(\d{3,4})\b(?![/0-9\-])', remaining))
    if m_nums:
        # Lấy số cuối cùng xuất hiện (thường giá để ở cuối lệnh bán)
        cand = m_nums[-1]
        val = float(cand.group(1))
        # Không nhầm với các số năm hoặc số size
        if val not in SUPPORTED_SIZES:
            price = val * 1000
            remaining = remaining[:cand.start()] + " " + remaining[cand.end():]
            return price, remaining

    # Mẫu 5: Số lớn đầy đủ 5-8 chữ số (VD: 1500000, 890000)
    m_big = list(re.finditer(r'(?<![/0-9\-])\b(\d{5,8})\b(?![/0-9\-])', remaining))
    if m_big:
        cand = m_big[-1]
        price = float(cand.group(1))
        remaining = remaining[:cand.start()] + " " + remaining[cand.end():]
        return price, remaining

    return None, remaining


def extract_quantity(text: str) -> Tuple[int, str]:
    """Trích xuất số lượng hàng hóa (mặc định 1)."""
    remaining = text
    qty = 1

    m1 = re.search(r'\b(\d+)\s*(?:đôi|cặp|chiec|chiếc)\b', remaining, re.I)
    if m1:
        qty = int(m1.group(1))
        remaining = remaining[:m1.start()] + " " + remaining[m1.end():]
        return qty, remaining

    m2 = re.search(r'(?:số\s*lượng|sl|so\s*luong|\bx)\s*[:=]?\s*(\d+)', remaining, re.I)
    if m2:
        qty = int(m2.group(1))
        remaining = remaining[:m2.start()] + " " + remaining[m2.end():]
        return qty, remaining

    return qty, remaining


def extract_name_and_address(original_text: str, remaining_text: str, tx_type: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Bóc tách Tên khách hàng và Địa chỉ chính xác từ remaining_text (đã bóc sạch SĐT, mã giày, size, giá, kho, nền tảng, ghi chú).
    - Hỗ trợ tách theo dấu phẩy, chấm phẩy, xuống dòng, tab, gạch đứng VÀ dấu chấm hết câu (bảo vệ TP., P., Q., Đ., TX., TT.).
    - Ưu tiên nhận diện tên có danh xưng (A/Anh/Chị/C/Em/Mr/Ms/Bác/Chú/Cô/Tên/Khách/Người nhận).
    - Dùng word-boundary cho từ khóa địa chỉ để không nhận nhầm tên người Việt thành địa chỉ.
    """
    if tx_type == "INBOUND":
        m_sup = re.search(r'(?:từ|nhà cung cấp|ncc|xưởng)[\s:]+([^,;\n]+)', original_text, re.I)
        name = m_sup.group(1).strip().title() if m_sup else "Nhà cung cấp / Xưởng sản xuất"
        return name, None

    if tx_type == "TRANSFER":
        return "Điều chuyển nội bộ", None

    def clean_addr_str(raw: Optional[str]) -> Optional[str]:
        if not raw:
            return None
        res = re.sub(r'^(?:địa\s*chỉ|dia\s*chi|đ/c|đc|dc|ở|tại)\s*[:\-]?\s*', '', raw, flags=re.I)
        res = re.sub(r'\s*(?:lấy|lay|nhận|nhan|đôi|doi|giày|giay|hàng|hang|nhé|nha|ạ)\s*$', '', res, flags=re.I)
        res = re.sub(r'\s+', ' ', res).strip(" ,.-:;|")
        return res if len(res) > 1 else None

    # Danh sách từ nhãn rác tuyệt đối không bao giờ là tên khách hàng
    INVALID_NAME_WORDS = {
        "sdt", "sđt", "đt", "dt", "phone", "tel", "zalo", "fb", "facebook", "page",
        "địa chỉ", "dia chi", "đ/c", "đc", "dc", "kho", "nhà", "nha", "k", "ok",
        "size", "sz", "cỡ", "giá", "gia", "đôi", "doi", "giày", "giay", "ship",
        "gửi", "gui", "nhận", "nhan", "lấy", "lay", "bán", "ban", "xuất", "xuat",
        "khách", "khach", "tên", "ten", "anh", "chị", "chi", "em", "a", "c", "e", "mr", "ms"
    }

    # Chuẩn bị chuỗi remaining_text
    clean_rem = remaining_text

    # Xóa các từ nhãn thừa độc lập trước khi tách đoạn (nhưng GIỮ danh xưng A/Anh/Chị/Mr... để nhận diện đoạn tên!)
    label_garbage = [
        r'\b(?:sđt|sdt|số\s*đt|so\s*dt|số\s*điện\s*thoại|điện\s*thoại|phone|tel)\b\s*[:\.\-]?',
        r'\bbán\s+(?:từ\s+)?cho\b', r'\bbán\s+từ\b', r'\bbán\b', r'\bxuất\s+cho\b', r'\bxuất\b',
        r'\bđôi\s+giày\b', r'\bđôi\b', r'\bgiày\b', r'\bdây\s*lưng\b',
        r'\bqua\b', r'\bvà\b', r'\bvới\b', r'\blấy\b', r'\blay\b', r'\btừ\b',
        r'(?:^|[\s,;])k(?=$|[\s,;])'
    ]
    for g in label_garbage:
        clean_rem = re.sub(g, " ", clean_rem, flags=re.I)

    # Bảo vệ các viết tắt địa chỉ trước khi tách theo dấu chấm hết câu (TP., P., Q., Đ., TX., TT., H., X., KP., TDP.)
    protected = re.sub(
        r'\b(TP|P|Q|Đ|D|TX|TT|H|X|KP|TDP|Mr|Ms|Mrs|Dr)\.\s*',
        lambda m: f"{m.group(1)}__DOT__ ",
        clean_rem,
        flags=re.I
    )
    # Tách thêm ranh giới khi có cụm "ở <địa chỉ>", "tại <địa chỉ>", "địa chỉ:", "đ/c:", hoặc "số <số nhà>" nằm giữa đoạn không có dấu phẩy
    protected = re.sub(
        r'(?<!ngõ)(?<!ngo)(?<!ngách)(?<!ngach)(?<!hẻm)(?<!hem)(?<!nhà)(?<!nha)\s+(?=(?:địa\s*chỉ|dia\s*chi|đ/c|đc|ở|tại)\b[\s:]+|\bsố\s+\d+\b)',
        ' | ',
        protected,
        flags=re.I
    )
    # Tách đoạn theo dấu phẩy, chấm phẩy, xuống dòng, tab, gạch đứng, dấu chấm hết câu (. + khoảng trắng hoặc cuối dòng), hoặc " - "
    raw_parts = re.split(r'[,;\n\t|]+|\.\s+|\.$|\s+-\s+', protected)
    parts = [p.replace("__DOT__", ".").strip(" ,.-:;|") for p in raw_parts if p and p.strip(" ,.-:;|")]

    # Pattern kiểm tra địa chỉ dùng word-boundary chuẩn
    addr_kw_pattern = r'(?:^|[\s,/\.])(?:' + '|'.join(re.escape(kw) for kw in ADDRESS_KEYWORDS) + r')(?=$|[\s,/\.\d])'
    honorific_pattern = r'^(?:(?:người\s*nhận|nguoi\s*nhan|khách\s*hàng|khach\s*hang|khách|khach|tên|ten|cho)\s*[:\-]?\s*)?(?:(?:anh|chị|chi|em|bác|bac|chú|chu|cô|co|mr\.?|ms\.?|mrs\.?|a\.?|c\.?|e\.?)\s+)(.+)$'
    explicit_name_label = r'^(?:người\s*nhận|nguoi\s*nhan|khách\s*hàng|khach\s*hang|khách|khach|tên|ten|bán\s*cho|gửi\s*cho|cho)\s*[:\-]?\s+(.+)$'

    name = None
    explicit_name_candidates: List[str] = []
    plain_name_candidates: List[str] = []
    address_parts: List[str] = []

    def is_address_segment(seg: str) -> bool:
        seg_l = seg.lower()
        if re.match(r'^(?:địa\s*chỉ|dia\s*chi|đ/c|đc|dc|ở|tại)\b', seg_l):
            return True
        if re.search(addr_kw_pattern, seg_l, re.I):
            return True
        if re.search(r'\d+\s*[/\-]\s*\d+', seg):
            return True
        if re.search(r'\b(?:p|q|kp|tdp)\.?\s*\d+\b', seg_l):
            return True
        if re.search(r'\d+', seg):
            return True
        return False

    def is_valid_person_name(cand: str) -> bool:
        c = re.sub(r'\s+', ' ', cand).strip(" ,.-:;|")
        if not c or len(c) < 2 or len(c) > 45:
            return False
        if c.lower() in INVALID_NAME_WORDS:
            return False
        if re.search(r'\d', c):
            return False
        words = c.split()
        if not (1 <= len(words) <= 6):
            return False
        if all(w.lower().strip('.') in INVALID_NAME_WORDS for w in words):
            return False
        return True

    for part in parts:
        part_clean = re.sub(r'\s+', ' ', part).strip(" ,.-:;|")
        if not part_clean or part_clean.lower() in INVALID_NAME_WORDS:
            continue

        # Ưu tiên 1: Có tiền tố danh xưng rõ ràng (VD: "A Việt Quốc", "Anh Tuấn", "Chị Hoa", "Mr Tình")
        m_hon = re.match(honorific_pattern, part_clean, re.I)
        if m_hon and not is_address_segment(part_clean):
            cand_core = m_hon.group(1).strip(" ,.-:;|")
            if is_valid_person_name(cand_core):
                # Giữ nguyên gọn đẹp (VD: "A Việt Quốc" -> "Việt Quốc" nếu muốn gọn, hoặc giữ nguyên tên lõi)
                explicit_name_candidates.append(cand_core)
                continue

        # Ưu tiên 2: Có nhãn "Tên: ...", "Khách: ...", "Người nhận: ..."
        m_lbl = re.match(explicit_name_label, part_clean, re.I)
        if m_lbl and not is_address_segment(m_lbl.group(1)):
            cand_core = m_lbl.group(1).strip(" ,.-:;|")
            if is_valid_person_name(cand_core):
                explicit_name_candidates.append(cand_core)
                continue

        # Ưu tiên 3: Kiểm tra dấu hiệu địa chỉ
        if is_address_segment(part_clean):
            cleaned_a = clean_addr_str(part_clean)
            if cleaned_a:
                address_parts.append(cleaned_a)
            continue

        # Ưu tiên 4: Chuỗi ngắn không có số, không có từ khóa địa chỉ -> ứng viên tên khách
        if is_valid_person_name(part_clean):
            plain_name_candidates.append(part_clean)
        else:
            cleaned_a = clean_addr_str(part_clean)
            if cleaned_a:
                address_parts.append(cleaned_a)

    # Chọn tên khách hàng tốt nhất
    if explicit_name_candidates:
        name = explicit_name_candidates[0].title()
        # Các ứng viên còn lại (nếu khác tên) đưa về địa chỉ (VD: tên khu vực/phường không ghi chữ phường)
        for extra in explicit_name_candidates[1:] + plain_name_candidates:
            if extra.lower() != name.lower():
                address_parts.append(extra)
    elif plain_name_candidates:
        # Nếu có nhiều ứng viên tên (VD: "Trần Minh Trí", "Thanh Khê"), chọn ứng viên đầu tiên làm tên, phần sau là địa chỉ
        name = plain_name_candidates[0].title()
        for extra in plain_name_candidates[1:]:
            if extra.lower() != name.lower():
                address_parts.append(extra)

    # Dọn sạch địa chỉ cuối cùng
    clean_address_parts = []
    for ap in address_parts:
        if name and ap.lower() == name.lower():
            continue
        ap_c = clean_addr_str(ap)
        if ap_c and ap_c.lower() not in INVALID_NAME_WORDS:
            clean_address_parts.append(ap_c)

    address = ", ".join(clean_address_parts) if clean_address_parts else None
    address = clean_addr_str(address)
    return name, address


def extract_warehouse(text: str, tx_type: str) -> Tuple[Optional[int], Optional[int], bool, str]:
    """
    Trích xuất thông tin Kho hàng và loại bỏ khỏi chuỗi để tránh lẫn vào Tên / Địa chỉ.
    Trả về: (source_wh, target_wh, is_explicit, remaining_text)
    - is_explicit: True nếu người dùng có gõ rõ từ khóa kho (kho tổng, cửa hàng, kho 1, kho 2...).
    """
    remaining = text
    is_explicit = False
    source_wh = None
    target_wh = None

    if tx_type == "TRANSFER":
        # Mẫu 1: Từ cửa hàng về kho tổng / Từ kho 2 sang kho 1
        m_t1 = re.search(r'\btừ\s+(?:kho\s+)?(?:cửa\s*hàng|cua\s*hang|showroom|2)\s+(?:về|sang|đến|qua)\s+(?:kho\s+)?(?:tổng|tong|ở\s*nhà|o\s*nha|1)\b', remaining, re.I)
        if m_t1:
            source_wh = 2
            target_wh = 1
            is_explicit = True
            remaining = remaining[:m_t1.start()] + " " + remaining[m_t1.end():]
            return source_wh, target_wh, is_explicit, remaining

        # Mẫu 2: Từ kho tổng sang cửa hàng / Từ kho 1 sang kho 2
        m_t2 = re.search(r'\btừ\s+(?:kho\s+)?(?:tổng|tong|ở\s*nhà|o\s*nha|1)\s+(?:sang|về|đến|qua)\s+(?:kho\s+)?(?:cửa\s*hàng|cua\s*hang|showroom|2)\b', remaining, re.I)
        if m_t2:
            source_wh = 1
            target_wh = 2
            is_explicit = True
            remaining = remaining[:m_t2.start()] + " " + remaining[m_t2.end():]
            return source_wh, target_wh, is_explicit, remaining

        # Mặc định chuyển từ Kho 1 sang Kho 2
        source_wh = 1
        target_wh = 2
        return source_wh, target_wh, False, remaining

    # Đối với OUTBOUND hoặc INBOUND:
    # 1. Từ khóa Kho 1 (Kho Tổng / Ở Nhà)
    wh1_pattern = r'(?:\bvào|\bvao|\btại|\btai|\bở|\bo|\bvề|\bve|\bcho|\bsang)?\s*(?:kho\s*tổng|kho\s*tong|kho\s*1|ở\s*nhà|o\s*nha|kho\s*nhà|kho\s*nha)\b'
    # 2. Từ khóa Kho 2 (Cửa Hàng / Showroom)
    wh2_pattern = r'(?:\bvào|\bvao|\btại|\btai|\bở|\bo|\bvề|\bve|\bcho|\bsang)?\s*(?:kho\s*cửa\s*hàng|kho\s*cua\s*hang|cửa\s*hàng|cua\s*hang|showroom|shop|kho\s*2)\b'

    m_wh1 = re.search(wh1_pattern, remaining, re.I)
    m_wh2 = re.search(wh2_pattern, remaining, re.I)

    if m_wh1:
        is_explicit = True
        if tx_type == "OUTBOUND":
            source_wh = 1
        else:
            target_wh = 1
        remaining = re.sub(wh1_pattern, " ", remaining, flags=re.I)
    elif m_wh2:
        is_explicit = True
        if tx_type == "OUTBOUND":
            source_wh = 2
        else:
            target_wh = 2
        remaining = re.sub(wh2_pattern, " ", remaining, flags=re.I)
    else:
        # Mặc định khi không ghi rõ:
        if tx_type == "OUTBOUND":
            source_wh = 2 # Mặc định xuất bán tại Cửa hàng
        else:
            target_wh = 1 # Mặc định nhập hàng vào Kho tổng

    return source_wh, target_wh, is_explicit, remaining


def parse_exchange_request(text_clean: str, text_normalized: str, all_prods: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    Nhận diện yêu cầu Khách đổi size hoặc đổi mẫu giày:
    VD:
    - khách Trần Minh Trí đổi size 43 sang 42 lấy từ kho tổng
    - Trần Minh Trí đổi size 42 lấy ở nhà
    - khách 0344117974 đổi CTD 43 sang CTD 42 ở cửa hàng
    - 0344117974 đổi sang size 42 lấy ở cửa hàng
    - khách Long Phạm đổi sang CTD 43 ở nhà
    - khách Nguyễn Tuấn đổi CTD 42 sang LTN 43 từ kho tổng
    """
    is_exchange = bool(
        re.search(r'\b(?:đổi\s*size|đổi\s*mẫu|đổi\s*sang|đổi\s*thành|đổi\s*lấy|đổi)\b', text_clean, re.I) or
        re.search(r'\b(?:doi\s*size|doi\s*mau|doi\s*sang|doi\s*thanh|doi\s*lay)\b', text_normalized)
    )
    if not is_exchange:
        return None

    # 1. Trích xuất SĐT hoặc Tên khách
    phone, _ = extract_phone(text_clean)

    doi_split = re.split(r'\b(?:đổi\s*size|đổi\s*mẫu|đổi\s*sang|đổi\s*thành|đổi\s*lấy|đổi|doi\s*size|doi\s*mau|doi\s*sang|doi\s*thanh|doi\s*lay|doi)\b', text_clean, flags=re.I)
    before_doi = doi_split[0].strip() if len(doi_split) > 1 else ""
    after_doi = doi_split[1].strip() if len(doi_split) > 1 else text_clean

    customer_name = None
    cust_search = phone
    if not cust_search and before_doi:
        cand_name = re.sub(r'^(?:khách\s*hàng|khách|khach)\s*', '', before_doi, flags=re.I).strip(" ,.-:")
        if cand_name and len(cand_name) >= 2:
            customer_name = cand_name.title()
            cust_search = customer_name

    order = None
    if cust_search:
        order = database.find_customer_order(cust_search)

    # 2. Xác định kho lấy hàng mới
    target_wh = None
    if any(k in text_normalized for k in ["kho tong", "o nha", "kho 1", "tong"]):
        target_wh = 1
    elif any(k in text_normalized for k in ["cua hang", "showroom", "kho 2"]):
        target_wh = 2

    if not target_wh:
        target_wh = order["source_warehouse_id"] if order else 1

    # 3. Phân tích mã giày và size cũ / mới
    prod_codes = set(p['code'].upper() for p in all_prods)
    prod_map = {p['code'].upper(): p for p in all_prods}
    code_pat = r'\b(' + '|'.join(re.escape(c) for c in prod_codes) + r')\b'

    codes_found = [x.upper() for x in re.findall(code_pat, after_doi, flags=re.I)]
    sizes_found = [int(x) for x in re.findall(r'\b(3[8-9]|4[0-8])\b', after_doi)]

    if len(sizes_found) >= 2:
        old_size, new_size = sizes_found[0], sizes_found[1]
    elif len(sizes_found) == 1:
        new_size = sizes_found[0]
        old_size = order["size"] if order else None
    else:
        new_size = None
        old_size = order["size"] if order else None

    if len(codes_found) >= 2:
        old_code, new_code = codes_found[0], codes_found[1]
    elif len(codes_found) == 1:
        new_code = codes_found[0]
        old_code = order["product_code"] if order else new_code
    else:
        old_code = order["product_code"] if order else None
        new_code = old_code

    wh_names = {1: "Kho 1 (Kho Tổng - Ở Nhà)", 2: "Kho 2 (Cửa Hàng / Showroom)"}
    new_wh_name = wh_names.get(target_wh, f"Kho {target_wh}")
    old_wh_name = wh_names.get(order["source_warehouse_id"], f"Kho {order['source_warehouse_id']}") if order else "Kho xuất cũ"

    # 4. Kiểm tra tồn kho của đôi mới
    new_prod = prod_map.get(new_code) if new_code else None
    new_stock = 0
    new_variant_id = None
    if new_prod and new_size:
        v_info = find_variant_with_stock(new_prod['id'], new_size)
        if v_info:
            new_variant_id = v_info["variant_id"]
            new_stock = v_info["stock_wh1"] if target_wh == 1 else v_info["stock_wh2"]

    is_enough = (new_stock >= 1)

    missing_fields = []
    if not cust_search:
        missing_fields.append("Tên hoặc SĐT khách hàng cần đổi")
    elif not order:
        missing_fields.append(f"Không tìm thấy đơn xuất hàng của khách '{cust_search}'")
    if not new_code:
        missing_fields.append("Mã giày mới")
    if not new_size:
        missing_fields.append("Size giày mới cần đổi sang")

    cust_disp = order["partner_name"] if order else (customer_name or "Khách hàng")
    if " - " in cust_disp:
        cust_disp = cust_disp.split(" - ")[0].strip()

    return {
        "type": "EXCHANGE",
        "raw_text": text_clean,
        "partner_name": cust_disp,
        "phone": order["customer_phone"] if order else phone,
        "address": order["customer_address"] if order else None,
        "platform": order["platform"] if order else "Khác",
        "order_id": order["transaction_id"] if order else None,
        "order_code": order["transaction_code"] if order else None,
        "item_id": order["item_id"] if order else None,
        "old_variant_id": order["variant_id"] if order else None,
        "old_product_id": order["product_id"] if order else None,
        "old_product_code": old_code,
        "old_product_name": order["product_name"] if order else None,
        "old_size": old_size,
        "old_warehouse_id": order["source_warehouse_id"] if order else 1,
        "old_warehouse_name": old_wh_name,
        "new_product_id": new_prod['id'] if new_prod else None,
        "new_product_code": new_code,
        "new_product_name": new_prod['name'] if new_prod else None,
        "new_size": new_size,
        "new_warehouse_id": target_wh,
        "new_warehouse_name": new_wh_name,
        "new_stock": new_stock,
        "is_enough": is_enough,
        "unit_price": new_prod['retail_price'] if new_prod else 0,
        "total_amount": 0,
        "total_quantity": 1,
        "missing_fields": missing_fields,
        "notes": f"Đổi hàng: Hoàn {old_code} sz {old_size} về {new_wh_name} ➔ Trừ {new_code} sz {new_size} tại {new_wh_name}"
    }


def parse_adjustment_request(text_clean: str, text_normalized: str, all_prods: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    Nhận diện yêu cầu Bớt hoặc Thêm số lượng tồn kho nhanh:
    VD:
    - kho tổng bớt 2 đôi WTD 43
    - kho tổng thêm 2 đôi WTD 43
    - cửa hàng bớt 1 đôi CTD 41
    - ở nhà thêm 3 đôi OGD 40
    - bớt 2 đôi WTD 43 ở kho tổng
    - kho 1 giảm 2 đôi WTD 43
    - kho 2 tăng 1 đôi CTD 40
    - thêm 2 đôi WTD 43 vào cửa hàng
    - trừ 1 đôi OXD 41 ở kho 1
    """
    # Nhận diện hành động tăng / giảm tồn kho
    m_dec = re.search(r'\b(?:bớt|giảm|trừ|bỏ|hỏng|bot|giam|tru|bo|hong)\b', text_clean, re.I)
    m_inc = re.search(r'\b(?:thêm|tăng|cộng|bù|dư|them|tang|cong|bu|du)\b', text_clean, re.I)

    if not m_dec and not m_inc:
        return None

    # Loại trừ nếu là giao dịch bán cho khách (có giá tiền, sđt, từ khóa bán)
    if re.search(r'\b(?:ban cho|bán cho|xuat cho|xuất cho|giao cho|khach|khách)\b', text_clean, re.I):
        return None
    if re.search(r'\b0[35789]\d{8}\b', text_clean):
        return None
    if re.search(r'\b(?:đổi\s*size|đổi\s*mẫu|đổi\s*sang|đổi)\b', text_clean, re.I):
        return None
    if re.search(r'\b\d+\s*(?:k|tr|triệu|nghìn|vnd|đ)\b', text_clean, re.I):
        return None

    is_decrease = bool(m_dec)
    action_label = "Bớt" if is_decrease else "Thêm"
    action_type = "DECREASE" if is_decrease else "INCREASE"

    m_act = re.search(r'\b(?:bớt|giảm|trừ|bỏ|hỏng|thêm|tăng|cộng|bù|dư|bot|giam|tru|bo|hong|them|tang|cong|bu|du)\s*(\d+)\s*(?:đôi|doi|cặp|cap|chiếc|chiec)?\b', text_clean, re.I)
    if m_act and m_act.group(1):
        qty = int(m_act.group(1))
    else:
        m_q2 = re.search(r'\b(\d+)\s*(?:đôi|doi|cặp|cap|chiếc|chiec)\b', text_clean, re.I)
        qty = int(m_q2.group(1)) if m_q2 else 1

    delta = -qty if is_decrease else qty

    wh = None
    if any(re.search(rf'\b{re.escape(k)}\b', text_normalized) for k in ["kho tong", "o nha", "kho 1", "tong"]):
        wh = 1
    elif any(re.search(rf'\b{re.escape(k)}\b', text_normalized) for k in ["cua hang", "showroom", "kho 2"]):
        wh = 2

    wh_names = {1: "Kho 1 (Kho Tổng - Ở Nhà)", 2: "Kho 2 (Cửa Hàng / Showroom)"}

    prod_codes = set(p['code'].upper() for p in all_prods)
    prod_map = {p['code'].upper(): p for p in all_prods}
    code_pat = r'\b(' + '|'.join(re.escape(c) for c in prod_codes) + r')\b'

    m_code = re.search(code_pat, text_clean, flags=re.I)
    code = m_code.group(1).upper() if m_code else None
    matched_prod = prod_map.get(code) if code else None

    sizes_found = [int(x) for x in re.findall(r'\b(3[8-9]|4[0-8])\b', text_clean)]
    sz = sizes_found[-1] if sizes_found else None

    missing_fields = []
    if not wh:
        missing_fields.append("Kho cần điều chỉnh ('kho tổng' hoặc 'cửa hàng')")
    if not matched_prod:
        missing_fields.append("Mã mẫu giày")
    if not sz:
        missing_fields.append("Size giày (38-48)")

    current_stock = 0
    new_stock = 0
    variant_id = None
    is_enough = True

    if wh and matched_prod and sz:
        v_info = find_variant_with_stock(matched_prod['id'], sz)
        if v_info:
            variant_id = v_info["variant_id"]
            current_stock = v_info["stock_wh1"] if wh == 1 else v_info["stock_wh2"]
            new_stock = current_stock + delta
            if new_stock < 0:
                is_enough = False
        else:
            missing_fields.append(f"Không tìm thấy biến thể size {sz} trong hệ thống")

    wh_name = wh_names.get(wh, "Chưa chọn kho") if wh else "Chưa chọn kho"

    return {
        "type": "ADJUSTMENT",
        "raw_text": text_clean,
        "action": action_type,
        "action_label": action_label,
        "delta": delta,
        "quantity": qty,
        "total_quantity": qty,
        "warehouse_id": wh,
        "warehouse_name": wh_name,
        "product_id": matched_prod['id'] if matched_prod else None,
        "product_code": code,
        "product_name": matched_prod['name'] if matched_prod else None,
        "size": sz,
        "variant_id": variant_id,
        "current_stock": current_stock,
        "new_stock": new_stock,
        "is_enough": is_enough,
        "missing_fields": missing_fields,
        "total_amount": 0,
        "notes": f"Cân đối tồn kho: {action_label} {qty} đôi {code} size {sz} tại {wh_name} (Tồn cũ: {current_stock} ➔ Tồn mới: {new_stock})"
    }


def parse_cancel_request(text_clean: str, text_normalized: str) -> Optional[Dict[str, Any]]:
    """
    Nhận diện yêu cầu HỦY ĐƠN HÀNG:
    VD:
    - khách A hủy đơn
    - 0344117974 hủy đơn
    - hủy đơn khách Trần Minh Trí
    - hủy đơn 0344117974
    - hủy đơn PX-0144
    - hủy phiếu PX-0144
    """
    is_cancel = bool(
        re.search(r'\b(?:hủy\s*đơn\s*hàng|hủy\s*đơn|hủy\s*phiếu\s*xuất|hủy\s*phiếu|hủy\s*order)\b', text_clean, re.I) or
        re.search(r'\b(?:huy\s*don\s*hang|huy\s*don|huy\s*phieu\s*xuat|huy\s*phieu)\b', text_normalized) or
        (re.search(r'\b(?:hủy|huy)\b', text_normalized) and re.search(r'\b(?:đơn|phiếu|don|phieu|px-[\w\-]+)\b', text_clean, re.I))
    )
    if not is_cancel:
        return None

    # Không nhận nhầm nếu có từ khóa đổi size
    if re.search(r'\b(?:đổi\s*size|đổi\s*mẫu|doi\s*size|doi\s*mau)\b', text_clean, re.I):
        return None

    # 1. Trích xuất mã phiếu PX-...
    m_code = re.search(r'\b(P[XNC]-[\w\-]+)\b', text_clean, re.I)
    search_term = None
    if m_code:
        search_term = m_code.group(1).upper()

    # 2. SĐT
    if not search_term:
        phone, _ = extract_phone(text_clean)
        if phone:
            search_term = phone

    # 3. Tên khách hàng từ chuỗi
    if not search_term:
        parts = re.split(r'\b(?:hủy\s*đơn\s*hàng|hủy\s*đơn|hủy\s*phiếu\s*xuất|hủy\s*phiếu|hủy|huy\s*don|huy\s*phieu|huy)\b', text_clean, flags=re.I)
        cand_str = ""
        if len(parts) > 1:
            if parts[0].strip():
                cand_str = parts[0].strip()
            else:
                cand_str = parts[1].strip()
        else:
            cand_str = text_clean

        cand_str = re.sub(r'^(?:của\s+khách\s+hàng|của\s+khách|của\s+anh|của\s+chị|của\s+em|của|khách\s+hàng|khách|anh|chị|em|bạn)\s+', '', cand_str, flags=re.I).strip(" ,.-:")
        cand_str = re.sub(r'\s+(?:ạ|nhé|nha|với|nhá|giúp)$', '', cand_str, flags=re.I).strip(" ,.-:")
        if cand_str and len(cand_str) >= 2:
            search_term = cand_str.title()

    order = None
    if search_term:
        order = database.find_order_for_cancellation(search_term)

    missing_fields = []
    if not search_term:
        missing_fields.append("Mã phiếu (PX-...) hoặc Tên/SĐT khách cần hủy đơn")
    elif not order:
        missing_fields.append(f"Không tìm thấy đơn hàng xuất bán phù hợp với '{search_term}'")

    is_already_cancelled = False
    if order and order.get("status") == "CANCELLED":
        is_already_cancelled = True

    items = order.get("items", []) if order else []
    items_summary = ", ".join([f"{it['product_code']} sz {it['size']} ({it['quantity']} đôi)" for it in items])
    total_qty = order.get("total_quantity", 0) if order else 0
    total_amount = order.get("total_amount", 0) if order else 0
    wh_name = order.get("warehouse_name") if order else "Kho xuất"
    cust_disp = order.get("partner_name", "") if order else (search_term or "Khách hàng")
    if " - " in cust_disp:
        cust_disp = cust_disp.split(" - ")[0].strip()

    notes_action = f"Hủy phiếu {order.get('code', '')}: Hoàn trả {total_qty} đôi ({items_summary}) vào {wh_name}" if order else ""

    return {
        "type": "CANCEL",
        "raw_text": text_clean,
        "search_term": search_term,
        "transaction_id": order["id"] if order else None,
        "transaction_code": order["code"] if order else None,
        "status": order.get("status") if order else None,
        "is_already_cancelled": is_already_cancelled,
        "partner_name": cust_disp,
        "phone": order.get("customer_phone") if order else None,
        "address": order.get("customer_address") if order else None,
        "platform": order.get("platform", "Khác") if order else "Khác",
        "warehouse_id": order.get("source_warehouse_id") if order else None,
        "warehouse_name": wh_name,
        "items": items,
        "total_quantity": total_qty,
        "total_amount": total_amount,
        "missing_fields": missing_fields,
        "notes": notes_action
    }


def parse_natural_language(text: str) -> Dict[str, Any]:
    """
    Phân tích toàn năng văn bản tự nhiên:
    Hỗ trợ OUTBOUND (xuất bán), INBOUND (nhập kho), TRANSFER (chuyển kho),
    EXCHANGE (khách đổi size/đổi mẫu), ADJUSTMENT (cân đối / thêm bớt tồn kho),
    CANCEL (hủy đơn hàng).
    """
    text_clean = text.strip()
    if not text_clean:
        return {"error": "Vui lòng nhập nội dung giao dịch."}

    text_normalized = normalize_vietnamese(text_clean)
    all_prods = get_all_products()

    # 0. Kiểm tra yêu cầu HỦY ĐƠN HÀNG (CANCEL)
    cancel_parsed = parse_cancel_request(text_clean, text_normalized)
    if cancel_parsed:
        return cancel_parsed

    # 0.1 Kiểm tra yêu cầu CÂN ĐỐI / THÊM / BỚT TỒN KHO NHANH (ADJUSTMENT)
    adj_parsed = parse_adjustment_request(text_clean, text_normalized, all_prods)
    if adj_parsed:
        return adj_parsed

    # 0.2 Kiểm tra yêu cầu KHÁCH ĐỔI SIZE / ĐỔI MẪU (EXCHANGE)
    ex_parsed = parse_exchange_request(text_clean, text_normalized, all_prods)
    if ex_parsed:
        return ex_parsed

    # 1. Xác định Loại giao dịch
    is_transfer = any(kw in text_normalized for kw in [
        "chuyen kho", "chuyển kho", "chuyen tu", "chuyển từ", "dieu chuyen", "điều chuyển", "chuyen", "chuyển"
    ]) and any(kw in text_normalized for kw in ["sang", "ve", "về", "den", "đến", "kho"])

    has_inbound_kws = any(kw in text_normalized for kw in [
        "nhap kho", "nhập kho", "nhap vao", "nhập vào", "nhap hang", "nhập hàng",
        "nhap tu", "nhập từ", "mua vao", "mua vào", "nhap", "nhập",
        "nhan hang", "nhận hàng", "nhan vao", "nhận vào"
    ])

    has_into_warehouse = any(kw in text_normalized for kw in [
        "vao cua hang", "vào cửa hàng", "vao kho", "vào kho", "ve kho", "về kho",
        "nhap cua hang", "nhập cửa hàng"
    ])

    if is_transfer:
        tx_type = "TRANSFER"
    elif has_inbound_kws:
        tx_type = "INBOUND"
    elif has_into_warehouse and not any(kw in text_normalized for kw in [
        "ban cho", "bán cho", "xuat cho", "xuất cho", "giao cho", "khach", "khách", "sdt", "phone"
    ]):
        tx_type = "INBOUND"
    else:
        tx_type = "OUTBOUND"

    # 2. Nền tảng bán hàng
    platform = extract_platform(text_clean)

    # 2.5 Tách các cụm ghi chú (chạy quảng cáo, freeship, CK/COD, URL...) để không lẫn vào Tên/Địa chỉ
    extra_notes, text_after_notes = extract_extra_notes(text_clean)

    # 3. Bóc tách số điện thoại
    phone, text_after_phone = extract_phone(text_after_notes)

    # 4. Bóc tách sản phẩm & danh sách size giày + số lượng (hỗ trợ nhiều size)
    all_prods = get_all_products()
    matched_prod, parsed_items, text_after_prod = extract_product_and_items(text_after_phone, all_prods)

    # 5. Bóc tách giá tiền (với quy tắc 3-4 chữ số tự nhân 1000)
    price, text_after_price = extract_price(text_after_prod)

    # Loại bỏ từ khóa nền tảng ra khỏi chuỗi còn lại
    remaining_clean = text_after_price
    for _, patterns in PLATFORM_KEYWORDS:
        for p in patterns:
            remaining_clean = re.sub(p, " ", remaining_clean, flags=re.I)

    # 6. Bóc tách Kho hàng
    source_wh, target_wh, is_explicit_wh, text_after_wh = extract_warehouse(remaining_clean, tx_type)

    # 7. Bóc tách Tên khách hàng & Địa chỉ từ chuỗi đã bóc sạch kho, giá, size, sđt
    name, address = extract_name_and_address(text_clean, text_after_wh, tx_type)

    # 7.1 Tự động lấy thông tin khách cũ (Địa chỉ, SĐT, Tên, Nền tảng) nếu còn thiếu
    is_autofilled = False
    autofill_fields = []
    if tx_type == "OUTBOUND" and (phone or (name and len(name) >= 2)):
        cust_profile = database.find_customer_profile(phone=phone, name=name)
        if cust_profile:
            if not phone and cust_profile.get("phone"):
                phone = cust_profile["phone"]
                is_autofilled = True
                autofill_fields.append("SĐT")
            if not name and cust_profile.get("name"):
                name = cust_profile["name"]
                is_autofilled = True
                autofill_fields.append("Tên")
            if not address and cust_profile.get("address"):
                address = cust_profile["address"]
                is_autofilled = True
                autofill_fields.append("Địa chỉ")
            if (not platform or platform == "Khác") and cust_profile.get("platform") and cust_profile["platform"] != "Khác":
                platform = cust_profile["platform"]
                is_autofilled = True
                autofill_fields.append("Nền tảng")

    # Đơn giá
    if tx_type == "TRANSFER":
        final_price = 0
    elif price is not None:
        final_price = price
    else:
        if matched_prod:
            final_price = matched_prod['cost_price'] if tx_type == "INBOUND" else matched_prod['retail_price']
        else:
            final_price = 0

    # 8. Xây dựng danh sách items_info và kiểm tra tồn kho từng biến thể
    items_info = []
    total_qty = 0
    total_amt = 0
    all_available = True
    prod_has_size = int(matched_prod.get("has_size", 1)) if matched_prod else 1
    prod_track_inv = int(matched_prod.get("track_inventory", 1)) if matched_prod else 1

    if matched_prod and parsed_items:
        for it in parsed_items:
            sz = it["size"]
            qty = it["quantity"]
            v_info = find_variant_with_stock(matched_prod['id'], sz)
            unit_price_item = 0 if tx_type == "TRANSFER" else final_price
            if v_info:
                stk_wh1 = v_info['stock_wh1']
                stk_wh2 = v_info['stock_wh2']
                if prod_track_inv == 0:
                    avail = 9999
                    is_ok = True
                elif tx_type in ["OUTBOUND", "TRANSFER"]:
                    # Nếu chưa chỉ định kho cụ thể và kho 2 không đủ nhưng kho 1 đủ
                    if not is_explicit_wh and source_wh == 2 and stk_wh2 < qty and stk_wh1 >= qty:
                        source_wh = 1
                    avail = stk_wh1 if source_wh == 1 else stk_wh2
                    is_ok = (avail >= qty)
                else:
                    avail = stk_wh1 if target_wh == 1 else stk_wh2
                    is_ok = True

                if not is_ok:
                    all_available = False

                items_info.append({
                    "variant_id": v_info["variant_id"],
                    "size": sz,
                    "quantity": qty,
                    "unit_price": unit_price_item,
                    "amount": qty * unit_price_item,
                    "stock_wh1": stk_wh1,
                    "stock_wh2": stk_wh2,
                    "available_stock": avail,
                    "is_available": is_ok,
                    "barcode": v_info["barcode"]
                })
            else:
                all_available = False
                items_info.append({
                    "variant_id": None,
                    "size": sz,
                    "quantity": qty,
                    "unit_price": unit_price_item,
                    "amount": qty * unit_price_item,
                    "stock_wh1": 0,
                    "stock_wh2": 0,
                    "available_stock": 0,
                    "is_available": False,
                    "barcode": None
                })
            total_qty += qty
            if tx_type != "TRANSFER":
                total_amt += qty * final_price

    # 9. Tự động tính số lần mua của khách hàng (Lần 1, Lần 2, Lần 3...)
    purchase_count = 1
    if tx_type == "OUTBOUND":
        purchase_count = database.get_customer_purchase_count(phone=phone, name=name)

    # Tên kho hiển thị
    wh_names = {
        1: "Kho 1 (Kho Tổng - Ở Nhà)",
        2: "Kho 2 (Cửa Hàng / Showroom)"
    }
    source_wh_name = wh_names.get(source_wh, "Kho 2 (Cửa Hàng)") if source_wh else None
    target_wh_name = wh_names.get(target_wh, "Kho 1 (Kho Tổng)") if target_wh else None

    if tx_type == "TRANSFER":
        warehouse_name_display = f"{source_wh_name} ➔ {target_wh_name}"
    elif tx_type == "INBOUND":
        warehouse_name_display = target_wh_name
    else:
        warehouse_name_display = source_wh_name

    # Ghi chú tổng hợp (giữ gọn gàng, lưu các ghi chú phụ như Chạy QC / Freeship / CK)
    notes_parts = []
    if extra_notes:
        notes_parts.extend(extra_notes)
    if tx_type == "OUTBOUND" and purchase_count > 1:
        notes_parts.append(f"Mua lần {purchase_count}")
    notes = " | ".join(notes_parts) if notes_parts else ""

    # Kiểm tra trường còn thiếu
    missing_fields = []
    if not matched_prod:
        missing_fields.append("Mã giày")
    if not items_info:
        missing_fields.append("Size giày")
    if tx_type == "OUTBOUND" and not name and not phone:
        missing_fields.append("Tên hoặc SĐT khách hàng")

    # Các thông tin tương thích ngược với 1 size
    first_item = items_info[0] if items_info else None
    primary_size = first_item["size"] if first_item else None
    primary_variant_id = first_item["variant_id"] if first_item else None
    primary_stock_wh1 = first_item["stock_wh1"] if first_item else 0
    primary_stock_wh2 = first_item["stock_wh2"] if first_item else 0
    primary_available = first_item["available_stock"] if first_item else 0

    return {
        "raw_text": text_clean,
        "type": tx_type,
        "partner_name": name,
        "phone": phone,
        "address": address,
        "platform": platform,
        "purchase_count": purchase_count,
        "product_id": matched_prod['id'] if matched_prod else None,
        "product_code": matched_prod['code'] if matched_prod else None,
        "product_name": matched_prod['name'] if matched_prod else None,
        "has_size": prod_has_size,
        "track_inventory": prod_track_inv,
        "items": items_info,
        "size": primary_size,
        "quantity": total_qty if total_qty > 0 else 1,
        "total_quantity": total_qty,
        "unit_price": final_price,
        "total_amount": total_amt,
        "source_warehouse_id": source_wh,
        "source_warehouse_name": source_wh_name,
        "target_warehouse_id": target_wh,
        "target_warehouse_name": target_wh_name,
        # Giữ tương thích ngược với warehouse_id
        "warehouse_id": source_wh if tx_type in ["OUTBOUND", "TRANSFER"] else target_wh,
        "warehouse_name": warehouse_name_display,
        "stock_wh1": primary_stock_wh1,
        "stock_wh2": primary_stock_wh2,
        "available_stock": primary_available,
        "all_available": all_available,
        "is_explicit_warehouse": is_explicit_wh,
        "variant_id": primary_variant_id,
        "notes": notes,
        "missing_fields": missing_fields,
        "is_autofilled": is_autofilled,
        "autofill_fields": autofill_fields
    }


def parse_and_create_transaction(text: str) -> Dict[str, Any]:
    """Phân tích văn bản tự nhiên và thực hiện tạo giao dịch vào DB."""
    parsed = parse_natural_language(text)

    if parsed.get("error"):
        return {"success": False, "error": parsed["error"], "parsed": parsed}

    if parsed.get("missing_fields"):
        return {
            "success": False,
            "error": f"Chưa đủ thông tin để tạo phiếu: Thiếu {', '.join(parsed['missing_fields'])}",
            "parsed": parsed
        }

    # 0. Nghiệp vụ HỦY ĐƠN HÀNG (CANCEL)
    if parsed.get("type") == "CANCEL":
        if parsed.get("is_already_cancelled"):
            return {
                "success": False,
                "error": f"Đơn hàng {parsed['transaction_code']} của khách {parsed['partner_name']} đã bị hủy trước đó.",
                "parsed": parsed
            }
        try:
            res = database.cancel_transaction(parsed["transaction_id"])
            items_str = ", ".join([f"{it['product_code']} sz {it['size']} ({it['quantity']} đôi)" for it in parsed.get("items", [])])
            msg = f"Đã HỦY ĐƠN {parsed['transaction_code']} của khách {parsed['partner_name']} thành công. Toàn bộ {parsed['total_quantity']} đôi ({items_str}) đã được hoàn trả lại vào {parsed['warehouse_name']}."
            return {
                "success": True,
                "message": msg,
                "transaction": res,
                "parsed": parsed
            }
        except Exception as e:
            return {"success": False, "error": f"Lỗi khi hủy đơn hàng: {str(e)}", "parsed": parsed}

    # 1. Nghiệp vụ ĐỔI SIZE / ĐỔI MẪU CHO KHÁCH (EXCHANGE)
    if parsed.get("type") == "EXCHANGE":
        if not parsed.get("is_enough"):
            return {
                "success": False,
                "error": f"{parsed['new_warehouse_name']} hiện không đủ hàng (tồn: {parsed['new_stock']}) để đổi cho khách.",
                "parsed": parsed
            }
        try:
            res = database.execute_exchange_transaction(
                transaction_id=parsed["order_id"],
                item_id=parsed["item_id"],
                old_variant_id=parsed["old_variant_id"],
                old_warehouse_id=parsed["old_warehouse_id"],
                new_product_id=parsed["new_product_id"],
                new_size=parsed["new_size"],
                new_warehouse_id=parsed["new_warehouse_id"],
                new_unit_price=parsed.get("unit_price"),
                exchange_note=parsed.get("notes")
            )
            msg = f"Đã thực hiện ĐỔI HÀNG thành công cho khách {parsed['partner_name']}: {parsed['old_product_code']} sz {parsed['old_size']} ➔ {parsed['new_product_code']} sz {parsed['new_size']} (lấy từ {parsed['new_warehouse_name']}). Đơn hàng {parsed['order_code']} và ma trận kho đã được cập nhật tự động."
            return {
                "success": True,
                "message": msg,
                "transaction": res,
                "parsed": parsed
            }
        except Exception as e:
            return {"success": False, "error": f"Lỗi khi thực hiện đổi hàng: {str(e)}", "parsed": parsed}

    # 2. Nghiệp vụ CÂN ĐỐI / BỚT / THÊM TỒN KHO NHANH (ADJUSTMENT)
    if parsed.get("type") == "ADJUSTMENT":
        if not parsed.get("is_enough"):
            return {
                "success": False,
                "error": f"{parsed['warehouse_name']} hiện có {parsed['current_stock']} đôi, không thể bớt {parsed['quantity']} đôi (tồn kho không thể âm).",
                "parsed": parsed
            }
        try:
            res = database.execute_stock_adjustment(
                warehouse_id=parsed["warehouse_id"],
                product_id=parsed["product_id"],
                size=parsed["size"],
                delta=parsed["delta"],
                reason=parsed.get("notes")
            )
            msg = f"Đã cập nhật tồn kho thành công tại {parsed['warehouse_name']}: {parsed['action_label']} {parsed['quantity']} đôi {parsed['product_code']} size {parsed['size']}. Tồn mới: {res['new_stock']} đôi."
            return {
                "success": True,
                "message": msg,
                "transaction": res,
                "parsed": parsed
            }
        except Exception as e:
            return {"success": False, "error": f"Lỗi khi cân đối tồn kho: {str(e)}", "parsed": parsed}

    items = parsed.get("items", [])
    if not items:
        return {
            "success": False,
            "error": "Không có sản phẩm/size hợp lệ trong nội dung.",
            "parsed": parsed
        }

    # Kiểm tra biến thể và tồn kho đối với OUTBOUND và TRANSFER
    for it in items:
        if not it.get("variant_id"):
            return {
                "success": False,
                "error": f"Không tìm thấy biến thể size {it['size']} của mã {parsed['product_code']} trong hệ thống.",
                "parsed": parsed
            }

        if parsed.get("track_inventory", 1) == 1 and parsed["type"] in ["OUTBOUND", "TRANSFER"]:
            if it["available_stock"] < it["quantity"]:
                wh_name = parsed["source_warehouse_name"] or parsed["warehouse_name"]
                return {
                    "success": False,
                    "error": f"{wh_name} chỉ còn {it['available_stock']} đôi mã {parsed['product_code']} size {it['size']}, không đủ xuất/chuyển {it['quantity']} đôi.",
                    "parsed": parsed
                }

    partner = parsed["partner_name"] or ("Nhà cung cấp / Xưởng sản xuất" if parsed["type"] == "INBOUND" else "Khách lẻ")

    tx_items = [{
        "variant_id": it["variant_id"],
        "size": it["size"],
        "quantity": it["quantity"],
        "unit_price": it["unit_price"]
    } for it in items]

    tx_data = {
        "type": parsed["type"],
        "source_warehouse_id": parsed["source_warehouse_id"],
        "target_warehouse_id": parsed["target_warehouse_id"],
        "partner_name": partner,
        "customer_phone": parsed["phone"],
        "customer_address": parsed["address"],
        "platform": parsed["platform"],
        "purchase_count": parsed["purchase_count"],
        "status": "COMPLETED",
        "notes": parsed["notes"],
        "items": tx_items
    }

    try:
        result = database.execute_stock_transaction(tx_data)
        
        type_labels = {
            "OUTBOUND": "phiếu xuất bán",
            "INBOUND": "phiếu nhập kho",
            "TRANSFER": "phiếu chuyển kho"
        }
        label = type_labels.get(parsed["type"], "phiếu giao dịch")

        customer_badge = ""
        if parsed["type"] == "OUTBOUND":
            if parsed["purchase_count"] == 1:
                customer_badge = " (Khách mới - Mua lần 1)"
            else:
                customer_badge = f" (Khách quen - Mua lần {parsed['purchase_count']})"

        wh_detail = f" từ {parsed['warehouse_name']}" if parsed["type"] == "OUTBOUND" else (f" vào {parsed['warehouse_name']}" if parsed["type"] == "INBOUND" else f" ({parsed['warehouse_name']})")
        
        items_summary = ", ".join([f"Size {it['size']} ({it['quantity']} đôi)" for it in items])
        total_qty = sum(it['quantity'] for it in items)
        
        if len(items) > 1:
            prod_summary = f"{parsed['product_code']} (Tổng {total_qty} đôi: {items_summary})"
        else:
            prod_summary = f"{parsed['product_code']} {items_summary}"

        partner_display = parsed['partner_name'] or ('Kho' if parsed['type'] == 'INBOUND' else 'Khách hàng')
        msg = f"Đã tạo thành công {label} {result['code']}{wh_detail}: {prod_summary} cho {partner_display}{customer_badge}."
        return {
            "success": True,
            "message": msg,
            "transaction": result,
            "parsed": parsed
        }
    except Exception as e:
        return {"success": False, "error": f"Lỗi khi ghi nhận phiếu: {str(e)}", "parsed": parsed}
