from __future__ import annotations

import subprocess
import sys
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config.settings import BASE_DIR
import db.session
from db.models import Base, Product
from sebar.products.sync import parse_price, sync_products


@pytest.fixture()
def db_session(monkeypatch):
    eng = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)
    monkeypatch.setattr(
        db.session,
        "SessionLocal",
        sessionmaker(bind=eng, autoflush=False, expire_on_commit=False),
    )


def test_insert_and_second_run_all_unchanged(db_session, tmp_path):
    csv_file = tmp_path / "products.csv"
    csv_file.write_text(
        "sku,name,price,product_url\n"
        "DEMO-001,Product One,189000,https://example.com/1\n"
        "DEMO-002,Product Two,250000,\n"
    )

    res1 = sync_products(csv_file)
    assert res1 == {"inserted": 2, "updated": 0, "unchanged": 0, "skipped": 0}

    with db.session.get_session() as s:
        products = s.scalars(select(Product).order_by(Product.sku)).all()
        assert len(products) == 2
        assert products[0].sku == "DEMO-001"
        assert products[0].name == "Product One"
        assert int(products[0].price) == 189000
        assert products[0].product_url == "https://example.com/1"
        assert products[1].sku == "DEMO-002"
        assert products[1].product_url is None

    res2 = sync_products(csv_file)
    assert res2 == {"inserted": 0, "updated": 0, "unchanged": 2, "skipped": 0}


def test_price_change_updates(db_session, tmp_path):
    csv_file = tmp_path / "products.csv"
    csv_file.write_text(
        "sku,name,price,product_url\n"
        "DEMO-001,Product One,189000,https://example.com/1\n"
    )
    sync_products(csv_file)

    csv_file.write_text(
        "sku,name,price,product_url\n"
        "DEMO-001,Product One Updated,209000,https://example.com/1\n"
    )
    res = sync_products(csv_file)
    assert res == {"inserted": 0, "updated": 1, "unchanged": 0, "skipped": 0}

    with db.session.get_session() as s:
        p = s.get(Product, "DEMO-001")
        assert p is not None
        assert p.name == "Product One Updated"
        assert int(p.price) == 209000


def test_price_formats(db_session, tmp_path):
    csv_file = tmp_path / "products.csv"
    csv_file.write_text(
        "sku,name,price,product_url\n"
        "P-01,Product 1,189000,\n"
        "P-02,Product 2,189.000,\n"
        "P-03,Product 3,Rp189.000,\n"
        "P-04,Product 4,Rp 189.000,\n"
    )
    res = sync_products(csv_file)
    assert res["inserted"] == 4

    with db.session.get_session() as s:
        for sku in ["P-01", "P-02", "P-03", "P-04"]:
            p = s.get(Product, sku)
            assert p is not None
            assert int(p.price) == 189000

    assert parse_price("189000", 2) == 189000
    assert parse_price("189.000", 2) == 189000
    assert parse_price("Rp189.000", 2) == 189000
    assert parse_price("Rp 189.000", 2) == 189000


def test_bad_price_writes_nothing_and_names_row(db_session, tmp_path):
    with db.session.get_session() as s:
        s.add(Product(sku="EXIST-001", name="Existing Product", price=50000))

    csv_file = tmp_path / "products.csv"
    csv_file.write_text(
        "sku,name,price,product_url\n"
        "VALID-001,Valid Product,100000,\n"
        "BAD-001,Bad Product,0,\n"
    )

    with pytest.raises(ValueError, match=r"Row 3.*price"):
        sync_products(csv_file)

    with db.session.get_session() as s:
        all_prods = s.scalars(select(Product)).all()
        assert len(all_prods) == 1
        assert all_prods[0].sku == "EXIST-001"

    csv_file_bad2 = tmp_path / "bad2.csv"
    csv_file_bad2.write_text(
        "sku,name,price,product_url\nBAD-002,Bad Product,not_a_number,\n"
    )
    with pytest.raises(ValueError, match=r"Row 2.*invalid price"):
        sync_products(csv_file_bad2)

    csv_file_bad3 = tmp_path / "bad3.csv"
    csv_file_bad3.write_text(
        "sku,name,price,product_url\n"
        "VALID-002,Valid Product,100000,\n"
        "VALID-003,Valid Product,100000,\n"
        "BAD-003,Bad Product,-50000,\n"
    )
    with pytest.raises(ValueError, match=r"Row 4.*invalid price"):
        sync_products(csv_file_bad3)


def test_duplicate_sku_last_row_wins(db_session, tmp_path):
    csv_file = tmp_path / "products.csv"
    csv_file.write_text(
        "sku,name,price,product_url\n"
        "DUP-001,First Version,100000,https://example.com/first\n"
        "DUP-001,Final Version,200000,https://example.com/final\n"
    )

    res = sync_products(csv_file)
    assert res == {"inserted": 1, "updated": 0, "unchanged": 0, "skipped": 0}

    with db.session.get_session() as s:
        p = s.get(Product, "DUP-001")
        assert p is not None
        assert p.name == "Final Version"
        assert int(p.price) == 200000
        assert p.product_url == "https://example.com/final"


def test_rows_missing_from_csv_are_kept(db_session, tmp_path):
    with db.session.get_session() as s:
        s.add(Product(sku="OLD-001", name="Old Item", price=75000))

    csv_file = tmp_path / "products.csv"
    csv_file.write_text("sku,name,price,product_url\nNEW-001,New Item,125000,\n")

    sync_products(csv_file)

    with db.session.get_session() as s:
        old_item = s.get(Product, "OLD-001")
        new_item = s.get(Product, "NEW-001")
        assert old_item is not None
        assert new_item is not None
        assert int(old_item.price) == 75000
        assert int(new_item.price) == 125000


def test_missing_file_raises(tmp_path):
    missing_path = tmp_path / "does_not_exist.csv"
    with pytest.raises(FileNotFoundError, match="not found"):
        sync_products(missing_path)


def test_invalid_sku_is_skipped(db_session, tmp_path):
    csv_file = tmp_path / "products.csv"
    csv_file.write_text(
        "sku,name,price,product_url\n"
        "VALID-001,Valid Item,100000,\n"
        "INVALID SKU SPACES,Invalid Item,150000,\n"
    )
    res = sync_products(csv_file)
    assert res == {"inserted": 1, "updated": 0, "unchanged": 0, "skipped": 1}

    with db.session.get_session() as s:
        assert s.get(Product, "VALID-001") is not None
        assert s.get(Product, "INVALID SKU SPACES") is None


def test_example_csv_loads_successfully(db_session):
    example_path = BASE_DIR / "data" / "products.example.csv"
    assert example_path.is_file()

    res = sync_products(example_path)
    assert res == {"inserted": 3, "updated": 0, "unchanged": 0, "skipped": 0}

    with db.session.get_session() as s:
        p1 = s.get(Product, "DEMO-001")
        assert p1 is not None
        assert int(p1.price) == 189000
        assert p1.name == "Demo Gamis Casual"


def test_cli_execution(tmp_path):
    import os

    db_file = tmp_path / "test.db"
    eng = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(eng)

    csv_file = tmp_path / "products.csv"
    csv_file.write_text("sku,name,price,product_url\nCLI-001,CLI Product,99000,\n")
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_file}"
    proc = subprocess.run(
        [sys.executable, "-m", "sebar.products.sync", str(csv_file)],
        capture_output=True,
        text=True,
        cwd=str(BASE_DIR),
        env=env,
    )
    assert proc.returncode == 0
    assert "'inserted': 1" in proc.stdout


def test_empty_name_rejected(tmp_path):
    from sebar.products.sync import sync_products

    csv_file = tmp_path / "p.csv"
    csv_file.write_text("sku,name,price,product_url\nDEMO-009,,100000,\n")
    with pytest.raises(ValueError, match="name is empty"):
        sync_products(csv_file)
