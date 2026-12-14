import os
from contextlib import contextmanager

import mssql_python
from azure.identity import DefaultAzureCredential


@contextmanager
def transaction():
    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    connection = mssql_python.connect(
        f"Server={os.environ['SQL_SERVER']};Database={os.environ['SQL_DATABASE']};"
        "Encrypt=yes;TrustServerCertificate=no;",
        token_provider=credential,
    )
    try:
        yield connection.cursor()
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
