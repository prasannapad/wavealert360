import os
import struct
from contextlib import contextmanager

import pyodbc
from azure.identity import DefaultAzureCredential

credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)


@contextmanager
def transaction():
    drivers = pyodbc.drivers()
    driver = next(
        (
            name
            for name in ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server")
            if name in drivers
        ),
        None,
    )
    if driver is None:
        raise RuntimeError("Microsoft ODBC Driver 17 or 18 for SQL Server is required.")
    token = credential.get_token("https://database.windows.net/.default").token.encode("utf-16-le")
    connection = pyodbc.connect(
        f"Driver={{{driver}}};Server=tcp:{os.environ['SQL_SERVER']},1433;"
        f"Database={os.environ['SQL_DATABASE']};Encrypt=yes;TrustServerCertificate=no;Connection Timeout=15;",
        attrs_before={1256: struct.pack(f"<I{len(token)}s", len(token), token)},
    )
    connection.timeout = 20
    try:
        yield connection.cursor()
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def rows(cursor) -> list[dict]:
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def one(cursor) -> dict | None:
    names = [column[0] for column in cursor.description]
    row = cursor.fetchone()
    return dict(zip(names, row, strict=True)) if row is not None else None
