import os, sqlite3
from pathlib import Path
from urllib.parse import urlparse
SCHEMA=Path(__file__).resolve().parents[1].joinpath('schema.sql').read_text(encoding='utf-8-sig')
URL=os.getenv('DATABASE_URL','sqlite:///./shop.db')
def connect():
    if URL.startswith('mysql://'):
        import pymysql
        u=urlparse(URL); c=pymysql.connect(host=u.hostname or 'localhost',port=u.port or 3306,user=u.username,password=u.password,database=u.path.lstrip('/'),autocommit=False,cursorclass=pymysql.cursors.DictCursor)
        # This project schema is SQLite/MySQL compatible after small syntax adaptation.
        return MySQLConnection(c)
    path=URL.removeprefix('sqlite:///'); c=sqlite3.connect(path,timeout=15); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA busy_timeout=15000'); return c
class MySQLConnection:
    def __init__(self,c): self.c=c
    def execute(self,sql,args=()):
        cur=self.c.cursor(); cur.execute(sql.replace('?', '%s'),args); return cur
    def executescript(self,sql):
        for statement in sql.split(';'):
            if statement.strip(): self.execute(statement)
    def commit(self): self.c.commit()
    def rollback(self): self.c.rollback()
    def close(self): self.c.close()
def init_db():
    c=connect()
    if isinstance(c,MySQLConnection):
        # MySQL does not support SQLite AUTOINCREMENT or IF NOT EXISTS index syntax.
        schema=SCHEMA.replace('INTEGER','BIGINT').replace('AUTOINCREMENT','AUTO_INCREMENT').replace(' REAL ',' DOUBLE ').replace(' TEXT',' VARCHAR(2000)')
        schema=schema.replace('CREATE INDEX IF NOT EXISTS','CREATE INDEX')
        for stmt in schema.split(';'):
            if stmt.strip():
                try: c.execute(stmt)
                except Exception as e:
                    if 'Duplicate key name' not in str(e): raise
    else: c.executescript(SCHEMA)
    # Add applied_amount to databases created by earlier app versions. Any
    # historical payment was fully applied before overpayments were supported.
    if isinstance(c,MySQLConnection):
        found=c.execute("SHOW COLUMNS FROM payments LIKE 'applied_amount'").fetchone()
        if not found:
            c.execute('ALTER TABLE payments ADD COLUMN applied_amount DOUBLE NOT NULL DEFAULT 0')
            c.execute('UPDATE payments SET applied_amount=amount')
    else:
        cols={row['name'] for row in c.execute('PRAGMA table_info(payments)').fetchall()}
        if 'applied_amount' not in cols:
            c.execute('ALTER TABLE payments ADD COLUMN applied_amount REAL NOT NULL DEFAULT 0')
            c.execute('UPDATE payments SET applied_amount=amount')
    c.commit(); c.close()
