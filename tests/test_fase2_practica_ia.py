"""Pruebas de integración para Fase 2: Práctica libre y Tutor IA (reutilizando Gemini).

Mockea las llamadas a Gemini para correr offline sin consumir cuota ni tocar producción.
Ejecutar con: pytest tests/test_fase2_practica_ia.py -v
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

_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_fase2_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-fase2-very-long-1234567890")

from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import User, UserRole, Student, Course, Level, Plan, Enrollment, Modality


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env2():
    await init_db()
    async with SessionLocal() as db:
        admin = User(
            email="admin.f2@dorismon.do",
            full_name="Admin Fase2",
            password_hash=hash_password("AdminPass123!"),
            role=UserRole.super_admin,
            is_active=True,
        )
        stu_starter = User(
            email="stu.starter.f2@dorismon.do",
            full_name="Estudiante Starter",
            password_hash=hash_password("StuPass123!"),
            role=UserRole.student,
            is_active=True,
        )
        stu_pro = User(
            email="stu.pro.f2@dorismon.do",
            full_name="Estudiante Pro",
            password_hash=hash_password("StuPass123!"),
            role=UserRole.student,
            is_active=True,
        )
        db.add_all([admin, stu_starter, stu_pro])
        await db.flush()

        course = Course(code="EN-F2", name="Inglés General", is_active=True)
        db.add(course)
        await db.flush()

        lvl_b1 = Level(course_id=course.id, code="B1", name="Intermedio", order_index=3)
        lvl_a2 = Level(course_id=course.id, code="A2", name="Elemental", order_index=2)
        db.add_all([lvl_b1, lvl_a2])
        await db.flush()

        db.add(Student(user_id=stu_starter.id, current_level_id=lvl_a2.id, placement_done=True))
        db.add(Student(user_id=stu_pro.id, current_level_id=lvl_b1.id, placement_done=True))

        p_starter = Plan(code="starter", name="Starter", price=1500.00, currency="DOP", duration_months=1)
        p_pro = Plan(code="professional", name="Professional", price=3000.00, currency="DOP", duration_months=1)
        db.add_all([p_starter, p_pro])
        await db.flush()

        db.add(Enrollment(
            student_id=stu_starter.id, course_id=course.id, level_id=lvl_a2.id,
            plan_id=p_starter.id, modality=Modality.online, is_active=True,
        ))
        db.add(Enrollment(
            student_id=stu_pro.id, course_id=course.id, level_id=lvl_b1.id,
            plan_id=p_pro.id, modality=Modality.online, is_active=True,
        ))
        await db.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def tok(email, pw):
            r = await client.post("/auth/login", json={"email": email, "password": pw})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}

        yield {
            "client": client,
            "AH": await tok("admin.f2@dorismon.do", "AdminPass123!"),
            "SH_STARTER": await tok("stu.starter.f2@dorismon.do", "StuPass123!"),
            "SH_PRO": await tok("stu.pro.f2@dorismon.do", "StuPass123!"),
        }

    try:
        os.unlink(_TMP_DB.name)
    except OSError:
        pass


@pytest.mark.asyncio(loop_scope="module")
async def test_staff_ai_bloqueado_para_estudiantes_y_status_practica(env2, monkeypatch):
    c = env2["client"]
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-test")

    # 1. /ai/* sigue bloqueado (_solo_staff intacto) para estudiantes
    r_staff = await c.post("/ai/quiz", headers=env2["SH_STARTER"], json={"topic": "greetings", "level_code": "A1"})
    assert r_staff.status_code == 403

    # 2. /practice/status funciona para estudiantes y refleja su nivel y plan
    r_st = await c.get("/practice/status", headers=env2["SH_STARTER"])
    assert r_st.status_code == 200, r_st.text
    d = r_st.json()
    assert d["ai_ready"] is True
    assert d["level_code"] == "A2"
    assert d["plan_code"] == "starter"
    assert d["daily_limit"] == 15
    assert d["messages_used"] == 0
    assert d["remaining"] == 15
    assert d["is_official_grade"] is False

    # 3. Admin no usa /practice/status (es exclusivo de estudiantes)
    r_adm = await c.get("/practice/status", headers=env2["AH"])
    assert r_adm.status_code == 403


@pytest.mark.asyncio(loop_scope="module")
async def test_tutor_adapta_nivel_incrementa_contador_y_aplica_limite_429(env2, monkeypatch):
    c = env2["client"]
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-test")
    monkeypatch.setenv("PRACTICE_LIMIT_STARTER", "2")

    llamadas = []

    async def fake_generar(prompt: str, instruccion: str, json_esperado: bool = True):
        llamadas.append({"prompt": prompt, "instruccion": instruccion})
        return {
            "reply_en": "That sounds great! I love drinking coffee in the morning too.",
            "correction_es": "Mejor di 'I drink coffee every morning' en lugar de 'I drinking coffee'.",
            "tip_es": "Usa el presente simple para hábitos diarios.",
            "follow_up_en": "What else do you usually have for breakfast?",
        }

    monkeypatch.setattr("app.services.ai_service._generar", fake_generar)

    # Turno 1 (con voz)
    r1 = await c.post("/practice/tutor", headers=env2["SH_STARTER"], json={
        "message": "I drinking coffee every morning",
        "mode": "free",
        "used_voice": True,
    })
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["level_code"] == "A2"
    assert "Nivel CEFR del estudiante: A2" in llamadas[-1]["prompt"]
    assert b1["usage"]["messages_used"] == 1
    assert b1["usage"]["voice_turns_used"] == 1
    assert b1["usage"]["daily_limit"] == 2
    assert b1["usage"]["remaining"] == 1
    assert b1["is_official_grade"] is False

    # Turno 2 (texto)
    r2 = await c.post("/practice/tutor", headers=env2["SH_STARTER"], json={
        "message": "I also eat eggs and toast.",
        "mode": "grammar",
        "used_voice": False,
        "history": [{"role": "user", "text": "I drinking coffee"}, {"role": "assistant", "text": b1["reply_en"]}],
    })
    assert r2.status_code == 200, r2.text
    assert r2.json()["usage"]["messages_used"] == 2
    assert r2.json()["usage"]["remaining"] == 0

    # Turno 3 → supera límite diario de 2 → 429 en español
    r3 = await c.post("/practice/tutor", headers=env2["SH_STARTER"], json={
        "message": "One more question please",
        "mode": "free",
    })
    assert r3.status_code == 429
    assert "límite diario" in r3.json()["detail"].lower()


@pytest.mark.asyncio(loop_scope="module")
async def test_daily_challenge_y_fallback_texto_plano(env2, monkeypatch):
    c = env2["client"]
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-test")

    # 1. Respuesta JSON estructurada
    async def fake_json(prompt: str, instruccion: str, json_esperado: bool = True):
        assert "Nivel CEFR: B1" in prompt
        return {
            "title": "Hablar de tus planes de viaje",
            "level": "B1",
            "vocabulary": [
                {"word": "itinerary", "meaning_es": "itinerario", "example_en": "Let's check our itinerary for tomorrow."}
            ],
            "fill_blank": {
                "sentence": "We are going to ___ a hotel near the beach.",
                "answer": "book",
                "hint_es": "Verbo para reservar",
            },
            "speaking_prompt": {
                "question_en": "Where would you like to travel next year and why?",
                "tip_es": "Usa 'I would like to visit...' para sonar natural.",
            },
        }

    monkeypatch.setattr("app.services.ai_service._generar", fake_json)
    r = await c.post("/practice/daily-challenge", headers=env2["SH_PRO"], json={"topic": "viajes"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["level_code"] == "B1"
    assert d["challenge"]["title"] == "Hablar de tus planes de viaje"
    assert len(d["challenge"]["vocabulary"]) == 1
    assert d["challenge"]["fill_blank"]["answer"] == "book"

    # 2. Fallback limpio si Gemini devuelve texto plano (error de JSON en primer intento)
    async def fake_plain(prompt: str, instruccion: str, json_esperado: bool = True):
        if json_esperado:
            raise RuntimeError("La IA devolvió algo que no se pudo leer. Intenta generar de nuevo.")
        return {"text": "Practice introducing yourself in 3 sentences using the simple present."}

    monkeypatch.setattr("app.services.ai_service._generar", fake_plain)
    r2 = await c.post("/practice/daily-challenge", headers=env2["SH_PRO"], json={})
    assert r2.status_code == 200, r2.text
    assert "Practice introducing yourself" in r2.json()["challenge"]["speaking_prompt"]["question_en"]


@pytest.mark.asyncio(loop_scope="module")
async def test_vocabulario_escucha_actividad_y_resumen_profesor(env2):
    from app.models import Teacher
    from app.services.limites_video import LimitadorEnMemoria, Limite, comprobar, LIMITADOR
    from fastapi import HTTPException

    c = env2["client"]

    # 1. Vocabulario y Escuchar y completar adaptados al nivel CEFR (B1 para Pro, A2 para Starter)
    rv = await c.get("/practice/vocabulary", headers=env2["SH_PRO"])
    assert rv.status_code == 200, rv.text
    assert rv.json()["level_code"] == "B1"
    assert len(rv.json()["cards"]) >= 3

    rl = await c.get("/practice/listening", headers=env2["SH_STARTER"])
    assert rl.status_code == 200, rl.text
    assert rl.json()["level_code"] == "A2"
    assert len(rl.json()["items"]) >= 2

    # 2. Registrar actividad (vocabulario + reto)
    ra1 = await c.post("/practice/activity", headers=env2["SH_STARTER"], json={"kind": "vocabulary", "topic": "A2 Vocab"})
    assert ra1.status_code == 200, ra1.text
    assert ra1.json()["exercises_completed"] >= 1

    ra2 = await c.post("/practice/activity", headers=env2["SH_STARTER"], json={"kind": "challenge", "topic": "Mini reto"})
    assert ra2.status_code == 200, ra2.text
    assert ra2.json()["challenges_completed"] >= 1

    # 3. Resumen para profesor: 403 a estudiante, 200 a admin/profesor con conteo de últimos 7 días
    r_forb = await c.get("/practice/teacher/summary", headers=env2["SH_STARTER"])
    assert r_forb.status_code == 403

    r_sum = await c.get("/practice/teacher/summary", headers=env2["AH"])
    assert r_sum.status_code == 200, r_sum.text
    items = r_sum.json()["items"]
    by_email = {x["student_email"]: x for x in items}
    assert "stu.starter.f2@dorismon.do" in by_email
    st_row = by_email["stu.starter.f2@dorismon.do"]
    assert st_row["messages_7d"] >= 2
    assert st_row["voice_turns_7d"] >= 1
    assert st_row["exercises_7d"] >= 1
    assert st_row["challenges_7d"] >= 1
    assert st_row["active_days_7d"] >= 1
    assert len(st_row["frequent_corrections"]) >= 1

    # 4. GET /admin/enrollments/duplicates (solo lectura)
    rd = await c.get("/admin/enrollments/duplicates", headers=env2["AH"])
    assert rd.status_code == 200, rd.text
    assert rd.json()["read_only"] is True

    # 5. Diferenciación explícita de 429 propio vs LiveKit via X-RateLimit-Source
    # Agotar 12 tokens de join_clase para un usuario ficticio y comprobar el header
    uid = "test-429-header-user"
    got_429 = None
    for _ in range(15):
        try:
            comprobar("join_clase", uid, "sess-test")
        except HTTPException as exc:
            got_429 = exc
            break
    assert got_429 is not None and got_429.status_code == 429
    assert got_429.headers.get("X-RateLimit-Source") == "dorismon-local"
    assert "Retry-After" in got_429.headers


@pytest.mark.asyncio(loop_scope="module")
async def test_soporte_publico_crea_ticket_para_admin(env2):
    from app.routers import support as support_mod
    support_mod._IP_HITS.clear()
    c = env2["client"]

    # Validación: mensaje demasiado corto -> 422
    r_bad = await c.post("/support/public", json={
        "full_name": "Carlos Pérez",
        "contact_email": "carlos.nuevo@gmail.com",
        "category": "lost_email",
        "message": "corto",
    })
    assert r_bad.status_code == 422

    # Envío público válido sin token -> 201 y aparece en /messages/admin/tickets
    r_ok = await c.post("/support/public", json={
        "full_name": "Carlos Pérez",
        "contact_email": "carlos.nuevo@gmail.com",
        "phone": "809-555-0199",
        "account_email": "carlos.viejo@hotmail.com",
        "category": "lost_email",
        "message": "Perdí acceso a mi correo anterior y cambié de celular, necesito recuperar mi cuenta.",
    })
    assert r_ok.status_code == 201, r_ok.text
    tid = r_ok.json()["ticket_id"]
    assert tid

    r_list = await c.get("/messages/admin/tickets", headers=env2["AH"])
    assert r_list.status_code == 200, r_list.text
    found = [t for t in r_list.json() if t["id"] == tid]
    assert len(found) == 1
    assert found[0]["from_name"] == "Carlos Pérez"
    assert found[0]["is_public_support"] is True
    assert "carlos.nuevo@gmail.com" in found[0]["body"]
    assert "carlos.viejo@hotmail.com" in found[0]["body"]
