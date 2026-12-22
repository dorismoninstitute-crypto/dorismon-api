"""Mejora clases de prueba: teléfono/WhatsApp y datos de video en el listado admin.

Base SQLite temporal, sin tocar producción.
Ejecutar: pytest tests/test_trial_whatsapp_video.py -v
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

_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_trialwa_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-trialwa-very-long-1234567890")

from sqlalchemy import select
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import User, UserRole, Student, Teacher, Course, Level, TrialClass, ClassSession


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        admin = User(email="admin.tw@dorismon.do", full_name="Admin", password_hash=hash_password("AdminPass123!"),
                     role=UserRole.super_admin, is_active=True)
        teacher = User(email="prof.tw@dorismon.do", full_name="Prof", password_hash=hash_password("ProfPass123!"),
                       role=UserRole.teacher, is_active=True)
        s1 = User(email="s1.tw@dorismon.do", full_name="Ana", password_hash=hash_password("StuPass123!"),
                  role=UserRole.student, is_active=True, phone="809-111-2222")
        s2 = User(email="s2.tw@dorismon.do", full_name="Beto", password_hash=hash_password("StuPass123!"),
                  role=UserRole.student, is_active=True, phone="829-333-4444")
        s3 = User(email="s3.tw@dorismon.do", full_name="Carla", password_hash=hash_password("StuPass123!"),
                  role=UserRole.student, is_active=True, phone="849-555-6666")
        s4 = User(email="s4.tw@dorismon.do", full_name="Dario", password_hash=hash_password("StuPass123!"),
                  role=UserRole.student, is_active=True)
        db.add_all([admin, teacher, s1, s2, s3, s4])
        await db.flush()
        db.add(Teacher(user_id=teacher.id))
        for s in (s1, s2, s3, s4):
            db.add(Student(user_id=s.id, placement_done=False))
        c = Course(code="EN-GEN", name="Inglés General", is_active=True)
        db.add(c)
        await db.flush()
        db.add(Level(course_id=c.id, code="A1", name="Principiante", order_index=1))
        await db.commit()
        ids = {"teacher": teacher.id, "s1": s1.id, "s2": s2.id, "s3": s3.id, "s4": s4.id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def tok(email, pw):
            r = await client.post("/auth/login", json={"email": email, "password": pw})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["AH"] = await tok("admin.tw@dorismon.do", "AdminPass123!")
        ids["H1"] = await tok("s1.tw@dorismon.do", "StuPass123!")
        ids["H2"] = await tok("s2.tw@dorismon.do", "StuPass123!")
        ids["H3"] = await tok("s3.tw@dorismon.do", "StuPass123!")
        ids["H4"] = await tok("s4.tw@dorismon.do", "StuPass123!")
        yield ids


async def _phone(uid):
    async with SessionLocal() as db:
        return (await db.get(User, uid)).phone


async def _trial_row(client, admin_h, sid):
    r = await client.get("/admin/trial-classes?status=all", headers=admin_h)
    assert r.status_code == 200, r.text
    return next(t for t in r.json() if t["student_id"] == sid)


@pytest.mark.asyncio(loop_scope="module")
async def test_request_saves_optional_whatsapp(env):
    c = env["client"]
    r = await c.post("/payments/trial-class/request", headers=env["H1"],
                     json={"modality": "online", "phone": " 809 777 8888 "})
    assert r.status_code == 201, r.text
    assert await _phone(env["s1"]) == "809 777 8888"
    row = await _trial_row(c, env["AH"], env["s1"])
    assert row["student_phone"] == "809 777 8888"
    assert row["video_provider"] is None and row["meeting_url"] is None


@pytest.mark.asyncio(loop_scope="module")
async def test_request_without_phone_keeps_existing(env):
    c = env["client"]
    r = await c.post("/payments/trial-class/request", headers=env["H2"], json={"modality": "online"})
    assert r.status_code == 201, r.text
    assert await _phone(env["s2"]) == "829-333-4444"


@pytest.mark.asyncio(loop_scope="module")
async def test_request_empty_phone_keeps_existing(env):
    c = env["client"]
    r = await c.post("/payments/trial-class/request", headers=env["H3"], json={"modality": "online", "phone": "   "})
    assert r.status_code == 201, r.text
    assert await _phone(env["s3"]) == "849-555-6666"


@pytest.mark.asyncio(loop_scope="module")
async def test_request_invalid_phone_rejected(env):
    c = env["client"]
    r = await c.post("/payments/trial-class/request", headers=env["H4"],
                     json={"modality": "online", "phone": "<script>alert(1)<script-fin>"})
    assert r.status_code == 400, r.text
    async with SessionLocal() as db:
        tc = (await db.execute(select(TrialClass).where(TrialClass.student_id == env["s4"]))).scalar_one_or_none()
        assert tc is None


@pytest.mark.asyncio(loop_scope="module")
async def test_schedule_dorismon_and_meet_listed(env):
    c = env["client"]
    row1 = await _trial_row(c, env["AH"], env["s1"])
    r = await c.post(f"/admin/trial-classes/{row1['id']}/schedule", headers=env["AH"],
                     json={"teacher_id": env["teacher"], "scheduled_at": "2027-01-10T15:00:00-04:00",
                           "video_provider": "dorismon"})
    assert r.status_code == 200, r.text
    row1 = await _trial_row(c, env["AH"], env["s1"])
    assert row1["status"] == "scheduled"
    assert row1["video_provider"] == "dorismon"
    assert row1["meeting_url"] is None
    assert row1["session_id"]

    row2 = await _trial_row(c, env["AH"], env["s2"])
    r = await c.post(f"/admin/trial-classes/{row2['id']}/schedule", headers=env["AH"],
                     json={"teacher_id": env["teacher"], "scheduled_at": "2027-01-11T15:00:00-04:00",
                           "video_provider": "meet", "meeting_url": "https://meet.google.com/abc-defg-hij"})
    assert r.status_code == 200, r.text
    row2 = await _trial_row(c, env["AH"], env["s2"])
    assert row2["video_provider"] == "meet"
    assert row2["meeting_url"] == "https://meet.google.com/abc-defg-hij"
