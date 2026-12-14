import struct
from unittest.mock import Mock

import pytest

from wavealert import db


@pytest.mark.parametrize("driver", ["ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server"])
def test_runtime_uses_encrypted_token_connection_and_commits(monkeypatch, driver):
    monkeypatch.setenv("SQL_SERVER", "test.database.windows.net")
    monkeypatch.setenv("SQL_DATABASE", "wa360_test_unit")
    monkeypatch.setattr(db.pyodbc, "drivers", lambda: [driver])
    monkeypatch.setattr(db.credential, "get_token", Mock(return_value=Mock(token="test-access-token")))
    connection = Mock()
    connect = Mock(return_value=connection)
    monkeypatch.setattr(db.pyodbc, "connect", connect)
    with db.transaction() as cursor:
        assert cursor is connection.cursor.return_value
    assert "Encrypt=yes;TrustServerCertificate=no" in connect.call_args.args[0]
    packed = connect.call_args.kwargs["attrs_before"][1256]
    length = struct.unpack("<I", packed[:4])[0]
    assert packed[4 : 4 + length].decode("utf-16-le") == "test-access-token"
    connection.commit.assert_called_once()
    connection.rollback.assert_not_called()
    connection.close.assert_called_once()


def test_runtime_rolls_back_closes_and_propagates_failures(monkeypatch):
    monkeypatch.setenv("SQL_SERVER", "test")
    monkeypatch.setenv("SQL_DATABASE", "wa360_test_unit")
    monkeypatch.setattr(db.pyodbc, "drivers", lambda: ["ODBC Driver 18 for SQL Server"])
    monkeypatch.setattr(db.credential, "get_token", Mock(return_value=Mock(token="test")))
    connection = Mock()
    monkeypatch.setattr(db.pyodbc, "connect", lambda *a, **k: connection)
    with pytest.raises(RuntimeError, match="write failed"), db.transaction():
        raise RuntimeError("write failed")
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
    connection.commit.assert_not_called()
    monkeypatch.setattr(db.pyodbc, "drivers", lambda: [])
    with pytest.raises(RuntimeError, match="ODBC Driver"), db.transaction():
        pytest.fail("A connection without a supported driver must never open.")


def test_row_helpers_preserve_column_names_and_missing_rows():
    cursor = Mock(description=[("id",), ("name",)])
    cursor.fetchall.return_value = [(1, "one"), (2, "two")]
    cursor.fetchone.return_value = (1, "one")
    assert db.rows(cursor) == [{"id": 1, "name": "one"}, {"id": 2, "name": "two"}]
    assert db.one(cursor) == {"id": 1, "name": "one"}
    cursor.fetchone.return_value = None
    assert db.one(cursor) is None
