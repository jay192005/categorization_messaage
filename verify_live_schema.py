"""
verify_live_schema.py — confirm the live MySQL matches the upgraded 4-table
schema. READ-ONLY: no DROP, no CREATE, no ALTER.
"""
import asyncio
import os
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

load_dotenv()
URL = (f"mysql+aiomysql://{os.getenv('DB_USER','root')}:"
       f"{quote_plus(os.getenv('DB_PASSWORD',''))}"
       f"@{os.getenv('DB_HOST','localhost')}:{os.getenv('DB_PORT','3306')}"
       f"/{os.getenv('DB_NAME','whatsapp_notices')}?charset=utf8mb4")
engine = create_async_engine(URL, pool_recycle=3600, pool_pre_ping=False)


async def run():
    async with engine.connect() as c:
        print("DB charset/collation:")
        r = (await c.execute(text(
            "SELECT @@character_set_database, @@collation_database"))).fetchone()
        print("  ", r)

        print("\nTables:")
        rows = (await c.execute(text("SHOW TABLES"))).fetchall()
        tables = {x[0] for x in rows}
        for t in ["categories", "notices", "notice_categories", "user_notice_states"]:
            print(f"   [{'OK' if t in tables else 'MISSING!'}] {t}")

        print("\nnotices columns:")
        cols = (await c.execute(text(
            "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='notices' "
            "ORDER BY ORDINAL_POSITION"))).fetchall()
        for name, ctype, nullable in cols:
            print(f"   {name:<24} {ctype:<70} {nullable}")

        print("\nnotices indexes:")
        idx = (await c.execute(text("SHOW INDEX FROM notices"))).fetchall()
        seen = set()
        for row in idx:
            if row[2] not in seen:
                seen.add(row[2])
                print(f"   {row[2]}  (type={row[10]})")

        print("\nnotice_categories columns:")
        nc = (await c.execute(text(
            "SELECT COLUMN_NAME, COLUMN_TYPE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='notice_categories' "
            "ORDER BY ORDINAL_POSITION"))).fetchall()
        for name, ctype in nc:
            print(f"   {name:<22} {ctype}")

        print("\nuser_notice_states columns:")
        us = (await c.execute(text(
            "SELECT COLUMN_NAME, COLUMN_TYPE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='user_notice_states' "
            "ORDER BY ORDINAL_POSITION"))).fetchall()
        for name, ctype in us:
            print(f"   {name:<18} {ctype}")

        print("\ncategories rows:")
        cats = (await c.execute(text("SELECT id, name FROM categories ORDER BY id"))).fetchall()
        print("  ", cats)

    await engine.dispose()

asyncio.run(run())
