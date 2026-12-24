"""Foto de perfil para cualquier rol (admin, profesor, estudiante).

POST   /auth/me/avatar  → sube JPG/PNG/WEBP (máx. 5 MB) a Cloudinary y guarda users.avatar_url
DELETE /auth/me/avatar  → quita la foto (avatar_url = None)
Se refleja en /auth/me, /admin/users y /admin/students-by-teacher (teacher_avatar_url).
Los endpoints de estudiantes /student/profile/avatar siguen igual.

La subida a Cloudinary se simula (sin red).
Corre sobre SQLite temporal por defecto. PostgreSQL:
  AVATAR_DATABASE_URL=postgresql+asyncpg://... pytest tests/test_all_roles_avatar.py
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
    _TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_allavatar_", suffix=".db", delete=False)
    _TMP_DB.close()
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-avatar-very-long-1234567890")
os.environ["CLOUDINARY_URL"] = "cloudinary://key:secret@dorismon-test"

from PIL import Image
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import User, UserRole, Student, Teacher, Enrollment, Course, Level
import app.services.avatar_service as avatar_svc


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


async def _avatar_db(uid):
    async with SessionLocal() as db:
        u = await db.get(User, uid)
        return u.avatar_url


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        pw = hash_password("Clave123!")
        admin = User(email="admin.aar@dorismon.do", full_name="Admin", password_hash=pw,
                     role=UserRole.super_admin, is_active=True)
        teacher = User(email="prof.aar@dorismon.do", full_name="Prof", password_hash=pw,
                       role=UserRole.teacher, is_active=True)
        stu = User(email="ana.aar@dorismon.do", full_name="Ana Pérez", phone="8095550101",
                   password_hash=pw, role=UserRole.student, is_active=True)
        db.add_all([admin, teacher, stu])
        await db.flush()
        db.add_all([Student(user_id=stu.id), Teacher(user_id=teacher.id)])
        await db.flush()
        c = Course(code="EN-AAR", name="Inglés", is_active=True)
        db.add(c)
        await db.flush()
        lv = Level(course_id=c.id, code="B1", name="Intermedio", order_index=3)
        db.add(lv)
        await db.flush()
        db.add(Enrollment(student_id=stu.id, teacher_id=teacher.id, course_id=c.id,
                          level_id=lv.id, is_active=True))
        await db.commit()
        ids = {"stu": stu.id, "teacher": teacher.id, "admin": admin.id}

    avatar_svc.subir_avatar = _fake_subir
    import app.services.cloudinary_service as cs
    cs.delete_image_sync = _fake_borrar

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def login(email):
            r = await client.post("/auth/login", json={"email": email, "password": "Clave123!"})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["SH"] = await login("ana.aar@dorismon.do")
        ids["TH"] = await login("prof.aar@dorismon.do")
        ids["AH"] = await login("admin.aar@dorismon.do")
        yield ids


async def _sbt_teacher(c, ah, tid):
    r = await c.get("/admin/students-by-teacher", headers=ah)
    assert r.status_code == 200, r.text
    return next(t for t in r.json()["teachers"] if t["teacher_id"] == tid)


@pytest.mark.asyncio(loop_scope="module")
async def test_admin_y_profesor_suben_y_se_refleja(env):
    c = env["client"]
    for hdr, uid, fmt, ctype in [(env["AH"], env["admin"], "JPEG", "image/jpeg"),
                                 (env["TH"], env["teacher"], "PNG", "image/png"),
                                 (env["SH"], env["stu"], "WEBP", "image/webp")]:
        r = await c.post("/auth/me/avatar", headers=hdr,
                         files={"file": ("foto", _img(fmt), ctype)})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True and "dorismon/avatars/" in body["avatar_url"]
        url = body["avatar_url"]
        assert await _avatar_db(uid) == url
        r = await c.get("/auth/me", headers=hdr)
        assert r.json()["avatar_url"] == url
        r = await c.get("/admin/users?limit=100", headers=env["AH"])
        por_id = {u["id"]: u for u in r.json()["items"]}
        assert por_id[uid]["avatar_url"] == url

    t = await _sbt_teacher(c, env["AH"], env["teacher"])
    assert t["teacher_avatar_url"] == await _avatar_db(env["teacher"])
    assert t["students"][0]["avatar_url"] == await _avatar_db(env["stu"])


@pytest.mark.asyncio(loop_scope="module")
async def test_cambiar_foto_borra_anterior(env):
    c = env["client"]
    antes = len(BORRADOS)
    r = await c.post("/auth/me/avatar", headers=env["TH"],
                     files={"file": ("otra.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert len(BORRADOS) == antes + 1
    assert BORRADOS[-1].startswith("dorismon/avatars/avatar_" + env["teacher"])


@pytest.mark.asyncio(loop_scope="module")
async def test_rechaza_invalidos_y_grandes(env):
    c = env["client"]
    for hdr, uid in [(env["AH"], env["admin"]), (env["TH"], env["teacher"])]:
        antes = await _avatar_db(uid)
        r = await c.post("/auth/me/avatar", headers=hdr,
                         files={"file": ("doc.pdf", b"%PDF-1.4 hola", "application/pdf")})
        assert r.status_code == 400, r.text
        r = await c.post("/auth/me/avatar", headers=hdr,
                         files={"file": ("falsa.jpg", b"esto no es una imagen", "image/jpeg")})
        assert r.status_code == 400, r.text
        grande = _img("JPEG") + b"\x00" * (5 * 1024 * 1024 + 10)
        r = await c.post("/auth/me/avatar", headers=hdr,
                         files={"file": ("grande.jpg", grande, "image/jpeg")})
        assert r.status_code == 400, r.text
        assert "5 MB" in r.json()["detail"]
        assert await _avatar_db(uid) == antes


@pytest.mark.asyncio(loop_scope="module")
async def test_sin_sesion_401(env):
    c = env["client"]
    r = await c.post("/auth/me/avatar", files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code in (401, 403), r.text
    r = await c.delete("/auth/me/avatar")
    assert r.status_code in (401, 403), r.text


@pytest.mark.asyncio(loop_scope="module")
async def test_compatibilidad_endpoints_estudiante(env):
    c = env["client"]
    r = await c.post("/student/profile/avatar", headers=env["SH"],
                     files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    r = await c.post("/student/profile/avatar", headers=env["TH"],
                     files={"file": ("foto.jpg", _img(), "image/jpeg")})
    assert r.status_code == 403, r.text
    r = await c.delete("/student/profile/avatar", headers=env["SH"])
    assert r.json() == {"ok": True, "avatar_url": None}


@pytest.mark.asyncio(loop_scope="module")
async def test_delete_limpia_avatar_todos_los_roles(env):
    c = env["client"]
    for hdr, uid in [(env["AH"], env["admin"]), (env["TH"], env["teacher"]), (env["SH"], env["stu"])]:
        r = await c.post("/auth/me/avatar", headers=hdr,
                         files={"file": ("foto.jpg", _img(), "image/jpeg")})
        assert r.status_code == 200, r.text
        antes = len(BORRADOS)
        r = await c.delete("/auth/me/avatar", headers=hdr)
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "avatar_url": None}
        assert await _avatar_db(uid) is None
        assert len(BORRADOS) == antes + 1
        r = await c.get("/auth/me", headers=hdr)
        assert r.json()["avatar_url"] is None
    t = await _sbt_teacher(c, env["AH"], env["teacher"])
    assert t["teacher_avatar_url"] is None
