"""Foto de perfil del estudiante.

POST   /student/profile/avatar  → sube JPG/PNG/WEBP (máx. 5 MB) a Cloudinary y guarda users.avatar_url
DELETE /student/profile/avatar  → quita la foto (avatar_url = None)
GET    /student/profile y GET /admin/users devuelven avatar_url.

La subida a Cloudinary se simula (sin red).
Corre sobre SQLite temporal por defecto. PostgreSQL:
  AVATAR_DATABASE_URL=postgresql+asyncpg://... pytest tests/test_student_avatar.py
"""
import io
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

if os.environ.get("AVATAR_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["AVATAR_DATABASE_URL"]
else:
    _TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_avatar_", suffix=".db", delete=False)
    _TMP_DB.close()
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-avatar-very-long-1234567890")
# Cloudinary "configurado" pero simulado
os.environ["CLOUDINARY_URL"] = "cloudinary://key:secret@dorismon-test"

from PIL import Image
from sqlalchemy import select
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import User, UserRole, Student
import app.routers.student as student_router


def _img(fmt="JPEG", size=(300, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 90, 200)).save(buf, format=fmt)
    return buf.getvalue()


SUBIDAS = []
BORRADOS = []


def _fake_subir(datos, user_id):
    SUBIDAS.append((len(datos), user_id))
    n = len(SUBIDAS)
    return {
        "url": f"https://res.cloudinary.com/dorismon-test/image/upload/c_fill,g_face,h_512,w_512/v170000000{n}/dorismon/avatars/avatar_{user_id}_{n}.jpg",
        "public_id": f"dorismon/avatars/avatar_{user_id}_{n}",
    }


def _fake_borrar(pid):
    BORRADOS.append(pid)
    return True


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        pw = hash_password("Clave123!")
        admin = User(email="admin.av@dorismon.do", full_name="Admin", password_hash=pw,
                     role=UserRole.super_admin, is_active=True)
        teacher = User(email="prof.av@dorismon.do", full_name="Prof", password_hash=pw,
                       role=UserRole.teacher, is_active=True)
        stu = User(email="ana.av@dorismon.do", full_name="Ana Pérez", phone="8095550101",
                   password_hash=pw, role=UserRole.student, is_active=True)
        stu2 = User(email="beto.av@dorismon.do", full_name="Beto Gómez",
                    password_hash=pw, role=UserRole.student, is_active=True)
        db.add_all([admin, teacher, stu, stu2])
        await db.flush()
        db.add_all([Student(user_id=stu.id), Student(user_id=stu2.id)])
        await db.commit()
        ids = {"stu": stu.id, "stu2": stu2.id}

    student_router._subir_avatar = _fake_subir
    import app.services.cloudinary_service as cs
    cs.delete_image_sync = _fake_borrar

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def login(email):
            r = await client.post("/auth/login", json={"email": email, "password": "Clave123!"})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["SH"] = await login("ana.av@dorismon.do")
        ids["S2H"] = await login("beto.av@dorismon.do")
        ids["TH"] = await login("prof.av@dorismon.do")
        ids["AH"] = await login("admin.av@dorismon.do")
        yield ids


async def _avatar_db(uid):
    async with SessionLocal() as db:
        u = await db.get(User, uid)
        return u.avatar_url


@pytest.mark.asyncio(loop_scope="module")
async def test_subida_valida_actualiza_avatar(env):
    c = env["client"]
    for fmt, ctype, nombre in [("JPEG", "image/jpeg", "foto.jpg"), ("PNG", "image/png", "foto.png"),
                               ("WEBP", "image/webp", "foto.webp")]:
        r = await c.post("/student/profile/avatar", headers=env["SH"],
                         files={"file": (nombre, _img(fmt), ctype)})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["avatar_url"].startswith("https://res.cloudinary.com/")
        assert "dorismon/avatars/" in body["avatar_url"]
        assert await _avatar_db(env["stu"]) == body["avatar_url"]
    # Al cambiar la foto se borra la anterior de Cloudinary
    assert len(BORRADOS) >= 2


@pytest.mark.asyncio(loop_scope="module")
async def test_rechaza_no_imagen(env):
    c = env["client"]
    antes = await _avatar_db(env["stu"])
    # PDF por Content-Type
    r = await c.post("/student/profile/avatar", headers=env["SH"],
                     files={"file": ("doc.pdf", b"%PDF-1.4 hola", "application/pdf")})
    assert r.status_code == 400, r.text
    # Dice ser imagen pero el contenido no lo es
    r = await c.post("/student/profile/avatar", headers=env["SH"],
                     files={"file": ("falsa.jpg", b"esto no es una imagen", "image/jpeg")})
    assert r.status_code == 400, r.text
    # Vacía
    r = await c.post("/student/profile/avatar", headers=env["SH"],
                     files={"file": ("vacia.png", b"", "image/png")})
    assert r.status_code == 400, r.text
    assert await _avatar_db(env["stu"]) == antes


@pytest.mark.asyncio(loop_scope="module")
async def test_rechaza_demasiado_grande(env):
    c = env["client"]
    antes = await _avatar_db(env["stu"])
    grande = _img("JPEG") + b"\x00" * (5 * 1024 * 1024 + 10)
    r = await c.post("/student/profile/avatar", headers=env["SH"],
                     files={"file": ("grande.jpg", grande, "image/jpeg")})
    assert r.status_code == 400, r.text
    assert "5 MB" in r.json()["detail"]
    assert await _avatar_db(env["stu"]) == antes


@pytest.mark.asyncio(loop_scope="module")
async def test_sin_cloudinary_503(env, monkeypatch):
    import app.services.cloudinary_service as cs
    monkeypatch.setattr(cs, "cloudinary_ready", lambda: False)
    r = await env["client"].post("/student/profile/avatar", headers=env["S2H"],
                                 files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code == 503, r.text


@pytest.mark.asyncio(loop_scope="module")
async def test_requiere_sesion_y_rol_estudiante(env):
    c = env["client"]
    r = await c.post("/student/profile/avatar", files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code in (401, 403), r.text
    r = await c.post("/student/profile/avatar", headers=env["TH"],
                     files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code == 403, r.text


@pytest.mark.asyncio(loop_scope="module")
async def test_get_perfil_y_admin_users_devuelven_avatar(env):
    c = env["client"]
    r = await c.post("/student/profile/avatar", headers=env["SH"],
                     files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    url = r.json()["avatar_url"]

    r = await c.get("/student/profile", headers=env["SH"])
    assert r.status_code == 200, r.text
    assert r.json()["avatar_url"] == url

    r = await c.get("/auth/me", headers=env["SH"])
    assert r.status_code == 200, r.text
    assert r.json()["avatar_url"] == url

    r = await c.get("/admin/users?limit=100", headers=env["AH"])
    assert r.status_code == 200, r.text
    por_id = {u["id"]: u for u in r.json()["items"]}
    assert por_id[env["stu"]]["avatar_url"] == url
    assert "avatar_url" in por_id[env["stu2"]]

    r = await c.get(f"/admin/students/{env['stu']}/profile", headers=env["AH"])
    assert r.status_code == 200, r.text
    assert r.json()["avatar_url"] == url

    r = await c.get("/admin/students-by-teacher", headers=env["AH"])
    assert r.status_code == 200, r.text


@pytest.mark.asyncio(loop_scope="module")
async def test_delete_limpia_avatar(env):
    c = env["client"]
    r = await c.post("/student/profile/avatar", headers=env["SH"],
                     files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200
    r = await c.delete("/student/profile/avatar", headers=env["SH"])
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "avatar_url": None}
    assert await _avatar_db(env["stu"]) is None
    r = await c.get("/student/profile", headers=env["SH"])
    assert r.json()["avatar_url"] is None
    # La foto de otro estudiante no se toca
    assert await _avatar_db(env["stu2"]) is None
