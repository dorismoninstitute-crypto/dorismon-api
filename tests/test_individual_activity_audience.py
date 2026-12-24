"""Asignación individual (1-a-1 o varios estudiantes) de Tareas y Quizzes.

Escenario: un profesor, un nivel, dos grupos (A y B) y un estudiante de clase
privada 1-a-1 sin grupo. Otro profesor con su propio estudiante.

SQLite temporal por defecto. PostgreSQL:
  INDIVIDUAL_DATABASE_URL=postgresql+asyncpg://... pytest tests/test_individual_activity_audience.py
"""
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import pytest
import pytest_asyncio
import httpx

if os.environ.get("INDIVIDUAL_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["INDIVIDUAL_DATABASE_URL"]
else:
    _TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_individual_", suffix=".db", delete=False)
    _TMP_DB.close()
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-individual-very-long-1234567890")

from sqlalchemy import select
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (User, UserRole, Student, Teacher, Enrollment, Course, Level,
                        ClassSeries, Modality, Notification, ActivityAudience)

PW = "Clave123!"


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
        admin = await _usuario(db, "admin.ind@dorismon.do", "Admin Ind", UserRole.super_admin)
        profe = await _usuario(db, "profe.ind@dorismon.do", "Profe Ind", UserRole.teacher)
        otro = await _usuario(db, "otro.ind@dorismon.do", "Otro Profe", UserRole.teacher)
        ana = await _usuario(db, "ana.ind@dorismon.do", "Ana Beltré", UserRole.student)
        beto = await _usuario(db, "beto.ind@dorismon.do", "Beto Ruiz", UserRole.student)
        caro = await _usuario(db, "caro.ind@dorismon.do", "Caro Peña", UserRole.student)
        priv = await _usuario(db, "priv.ind@dorismon.do", "Dani Privado", UserRole.student)
        ajeno = await _usuario(db, "ajeno.ind@dorismon.do", "Eva Ajena", UserRole.student)
        db.add_all([Teacher(user_id=profe.id), Teacher(user_id=otro.id)])
        db.add_all([Student(user_id=s.id, placement_done=True) for s in (ana, beto, caro, priv, ajeno)])
        await db.flush()
        c = Course(code="EN-IND", name="Inglés", is_active=True)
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
            # clase privada 1-a-1: sin grupo
            Enrollment(student_id=priv.id, teacher_id=profe.id, course_id=c.id, level_id=lv.id,
                       series_id=None, is_active=True),
            Enrollment(student_id=ajeno.id, teacher_id=otro.id, course_id=c.id, level_id=lv.id,
                       series_id=None, is_active=True),
        ])
        await db.commit()
        ids = {"level": lv.id, "ga": ga.id, "gb": gb.id, "ana": ana.id, "beto": beto.id,
               "caro": caro.id, "priv": priv.id, "ajeno": ajeno.id, "profe": profe.id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def login(email):
            r = await client.post("/auth/login", json={"email": email, "password": PW})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["T"] = await login("profe.ind@dorismon.do")
        ids["ADM"] = await login("admin.ind@dorismon.do")
        for k, e in (("ANA", "ana"), ("BETO", "beto"), ("CARO", "caro"), ("PRIV", "priv"), ("AJENO", "ajeno")):
            ids[k] = await login(f"{e}.ind@dorismon.do")
        yield ids


async def _crear_tarea(env, **extra):
    body = {"title": extra.pop("title", "Tarea"), "level_id": env["level"], **extra}
    return await env["client"].post("/teacher/assignments", json=body, headers=env["T"])


async def _crear_quiz(env, **extra):
    body = {"title": extra.pop("title", "Quiz"), "level_id": env["level"],
            "questions": [{"type": "true_false", "statement": "I am", "correct_answer": "True", "points": 10}],
            **extra}
    return await env["client"].post("/teacher/quizzes", json=body, headers=env["T"])


async def _tareas(env, quien):
    r = await env["client"].get("/student/assignments", headers=env[quien])
    assert r.status_code == 200, r.text
    d = r.json()
    return {a["id"] for a in (d if isinstance(d, list) else d["items"])}


async def _quizzes(env, quien):
    r = await env["client"].get("/student/quizzes", headers=env[quien])
    assert r.status_code == 200, r.text
    d = r.json()
    return {q["id"] for q in (d if isinstance(d, list) else d["items"])}


async def _avisados(prefijo_titulo, titulo_actividad):
    """Destinatarios del aviso de actividad nueva (no cuenta avisos de entrega al profesor)."""
    async with SessionLocal() as db:
        filas = (await db.execute(select(Notification.user_id, Notification.title, Notification.body))).all()
    return {uid for uid, t, b in filas
            if (t or "").startswith(prefijo_titulo) and titulo_actividad in f"{t} {b}"}


TAREA = "Nueva tarea:"
QUIZ = "📝 Nuevo quiz disponible"


M = pytest.mark.asyncio(loop_scope="module")


@M
async def test_tarea_individual_un_estudiante(env):
    r = await _crear_tarea(env, title="Tarea solo Ana", student_ids=[env["ana"]])
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    assert aid in await _tareas(env, "ANA")
    for otro in ("BETO", "CARO", "PRIV", "AJENO"):
        assert aid not in await _tareas(env, otro), otro
        d = await env["client"].get(f"/student/assignments/{aid}", headers=env[otro])
        assert d.status_code == 404, (otro, d.text)
        s = await env["client"].post(f"/student/assignments/{aid}/submit", json={"content": "x"}, headers=env[otro])
        assert s.status_code == 404, (otro, s.text)
    s = await env["client"].post(f"/student/assignments/{aid}/submit", json={"content": "Hola"}, headers=env["ANA"])
    assert s.status_code == 200, s.text
    assert await _avisados(TAREA, "Tarea solo Ana") == {env["ana"]}
    async with SessionLocal() as db:
        filas = (await db.execute(select(ActivityAudience).where(
            ActivityAudience.activity_type == "assignment", ActivityAudience.activity_id == aid))).scalars().all()
    assert [f.student_id for f in filas] == [env["ana"]]


@M
async def test_tarea_individual_dos_estudiantes_incluido_privado_sin_grupo(env):
    # duplicados y espacios se limpian
    r = await _crear_tarea(env, title="Tarea Ana y Dani", series_id=env["gb"],
                           student_ids=[env["ana"], f" {env['priv']} ", env["ana"]])
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    assert aid in await _tareas(env, "ANA")
    assert aid in await _tareas(env, "PRIV")
    for otro in ("BETO", "CARO", "AJENO"):
        assert aid not in await _tareas(env, otro), otro
        s = await env["client"].post(f"/student/assignments/{aid}/submit", json={"content": "x"}, headers=env[otro])
        assert s.status_code == 404
    for quien in ("ANA", "PRIV"):
        s = await env["client"].post(f"/student/assignments/{aid}/submit", json={"content": "ok"}, headers=env[quien])
        assert s.status_code == 200, s.text
    assert await _avisados(TAREA, "Tarea Ana y Dani") == {env["ana"], env["priv"]}

    lista = (await env["client"].get("/teacher/assignments", headers=env["T"])).json()
    item = next(a for a in lista if a["id"] == aid)
    assert item["audience_type"] == "students"
    assert item["series_id"] is None  # individual no se mezcla con grupo
    assert item["audience_label"] == "Para 2 estudiantes"
    assert {s["id"] for s in item["audience_students"]} == {env["ana"], env["priv"]}
    assert {s["full_name"] for s in item["audience_students"]} == {"Ana Beltré", "Dani Privado"}
    uno = next(a for a in lista if a["title"] == "Tarea solo Ana")
    assert uno["audience_label"] == "Solo para Ana Beltré"


@M
async def test_quiz_individual_un_estudiante(env):
    r = await _crear_quiz(env, title="Quiz solo Dani", student_ids=[env["priv"]])
    assert r.status_code == 201, r.text
    qid = r.json()["id"]
    assert qid in await _quizzes(env, "PRIV")
    for otro in ("ANA", "BETO", "CARO", "AJENO"):
        assert qid not in await _quizzes(env, otro), otro
        d = await env["client"].get(f"/student/quizzes/{qid}", headers=env[otro])
        assert d.status_code == 404, (otro, d.text)
    d = await env["client"].get(f"/student/quizzes/{qid}", headers=env["PRIV"])
    assert d.status_code == 200, d.text
    preg = d.json()["questions"][0]["id"]
    malo = await env["client"].post(f"/student/quizzes/{qid}/submit",
                                   json={"answers": [{"question_id": preg, "answer": "True"}]}, headers=env["ANA"])
    assert malo.status_code == 404
    ok = await env["client"].post(f"/student/quizzes/{qid}/submit",
                                 json={"answers": [{"question_id": preg, "answer": "True"}]}, headers=env["PRIV"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["passed"] is True
    assert await _avisados(QUIZ, "Quiz solo Dani") == {env["priv"]}

    lista = (await env["client"].get("/teacher/quizzes", headers=env["T"])).json()
    item = next(q for q in lista if q["id"] == qid)
    assert item["audience_type"] == "students"
    assert item["audience_label"] == "Solo para Dani Privado"


@M
async def test_quiz_individual_dos_y_publicar_avisa_solo_asignados(env):
    r = await _crear_quiz(env, title="Quiz borrador dos", student_ids=[env["beto"], env["caro"]])
    assert r.status_code == 201, r.text
    qid = r.json()["id"]
    # despublicar y volver a publicar: el aviso sigue yendo solo a los asignados
    assert (await env["client"].post(f"/teacher/quizzes/{qid}/unpublish", headers=env["T"])).status_code == 200
    p = await env["client"].post(f"/teacher/quizzes/{qid}/publish", headers=env["T"])
    assert p.status_code == 200, p.text
    assert p.json()["notified"] == 2
    assert qid in await _quizzes(env, "BETO") and qid in await _quizzes(env, "CARO")
    for otro in ("ANA", "PRIV", "AJENO"):
        assert qid not in await _quizzes(env, otro)


@M
async def test_nivel_y_grupo_siguen_igual(env):
    r = await _crear_tarea(env, title="Tarea nivel")
    assert r.status_code == 201, r.text
    nivel = r.json()["id"]
    r = await _crear_tarea(env, title="Tarea grupo A", series_id=env["ga"])
    assert r.status_code == 201, r.text
    grupo = r.json()["id"]
    r = await _crear_tarea(env, title="Tarea vacia", student_ids=[])
    assert r.status_code == 201, r.text
    vacia = r.json()["id"]

    for quien in ("ANA", "BETO", "CARO", "PRIV"):
        t = await _tareas(env, quien)
        assert nivel in t and vacia in t, quien
    assert nivel not in await _tareas(env, "AJENO")
    assert grupo in await _tareas(env, "ANA") and grupo in await _tareas(env, "BETO")
    for quien in ("CARO", "PRIV", "AJENO"):
        assert grupo not in await _tareas(env, quien), quien

    q = await _crear_quiz(env, title="Quiz nivel")
    qn = q.json()["id"]
    q = await _crear_quiz(env, title="Quiz grupo B", series_id=env["gb"])
    qg = q.json()["id"]
    for quien in ("ANA", "BETO", "CARO", "PRIV"):
        assert qn in await _quizzes(env, quien), quien
    assert qg in await _quizzes(env, "CARO")
    for quien in ("ANA", "BETO", "PRIV"):
        assert qg not in await _quizzes(env, quien), quien

    lista = (await env["client"].get("/teacher/assignments", headers=env["T"])).json()
    assert next(a for a in lista if a["id"] == nivel)["audience_type"] == "level"
    g = next(a for a in lista if a["id"] == grupo)
    assert g["audience_type"] == "series" and g["audience_label"] == "Grupo B1 Mañana"
    assert g["series_id"] == env["ga"]
    lq = (await env["client"].get("/teacher/quizzes", headers=env["T"])).json()
    assert next(x for x in lq if x["id"] == qg)["audience_type"] == "series"
    assert next(x for x in lq if x["id"] == qn)["audience_type"] == "level"


@M
async def test_permisos_y_validacion(env):
    for crear in (_crear_tarea, _crear_quiz):
        r = await crear(env, title="Ajena", student_ids=[env["ana"], env["ajeno"]])
        assert r.status_code == 403, r.text
        r = await crear(env, title="Inexistente", student_ids=["no-existe"])
        assert r.status_code == 400, r.text
        r = await crear(env, title="Mal tipo", student_ids="abc")
        assert r.status_code == 400, r.text
    # nada de lo rechazado quedó creado
    lista = (await env["client"].get("/teacher/assignments", headers=env["T"])).json()
    assert not any(a["title"] in ("Ajena", "Inexistente", "Mal tipo") for a in lista)



