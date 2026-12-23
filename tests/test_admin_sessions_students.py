"""Admin → Clases: estudiantes (con teléfono) y hora con zona UTC.

GET /admin/sessions debe devolver, además de todo lo de antes, la lista
`students` [{id, name, phone}] de cada clase, con la misma regla que los
avisos (destinatarios_de_clase): privada/prueba, serie con inscritos activos,
estudiantes concretos y clase por nivel. Y `starts_at_utc` con zona UTC
explícita (+00:00), también en SQLite.

Corre sobre SQLite temporal por defecto. PostgreSQL:
  ADMIN_SESS_DATABASE_URL=postgresql+asyncpg://... pytest tests/test_admin_sessions_students.py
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

if os.environ.get("ADMIN_SESS_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["ADMIN_SESS_DATABASE_URL"]
else:
    _TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_adminsess_", suffix=".db", delete=False)
    _TMP_DB.close()
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-adminsess-very-long-1234567890")

from sqlalchemy import select
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (
    User, UserRole, Student, Teacher, Course, Level, TrialClass, ClassSession,
    ClassSeries, Enrollment, Modality,
)
from app.models.placement_booking import SessionAudience

BASE = datetime(2027, 3, 1, 22, 0, tzinfo=timezone.utc)  # 6:00 p. m. RD


def _sesion(titulo, horas, course_id, level_id, teacher_id, **kw):
    ini = BASE + timedelta(hours=horas)
    return ClassSession(
        title=titulo, modality=Modality.online, starts_at_utc=ini, ends_at_utc=ini + timedelta(hours=1),
        course_id=course_id, level_id=level_id, teacher_id=teacher_id, video_provider="dorismon", **kw,
    )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        pw_a = hash_password("AdminPass123!")
        admin = User(email="admin.as@dorismon.do", full_name="Admin", password_hash=pw_a,
                     role=UserRole.super_admin, is_active=True)
        teacher = User(email="prof.as@dorismon.do", full_name="Prof", password_hash=pw_a,
                       role=UserRole.teacher, is_active=True)
        datos = [
            ("ana", "Ana Pérez", "8095550101"),
            ("beto", "Beto Gómez", None),
            ("carla", "Carla Ruiz", "8295550103"),
            ("dario", "Darío Soto", "8495550104"),
            ("elena", "Elena Marte", "8095550105"),   # inscrita pero inactiva en la serie
            ("prueba", "Paula Prueba", "8095550106"),
        ]
        est = {k: User(email=f"{k}.as@dorismon.do", full_name=n, phone=p,
                       password_hash=pw_a, role=UserRole.student, is_active=True)
               for k, n, p in datos}
        db.add_all([admin, teacher, *est.values()])
        await db.flush()
        db.add(Teacher(user_id=teacher.id))
        for u in est.values():
            db.add(Student(user_id=u.id, placement_done=True))
        c = Course(code="EN-AS", name="Inglés", is_active=True)
        db.add(c)
        await db.flush()
        lv = Level(course_id=c.id, code="B1", name="Intermedio", order_index=3)
        lv2 = Level(course_id=c.id, code="A2", name="Básico", order_index=2)
        db.add_all([lv, lv2])
        await db.flush()

        serie = ClassSeries(name="B1 Noche", course_id=c.id, level_id=lv.id, teacher_id=teacher.id,
                            days_of_week="mon,wed", start_time_hhmm="19:00", is_active=True,
                            start_date=BASE.date(), modality=Modality.online)
        db.add(serie)
        await db.flush()

        # Inscripciones: nivel B1 con este profesor
        db.add(Enrollment(student_id=est["ana"].id, course_id=c.id, level_id=lv.id,
                          teacher_id=teacher.id, series_id=serie.id, is_active=True))
        db.add(Enrollment(student_id=est["beto"].id, course_id=c.id, level_id=lv.id,
                          teacher_id=teacher.id, series_id=serie.id, is_active=True))
        db.add(Enrollment(student_id=est["elena"].id, course_id=c.id, level_id=lv.id,
                          teacher_id=teacher.id, series_id=serie.id, is_active=False))
        # Nivel A2 (clase por nivel, sin serie)
        db.add(Enrollment(student_id=est["carla"].id, course_id=c.id, level_id=lv2.id,
                          teacher_id=teacher.id, is_active=True))
        db.add(Enrollment(student_id=est["dario"].id, course_id=c.id, level_id=lv2.id,
                          teacher_id=teacher.id, is_active=True))

        ids = {"teacher": teacher.id, "course": c.id, "level": lv.id, "level2": lv2.id,
               **{"stu_" + k: u.id for k, u in est.items()}}

        privada = _sesion("Privada Ana", 0, c.id, lv.id, teacher.id, student_id=est["ana"].id)
        prueba = _sesion("🎁 Clase de prueba", 2, c.id, lv.id, teacher.id, student_id=est["prueba"].id,
                         counts_for_progress=False)
        de_serie = _sesion("Serie B1", 4, c.id, lv.id, teacher.id, series_id=serie.id)
        concretos = _sesion("Refuerzo", 6, c.id, lv.id, teacher.id)
        nivel = _sesion("Clase A2", 8, c.id, lv2.id, teacher.id)
        db.add_all([privada, prueba, de_serie, concretos, nivel])
        await db.flush()
        db.add(TrialClass(student_id=est["prueba"].id, status="scheduled", session_id=prueba.id,
                          scheduled_at=prueba.starts_at_utc, teacher_id=teacher.id))
        db.add(SessionAudience(session_id=concretos.id, student_id=est["carla"].id))
        db.add(SessionAudience(session_id=concretos.id, student_id=est["dario"].id))
        await db.commit()
        ids.update({"privada": privada.id, "prueba": prueba.id, "serie": de_serie.id,
                    "concretos": concretos.id, "nivel": nivel.id})

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/auth/login", json={"email": "admin.as@dorismon.do", "password": "AdminPass123!"})
        assert r.status_code == 200, r.text
        ids["client"] = client
        ids["AH"] = {"Authorization": f"Bearer {r.json()['access_token']}"}
        r = await client.get("/admin/sessions?filter_period=all&limit=200", headers=ids["AH"])
        assert r.status_code == 200, r.text
        ids["items"] = {i["id"]: i for i in r.json()["items"]}
        yield ids


def _por_id(lista):
    return {e["id"]: e for e in lista}


@pytest.mark.asyncio(loop_scope="module")
async def test_privada_trae_estudiante_con_telefono(env):
    fila = env["items"][env["privada"]]
    assert fila["students"] == [{"id": env["stu_ana"], "name": "Ana Pérez", "phone": "8095550101"}]
    assert fila["is_private"] is True


@pytest.mark.asyncio(loop_scope="module")
async def test_prueba_trae_estudiante_con_telefono(env):
    fila = env["items"][env["prueba"]]
    assert fila["kind"] == "trial"
    assert fila["students"] == [{"id": env["stu_prueba"], "name": "Paula Prueba", "phone": "8095550106"}]


@pytest.mark.asyncio(loop_scope="module")
async def test_estudiantes_concretos_varios(env):
    fila = env["items"][env["concretos"]]
    ids = [e["id"] for e in fila["students"]]
    assert ids == [env["stu_carla"], env["stu_dario"]]  # orden por nombre, sin duplicados
    assert _por_id(fila["students"])[env["stu_carla"]]["phone"] == "8295550103"
    assert fila["audience_count"] == 2


@pytest.mark.asyncio(loop_scope="module")
async def test_serie_solo_inscritos_activos(env):
    fila = env["items"][env["serie"]]
    ids = {e["id"] for e in fila["students"]}
    assert ids == {env["stu_ana"], env["stu_beto"]}
    assert _por_id(fila["students"])[env["stu_beto"]]["phone"] is None


@pytest.mark.asyncio(loop_scope="module")
async def test_clase_por_nivel(env):
    fila = env["items"][env["nivel"]]
    assert {e["id"] for e in fila["students"]} == {env["stu_carla"], env["stu_dario"]}
    for e in fila["students"]:
        assert set(e) == {"id", "name", "phone"}


@pytest.mark.asyncio(loop_scope="module")
async def test_starts_at_con_zona_utc(env):
    for fila in env["items"].values():
        s = fila["starts_at_utc"]
        assert s.endswith("+00:00") or s.endswith("Z"), s
    assert env["items"][env["privada"]]["starts_at_utc"] == "2027-03-01T22:00:00+00:00"


@pytest.mark.asyncio(loop_scope="module")
async def test_contrato_anterior_intacto(env):
    fila = env["items"][env["serie"]]
    for k in ("id", "title", "modality", "starts_at_utc", "ends_at_utc", "teacher_id", "teacher_name",
              "course_id", "course_name", "level_id", "level_code", "status", "is_open_event",
              "is_private", "series_id", "is_trial", "kind", "video_provider", "audience_count"):
        assert k in fila, k
    assert fila["audience_count"] == 0
