"""Visibilidad de la foto de perfil para los usuarios.

Comprueba que los endpoints donde estudiantes, profesores y admin ven a otras
personas devuelven su foto (avatar_url / teacher_avatar_url / from_avatar_url /
to_avatar_url):
- Mensajes: /messages/inbox, /messages/sent, /messages/contacts, /messages/admin/tickets
- Estudiante: /student/dashboard (matrículas y próximas clases), /student/courses,
  /progress/my-course (próxima clase), /events/
- Profesor: /teacher/my-students, /teacher/my-students-by-level,
  /teacher/sessions/{id}/attendance
- Admin: /admin/teachers-schedule, /admin/teacher-payments, /admin/certification-candidates

Corre sobre SQLite temporal por defecto. PostgreSQL:
  AVATAR_DATABASE_URL=postgresql+asyncpg://... pytest tests/test_avatar_visibility.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import pytest
import pytest_asyncio
import httpx

if os.environ.get("AVATAR_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["AVATAR_DATABASE_URL"]
else:
    _TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_avatarvis_", suffix=".db", delete=False)
    _TMP_DB.close()
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-avatar-very-long-1234567890")

from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (User, UserRole, Student, Teacher, Enrollment, Course, Level,
                        ClassSession, Message, Modality)

FOTO_PROFE = "https://res.cloudinary.com/dorismon-test/image/upload/dorismon/avatars/profe.jpg"
FOTO_EST = "https://res.cloudinary.com/dorismon-test/image/upload/dorismon/avatars/ana.jpg"
FOTO_ADMIN = "https://res.cloudinary.com/dorismon-test/image/upload/dorismon/avatars/admin.jpg"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    now = datetime.now(timezone.utc)
    async with SessionLocal() as db:
        pw = hash_password("Clave123!")
        admin = User(email="admin.vis@dorismon.do", full_name="Admin Vis", password_hash=pw,
                     role=UserRole.super_admin, is_active=True, avatar_url=FOTO_ADMIN)
        teacher = User(email="prof.vis@dorismon.do", full_name="Profe Vis", password_hash=pw,
                       role=UserRole.teacher, is_active=True, avatar_url=FOTO_PROFE)
        stu = User(email="ana.vis@dorismon.do", full_name="Ana Vis", phone="8095550101",
                   password_hash=pw, role=UserRole.student, is_active=True, avatar_url=FOTO_EST)
        db.add_all([admin, teacher, stu])
        await db.flush()
        db.add_all([Student(user_id=stu.id, placement_done=True), Teacher(user_id=teacher.id)])
        await db.flush()
        c = Course(code="EN-VIS", name="Inglés", is_active=True)
        db.add(c)
        await db.flush()
        lv = Level(course_id=c.id, code="B1", name="Intermedio", order_index=3)
        db.add(lv)
        await db.flush()
        db.add(Enrollment(student_id=stu.id, teacher_id=teacher.id, course_id=c.id,
                          level_id=lv.id, is_active=True))
        ses = ClassSession(course_id=c.id, level_id=lv.id, teacher_id=teacher.id,
                           title="Clase visibilidad", modality=Modality.online,
                           starts_at_utc=now + timedelta(hours=20),
                           ends_at_utc=now + timedelta(hours=21))
        db.add(ses)
        db.add_all([
            Message(from_user_id=teacher.id, to_user_id=stu.id, subject="Hola Ana", body="Nos vemos"),
            Message(from_user_id=stu.id, to_user_id=teacher.id, subject="Hola profe", body="Gracias"),
            Message(from_user_id=stu.id, to_user_id=admin.id, subject="Ayuda", body="Ticket", is_ticket=True),
        ])
        await db.commit()
        ids = {"stu": stu.id, "teacher": teacher.id, "admin": admin.id, "ses": ses.id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def login(email):
            r = await client.post("/auth/login", json={"email": email, "password": "Clave123!"})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["SH"] = await login("ana.vis@dorismon.do")
        ids["TH"] = await login("prof.vis@dorismon.do")
        ids["AH"] = await login("admin.vis@dorismon.do")
        yield ids


async def _get(env, path, hdr):
    r = await env["client"].get(path, headers=hdr)
    assert r.status_code == 200, f"{path}: {r.status_code} {r.text}"
    return r.json()


def _lista(d, *claves):
    if isinstance(d, list):
        return d
    for k in claves:
        if isinstance(d.get(k), list):
            return d[k]
    return []


@pytest.mark.asyncio(loop_scope="module")
async def test_mensajes_incluyen_foto(env):
    inbox = await _get(env, "/messages/inbox", env["SH"])
    m = next(x for x in inbox if x["from_user_id"] == env["teacher"])
    assert m["from_avatar_url"] == FOTO_PROFE

    sent = await _get(env, "/messages/sent", env["SH"])
    m = next(x for x in sent if x["to_user_id"] == env["teacher"])
    assert m["to_avatar_url"] == FOTO_PROFE
    assert "to_gender" in m

    contactos = await _get(env, "/messages/contacts", env["SH"])
    profe = next(x for x in contactos if x["user_id"] == env["teacher"])
    assert profe["avatar_url"] == FOTO_PROFE
    admin = next(x for x in contactos if x["user_id"] == env["admin"])
    assert admin["avatar_url"] == FOTO_ADMIN

    contactos_t = await _get(env, "/messages/contacts", env["TH"])
    est = next(x for x in contactos_t if x["user_id"] == env["stu"])
    assert est["avatar_url"] == FOTO_EST

    tickets = _lista(await _get(env, "/messages/admin/tickets", env["AH"]), "items", "tickets")
    t = next(x for x in tickets if x["from_user_id"] == env["stu"])
    assert t["from_avatar_url"] == FOTO_EST


@pytest.mark.asyncio(loop_scope="module")
async def test_estudiante_ve_foto_del_profesor(env):
    d = await _get(env, "/student/dashboard", env["SH"])
    enr = [e for e in d.get("enrollments", []) if e.get("teacher_id") == env["teacher"]]
    assert enr and all(e["teacher_avatar_url"] == FOTO_PROFE for e in enr)
    clases = [c for c in d.get("next_classes", []) if c["id"] == env["ses"]]
    assert clases, d.get("next_classes")
    assert clases[0]["teacher_avatar_url"] == FOTO_PROFE

    cursos = _lista(await _get(env, "/student/courses", env["SH"]), "items", "courses")
    assert cursos and any(c.get("teacher_avatar_url") == FOTO_PROFE for c in cursos)

    p = await _get(env, "/progress/my-course", env["SH"])
    sesiones = []
    if p.get("next_session"):
        sesiones.append(p["next_session"])
    sesiones += p.get("next_classes") or []
    con_profe = [s for s in sesiones if s.get("teacher_name")]
    assert con_profe, p.keys()
    assert all(s.get("teacher_avatar_url") == FOTO_PROFE for s in con_profe)


@pytest.mark.asyncio(loop_scope="module")
async def test_profesor_ve_foto_de_estudiantes(env):
    mine = _lista(await _get(env, "/teacher/my-students", env["TH"]), "items", "students")
    s = next(x for x in mine if x["student_id"] == env["stu"])
    assert s["avatar_url"] == FOTO_EST

    grupos = _lista(await _get(env, "/teacher/my-students-by-level", env["TH"]), "items")
    st = next(x for g in grupos for x in g["students"] if x["id"] == env["stu"])
    assert st["avatar_url"] == FOTO_EST

    att = await _get(env, f"/teacher/sessions/{env['ses']}/attendance", env["TH"])
    st = next(x for x in att["students"] if x["student_id"] == env["stu"])
    assert st["avatar_url"] == FOTO_EST

    td = await _get(env, "/teacher/dashboard", env["TH"])
    assert td["user"]["avatar_url"] == FOTO_PROFE


@pytest.mark.asyncio(loop_scope="module")
async def test_admin_ve_fotos(env):
    sch = await _get(env, "/admin/teachers-schedule", env["AH"])
    t = next(x for x in sch["teachers"] if x["teacher_id"] == env["teacher"])
    assert t["teacher_avatar_url"] == FOTO_PROFE

    pays = _lista(await _get(env, "/admin/teacher-payments", env["AH"]), "items", "teachers", "payments")
    tp = [x for x in pays if x.get("teacher_id") == env["teacher"]]
    for x in tp:
        assert x["avatar_url"] == FOTO_PROFE

    cands = _lista(await _get(env, "/admin/certification-candidates", env["AH"]), "items", "candidates")
    for x in cands:
        assert "avatar_url" in x
