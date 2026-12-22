"""Fechas en UTC para las respuestas de la API.

SQLite devuelve las fechas sin zona horaria aunque la columna sea
DateTime(timezone=True); PostgreSQL las devuelve con zona. Para que el
navegador interprete siempre el mismo instante, serializamos con zona UTC
explícita (+00:00). Una fecha sin zona se asume UTC, igual que el resto del
backend.
"""
from datetime import datetime, timezone as tz


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz.utc)
    return dt.astimezone(tz.utc).isoformat()
