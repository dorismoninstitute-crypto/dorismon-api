"""Recordatorios automáticos: hora RD, audiencia 1-a-1 en tareas, quizzes por
vencer y planificador interno.
"""
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone as tz
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import pytest
import pytest_asyncio
import httpx

_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_recordatorios_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ["REMINDER_CRON_SECRET"] = "secreto-cron-pruebas"
os.environ.setdefault("SECRET_KEY", "test-secret-key-recordatorios-very-long-1234567890")

from sqlalchemy import select
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (User, UserRole, Student, Teacher, Enrollment, Course, Level,
                        ClassSeries, Modality, Notification, ActivityAudience, ClassSession,
                        SessionStatus, Assignment, AssignmentSubmission, Quiz, QuizAttempt)
from app.services import recordatorios as rec

PW = "Clave123!"
CRON = {"X-Cron-Secret": "secreto-cron-pruebas"}
M = pytest.mark.asyncio(loop_scope="module")


async def _usuario(db, email, nombre, rol):
    u = User(email=email, full_name=nombre, password_hash=hash_password(PW), role=rol,
             is_active=True, email_verified=True)
    db.add(u)
    await db.flush()
    return u


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        profe = await _usuario(db, "profe.rec@dorismon.do", "Profe Rec", UserRole.teacher)
        ana = await _usuario(db, "ana.rec@dorismon.do", "Ana Recordada", UserRole.student)
        beto = await _usuario(db, "beto.rec@dorismon.do", "Beto Mismo Nivel", UserRole.student)
        caro = await _usuario(db, "caro.rec@dorismon.do", "Caro Otro Grupo", UserRole.student)
        db.add(Teacher(user_id=profe.id))
        db.add_all([Student(user_id=s.id, placement_done=True) for s in (ana, beto, caro)])
        await db.flush()
        c = Course(code="EN-REC", name="Inglés", is_active=True)
        db.add(c)
        await db.flush()
        lv = Level(course_id=c.id, code="B1", name="Intermedio", order_index=3)
        db.add(lv)
        await db.flush()
        ga = ClassSeries(name="B1 Mañana", course_id=c.id, level_id=lv.id, teacher_id=profe.id,
                         days_of_week="mon,wed", start_time_hhmm="08:00", start_date=date.today(),
                         modality=Modality.online)
        gb = ClassSeries(name="B1 Noche", course_id=c.id, level_id=lv.id, teacher_id=profe.id,
                         days_of_week="tue,thu", start_time_hhmm="19:00", start_date=date.today(),
                         modality=Modality.online)
        db.add_all([ga, gb])
        await db.flush()
        db.add_all([
            Enrollment(student_id=ana.id, teacher_id=profe.id, course_id=c.id, level_id=lv.id,
                       series_id=ga.id, is_active=True),
            Enrollment(student_id=beto.id, teacher_id=profe.id, course_id=c.id, level_id=lv.id,
                       series_id=ga.id, is_active=True),
            Enrollment(student_id=caro.id, teacher_id=profe.id, course_id=c.id, level_id=lv.id,
                       series_id=gb.id, is_active=True),
        ])
        await db.commit()
        ids = {"course": c.id, "level": lv.id, "ga": ga.id, "gb": gb.id,
               "ana": ana.id, "beto": beto.id, "caro": caro.id, "profe": profe.id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ids["client"] = client
        yield ids


async def _barrido(env, secret=CRON):
    r = await env["client"].post("/admin/send-class-reminders", headers=secret)
    return r


async def _avisos(user_id, link):
    async with SessionLocal() as db:
        return (await db.execute(select(Notification).where(
            Notification.user_id == user_id, Notification.link == link))).scalars().all()


# ───────────────────────── Hora RD en el correo de 24 h ─────────────────────────

def test_formato_hora_rd_convierte_utc():
    # 01:30 UTC del 26/12 = 9:30 PM del 25/12 en RD (UTC-4)
    utc = datetime(2026, 12, 26, 1, 30, tzinfo=tz.utc)
    assert rec.formatear_hora_rd(utc) == "25/12/2026 a las 9:30 PM (hora RD)"
    # SQLite devuelve fechas sin zona: se asumen UTC
    assert rec.formatear_hora_rd(datetime(2026, 12, 26, 1, 30)) == "25/12/2026 a las 9:30 PM (hora RD)"
    assert rec.formatear_hora_rd(utc, con_fecha=False) == "9:30 PM"


@M
async def test_correo_24h_muestra_hora_rd(env, monkeypatch):
    enviados = []

    async def fake_email(**kw):
        enviados.append(kw)
        return True

    monkeypatch.setattr("app.services.email_service.send_class_reminder_24h_email", fake_email)
    # Clase dentro de ~24 h, fijada a las 01:30 UTC para que en RD sea el día anterior 9:30 PM
    base = datetime.now(tz.utc) + timedelta(hours=24)
    inicio = base.replace(minute=30, second=0, microsecond=0)
    if not (datetime.now(tz.utc) + timedelta(hours=23) <= inicio <= datetime.now(tz.utc) + timedelta(hours=25)):
        inicio = base.replace(second=0, microsecond=0)
    async with SessionLocal() as db:
        s = ClassSession(course_id=env["course"], level_id=env["level"], teacher_id=env["profe"],
                         title="Clase nocturna RD", modality=Modality.online, series_id=env["ga"],
                         starts_at_utc=inicio, ends_at_utc=inicio + timedelta(hours=1),
                         status=SessionStatus.scheduled)
        db.add(s)
        await db.commit()
        sid = s.id

    r = await _barrido(env)
    assert r.status_code == 200, r.text
    esperado = rec.formatear_hora_rd(inicio)
    mios = [e for e in enviados if e["class_title"] == "Clase nocturna RD"]
    assert mios, "no se envió el correo de 24 h"
    for e in mios:
        assert e["when_local"] == esperado
        assert "UTC" not in e["when_local"]
        assert "(hora RD)" in e["when_local"]
    # La hora mostrada es la de RD (4 h menos que UTC)
    rd = inicio.astimezone(rec.RD)
    assert rd.strftime("%I:%M %p").lstrip("0") in mios[0]["when_local"]
    async with SessionLocal() as db:
        n = (await db.execute(select(Notification).where(
            Notification.link == f"/dashboard/student/sessions/{sid}"))).scalars().all()
    assert n and all("(hora RD)" in (x.body or "") for x in n)

    # Segundo barrido: no se repite (deduplicación por reminder_24h_sent_at)
    enviados.clear()
    r = await _barrido(env)
    assert r.status_code == 200
    assert not [e for e in enviados if e["class_title"] == "Clase nocturna RD"]


@M
async def test_endpoint_sigue_protegido(env):
    r = await _barrido(env, secret={})
    assert r.status_code == 401
    r = await _barrido(env, secret={"X-Cron-Secret": "malo"})
    assert r.status_code == 401


# ───────────────────────── Tareas 1-a-1 ─────────────────────────

@M
async def test_recordatorio_tarea_respeta_audiencia_individual(env):
    due = datetime.now(tz.utc) + timedelta(hours=24)
    async with SessionLocal() as db:
        individual = Assignment(teacher_id=env["profe"], level_id=env["level"],
                                title="Tarea solo para Ana", due_at=due)
        grupo = Assignment(teacher_id=env["profe"], level_id=env["level"], series_id=env["gb"],
                           title="Tarea grupo noche", due_at=due)
        vista = Assignment(teacher_id=env["profe"], level_id=env["level"],
                           title="Tarea solo para Beto ya vista", due_at=due)
        db.add_all([individual, grupo, vista])
        await db.flush()
        db.add(ActivityAudience(activity_type="assignment", activity_id=individual.id, student_id=env["ana"]))
        db.add(ActivityAudience(activity_type="assignment", activity_id=vista.id, student_id=env["beto"]))
        # Beto la abrió pero NO la entregó: igual debe recibir el recordatorio
        db.add(AssignmentSubmission(assignment_id=vista.id, student_id=env["beto"],
                                    viewed_at=datetime.now(tz.utc)))
        await db.commit()
        iid, gid, vid = individual.id, grupo.id, vista.id

    r = await _barrido(env)
    assert r.status_code == 200, r.text

    assert len(await _avisos(env["ana"], f"taskrem:{iid}")) == 1
    assert await _avisos(env["beto"], f"taskrem:{iid}") == []
    assert await _avisos(env["caro"], f"taskrem:{iid}") == []

    # Grupo: solo el grupo B
    assert len(await _avisos(env["caro"], f"taskrem:{gid}")) == 1
    assert await _avisos(env["ana"], f"taskrem:{gid}") == []
    assert await _avisos(env["beto"], f"taskrem:{gid}") == []

    assert len(await _avisos(env["beto"], f"taskrem:{vid}")) == 1
    assert await _avisos(env["ana"], f"taskrem:{vid}") == []

    # Segundo barrido: sin duplicados
    await _barrido(env)
    assert len(await _avisos(env["ana"], f"taskrem:{iid}")) == 1
    assert len(await _avisos(env["caro"], f"taskrem:{gid}")) == 1


# ───────────────────────── Quizzes por vencer ─────────────────────────

@M
async def test_recordatorio_quiz_audiencia_entregados_y_deduplicacion(env):
    due = datetime.now(tz.utc) + timedelta(hours=20)
    async with SessionLocal() as db:
        q1 = Quiz(teacher_id=env["profe"], level_id=env["level"], title="Quiz solo Ana",
                  is_published=True, due_at=due)
        q2 = Quiz(teacher_id=env["profe"], level_id=env["level"], title="Quiz todo el nivel",
                  is_published=True, due_at=due)
        q3 = Quiz(teacher_id=env["profe"], level_id=env["level"], title="Quiz sin publicar",
                  is_published=False, due_at=due)
        q4 = Quiz(teacher_id=env["profe"], level_id=env["level"], title="Quiz sin fecha",
                  is_published=True)
        q5 = Quiz(teacher_id=env["profe"], level_id=env["level"], title="Quiz lejano",
                  is_published=True, due_at=datetime.now(tz.utc) + timedelta(hours=72))
        db.add_all([q1, q2, q3, q4, q5])
        await db.flush()
        db.add(ActivityAudience(activity_type="quiz", activity_id=q1.id, student_id=env["ana"]))
        # Beto ya entregó el quiz del nivel
        db.add(QuizAttempt(quiz_id=q2.id, student_id=env["beto"], score=80, passed=True,
                           submitted_at=datetime.now(tz.utc)))
        await db.commit()
        ids = [q.id for q in (q1, q2, q3, q4, q5)]
    q1, q2, q3, q4, q5 = ids

    r = await _barrido(env)
    assert r.status_code == 200, r.text
    assert "quiz_reminders" in r.json()

    assert len(await _avisos(env["ana"], f"quizrem:{q1}")) == 1
    assert await _avisos(env["beto"], f"quizrem:{q1}") == []
    assert await _avisos(env["caro"], f"quizrem:{q1}") == []

    assert len(await _avisos(env["ana"], f"quizrem:{q2}")) == 1
    assert len(await _avisos(env["caro"], f"quizrem:{q2}")) == 1
    assert await _avisos(env["beto"], f"quizrem:{q2}") == []  # ya lo entregó

    for q in (q3, q4, q5):
        for s in ("ana", "beto", "caro"):
            assert await _avisos(env[s], f"quizrem:{q}") == []

    aviso = (await _avisos(env["ana"], f"quizrem:{q1}"))[0]
    assert "(hora RD)" in aviso.body

    # Segundo barrido: nadie recibe el aviso dos veces
    await _barrido(env)
    assert len(await _avisos(env["ana"], f"quizrem:{q1}")) == 1
    assert len(await _avisos(env["ana"], f"quizrem:{q2}")) == 1
    assert len(await _avisos(env["caro"], f"quizrem:{q2}")) == 1


@M
async def test_crear_quiz_con_fecha_limite(env):
    c = env["client"]
    r = await c.post("/auth/login", json={"email": "profe.rec@dorismon.do", "password": PW})
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await c.post("/teacher/quizzes", headers=h, json={
        "title": "Quiz con fecha", "level_id": env["level"], "due_at": "2026-12-30T19:00:00",
        "questions": [{"type": "true_false", "statement": "I am", "correct_answer": "True", "points": 10}],
    })
    assert r.status_code == 201, r.text
    async with SessionLocal() as db:
        q = await db.get(Quiz, r.json()["id"])
        d = q.due_at if q.due_at.tzinfo else q.due_at.replace(tzinfo=tz.utc)
    # 19:00 RD = 23:00 UTC
    assert d.astimezone(tz.utc).hour == 23
    r = await c.get("/teacher/quizzes", headers=h)
    assert r.status_code == 200
    items = r.json() if isinstance(r.json(), list) else r.json().get("items", [])
    assert any(i["title"] == "Quiz con fecha" and i.get("due_at") for i in items)


# ───────────────────────── Planificador interno ─────────────────────────

def test_planificador_apagado_en_tests(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "test")
    assert rec.planificador_habilitado() is False
    assert rec.iniciar_planificador() is None


def test_planificador_encendido_en_produccion(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("REMINDER_SCHEDULER_ENABLED", raising=False)
    assert rec.planificador_habilitado() is True
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    assert rec.planificador_habilitado() is False


def test_intervalo_configurable(monkeypatch):
    monkeypatch.delenv("REMINDER_INTERVAL_MINUTES", raising=False)
    assert rec.intervalo_recordatorios_minutos() == 15
    monkeypatch.setenv("REMINDER_INTERVAL_MINUTES", "30")
    assert rec.intervalo_recordatorios_minutos() == 30
    monkeypatch.setenv("REMINDER_INTERVAL_MINUTES", "abc")
    assert rec.intervalo_recordatorios_minutos() == 15
    monkeypatch.setenv("REMINDER_INTERVAL_MINUTES", "0")
    assert rec.intervalo_recordatorios_minutos() == 15


@M
async def test_lifespan_no_arranca_bucle_en_tests(monkeypatch):
    llamadas = []
    original = rec.bucle_recordatorios

    async def espia(*a, **k):
        llamadas.append(1)
        return await original(*a, **k)

    monkeypatch.setattr(rec, "bucle_recordatorios", espia)
    async with app.router.lifespan_context(app):
        pass
    assert llamadas == []
