from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path
from typing import Any

from config.logging_config import get_logger
from config.settings import BASE_DIR, settings
from db.models import Product
from db.session import get_session
from sebar.ingest.scan import parse_sku

log = get_logger(__name__)


def parse_price(raw_price: str, row_idx: int) -> int:
    s = str(raw_price).strip()
    if s.upper().startswith("RP"):
        s = s[2:].strip()
    s = s.replace(".", "")
    if not s.isdigit():
        raise ValueError(f"Row {row_idx}: invalid price {raw_price!r}")
    val = int(s)
    if val <= 0:
        raise ValueError(f"Row {row_idx}: price must be positive, got {raw_price!r}")
    return val


def sync_products(path: Path | str | None = None) -> dict[str, int]:
    if path is not None:
        csv_path = Path(path)
    else:
        csv_path = Path(settings.products_csv_path)
        if not csv_path.is_absolute():
            csv_path = BASE_DIR / csv_path

    if not csv_path.is_file():
        raise FileNotFoundError(f"Products CSV file not found: {csv_path}")

    parsed_rows: dict[str, dict[str, Any]] = {}
    skipped = 0

    with open(csv_path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError(f"CSV file {csv_path} has no header")

        normalized_headers = {h.strip() for h in reader.fieldnames if h}
        if not {"sku", "name", "price"}.issubset(normalized_headers):
            raise ValueError(f"CSV missing required headers: {reader.fieldnames}")

        for row in reader:
            if not any(v.strip() for v in row.values() if v):
                continue

            raw_sku = row.get("sku") or ""
            sku = parse_sku(raw_sku)
            if sku is None:
                log.warning("Row %d: skipped invalid SKU %r", reader.line_num, raw_sku)
                skipped += 1
                continue

            raw_price = row.get("price") or ""
            price = parse_price(raw_price, reader.line_num)
            name = (row.get("name") or "").strip()
            if not name:
                raise ValueError(f"Row {reader.line_num}: name is empty")
            url = (row.get("product_url") or "").strip() or None

            parsed_rows[sku] = {
                "name": name,
                "price": price,
                "product_url": url,
            }

    inserted = 0
    updated = 0
    unchanged = 0

    with get_session() as session:
        for sku, data in parsed_rows.items():
            product = session.get(Product, sku)
            if product is None:
                new_product = Product(
                    sku=sku,
                    name=data["name"],
                    price=data["price"],
                    product_url=data["product_url"],
                )
                session.add(new_product)
                inserted += 1
            else:
                current_price = int(product.price)
                if (
                    product.name != data["name"]
                    or current_price != data["price"]
                    or product.product_url != data["product_url"]
                ):
                    product.name = data["name"]
                    product.price = data["price"]
                    product.product_url = data["product_url"]
                    product.synced_at = dt.datetime.now(dt.timezone.utc)
                    updated += 1
                else:
                    unchanged += 1

        session.commit()

    return {
        "inserted": inserted,
        "updated": updated,
        "unchanged": unchanged,
        "skipped": skipped,
    }


if __name__ == "__main__":
    import sys

    csv_arg = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    result = sync_products(csv_arg)
    print(result)
