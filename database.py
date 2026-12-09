import sqlite3
import os
import re
from datetime import datetime
from typing import List, Dict, Any, Optional

DB_FILE = os.path.join(os.path.dirname(__file__), "warehouse.db")
SUPPORTED_SIZES = [38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48]

def get_db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    
    # 1. Bảng Kho Hàng (Warehouses)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS warehouses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        address TEXT,
        phone TEXT,
        is_default INTEGER DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 2. Bảng Mẫu Giày Da (Products)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,       -- Mã mẫu (SKU gốc, VD: GD-OXFORD-01)
        name TEXT NOT NULL,              -- Tên mẫu giày
        category TEXT DEFAULT 'Oxford',  -- Loại giày (Oxford, Derby, Loafer, Chelsea Boot...)
        material TEXT DEFAULT 'Da bò',   -- Chất liệu da (Da bò Ý, Da sáp, Da Nappa...)
        color TEXT DEFAULT 'Đen',        -- Màu sắc
        cost_price REAL DEFAULT 0,       -- Giá nhập (VNĐ)
        retail_price REAL DEFAULT 0,     -- Giá bán lẻ (VNĐ)
        min_stock_per_size INTEGER DEFAULT 2, -- Ngưỡng cảnh báo tồn tối thiểu mỗi size
        notes TEXT,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 3. Bảng Biến Thể Size (Product Variants)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS product_variants (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL,
        size INTEGER NOT NULL,           -- Kích thước (38, 39, 40, 41, 42, 43, 44)
        barcode TEXT UNIQUE,             -- Mã vạch / QR từng size (VD: GD-OXFORD-01-40)
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
        UNIQUE(product_id, size)
    );
    """)

    # 4. Bảng Tồn Kho theo từng Kho & từng Size (Inventory)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS inventory (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        variant_id INTEGER NOT NULL,
        warehouse_id INTEGER NOT NULL,
        quantity INTEGER DEFAULT 0,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (variant_id) REFERENCES product_variants(id) ON DELETE CASCADE,
        FOREIGN KEY (warehouse_id) REFERENCES warehouses(id) ON DELETE CASCADE,
        UNIQUE(variant_id, warehouse_id)
    );
    """)

    # 5. Bảng Giao Dịch Kho (Transactions: Nhập, Xuất, Chuyển, Kiểm kê)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,       -- Mã phiếu (VD: PN-20260907-001, PX-..., PC-...)
        type TEXT NOT NULL,              -- 'INBOUND' (Nhập), 'OUTBOUND' (Xuất), 'TRANSFER' (Chuyển kho), 'AUDIT' (Kiểm kê)
        source_warehouse_id INTEGER,     -- Kho xuất / gửi
        target_warehouse_id INTEGER,     -- Kho nhập / nhận
        partner_name TEXT,               -- Nhà cung cấp / Khách hàng / Nhân viên
        customer_phone TEXT,             -- Số điện thoại khách hàng
        customer_address TEXT,           -- Địa chỉ giao hàng
        platform TEXT DEFAULT 'Khác',    -- Nền tảng bán hàng: Page, Voz, Tiktok, Shopee, Cho tot, Các nhóm, Khác
        purchase_count INTEGER DEFAULT 1,-- Số lần mua của khách hàng (Lần 1, Lần 2, Lần 3...)
        status TEXT DEFAULT 'COMPLETED', -- Trạng thái: 'COMPLETED' (Hoàn thành / Giao thành công), 'CANCELLED' (Đã hủy đơn)
        total_quantity INTEGER DEFAULT 0,
        total_amount REAL DEFAULT 0,
        notes TEXT,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (source_warehouse_id) REFERENCES warehouses(id),
        FOREIGN KEY (target_warehouse_id) REFERENCES warehouses(id)
    );
    """)

    # Tự động nâng cấp bảng products nếu thiếu cột has_size / track_inventory
    existing_prod_cols = [row[1] for row in cursor.execute("PRAGMA table_info(products);").fetchall()]
    for col_name, col_type in [
        ("has_size", "INTEGER DEFAULT 1"),
        ("track_inventory", "INTEGER DEFAULT 1")
    ]:
        if col_name not in existing_prod_cols:
            cursor.execute(f"ALTER TABLE products ADD COLUMN {col_name} {col_type};")

    # Tự động nâng cấp bảng transactions nếu đã tồn tại nhưng thiếu các cột mới
    existing_cols = [row[1] for row in cursor.execute("PRAGMA table_info(transactions);").fetchall()]
    new_cols = [
        ("customer_phone", "TEXT"),
        ("customer_address", "TEXT"),
        ("platform", "TEXT DEFAULT 'Khác'"),
        ("purchase_count", "INTEGER DEFAULT 1"),
        ("status", "TEXT DEFAULT 'COMPLETED'")
    ]
    for col_name, col_type in new_cols:
        if col_name not in existing_cols:
            cursor.execute(f"ALTER TABLE transactions ADD COLUMN {col_name} {col_type};")

    # 6. Bảng Chi Tiết Giao Dịch theo từng Size (Transaction Items)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS transaction_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        transaction_id INTEGER NOT NULL,
        variant_id INTEGER NOT NULL,
        size INTEGER NOT NULL,
        quantity INTEGER NOT NULL,       -- Số lượng biến động
        unit_price REAL DEFAULT 0,
        system_quantity INTEGER,         -- Dùng cho kiểm kê (số trên máy)
        actual_quantity INTEGER,         -- Dùng cho kiểm kê (số đếm thực tế)
        FOREIGN KEY (transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
        FOREIGN KEY (variant_id) REFERENCES product_variants(id)
    );
    """)

    conn.commit()
    seed_initial_data(conn)
    ensure_default_accessories(conn)
    ensure_supported_sizes(conn)
    conn.close()

def ensure_supported_sizes(conn):
    """Đảm bảo mọi mẫu giày theo dõi size đều có đầy đủ biến thể size 38-48 và dòng tồn kho ở mọi kho."""
    cursor = conn.cursor()
    wh_ids = [r["id"] for r in cursor.execute("SELECT id FROM warehouses;").fetchall()]
    if not wh_ids:
        return
    products = cursor.execute(
        "SELECT id, code FROM products WHERE COALESCE(has_size, 1) = 1;"
    ).fetchall()
    changed = False
    for prod in products:
        p_id = prod["id"]
        code = prod["code"]
        existing_sizes = {
            r["size"]: r["id"]
            for r in cursor.execute(
                "SELECT id, size FROM product_variants WHERE product_id = ?;", (p_id,)
            ).fetchall()
        }
        for sz in SUPPORTED_SIZES:
            v_id = existing_sizes.get(sz)
            if not v_id:
                barcode = f"{code}-{sz}"
                cursor.execute(
                    "INSERT OR IGNORE INTO product_variants (product_id, size, barcode) VALUES (?, ?, ?);",
                    (p_id, sz, barcode)
                )
                row = cursor.execute(
                    "SELECT id FROM product_variants WHERE product_id = ? AND size = ?;",
                    (p_id, sz)
                ).fetchone()
                v_id = row["id"] if row else None
                changed = True
            if v_id:
                for wh_id in wh_ids:
                    cursor.execute(
                        "INSERT OR IGNORE INTO inventory (variant_id, warehouse_id, quantity) VALUES (?, ?, 0);",
                        (v_id, wh_id)
                    )
    if changed:
        conn.commit()

def ensure_default_accessories(conn):
    """Đảm bảo các mã phụ kiện không size (như Dây Lưng) luôn tồn tại để lên phiếu xuất & báo cáo."""
    cursor = conn.cursor()
    row = cursor.execute("SELECT id FROM products WHERE LOWER(code) = LOWER('Dây Lưng');").fetchone()
    if not row:
        cursor.execute("""
            INSERT INTO products (
                code, name, category, material, color, cost_price, retail_price,
                min_stock_per_size, notes, has_size, track_inventory
            )
            VALUES (
                'Dây Lưng', 'Dây Lưng Da Bò Kingsman', 'Phụ Kiện Da', 'Da bò nguyên tấm',
                'Đen/Nâu', 150000, 360000, 0,
                'Phụ kiện không có size, tạm chưa theo dõi tồn kho - dùng ghi nhận phiếu xuất & báo cáo',
                0, 0
            );
        """)
        p_id = cursor.lastrowid
    else:
        p_id = row["id"]
        cursor.execute("UPDATE products SET has_size = 0, track_inventory = 0, min_stock_per_size = 0 WHERE id = ?;", (p_id,))

    var_row = cursor.execute("SELECT id FROM product_variants WHERE product_id = ? AND size = 0;", (p_id,)).fetchone()
    if not var_row:
        cursor.execute("""
            INSERT INTO product_variants (product_id, size, barcode)
            VALUES (?, 0, 'DAY-LUNG-FS');
        """, (p_id,))
    conn.commit()

def seed_initial_data(conn):
    cursor = conn.cursor()
    # Kiểm tra xem đã có kho hàng chưa
    cursor.execute("SELECT COUNT(*) FROM warehouses;")
    if cursor.fetchone()[0] == 0:
        cursor.execute("""
        INSERT INTO warehouses (code, name, address, phone, is_default) VALUES 
        ('KHO-01', 'Kho 1 - Kho Tổng (Hà Nội)', 'Số 120 Đường Láng, Đống Đa, Hà Nội', '0988.111.222', 1),
        ('KHO-02', 'Kho 2 - Cửa Hàng / Showroom (HCM)', 'Số 45 Lê Văn Sỹ, Quận 3, TP.HCM', '0977.333.444', 0);
        """)
        conn.commit()

    # Kiểm tra xem đã có sản phẩm mẫu chưa
    cursor.execute("SELECT COUNT(*) FROM products;")
    if cursor.fetchone()[0] == 0:
        sample_products = [
            {
                "code": "GD-OXFORD-01",
                "name": "Giày Oxford Da Bò Ý Cổ Điển Cap-toe",
                "category": "Oxford",
                "material": "Da bò Ý trơn (Full Grain)",
                "color": "Đen Sang Trọng",
                "cost_price": 750000,
                "retail_price": 1450000,
                "min_stock": 2,
                "notes": "Dòng giày công sở cao cấp bán chạy nhất."
            },
            {
                "code": "GD-DERBY-02",
                "name": "Giày Derby Da Sáp Ngựa Điên (Crazy Horse)",
                "category": "Derby",
                "material": "Da bò sáp mộc",
                "color": "Nâu Vintage",
                "cost_price": 680000,
                "retail_price": 1290000,
                "min_stock": 2,
                "notes": "Chất da bụi bặm, bền bỉ, phối đồ jean/kaki."
            },
            {
                "code": "GD-LOAFER-03",
                "name": "Giày Penny Loafer Da Hạt Đế Phíp",
                "category": "Loafer",
                "material": "Da bò hạt (Pebble Grain)",
                "color": "Nâu Đậm Cafe",
                "cost_price": 620000,
                "retail_price": 1190000,
                "min_stock": 3,
                "notes": "Dáng xỏ tiện lợi, trẻ trung, lót da cừu êm chân."
            },
            {
                "code": "GD-CHELSEA-04",
                "name": "Chelsea Boot Da Bò Nappa Cổ Lửng",
                "category": "Boot",
                "material": "Da Nappa nhập khẩu",
                "color": "Đen Tuyển",
                "cost_price": 850000,
                "retail_price": 1650000,
                "min_stock": 2,
                "notes": "Chun co giãn 2 bên ôm chân, đế cao su đúc nguyên khối."
            }
        ]

        sizes = SUPPORTED_SIZES
        
        # Tồn kho mẫu phân bổ giữa Kho 1 và Kho 2:
        initial_stock_distribution = {
            "GD-OXFORD-01": {
                38: (3, 1),
                39: (8, 3),
                40: (12, 4),
                41: (10, 5),
                42: (7, 2),
                43: (4, 1),
                44: (2, 0)
            },
            "GD-DERBY-02": {
                38: (2, 1),
                39: (6, 2),
                40: (9, 3),
                41: (1, 1), # Cảnh báo size 41 sắp hết
                42: (5, 2),
                43: (3, 1),
                44: (2, 1)
            },
            "GD-LOAFER-03": {
                38: (4, 2),
                39: (10, 4),
                40: (0, 1), # Kho 1 hết sạch size 40!
                41: (8, 3),
                42: (6, 2),
                43: (3, 1),
                44: (1, 1)
            },
            "GD-CHELSEA-04": {
                38: (3, 1),
                39: (5, 2),
                40: (8, 3),
                41: (7, 3),
                42: (4, 1),
                43: (2, 1),
                44: (1, 0)
            }
        }

        for sp in sample_products:
            cursor.execute("""
            INSERT INTO products (code, name, category, material, color, cost_price, retail_price, min_stock_per_size, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (sp["code"], sp["name"], sp["category"], sp["material"], sp["color"], sp["cost_price"], sp["retail_price"], sp["min_stock"], sp["notes"]))
            product_id = cursor.lastrowid

            dist = initial_stock_distribution.get(sp["code"], {})

            for sz in sizes:
                barcode = f"{sp['code']}-{sz}"
                cursor.execute("""
                INSERT INTO product_variants (product_id, size, barcode)
                VALUES (?, ?, ?)
                """, (product_id, sz, barcode))
                variant_id = cursor.lastrowid

                wh1_qty, wh2_qty = dist.get(sz, (5, 2))
                # Kho 1 (id=1)
                cursor.execute("""
                INSERT INTO inventory (variant_id, warehouse_id, quantity)
                VALUES (?, 1, ?)
                """, (variant_id, wh1_qty))
                # Kho 2 (id=2)
                cursor.execute("""
                INSERT INTO inventory (variant_id, warehouse_id, quantity)
                VALUES (?, 2, ?)
                """, (variant_id, wh2_qty))

        # Tạo 1 giao dịch mẫu lịch sử
        cursor.execute("""
        INSERT INTO transactions (code, type, target_warehouse_id, partner_name, total_quantity, total_amount, notes, created_at)
        VALUES ('PN-INIT-001', 'INBOUND', 1, 'Xưởng Da Giày Phú Xuyên', 120, 85000000, 'Lô hàng đầu vụ Thu Đông nhập về Kho Tổng', datetime('now', '-2 days'))
        """)
        conn.commit()

# --- Query & Business Logic Functions ---

def get_warehouses():
    conn = get_db()
    rows = conn.execute("SELECT * FROM warehouses ORDER BY id ASC;").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_all_products_with_stock(warehouse_id: Optional[int] = None):
    conn = get_db()
    products = conn.execute("SELECT * FROM products ORDER BY id DESC;").fetchall()
    
    result = []
    for p in products:
        p_dict = dict(p)
        # Lấy các biến thể size
        variants = conn.execute("""
            SELECT pv.id as variant_id, pv.size, pv.barcode
            FROM product_variants pv
            WHERE pv.product_id = ?
            ORDER BY pv.size ASC;
        """, (p["id"],)).fetchall()
        
        var_list = []
        total_qty = 0
        wh1_total = 0
        wh2_total = 0
        
        for v in variants:
            v_dict = dict(v)
            # Lấy tồn kho theo kho 1 và kho 2
            inv_rows = conn.execute("""
                SELECT warehouse_id, quantity 
                FROM inventory 
                WHERE variant_id = ?;
            """, (v["variant_id"],)).fetchall()
            
            wh_map = {row["warehouse_id"]: row["quantity"] for row in inv_rows}
            wh1_qty = wh_map.get(1, 0)
            wh2_qty = wh_map.get(2, 0)
            
            wh1_total += wh1_qty
            wh2_total += wh2_qty
            
            v_dict["stock_wh1"] = wh1_qty
            v_dict["stock_wh2"] = wh2_qty
            v_dict["stock_total"] = wh1_qty + wh2_qty
            
            if warehouse_id == 1:
                v_dict["display_quantity"] = wh1_qty
            elif warehouse_id == 2:
                v_dict["display_quantity"] = wh2_qty
            else:
                v_dict["display_quantity"] = wh1_qty + wh2_qty
                
            total_qty += v_dict["display_quantity"]
            var_list.append(v_dict)
            
        p_dict["variants"] = var_list
        p_dict["total_stock"] = total_qty
        p_dict["stock_wh1_total"] = wh1_total
        p_dict["stock_wh2_total"] = wh2_total
        result.append(p_dict)
        
    conn.close()
    return result

def get_product_by_id(product_id: int):
    conn = get_db()
    p = conn.execute("SELECT * FROM products WHERE id = ?;", (product_id,)).fetchone()
    if not p:
        conn.close()
        return None
    p_dict = dict(p)
    variants = conn.execute("""
        SELECT pv.id as variant_id, pv.size, pv.barcode
        FROM product_variants pv
        WHERE pv.product_id = ?
        ORDER BY pv.size ASC;
    """, (product_id,)).fetchall()
    
    var_list = []
    for v in variants:
        v_dict = dict(v)
        inv_rows = conn.execute("SELECT warehouse_id, quantity FROM inventory WHERE variant_id = ?;", (v["variant_id"],)).fetchall()
        wh_map = {row["warehouse_id"]: row["quantity"] for row in inv_rows}
        v_dict["stock_wh1"] = wh_map.get(1, 0)
        v_dict["stock_wh2"] = wh_map.get(2, 0)
        v_dict["stock_total"] = v_dict["stock_wh1"] + v_dict["stock_wh2"]
        var_list.append(v_dict)
    p_dict["variants"] = var_list
    conn.close()
    return p_dict

def lookup_barcode(code_str: str):
    """Tìm kiếm sản phẩm theo Barcode hoặc SKU hoặc mã sản phẩm"""
    conn = get_db()
    code_clean = code_str.strip()
    
    # 1. Thử tìm theo Barcode chính xác của biến thể (VD: GD-OXFORD-01-40)
    variant = conn.execute("""
        SELECT pv.*, p.code as product_code, p.name as product_name, p.category, p.color, p.material, p.retail_price, p.cost_price
        FROM product_variants pv
        JOIN products p ON p.id = pv.product_id
        WHERE pv.barcode = ? OR pv.barcode LIKE ?;
    """, (code_clean, f"%{code_clean}%")).fetchone()
    
    if variant:
        v_dict = dict(variant)
        inv_rows = conn.execute("SELECT warehouse_id, quantity FROM inventory WHERE variant_id = ?;", (v_dict["id"],)).fetchall()
        wh_map = {row["warehouse_id"]: row["quantity"] for row in inv_rows}
        v_dict["stock_wh1"] = wh_map.get(1, 0)
        v_dict["stock_wh2"] = wh_map.get(2, 0)
        v_dict["stock_total"] = v_dict["stock_wh1"] + v_dict["stock_wh2"]
        conn.close()
        return {"found_type": "variant", "data": v_dict}
        
    # 2. Thử tìm theo mã mẫu giày (VD: GD-OXFORD-01)
    product = conn.execute("""
        SELECT * FROM products WHERE code = ? OR code LIKE ? OR name LIKE ?;
    """, (code_clean, f"%{code_clean}%", f"%{code_clean}%")).fetchone()
    
    if product:
        p_id = product["id"]
        conn.close()
        return {"found_type": "product", "data": get_product_by_id(p_id)}
        
    conn.close()
    return None

def create_product(data: Dict[str, Any]):
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute("""
    INSERT INTO products (code, name, category, material, color, cost_price, retail_price, min_stock_per_size, notes)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        data["code"].strip().upper(),
        data["name"].strip(),
        data.get("category", "Oxford"),
        data.get("material", "Da bò"),
        data.get("color", "Đen"),
        float(data.get("cost_price", 0)),
        float(data.get("retail_price", 0)),
        int(data.get("min_stock_per_size", 2)),
        data.get("notes", "")
    ))
    product_id = cursor.lastrowid
    
    sizes = data.get("sizes", SUPPORTED_SIZES)
    initial_stock_wh1 = data.get("initial_stock_wh1", {}) # {38: 5, 39: 10...}
    initial_stock_wh2 = data.get("initial_stock_wh2", {})
    
    for sz in sizes:
        barcode = f"{data['code'].strip().upper()}-{sz}"
        cursor.execute("INSERT INTO product_variants (product_id, size, barcode) VALUES (?, ?, ?);", (product_id, sz, barcode))
        variant_id = cursor.lastrowid
        
        qty_wh1 = int(initial_stock_wh1.get(str(sz), initial_stock_wh1.get(sz, 0)))
        qty_wh2 = int(initial_stock_wh2.get(str(sz), initial_stock_wh2.get(sz, 0)))
        
        cursor.execute("INSERT INTO inventory (variant_id, warehouse_id, quantity) VALUES (?, 1, ?);", (variant_id, qty_wh1))
        cursor.execute("INSERT INTO inventory (variant_id, warehouse_id, quantity) VALUES (?, 2, ?);", (variant_id, qty_wh2))
        
    conn.commit()
    conn.close()
    return get_product_by_id(product_id)

def execute_stock_transaction(tx_data: Dict[str, Any]):
    """
    Xử lý giao dịch:
    - INBOUND: Nhập hàng vào kho target_warehouse_id
    - OUTBOUND: Xuất bán từ kho source_warehouse_id
    - TRANSFER: Chuyển hàng từ source_warehouse_id sang target_warehouse_id
    - AUDIT: Cân đối kiểm kê cho kho target_warehouse_id
    """
    conn = get_db()
    cursor = conn.cursor()

    def get_inventory_quantity(variant_id: int, warehouse_id: int) -> int:
        row = cursor.execute(
            """
            SELECT quantity
            FROM inventory
            WHERE variant_id = ? AND warehouse_id = ?;
            """,
            (variant_id, warehouse_id),
        ).fetchone()
        return int(row["quantity"]) if row else 0

    try:
        tx_type = tx_data["type"].upper()
        source_wh = tx_data.get("source_warehouse_id")
        target_wh = tx_data.get("target_warehouse_id")
        partner_name = tx_data.get("partner_name", "")
        customer_phone = tx_data.get("customer_phone")
        customer_address = tx_data.get("customer_address")
        platform = tx_data.get("platform", "Khác")
        purchase_count = int(tx_data.get("purchase_count", 1))
        status = tx_data.get("status", "COMPLETED")
        notes = tx_data.get("notes", "")
        items = tx_data.get("items", []) # [{variant_id, size, quantity, unit_price, actual_quantity}]

        # Tạo mã giao dịch tự động (chống trùng mã nếu tạo 2 phiếu trong cùng 1 giây)
        now_str = datetime.now().strftime("%Y%m%d-%H%M%S")
        prefix_map = {"INBOUND": "PN", "OUTBOUND": "PX", "TRANSFER": "PC", "AUDIT": "PK"}
        prefix = prefix_map.get(tx_type, "TX")
        tx_code = f"{prefix}-{now_str}"
        suffix = 1
        while cursor.execute("SELECT 1 FROM transactions WHERE code = ?;", (tx_code,)).fetchone():
            suffix += 1
            tx_code = f"{prefix}-{now_str}-{suffix}"

        total_qty = 0
        total_amt = 0

        cursor.execute("""
        INSERT INTO transactions (
            code, type, source_warehouse_id, target_warehouse_id, partner_name,
            customer_phone, customer_address, platform, purchase_count, status,
            total_quantity, total_amount, notes
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?);
        """, (
            tx_code, tx_type, source_wh, target_wh, partner_name,
            customer_phone, customer_address, platform, purchase_count, status,
            notes
        ))
        tx_id = cursor.lastrowid

        for item in items:
            variant_id = item["variant_id"]
            size = int(item["size"])
            qty = int(item["quantity"])
            price = 0.0 if tx_type == "TRANSFER" else float(item.get("unit_price", 0))
            system_qty = item.get("system_quantity")
            actual_qty = item.get("actual_quantity")

            v_meta = cursor.execute("""
                SELECT p.code, COALESCE(p.has_size, 1) as has_size, COALESCE(p.track_inventory, 1) as track_inventory
                FROM product_variants pv
                JOIN products p ON p.id = pv.product_id
                WHERE pv.id = ?;
            """, (variant_id,)).fetchone()
            if not v_meta:
                raise ValueError(f"Không tìm thấy biến thể sản phẩm (variant_id={variant_id}).")

            has_size = int(v_meta["has_size"])
            track_inventory = int(v_meta["track_inventory"])

            if has_size == 1:
                if size not in SUPPORTED_SIZES:
                    raise ValueError(f"Size {size} khong nam trong dai size duoc ho tro.")
            else:
                size = 0

            if tx_type in {"INBOUND", "OUTBOUND", "TRANSFER"} and qty <= 0:
                raise ValueError(f"So luong giao dich phai lon hon 0.")

            if tx_type == "AUDIT":
                if actual_qty is None:
                    raise ValueError(f"Thieu so luong thuc te cho size {size}.")
                actual_qty = int(actual_qty)
                if actual_qty < 0:
                    raise ValueError(f"So luong kiem ke thuc te cua size {size} khong duoc am.")

            if track_inventory == 1 and tx_type in {"OUTBOUND", "TRANSFER"}:
                available_qty = get_inventory_quantity(variant_id, source_wh)
                if qty > available_qty:
                    raise ValueError(
                        f"Size {size} tai kho {source_wh} chi con {available_qty} doi, khong the xuat/chuyen {qty} doi."
                    )

            total_qty += abs(qty)
            if tx_type != "TRANSFER":
                total_amt += abs(qty) * price

            # Ghi chi tiết item
            cursor.execute("""
            INSERT INTO transaction_items (transaction_id, variant_id, size, quantity, unit_price, system_quantity, actual_quantity)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """, (tx_id, variant_id, size, qty, price, system_qty, actual_qty))

            # Cập nhật tồn kho theo loại giao dịch (chỉ với sản phẩm có quản lý kho)
            if track_inventory == 1:
                if tx_type == "INBOUND":
                    # Cộng tồn tại target_wh
                    cursor.execute("""
                    INSERT INTO inventory (variant_id, warehouse_id, quantity)
                    VALUES (?, ?, ?)
                    ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET 
                    quantity = quantity + excluded.quantity,
                    updated_at = CURRENT_TIMESTAMP;
                    """, (variant_id, target_wh, qty))

                elif tx_type == "OUTBOUND":
                    # Trừ tồn tại source_wh
                    cursor.execute("""
                    UPDATE inventory 
                    SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                    """, (qty, variant_id, source_wh))

                elif tx_type == "TRANSFER":
                    # Trừ tại source_wh, cộng tại target_wh
                    cursor.execute("""
                    UPDATE inventory 
                    SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                    """, (qty, variant_id, source_wh))

                    cursor.execute("""
                    INSERT INTO inventory (variant_id, warehouse_id, quantity)
                    VALUES (?, ?, ?)
                    ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET 
                    quantity = quantity + excluded.quantity,
                    updated_at = CURRENT_TIMESTAMP;
                    """, (variant_id, target_wh, qty))

                elif tx_type == "AUDIT":
                    # Đặt lại số tồn chính xác bằng actual_quantity
                    cursor.execute("""
                    INSERT INTO inventory (variant_id, warehouse_id, quantity)
                    VALUES (?, ?, ?)
                    ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET 
                    quantity = excluded.quantity,
                    updated_at = CURRENT_TIMESTAMP;
                    """, (variant_id, target_wh, actual_qty))

        # Cập nhật lại tổng số lượng và tiền trên phiếu
        if tx_type == "TRANSFER":
            total_amt = 0
        cursor.execute("UPDATE transactions SET total_quantity = ?, total_amount = ? WHERE id = ?;", (total_qty, total_amt, tx_id))
        conn.commit()
        return {"success": True, "transaction_id": tx_id, "code": tx_code, "total_quantity": total_qty}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def get_customer_purchase_count(phone: Optional[str] = None, name: Optional[str] = None) -> int:
    """Đếm số lần khách đã mua hàng thành công trước đây (chỉ tính OUTBOUND và status != 'CANCELLED')."""
    conn = get_db()
    try:
        count = 0
        if phone:
            clean_phone = "".join(c for c in str(phone) if c.isdigit())
            if clean_phone:
                row = conn.execute("""
                    SELECT COUNT(*) as cnt FROM transactions 
                    WHERE type = 'OUTBOUND' AND status != 'CANCELLED' 
                    AND (customer_phone = ? OR notes LIKE ?);
                """, (clean_phone, f"%{clean_phone}%")).fetchone()
                count = row["cnt"] if row else 0
        elif name:
            clean_name = name.strip()
            if clean_name and len(clean_name) >= 3:
                row = conn.execute("""
                    SELECT COUNT(*) as cnt FROM transactions 
                    WHERE type = 'OUTBOUND' AND status != 'CANCELLED' 
                    AND partner_name LIKE ?;
                """, (f"%{clean_name}%",)).fetchone()
                count = row["cnt"] if row else 0
        return count + 1
    finally:
        conn.close()

def cancel_transaction(tx_id: int) -> Dict[str, Any]:
    """
    Hủy phiếu giao dịch và tự động hoàn trả tồn kho:
    - OUTBOUND: Cộng lại vào source_warehouse_id
    - INBOUND: Trừ lại ở target_warehouse_id
    - TRANSFER: Cộng lại ở source_warehouse_id, trừ ở target_warehouse_id
    - Đổi status = 'CANCELLED'
    """
    conn = get_db()
    cursor = conn.cursor()
    try:
        tx = cursor.execute("SELECT * FROM transactions WHERE id = ?;", (tx_id,)).fetchone()
        if not tx:
            raise ValueError("Không tìm thấy phiếu giao dịch cần hủy.")
        
        tx_dict = dict(tx)
        if tx_dict.get("status") == "CANCELLED":
            raise ValueError("Phiếu giao dịch này đã bị hủy trước đó.")

        tx_type = tx_dict["type"].upper()
        source_wh = tx_dict.get("source_warehouse_id")
        target_wh = tx_dict.get("target_warehouse_id")

        items = cursor.execute("""
            SELECT ti.*, COALESCE(p.track_inventory, 1) as track_inventory
            FROM transaction_items ti
            JOIN product_variants pv ON pv.id = ti.variant_id
            JOIN products p ON p.id = pv.product_id
            WHERE ti.transaction_id = ?;
        """, (tx_id,)).fetchall()

        for it in items:
            if int(it["track_inventory"]) == 0:
                continue
            v_id = it["variant_id"]
            qty = it["quantity"]

            if tx_type == "OUTBOUND":
                # Trả lại kho xuất
                cursor.execute("""
                    UPDATE inventory 
                    SET quantity = quantity + ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                """, (qty, v_id, source_wh))

            elif tx_type == "INBOUND":
                # Trừ lại ở kho nhận
                cursor.execute("""
                    UPDATE inventory 
                    SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                """, (qty, v_id, target_wh))

            elif tx_type == "TRANSFER":
                # Hoàn trả kho xuất, trừ kho nhận
                cursor.execute("""
                    UPDATE inventory 
                    SET quantity = quantity + ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                """, (qty, v_id, source_wh))
                cursor.execute("""
                    UPDATE inventory 
                    SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                """, (qty, v_id, target_wh))

        cursor.execute("UPDATE transactions SET status = 'CANCELLED' WHERE id = ?;", (tx_id,))
        conn.commit()
        return {
            "success": True,
            "message": f"Đã hủy phiếu {tx_dict['code']} thành công và hoàn trả số lượng giày vào kho.",
            "transaction_id": tx_id,
            "code": tx_dict["code"]
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def restore_transaction(tx_id: int) -> Dict[str, Any]:
    """
    Khôi phục phiếu giao dịch đã bị hủy nhầm và tự động cập nhật lại tồn kho:
    - OUTBOUND: Kiểm tra tồn kho và trừ lại ở source_warehouse_id
    - INBOUND: Cộng lại vào target_warehouse_id
    - TRANSFER: Trừ lại ở source_warehouse_id, cộng lại ở target_warehouse_id
    - Bỏ qua các mặt hàng không quản lý tồn kho (track_inventory = 0, VD: Dây Lưng)
    - Đổi status = 'COMPLETED'
    """
    conn = get_db()
    cursor = conn.cursor()
    try:
        tx = cursor.execute("SELECT * FROM transactions WHERE id = ?;", (tx_id,)).fetchone()
        if not tx:
            raise ValueError("Không tìm thấy phiếu giao dịch cần khôi phục.")

        tx_dict = dict(tx)
        if tx_dict.get("status") != "CANCELLED":
            raise ValueError("Phiếu giao dịch này không ở trạng thái đã hủy.")

        tx_type = tx_dict["type"].upper()
        source_wh = tx_dict.get("source_warehouse_id")
        target_wh = tx_dict.get("target_warehouse_id")

        items = cursor.execute("""
            SELECT ti.*, p.code as product_code, COALESCE(p.track_inventory, 1) as track_inventory
            FROM transaction_items ti
            JOIN product_variants pv ON pv.id = ti.variant_id
            JOIN products p ON p.id = pv.product_id
            WHERE ti.transaction_id = ?;
        """, (tx_id,)).fetchall()

        for it in items:
            if int(it["track_inventory"]) == 0:
                continue
            v_id = it["variant_id"]
            qty = int(it["quantity"])
            p_code = it["product_code"]
            sz = it["size"]

            if tx_type == "OUTBOUND":
                row = cursor.execute(
                    "SELECT quantity FROM inventory WHERE variant_id = ? AND warehouse_id = ?;",
                    (v_id, source_wh)
                ).fetchone()
                avail = int(row["quantity"]) if row else 0
                if qty > avail:
                    raise ValueError(
                        f"Không thể khôi phục phiếu {tx_dict['code']}: Kho xuất hiện chỉ còn {avail} đôi {p_code} size {sz}, không đủ trừ lại {qty} đôi."
                    )
                cursor.execute("""
                    UPDATE inventory
                    SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                """, (qty, v_id, source_wh))

            elif tx_type == "INBOUND":
                cursor.execute("""
                    INSERT INTO inventory (variant_id, warehouse_id, quantity)
                    VALUES (?, ?, ?)
                    ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET
                        quantity = quantity + excluded.quantity,
                        updated_at = CURRENT_TIMESTAMP;
                """, (v_id, target_wh, qty))

            elif tx_type == "TRANSFER":
                row = cursor.execute(
                    "SELECT quantity FROM inventory WHERE variant_id = ? AND warehouse_id = ?;",
                    (v_id, source_wh)
                ).fetchone()
                avail = int(row["quantity"]) if row else 0
                if qty > avail:
                    raise ValueError(
                        f"Không thể khôi phục phiếu {tx_dict['code']}: Kho gửi hiện chỉ còn {avail} đôi {p_code} size {sz}, không đủ chuyển {qty} đôi."
                    )
                cursor.execute("""
                    UPDATE inventory
                    SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP
                    WHERE variant_id = ? AND warehouse_id = ?;
                """, (qty, v_id, source_wh))
                cursor.execute("""
                    INSERT INTO inventory (variant_id, warehouse_id, quantity)
                    VALUES (?, ?, ?)
                    ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET
                        quantity = quantity + excluded.quantity,
                        updated_at = CURRENT_TIMESTAMP;
                """, (v_id, target_wh, qty))

        cursor.execute("UPDATE transactions SET status = 'COMPLETED' WHERE id = ?;", (tx_id,))
        conn.commit()
        return {
            "success": True,
            "message": f"Đã khôi phục phiếu {tx_dict['code']} thành công và cập nhật lại tồn kho!",
            "transaction_id": tx_id,
            "code": tx_dict["code"]
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def get_dashboard_stats():
    conn = get_db()
    
    # 1. Tổng tồn toàn hệ thống
    total_pairs = conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM inventory;").fetchone()[0]
    
    # 2. Tồn theo từng kho
    wh1_pairs = conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM inventory WHERE warehouse_id = 1;").fetchone()[0]
    wh2_pairs = conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM inventory WHERE warehouse_id = 2;").fetchone()[0]
    
    # 3. Giá trị kho theo giá vốn & giá bán lẻ
    val_rows = conn.execute("""
        SELECT 
            SUM(i.quantity * p.cost_price) as total_cost_value,
            SUM(i.quantity * p.retail_price) as total_retail_value
        FROM inventory i
        JOIN product_variants pv ON pv.id = i.variant_id
        JOIN products p ON p.id = pv.product_id;
    """).fetchone()
    
    total_cost_val = val_rows["total_cost_value"] or 0
    total_retail_val = val_rows["total_retail_value"] or 0
    
    # 4. Cảnh báo ĐỨT GÃY SIZE VÀNG (Size 39, 40, 41, 42) & Hết hàng
    # Điều kiện: size thuộc (39, 40, 41, 42) và số tồn <= ngưỡng cảnh báo min_stock_per_size (hoặc <= 2)
    low_stock_rows = conn.execute("""
        SELECT 
            p.id as product_id,
            p.code as product_code,
            p.name as product_name,
            pv.size,
            pv.barcode,
            w.id as warehouse_id,
            w.name as warehouse_name,
            i.quantity,
            p.min_stock_per_size
        FROM inventory i
        JOIN product_variants pv ON pv.id = i.variant_id
        JOIN products p ON p.id = pv.product_id
        JOIN warehouses w ON w.id = i.warehouse_id
        WHERE i.quantity <= p.min_stock_per_size
          AND COALESCE(p.track_inventory, 1) = 1
          AND pv.size > 0
        ORDER BY i.quantity ASC, pv.size ASC;
    """).fetchall()
    
    golden_size_alerts = []
    other_alerts = []
    
    for r in low_stock_rows:
        item = dict(r)
        if item["size"] in [39, 40, 41, 42]:
            golden_size_alerts.append(item)
        else:
            other_alerts.append(item)
            
    # 5. Lịch sử 6 giao dịch gần nhất
    recent_txs = conn.execute("""
        SELECT 
            t.*,
            sw.name as source_warehouse_name,
            tw.name as target_warehouse_name
        FROM transactions t
        LEFT JOIN warehouses sw ON sw.id = t.source_warehouse_id
        LEFT JOIN warehouses tw ON tw.id = t.target_warehouse_id
        ORDER BY t.created_at DESC
        LIMIT 6;
    """).fetchall()
    
    conn.close()
    
    return {
        "total_pairs": total_pairs,
        "wh1_pairs": wh1_pairs,
        "wh2_pairs": wh2_pairs,
        "total_cost_value": total_cost_val,
        "total_retail_value": total_retail_val,
        "golden_size_alerts": golden_size_alerts,
        "other_alerts": other_alerts,
        "recent_transactions": [dict(t) for t in recent_txs]
    }

def get_transactions_list(limit: int = 50, tx_type: Optional[str] = None):
    conn = get_db()
    query = """
        SELECT 
            t.*,
            sw.name as source_warehouse_name,
            tw.name as target_warehouse_name
        FROM transactions t
        LEFT JOIN warehouses sw ON sw.id = t.source_warehouse_id
        LEFT JOIN warehouses tw ON tw.id = t.target_warehouse_id
    """
    params = []
    if tx_type:
        query += " WHERE t.type = ?"
        params.append(tx_type)
    query += " ORDER BY t.created_at DESC LIMIT ?;"
    params.append(limit)
    
    txs = conn.execute(query, params).fetchall()
    result = []
    for tx in txs:
        t_dict = dict(tx)
        items = conn.execute("""
            SELECT 
                ti.*,
                p.id as product_id,
                p.code as product_code,
                p.name as product_name,
                COALESCE(p.has_size, 1) as has_size,
                COALESCE(p.track_inventory, 1) as track_inventory
            FROM transaction_items ti
            JOIN product_variants pv ON pv.id = ti.variant_id
            JOIN products p ON p.id = pv.product_id
            WHERE ti.transaction_id = ?;
        """, (tx["id"],)).fetchall()
        t_dict["items"] = [dict(it) for it in items]
        result.append(t_dict)
    conn.close()
    return result

def update_transaction(tx_id: int, update_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Chỉnh sửa thủ công phiếu giao dịch trong Sổ Lịch Sử Giao Dịch:
    - Cập nhật thông tin chung (khách hàng, SĐT, địa chỉ, nền tảng, thời gian, kho, ghi chú)
    - Cập nhật danh sách mặt hàng (mã sản phẩm, size, số lượng, đơn giá)
    - Tự động tính lại chênh lệch tồn kho nguyên tử (chỉ cho sản phẩm có track_inventory = 1 và phiếu chưa bị hủy).
    """
    conn = get_db()
    cursor = conn.cursor()

    def get_inv(v_id: int, wh_id: int) -> int:
        r = cursor.execute(
            "SELECT quantity FROM inventory WHERE variant_id = ? AND warehouse_id = ?;",
            (v_id, wh_id)
        ).fetchone()
        return int(r["quantity"]) if r else 0

    def add_inv(v_id: int, wh_id: int, delta: int):
        cursor.execute("""
            INSERT INTO inventory (variant_id, warehouse_id, quantity)
            VALUES (?, ?, ?)
            ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET
                quantity = quantity + excluded.quantity,
                updated_at = CURRENT_TIMESTAMP;
        """, (v_id, wh_id, delta))

    try:
        tx = cursor.execute("SELECT * FROM transactions WHERE id = ?;", (tx_id,)).fetchone()
        if not tx:
            raise ValueError("Không tìm thấy phiếu giao dịch cần chỉnh sửa.")

        tx_dict = dict(tx)
        tx_type = tx_dict["type"].upper()
        is_cancelled = tx_dict.get("status") == "CANCELLED"

        old_source_wh = tx_dict.get("source_warehouse_id")
        old_target_wh = tx_dict.get("target_warehouse_id")

        new_partner = update_data.get("partner_name", tx_dict.get("partner_name"))
        new_phone = update_data.get("customer_phone", tx_dict.get("customer_phone"))
        new_address = update_data.get("customer_address", tx_dict.get("customer_address"))
        new_platform = update_data.get("platform", tx_dict.get("platform") or "Khác")
        new_notes = update_data.get("notes", tx_dict.get("notes"))
        new_created_at = update_data.get("created_at", tx_dict.get("created_at"))
        new_source_wh = update_data.get("source_warehouse_id", old_source_wh)
        new_target_wh = update_data.get("target_warehouse_id", old_target_wh)

        if tx_type == "TRANSFER" and new_source_wh == new_target_wh:
            raise ValueError("Kho gửi và kho nhận không được trùng nhau.")

        old_items = cursor.execute("""
            SELECT ti.*, COALESCE(p.track_inventory, 1) as track_inventory
            FROM transaction_items ti
            JOIN product_variants pv ON pv.id = ti.variant_id
            JOIN products p ON p.id = pv.product_id
            WHERE ti.transaction_id = ?;
        """, (tx_id,)).fetchall()

        new_items = update_data.get("items")
        has_items_update = new_items is not None
        wh_changed = (new_source_wh != old_source_wh) or (new_target_wh != old_target_wh)

        # Nếu phiếu còn hiệu lực và có sửa mặt hàng hoặc đổi kho -> đồng bộ lại tồn kho
        if not is_cancelled and tx_type in ("OUTBOUND", "INBOUND", "TRANSFER") and (has_items_update or wh_changed):
            # Bước 1: Hoàn ngược tác động kho của các dòng cũ
            for oit in old_items:
                if int(oit["track_inventory"]) == 0:
                    continue
                ov_id = oit["variant_id"]
                oqty = int(oit["quantity"])
                if tx_type == "OUTBOUND" and old_source_wh:
                    add_inv(ov_id, old_source_wh, oqty)
                elif tx_type == "INBOUND" and old_target_wh:
                    add_inv(ov_id, old_target_wh, -oqty)
                elif tx_type == "TRANSFER":
                    if old_source_wh:
                        add_inv(ov_id, old_source_wh, oqty)
                    if old_target_wh:
                        add_inv(ov_id, old_target_wh, -oqty)

            # Xác định danh sách dòng mới để áp dụng
            items_to_apply = new_items if has_items_update else [
                {
                    "variant_id": oit["variant_id"],
                    "size": oit["size"],
                    "quantity": oit["quantity"],
                    "unit_price": oit["unit_price"]
                } for oit in old_items
            ]

            if not items_to_apply:
                raise ValueError("Phiếu giao dịch phải có ít nhất 1 mặt hàng.")

            # Xóa chi tiết cũ và ghi chi tiết mới
            if has_items_update:
                cursor.execute("DELETE FROM transaction_items WHERE transaction_id = ?;", (tx_id,))

            total_qty = 0
            total_amt = 0.0

            for it in items_to_apply:
                v_id = int(it["variant_id"])
                qty = int(it["quantity"])
                size = int(it.get("size", 0))
                price = 0.0 if tx_type == "TRANSFER" else float(it.get("unit_price", 0))

                if qty <= 0:
                    raise ValueError("Số lượng từng mặt hàng phải lớn hơn 0.")

                v_meta = cursor.execute("""
                    SELECT p.code, COALESCE(p.has_size, 1) as has_size, COALESCE(p.track_inventory, 1) as track_inventory
                    FROM product_variants pv
                    JOIN products p ON p.id = pv.product_id
                    WHERE pv.id = ?;
                """, (v_id,)).fetchone()
                if not v_meta:
                    raise ValueError(f"Không tìm thấy sản phẩm (variant_id={v_id}).")

                has_size = int(v_meta["has_size"])
                track_inv = int(v_meta["track_inventory"])
                p_code = v_meta["code"]

                if has_size == 1:
                    if size not in SUPPORTED_SIZES:
                        raise ValueError(f"Size {size} của mẫu {p_code} không hợp lệ.")
                else:
                    size = 0

                # Bước 2: Áp dụng tồn kho mới (chỉ cho mặt hàng có quản lý tồn kho)
                if track_inv == 1:
                    if tx_type == "OUTBOUND":
                        avail = get_inv(v_id, new_source_wh)
                        if qty > avail:
                            raise ValueError(f"Kho xuất hiện chỉ còn {avail} đôi {p_code} size {size}, không đủ xuất {qty} đôi.")
                        add_inv(v_id, new_source_wh, -qty)
                    elif tx_type == "INBOUND":
                        add_inv(v_id, new_target_wh, qty)
                    elif tx_type == "TRANSFER":
                        avail = get_inv(v_id, new_source_wh)
                        if qty > avail:
                            raise ValueError(f"Kho gửi hiện chỉ còn {avail} đôi {p_code} size {size}, không đủ chuyển {qty} đôi.")
                        add_inv(v_id, new_source_wh, -qty)
                        add_inv(v_id, new_target_wh, qty)

                total_qty += qty
                if tx_type != "TRANSFER":
                    total_amt += qty * price

                if has_items_update:
                    cursor.execute("""
                        INSERT INTO transaction_items (transaction_id, variant_id, size, quantity, unit_price)
                        VALUES (?, ?, ?, ?, ?);
                    """, (tx_id, v_id, size, qty, price))

            cursor.execute("""
                UPDATE transactions
                SET partner_name = ?, customer_phone = ?, customer_address = ?, platform = ?,
                    source_warehouse_id = ?, target_warehouse_id = ?, notes = ?, created_at = ?,
                    total_quantity = ?, total_amount = ?
                WHERE id = ?;
            """, (
                new_partner, new_phone, new_address, new_platform,
                new_source_wh, new_target_wh, new_notes, new_created_at,
                total_qty, total_amt, tx_id
            ))
        else:
            # Nếu chỉ sửa thông tin chung (hoặc phiếu AUDIT / CANCELLED)
            if has_items_update and is_cancelled:
                # Cho phép sửa metadata nhưng giữ nguyên tồn kho đã hoàn
                cursor.execute("DELETE FROM transaction_items WHERE transaction_id = ?;", (tx_id,))
                total_qty = 0
                total_amt = 0.0
                for it in new_items:
                    v_id = int(it["variant_id"])
                    qty = int(it["quantity"])
                    size = int(it.get("size", 0))
                    price = 0.0 if tx_type == "TRANSFER" else float(it.get("unit_price", 0))
                    total_qty += qty
                    total_amt += qty * price
                    cursor.execute("""
                        INSERT INTO transaction_items (transaction_id, variant_id, size, quantity, unit_price)
                        VALUES (?, ?, ?, ?, ?);
                    """, (tx_id, v_id, size, qty, price))
                cursor.execute("""
                    UPDATE transactions
                    SET partner_name = ?, customer_phone = ?, customer_address = ?, platform = ?,
                        notes = ?, created_at = ?, total_quantity = ?, total_amount = ?
                    WHERE id = ?;
                """, (
                    new_partner, new_phone, new_address, new_platform,
                    new_notes, new_created_at, total_qty, total_amt, tx_id
                ))
            else:
                cursor.execute("""
                    UPDATE transactions
                    SET partner_name = ?, customer_phone = ?, customer_address = ?, platform = ?,
                        notes = ?, created_at = ?
                    WHERE id = ?;
                """, (
                    new_partner, new_phone, new_address, new_platform,
                    new_notes, new_created_at, tx_id
                ))

        conn.commit()
        return {
            "success": True,
            "transaction_id": tx_id,
            "code": tx_dict["code"],
            "message": f"Đã cập nhật phiếu {tx_dict['code']} thành công!"
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def find_customer_order(search_term: str, product_code: Optional[str] = None, size: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """
    Tìm đơn hàng xuất bán gần nhất của khách theo SĐT, Tên khách hoặc Mã phiếu.
    Có thể lọc theo mã sản phẩm hoặc size nếu khách có nhiều đơn.
    """
    conn = get_db()
    search_clean = search_term.strip()
    digits = "".join(c for c in search_clean if c.isdigit())
    
    query = """
        SELECT 
            t.id as transaction_id, t.code as transaction_code, t.partner_name,
            t.customer_phone, t.customer_address, t.platform, t.notes, t.source_warehouse_id,
            t.status, t.created_at,
            ti.id as item_id, ti.variant_id, ti.size, ti.quantity, ti.unit_price,
            p.id as product_id, p.code as product_code, p.name as product_name,
            w.name as warehouse_name
        FROM transactions t
        JOIN transaction_items ti ON ti.transaction_id = t.id
        JOIN product_variants pv ON pv.id = ti.variant_id
        JOIN products p ON p.id = pv.product_id
        JOIN warehouses w ON w.id = t.source_warehouse_id
        WHERE t.type = 'OUTBOUND' AND COALESCE(p.has_size, 1) = 1
    """
    params = []
    
    if len(digits) >= 9:
        query += " AND (t.customer_phone LIKE ? OR t.notes LIKE ?)"
        params.extend([f"%{digits}%", f"%{digits}%"])
    else:
        query += " AND (t.partner_name LIKE ? OR t.notes LIKE ? OR t.code = ?)"
        params.extend([f"%{search_clean}%", f"%{search_clean}%", search_clean.upper()])
        
    if product_code:
        query += " AND UPPER(p.code) = ?"
        params.append(product_code.upper())
    if size:
        query += " AND ti.size = ?"
        params.append(size)
        
    query += " ORDER BY CASE WHEN t.status != 'CANCELLED' THEN 0 ELSE 1 END, t.created_at DESC, t.id DESC LIMIT 1;"
    
    row = conn.execute(query, params).fetchone()
    conn.close()
    return dict(row) if row else None

def execute_exchange_transaction(
    transaction_id: int,
    item_id: int,
    old_variant_id: int,
    old_warehouse_id: int,
    new_product_id: int,
    new_size: int,
    new_warehouse_id: int,
    new_unit_price: Optional[float] = None,
    exchange_note: Optional[str] = ""
) -> Dict[str, Any]:
    """
    Thực hiện nghiệp vụ Khách Đổi Size / Đổi Mẫu:
    1. Hoàn trả lại đôi cũ vào kho xuất cũ (old_warehouse_id)
    2. Xuất đôi mới từ kho mới (new_warehouse_id)
    3. Cập nhật trực tiếp trên phiếu xuất: đổi sang mã/size mới và kho mới
    4. Cập nhật notes trên phiếu
    """
    conn = get_db()
    cursor = conn.cursor()
    try:
        # 1. Tìm biến thể mới của new_product_id và new_size
        new_var = cursor.execute("""
            SELECT pv.id as variant_id, p.code as product_code, p.name as product_name,
                   p.retail_price, COALESCE(i.quantity, 0) as stock_qty
            FROM product_variants pv
            JOIN products p ON p.id = pv.product_id
            LEFT JOIN inventory i ON i.variant_id = pv.id AND i.warehouse_id = ?
            WHERE pv.product_id = ? AND pv.size = ?;
        """, (new_warehouse_id, new_product_id, new_size)).fetchone()

        if not new_var:
            raise ValueError(f"Không tìm thấy biến thể size {new_size} của mẫu giày.")

        new_variant_id = new_var["variant_id"]
        new_stock = new_var["stock_qty"]
        new_code = new_var["product_code"]

        wh_names = {1: "Kho Tổng (Ở Nhà)", 2: "Cửa Hàng (Showroom)"}
        new_wh_name = wh_names.get(new_warehouse_id, f"Kho {new_warehouse_id}")
        old_wh_name = wh_names.get(old_warehouse_id, f"Kho {old_warehouse_id}")

        # Kiểm tra tồn kho của đôi mới
        if new_stock < 1:
            raise ValueError(f"{new_wh_name} hiện không còn mã {new_code} size {new_size} (Tồn: 0 đôi), không thể xuất đổi cho khách.")

        # Lấy thông tin đôi cũ
        old_item = cursor.execute("""
            SELECT ti.*, p.code as old_code, pv.size as old_size
            FROM transaction_items ti
            JOIN product_variants pv ON pv.id = ti.variant_id
            JOIN products p ON p.id = pv.product_id
            WHERE ti.id = ?;
        """, (item_id,)).fetchone()
        old_code = old_item["old_code"] if old_item else "Cũ"
        old_size = old_item["old_size"] if old_item else "?"

        # 2. Hoàn trả đôi cũ vào KHO MỚI (quy tắc người dùng: Hoàn kho mới ➔ Trừ kho mới)
        cursor.execute("""
            INSERT INTO inventory (variant_id, warehouse_id, quantity)
            VALUES (?, ?, 1)
            ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET 
                quantity = quantity + 1,
                updated_at = CURRENT_TIMESTAMP;
        """, (old_variant_id, new_warehouse_id))

        # 3. Xuất đôi mới tại kho mới (trừ tồn kho)
        cursor.execute("""
            UPDATE inventory 
            SET quantity = quantity - 1, updated_at = CURRENT_TIMESTAMP
            WHERE variant_id = ? AND warehouse_id = ?;
        """, (new_variant_id, new_warehouse_id))

        # Đơn giá đôi mới
        final_unit_price = new_unit_price if new_unit_price is not None else (new_var["retail_price"] or old_item["unit_price"])

        # 4. Cập nhật transaction_items trên phiếu xuất cũ
        cursor.execute("""
            UPDATE transaction_items 
            SET variant_id = ?, size = ?, unit_price = ?
            WHERE id = ?;
        """, (new_variant_id, new_size, final_unit_price, item_id))

        # 5. Cập nhật phiếu xuất: kho xuất mới và ghi chú đổi
        tx = cursor.execute("SELECT * FROM transactions WHERE id = ?;", (transaction_id,)).fetchone()
        current_notes = tx["notes"] or ""
        log_change = f"[Đổi hàng: Hoàn {old_code} sz {old_size} về {new_wh_name} ➔ Trừ {new_code} sz {new_size} tại {new_wh_name}]"
        updated_notes = f"{current_notes} | {log_change}" if current_notes else log_change
        if exchange_note:
            updated_notes += f" - {exchange_note}"

        cursor.execute("""
            UPDATE transactions 
            SET source_warehouse_id = ?, notes = ?, status = 'COMPLETED'
            WHERE id = ?;
        """, (new_warehouse_id, updated_notes, transaction_id))

        conn.commit()
        return {
            "success": True,
            "transaction_id": transaction_id,
            "code": tx["code"],
            "old_item": f"{old_code} size {old_size} ({old_wh_name})",
            "new_item": f"{new_code} size {new_size} ({new_wh_name})",
            "warehouse_name": new_wh_name,
            "message": f"Đã cập nhật phiếu xuất {tx['code']}: Đổi thành công từ {old_code} size {old_size} sang {new_code} size {new_size} tại {new_wh_name}. Tồn kho đã tự động cập nhật!"
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def execute_stock_adjustment(
    warehouse_id: int,
    product_id: int,
    size: int,
    delta: int,
    reason: Optional[str] = ""
) -> Dict[str, Any]:
    """
    Thực hiện bớt hoặc thêm số lượng tồn kho nhanh:
    - delta < 0: Bớt hàng (giảm tồn)
    - delta > 0: Thêm hàng (tăng tồn)
    Ghi nhận vào phiếu AUDIT để có lịch sử kiểm toán rõ ràng.
    """
    conn = get_db()
    cursor = conn.cursor()
    try:
        # 1. Tìm biến thể
        var_row = cursor.execute("""
            SELECT pv.id as variant_id, p.code as product_code, p.name as product_name, p.cost_price,
                   COALESCE(i.quantity, 0) as current_qty
            FROM product_variants pv
            JOIN products p ON p.id = pv.product_id
            LEFT JOIN inventory i ON i.variant_id = pv.id AND i.warehouse_id = ?
            WHERE pv.product_id = ? AND pv.size = ?;
        """, (warehouse_id, product_id, size)).fetchone()

        if not var_row:
            raise ValueError(f"Không tìm thấy biến thể size {size} của sản phẩm này.")

        variant_id = var_row["variant_id"]
        product_code = var_row["product_code"]
        current_qty = var_row["current_qty"]
        cost_price = var_row["cost_price"] or 0

        new_qty = current_qty + delta
        wh_names = {1: "Kho Tổng (Ở Nhà)", 2: "Cửa Hàng (Showroom)"}
        wh_name = wh_names.get(warehouse_id, f"Kho {warehouse_id}")

        if new_qty < 0:
            raise ValueError(f"{wh_name} hiện chỉ còn {current_qty} đôi {product_code} size {size}, không thể bớt {abs(delta)} đôi!")

        # 2. Cập nhật tồn kho
        cursor.execute("""
            INSERT INTO inventory (variant_id, warehouse_id, quantity)
            VALUES (?, ?, ?)
            ON CONFLICT(variant_id, warehouse_id) DO UPDATE SET 
                quantity = excluded.quantity,
                updated_at = CURRENT_TIMESTAMP;
        """, (variant_id, warehouse_id, new_qty))

        # 3. Tạo mã phiếu AUDIT cân đối
        from datetime import datetime
        tx_code = f"DC-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        action_str = f"Bớt {abs(delta)}" if delta < 0 else f"Thêm {abs(delta)}"
        notes_str = f"Cân đối tồn kho ({action_str} đôi): {product_code} size {size} tại {wh_name}. Tồn cũ: {current_qty} ➔ Tồn mới: {new_qty}"
        if reason:
            notes_str += f" | Lý do: {reason}"

        cursor.execute("""
            INSERT INTO transactions (code, type, target_warehouse_id, partner_name, total_quantity, total_amount, notes, status)
            VALUES (?, 'AUDIT', ?, 'Cân đối tồn kho nhanh', ?, 0, ?, 'COMPLETED');
        """, (tx_code, warehouse_id, abs(delta), notes_str))
        tx_id = cursor.lastrowid

        cursor.execute("""
            INSERT INTO transaction_items (transaction_id, variant_id, size, quantity, unit_price, system_quantity, actual_quantity)
            VALUES (?, ?, ?, ?, ?, ?, ?);
        """, (tx_id, variant_id, size, abs(delta), cost_price, current_qty, new_qty))

        conn.commit()
        return {
            "success": True,
            "transaction_id": tx_id,
            "code": tx_code,
            "product_code": product_code,
            "size": size,
            "warehouse_name": wh_name,
            "action": action_str,
            "current_stock": current_qty,
            "new_stock": new_qty,
            "delta": delta,
            "message": f"Đã cập nhật tồn kho: {wh_name} {action_str.lower()} đôi {product_code} {size} (Tồn cũ: {current_qty} đôi ➔ Tồn mới: {new_qty} đôi)."
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def find_customer_profile(phone: Optional[str] = None, name: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Tra cứu hồ sơ khách hàng cũ từng mua (từ đơn OUTBOUND gần nhất).
    Tự động trích xuất Tên, SĐT, Địa chỉ, Nền tảng kể cả khi lưu trong notes kiểu cũ.
    """
    conn = get_db()
    try:
        clean_phone = "".join(c for c in str(phone) if c.isdigit()) if phone else None
        clean_name = name.strip() if name else None
        
        row = None
        # 1. Ưu tiên tìm theo SĐT
        if clean_phone and len(clean_phone) >= 9:
            row = conn.execute("""
                SELECT partner_name, customer_phone, customer_address, platform, notes
                FROM transactions
                WHERE type = 'OUTBOUND' AND (customer_phone LIKE ? OR notes LIKE ? OR partner_name LIKE ?)
                ORDER BY CASE WHEN status != 'CANCELLED' THEN 0 ELSE 1 END, id DESC
                LIMIT 1;
            """, (f"%{clean_phone}%", f"%{clean_phone}%", f"%{clean_phone}%")).fetchone()
            
        # 2. Nếu chưa tìm thấy và có tên (ít nhất 2 ký tự)
        if not row and clean_name and len(clean_name) >= 2:
            row = conn.execute("""
                SELECT partner_name, customer_phone, customer_address, platform, notes
                FROM transactions
                WHERE type = 'OUTBOUND' AND (partner_name LIKE ? OR notes LIKE ?)
                ORDER BY CASE WHEN status != 'CANCELLED' THEN 0 ELSE 1 END, id DESC
                LIMIT 1;
            """, (f"%{clean_name}%", f"%{clean_name}%")).fetchone()
            
        if not row:
            return None
            
        r = dict(row)
        raw_name = r.get("partner_name") or ""
        # Bỏ SĐT ở cuối name nếu có: "Trần Minh Trí - 0344117974" -> "Trần Minh Trí"
        cust_name = re.sub(r'\s*[\-:]\s*0[35789]\d{8}\b', '', raw_name).strip()
        cust_phone = r.get("customer_phone")
        cust_addr = r.get("customer_address")
        cust_platform = r.get("platform") if r.get("platform") and r.get("platform") != "Khác" else None
        notes = r.get("notes") or ""
        
        # Bóc từ notes định dạng mới: SĐT: ... | Đ/c: ... | Nền tảng: ...
        if not cust_phone:
            m_p = re.search(r'(?:SĐT|SDT|phone)[\s:]*([0-9\.\s]{9,15})', notes, re.I)
            if m_p:
                raw_digits = re.sub(r'[^\d]', '', m_p.group(1))
                if len(raw_digits) in [10, 11]:
                    cust_phone = raw_digits
        if not cust_addr:
            m_a = re.search(r'(?:Đ/c|Địa chỉ|Dia chi)[\s:]*([^|\n]+)', notes, re.I)
            if m_a:
                cand = m_a.group(1).strip()
                if cand and cand != 'K':
                    cust_addr = cand
        if not cust_platform:
            m_pl = re.search(r'(?:Nền tảng|Platform)[\s:]*([^|\n]+)', notes, re.I)
            if m_pl:
                cand = m_pl.group(1).strip()
                if cand and cand != 'Khác':
                    cust_platform = cand

        # Bóc từ notes định dạng cũ của Excel: "Page | 0589126890 | 102 An Trạch"
        parts = [p.strip() for p in notes.split("|") if p.strip()]
        if len(parts) >= 2:
            if not cust_platform:
                p0 = parts[0]
                if any(kw in p0.lower() for kw in ["page", "voz", "tiktok", "shopee", "nhóm"]):
                    cust_platform = p0
            if not cust_phone:
                for pt in parts:
                    m_dig = re.search(r'\b(0[35789]\d{8})\b', pt)
                    if m_dig:
                        cust_phone = m_dig.group(1)
                        break
            if not cust_addr:
                for pt in parts:
                    if pt == cust_platform:
                        continue
                    if cust_phone and cust_phone in pt.replace(" ", ""):
                        continue
                    if pt != 'K' and len(pt) > 3:
                        cust_addr = pt
                        break

        return {
            "name": cust_name if cust_name else None,
            "phone": cust_phone,
            "address": cust_addr,
            "platform": cust_platform or "Khác"
        }
    finally:
        conn.close()


def find_order_for_cancellation(search_term: str) -> Optional[Dict[str, Any]]:
    """
    Tìm đơn hàng xuất bán (OUTBOUND) để thực hiện hủy đơn.
    Hỗ trợ tìm theo Mã phiếu (PX-...), Số điện thoại, hoặc Tên khách hàng.
    Ưu tiên các đơn đang hiệu lực (status != 'CANCELLED').
    """
    conn = get_db()
    try:
        term = search_term.strip()
        digits = "".join(c for c in term if c.isdigit())
        
        query = """
            SELECT t.*, w.name as warehouse_name
            FROM transactions t
            LEFT JOIN warehouses w ON w.id = t.source_warehouse_id
            WHERE t.type = 'OUTBOUND'
        """
        params = []
        
        # 1. Tìm theo mã phiếu (VD: PX-...)
        m_code = re.search(r'\b(PX-[\w\-]+)\b', term, re.I)
        if m_code:
            query += " AND UPPER(t.code) = ?"
            params.append(m_code.group(1).upper())
        elif len(digits) >= 9:
            query += " AND (t.customer_phone LIKE ? OR t.notes LIKE ? OR t.partner_name LIKE ?)"
            params.extend([f"%{digits}%", f"%{digits}%", f"%{digits}%"])
        else:
            query += " AND (t.partner_name LIKE ? OR t.notes LIKE ? OR UPPER(t.code) = ?)"
            params.extend([f"%{term}%", f"%{term}%", term.upper()])
            
        query += " ORDER BY CASE WHEN t.status != 'CANCELLED' THEN 0 ELSE 1 END, t.created_at DESC, t.id DESC LIMIT 1;"
        
        row = conn.execute(query, params).fetchone()
        if not row:
            return None
            
        tx = dict(row)
        items = conn.execute("""
            SELECT ti.*, p.code as product_code, p.name as product_name
            FROM transaction_items ti
            JOIN product_variants pv ON pv.id = ti.variant_id
            JOIN products p ON p.id = pv.product_id
            WHERE ti.transaction_id = ?;
        """, (tx["id"],)).fetchall()
        
        tx["items"] = [dict(it) for it in items]
        return tx
    finally:
        conn.close()


