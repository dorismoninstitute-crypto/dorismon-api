"""Zona horaria de las clases de prueba.

Agendar 2026-12-26T18:00:00-04:00 (6:00 p.m. hora de RD) debe guardar y devolver
el mismo instante (22:00 UTC) en TrialClass y en la ClassSession vinculada, y la
API debe devolverlo con zona explícita para que todas las pantallas muestren
6:00 p.m. en hora de RD.

Corre sobre SQLite temporal por defecto. Para probar contra PostgreSQL:
  TRIAL_TZ_DATABASE_URL=postgresql+asyncpg://... pytest tests/test_trial_timezone.py
"""
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import pytest
import pytest_asyncio
import httpx

if os.environ.get("TRIAL_TZ_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TRIAL_TZ_DATABASE_URL"]
else:
    _TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_trialtz_", suffix=".db", delete=False)
    _TMP_DB.close()
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-trialtz-very-long-1234567890")

from sqlalchemy import select, text
from app.main import app
from app.core.db import init_db, SessionLocal, engine
from app.core.security import hash_password
from app.core.fechas import iso_utc
from app.models import User, UserRole, Student, Teacher, Course, Level, TrialClass, ClassSession

RD = ZoneInfo("America/Santo_Domingo")
ESPERADO_UTC = datetime(2026, 12, 26, 22, 0, tzinfo=timezone.utc)


def _utc(dt):
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _hora_rd(iso):
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(RD).strftime("%I:%M %p").lstrip("0").replace("AM", "a. m.").replace("PM", "p. m.")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        admin = User(email="admin.tz@dorismon.do", full_name="Admin", password_hash=hash_password("AdminPass123!"),
                     role=UserRole.super_admin, is_active=True)
        teacher = User(email="prof.tz@dorismon.do", full_name="Prof", password_hash=hash_password("ProfPass123!"),
                       role=UserRole.teacher, is_active=True)
        s1 = User(email="s1.tz@dorismon.do", full_name="Ana", password_hash=hash_password("StuPass123!"),
                  role=UserRole.student, is_active=True)
        s2 = User(email="s2.tz@dorismon.do", full_name="Beto", password_hash=hash_password("StuPass123!"),
                  role=UserRole.student, is_active=True)
        db.add_all([admin, teacher, s1, s2])
        await db.flush()
        db.add(Teacher(user_id=teacher.id))
        db.add(Student(user_id=s1.id, placement_done=True))
        db.add(Student(user_id=s2.id, placement_done=True))
        c = Course(code="EN-GEN", name="Inglés General", is_active=True)
        db.add(c)
        await db.flush()
        db.add(Level(course_id=c.id, code="A1", name="Principiante", order_index=1))
        db.add(TrialClass(student_id=s1.id, status="requested"))
        db.add(TrialClass(student_id=s2.id, status="requested"))
        await db.commit()
        ids = {"teacher": teacher.id, "s1": s1.id, "s2": s2.id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def tok(email, pw):
            r = await client.post("/auth/login", json={"email": email, "password": pw})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["AH"] = await tok("admin.tz@dorismon.do", "AdminPass123!")
        ids["H1"] = await tok("s1.tz@dorismon.do", "StuPass123!")
        ids["H2"] = await tok("s2.tz@dorismon.do", "StuPass123!")
        yield ids


async def _agendar(env, sid, headers_student, cuando):
    c = env["client"]
    r = await c.get("/admin/trial-classes?status=all", headers=env["AH"])
    tid = next(t["id"] for t in r.json() if t["student_id"] == sid)
    r = await c.post(f"/admin/trial-classes/{tid}/schedule", headers=env["AH"],
                     json={"teacher_id": env["teacher"], "scheduled_at": cuando, "video_provider": "dorismon"})
    assert r.status_code == 200, r.text
    return tid


async def _verificar(env, sid, headers_student):
    c = env["client"]
    # Base de datos: mismo instante en la prueba y en su sesión
    async with SessionLocal() as db:
        tc = (await db.execute(select(TrialClass).where(TrialClass.student_id == sid))).scalar_one()
        ses = await db.get(ClassSession, tc.session_id)
        assert _utc(tc.scheduled_at) == ESPERADO_UTC, tc.scheduled_at
        assert _utc(ses.starts_at_utc) == ESPERADO_UTC, ses.starts_at_utc
        if engine.url.get_backend_name() == "sqlite":
            raw_tc = (await db.execute(text("select scheduled_at from trial_classes where id = :i"), {"i": tc.id})).scalar_one()
            raw_s = (await db.execute(text("select starts_at_utc from class_sessions where id = :i"), {"i": ses.id})).scalar_one()
            assert str(raw_tc).startswith("2026-12-26 22:00:00"), raw_tc
            assert str(raw_s).startswith("2026-12-26 22:00:00"), raw_s

    # API admin
    r = await c.get("/admin/trial-classes?status=all", headers=env["AH"])
    row = next(t for t in r.json() if t["student_id"] == sid)
    assert row["scheduled_at"] == "2026-12-26T22:00:00+00:00", row["scheduled_at"]
    assert _hora_rd(row["scheduled_at"]) == "6:00 p. m."

    # API estudiante: estado de la prueba
    r = await c.get("/payments/trial-class/status", headers=headers_student)
    assert r.json()["scheduled_at"] == "2026-12-26T22:00:00+00:00", r.text

    # API estudiante: dashboard (tarjeta de prueba + próxima clase)
    r = await c.get("/student/dashboard", headers=headers_student)
    d = r.json()
    assert d["trial_info"]["scheduled_at"].startswith("2026-12-26T22:00:00"), d["trial_info"]
    prox = [x for x in d.get("next_classes", []) if "prueba" in (x.get("title") or "")]
    assert prox, d.get("next_classes")
    assert _hora_rd(prox[0]["starts_at_utc"]) == "6:00 p. m.", prox[0]["starts_at_utc"]

    # API estudiante: calendario
    r = await c.get("/student/calendar", headers=headers_student)
    evs = r.json() if isinstance(r.json(), list) else r.json().get("events", [])
    clases = [e for e in evs if "prueba" in (e.get("title") or "")]
    assert clases, evs
    assert _hora_rd(clases[0]["starts_at"]) == "6:00 p. m.", clases[0]


@pytest.mark.asyncio(loop_scope="module")
async def test_agendar_con_offset_rd(env):
    await _agendar(env, env["s1"], env["H1"], "2026-12-26T18:00:00-04:00")
    await _verificar(env, env["s1"], env["H1"])


@pytest.mark.asyncio(loop_scope="module")
async def test_agendar_con_z_utc(env):
    await _agendar(env, env["s2"], env["H2"], "2026-12-26T22:00:00Z")
    await _verificar(env, env["s2"], env["H2"])


def test_iso_utc_helper():
    assert iso_utc(None) is None
    assert iso_utc(datetime(2026, 12, 26, 22, 0)) == "2026-12-26T22:00:00+00:00"
    assert iso_utc(datetime(2026, 12, 26, 18, 0, tzinfo=RD)) == "2026-12-26T22:00:00+00:00"
