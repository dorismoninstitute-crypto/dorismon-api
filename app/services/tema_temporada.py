"""Temas de temporada: validación y lectura/escritura de la configuración.

La temporada activa en modo automático se calcula en el navegador con la fecha
de America/Santo_Domingo (ver dorismon-web lib/temporada.ts), así que aquí solo
se guarda la configuración que decide el admin.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SeasonalThemeSetting

MODOS = ("auto", "manual", "off")
TEMPORADAS = ("normal", "navidad", "anio_nuevo", "primavera", "verano", "otono")
INTENSIDADES = ("sutil", "festivo")

DEFAULTS = {
    "mode": "auto",
    "manual_season": "navidad",
    "intensity": "sutil",
    "show_greeting": True,
}


class TemaInvalido(ValueError):
    pass


def serializar(s: SeasonalThemeSetting | None) -> dict:
    if s is None:
        return dict(DEFAULTS)
    return {
        "mode": s.mode if s.mode in MODOS else DEFAULTS["mode"],
        "manual_season": s.manual_season if s.manual_season in TEMPORADAS else DEFAULTS["manual_season"],
        "intensity": s.intensity if s.intensity in INTENSIDADES else DEFAULTS["intensity"],
        "show_greeting": bool(s.show_greeting) if s.show_greeting is not None else True,
    }


async def leer_tema(db: AsyncSession) -> dict:
    return serializar(await db.get(SeasonalThemeSetting, 1))


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "1", "si", "sí", "yes", "false", "0", "no"):
        return v.strip().lower() in ("true", "1", "si", "sí", "yes")
    raise TemaInvalido("«Mostrar saludo festivo» debe ser verdadero o falso.")


def validar(body: dict) -> dict:
    """Devuelve solo los campos presentes, ya validados. Lanza TemaInvalido."""
    if not isinstance(body, dict):
        raise TemaInvalido("Formato inválido.")
    out: dict = {}
    if "mode" in body:
        if body["mode"] not in MODOS:
            raise TemaInvalido("Modo inválido. Usa automático, manual o apagado.")
        out["mode"] = body["mode"]
    if "manual_season" in body:
        if body["manual_season"] not in TEMPORADAS:
            raise TemaInvalido("Temporada inválida.")
        out["manual_season"] = body["manual_season"]
    if "intensity" in body:
        if body["intensity"] not in INTENSIDADES:
            raise TemaInvalido("Intensidad inválida. Usa sutil o festivo.")
        out["intensity"] = body["intensity"]
    if "show_greeting" in body:
        out["show_greeting"] = _bool(body["show_greeting"])
    return out


async def guardar_tema(db: AsyncSession, cambios: dict) -> dict:
    s = await db.get(SeasonalThemeSetting, 1)
    if s is None:
        s = SeasonalThemeSetting(id=1, **DEFAULTS)
        db.add(s)
    for k, v in cambios.items():
        setattr(s, k, v)
    await db.flush()
    return serializar(s)
