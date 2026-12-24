"""Temas de temporada: valores por defecto, lectura pública, guardado por admin
y rechazo 403 a quien no es admin.

Corre sobre SQLite temporal:
  /workspace/dori-work/api-venv/bin/python -m pytest tests/test_tema_temporada.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import pytest
import pytest_asyncio
import httpx

_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_temporada_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-temporada-very-long-1234567890")

from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import User, UserRole, Student, Teacher

DEFAULTS = {"mode": "auto", "manual_season": "navidad", "intensity": "sutil", "show_greeting": True}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        pw = hash_password("Clave123!")
        admin = User(email="admin.temp@dorismon.do", full_name="Admin Temp", password_hash=pw,
                     role=UserRole.super_admin, is_active=True)
        teacher = User(email="prof.temp@dorismon.do", full_name="Profe Temp", password_hash=pw,
                       role=UserRole.teacher, is_active=True)
        stu = User(email="ana.temp@dorismon.do", full_name="Ana Temp", password_hash=pw,
                   role=UserRole.student, is_active=True)
        db.add_all([admin, teacher, stu])
        await db.flush()
        db.add_all([Student(user_id=stu.id, placement_done=True), Teacher(user_id=teacher.id)])
        await db.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def login(email):
            r = await client.post("/auth/login", json={"email": email, "password": "Clave123!"})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        yield {
            "client": client,
            "SH": await login("ana.temp@dorismon.do"),
            "TH": await login("prof.temp@dorismon.do"),
            "AH": await login("admin.temp@dorismon.do"),
        }


@pytest.mark.asyncio(loop_scope="module")
async def test_publico_devuelve_defaults_sin_login(env):
    r = await env["client"].get("/public/seasonal-theme")
    assert r.status_code == 200, r.text
    assert r.json() == DEFAULTS


@pytest.mark.asyncio(loop_scope="module")
async def test_admin_lee_defaults(env):
    r = await env["client"].get("/admin/seasonal-theme", headers=env["AH"])
    assert r.status_code == 200, r.text
    assert r.json() == DEFAULTS


@pytest.mark.asyncio(loop_scope="module")
async def test_admin_guarda_y_publico_lo_refleja(env):
    c = env["client"]
    nuevo = {"mode": "manual", "manual_season": "otono", "intensity": "festivo", "show_greeting": False}
    r = await c.put("/admin/seasonal-theme", headers=env["AH"], json=nuevo)
    assert r.status_code == 200, r.text
    assert {k: r.json()[k] for k in DEFAULTS} == nuevo

    pub = await c.get("/public/seasonal-theme")
    assert pub.json() == nuevo

    # Actualización parcial: solo cambia el modo
    r = await c.put("/admin/seasonal-theme", headers=env["AH"], json={"mode": "off"})
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "off"
    assert r.json()["manual_season"] == "otono"

    # Todas las temporadas y modos válidos se aceptan
    for s in ("normal", "navidad", "anio_nuevo", "primavera", "verano", "otono"):
        r = await c.put("/admin/seasonal-theme", headers=env["AH"], json={"manual_season": s})
        assert r.status_code == 200 and r.json()["manual_season"] == s
    for m in ("auto", "manual", "off"):
        r = await c.put("/admin/seasonal-theme", headers=env["AH"], json={"mode": m})
        assert r.status_code == 200 and r.json()["mode"] == m


@pytest.mark.asyncio(loop_scope="module")
async def test_valores_invalidos_rechazados(env):
    c = env["client"]
    antes = (await c.get("/public/seasonal-theme")).json()
    for bad in ({"mode": "siempre"}, {"manual_season": "invierno"}, {"intensity": "fuerte"},
                {"show_greeting": "quizas"}):
        r = await c.put("/admin/seasonal-theme", headers=env["AH"], json=bad)
        assert r.status_code == 400, f"{bad}: {r.status_code} {r.text}"
    assert (await c.get("/public/seasonal-theme")).json() == antes


@pytest.mark.asyncio(loop_scope="module")
async def test_no_admin_recibe_403(env):
    c = env["client"]
    antes = (await c.get("/public/seasonal-theme")).json()
    for H in (env["SH"], env["TH"]):
        r = await c.put("/admin/seasonal-theme", headers=H, json={"mode": "off"})
        assert r.status_code == 403, r.text
        r = await c.get("/admin/seasonal-theme", headers=H)
        assert r.status_code == 403, r.text
    r = await c.put("/admin/seasonal-theme", json={"mode": "off"})
    assert r.status_code in (401, 403), r.text
    assert (await c.get("/public/seasonal-theme")).json() == antes


@pytest.mark.asyncio(loop_scope="module")
async def test_settings_existentes_siguen_igual(env):
    r = await env["client"].get("/institute-settings")
    assert r.status_code == 200
    assert "name" in r.json()
