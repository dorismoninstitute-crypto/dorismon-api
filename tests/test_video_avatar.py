"""Fotos de perfil en la videollamada (cámara apagada).

El token de LiveKit que entrega POST /video/sessions/{id}/join lleva la foto de
perfil (users.avatar_url) como ATRIBUTO del participante "dorismon.avatar_url".
Va en attributes y no en metadata porque metadata sigue siendo "teacher" /
"student" (la pizarra y la moderación comparan metadata === "teacher").

  · con foto  → attributes["dorismon.avatar_url"] = URL
  · sin foto  → sin atributo (la web muestra las iniciales)
  · metadata intacta ("teacher" para moderadores, "student" para estudiantes)
  · /join añade el campo nuevo avatar_url y conserva todos los anteriores

Corre sobre SQLite temporal. Uso: pytest tests/test_video_avatar.py
"""
import base64
import json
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

_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_videoavatar_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-video-avatar-very-long-123456")
os.environ["LIVEKIT_URL"] = "wss://dorismon-test.livekit.cloud"
os.environ["LIVEKIT_API_KEY"] = "APIprueba"
os.environ["LIVEKIT_API_SECRET"] = "secretodepruebaparatest123456789"

from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (User, UserRole, Student, Teacher, Enrollment, Course, Level,
                        ClassSession, Modality)
from app.services.livekit_service import build_token, ATRIBUTO_AVATAR, avatar_para_token

FOTO_PROFE = "https://res.cloudinary.com/dorismon-test/image/upload/dorismon/avatars/profe.jpg"
FOTO_ADMIN = "https://res.cloudinary.com/dorismon-test/image/upload/dorismon/avatars/admin.jpg"

CAMPOS_PREVIOS = {"late", "token", "expires_in", "url", "room", "is_moderator",
                  "title", "display_name", "fallback_url", "grabando"}


def claims(tok: str) -> dict:
    p = tok.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    now = datetime.now(timezone.utc)
    async with SessionLocal() as db:
        pw = hash_password("Clave123!")
        admin = User(email="admin.va@dorismon.do", full_name="Admin VA", password_hash=pw,
                     role=UserRole.super_admin, is_active=True, avatar_url=FOTO_ADMIN)
        teacher = User(email="prof.va@dorismon.do", full_name="Profe VA", password_hash=pw,
                       role=UserRole.teacher, is_active=True, avatar_url=FOTO_PROFE)
        stu = User(email="ana.va@dorismon.do", full_name="Ana VA", phone="8095550101",
                   password_hash=pw, role=UserRole.student, is_active=True, avatar_url=None)
        db.add_all([admin, teacher, stu])
        await db.flush()
        db.add_all([Student(user_id=stu.id, placement_done=True), Teacher(user_id=teacher.id)])
        await db.flush()
        c = Course(code="EN-VA", name="Inglés", is_active=True)
        db.add(c)
        await db.flush()
        lv = Level(course_id=c.id, code="B1", name="Intermedio", order_index=3)
        db.add(lv)
        await db.flush()
        db.add(Enrollment(student_id=stu.id, teacher_id=teacher.id, course_id=c.id,
                          level_id=lv.id, is_active=True))
        ses = ClassSession(course_id=c.id, level_id=lv.id, teacher_id=teacher.id,
                           title="Clase fotos", modality=Modality.online,
                           video_provider="dorismon",
                           starts_at_utc=now + timedelta(minutes=5),
                           ends_at_utc=now + timedelta(minutes=65))
        db.add(ses)
        await db.commit()
        ids = {"stu": stu.id, "teacher": teacher.id, "admin": admin.id, "ses": ses.id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def login(email):
            r = await client.post("/auth/login", json={"email": email, "password": "Clave123!"})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["SH"] = await login("ana.va@dorismon.do")
        ids["TH"] = await login("prof.va@dorismon.do")
        ids["AH"] = await login("admin.va@dorismon.do")
        yield ids


async def _join(env, hdr):
    r = await env["client"].post(f"/video/sessions/{env['ses']}/join", headers=hdr)
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    return r.json()


@pytest.mark.asyncio(loop_scope="module")
async def test_profesor_con_foto(env):
    d = await _join(env, env["TH"])
    cl = claims(d["token"])
    assert cl["attributes"][ATRIBUTO_AVATAR] == FOTO_PROFE
    assert cl["metadata"] == "teacher"
    assert d["avatar_url"] == FOTO_PROFE
    assert CAMPOS_PREVIOS <= set(d), CAMPOS_PREVIOS - set(d)


@pytest.mark.asyncio(loop_scope="module")
async def test_admin_con_foto(env):
    d = await _join(env, env["AH"])
    cl = claims(d["token"])
    assert cl["attributes"][ATRIBUTO_AVATAR] == FOTO_ADMIN
    assert cl["metadata"] == "teacher"
    assert d["avatar_url"] == FOTO_ADMIN


@pytest.mark.asyncio(loop_scope="module")
async def test_estudiante_sin_foto(env):
    d = await _join(env, env["SH"])
    cl = claims(d["token"])
    assert ATRIBUTO_AVATAR not in (cl.get("attributes") or {})
    assert cl["metadata"] == "student"
    assert "avatar_url" in d and d["avatar_url"] is None


@pytest.mark.asyncio(loop_scope="module")
async def test_estudiante_sube_foto_y_luego_la_quita(env):
    async with SessionLocal() as db:
        u = await db.get(User, env["stu"])
        u.avatar_url = "https://res.cloudinary.com/dorismon-test/image/upload/dorismon/avatars/ana.jpg"
        await db.commit()
    cl = claims((await _join(env, env["SH"]))["token"])
    assert cl["attributes"][ATRIBUTO_AVATAR].endswith("/ana.jpg")
    assert cl["metadata"] == "student"
    async with SessionLocal() as db:
        u = await db.get(User, env["stu"])
        u.avatar_url = None
        await db.commit()
    cl = claims((await _join(env, env["SH"]))["token"])
    assert ATRIBUTO_AVATAR not in (cl.get("attributes") or {})


def test_build_token_directo():
    base = dict(session_id="s1", user_id="u1", display_name="Ana", is_moderator=False)
    assert claims(build_token(**base, avatar_url=FOTO_PROFE))["attributes"] == {ATRIBUTO_AVATAR: FOTO_PROFE}
    for sin in (None, "", "   ", "javascript:alert(1)", "data:image/png;base64,AAAA", 123):
        assert "attributes" not in claims(build_token(**base, avatar_url=sin)), sin
    # llamada antigua (sin avatar_url) sigue igual
    viejo = claims(build_token(**base))
    assert "attributes" not in viejo and viejo["metadata"] == "student"
    assert avatar_para_token("  https://x.test/a.jpg ") == "https://x.test/a.jpg"
