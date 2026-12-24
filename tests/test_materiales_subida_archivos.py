"""Subida directa de archivos en Materiales (PDF, imágenes, Office, TXT, audio).

Cloudinary se simula: no se sube nada a ningún servicio. Se comprueba que los
materiales por enlace (URL) siguen funcionando igual que antes.
"""
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_materiales_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-materiales-very-long-1234567890")
os.environ["CLOUDINARY_URL"] = "cloudinary://clave-falsa:secreto-falso@nube-falsa"

import pytest
import pytest_asyncio
import httpx
from sqlalchemy import select

from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (User, UserRole, Student, Teacher, Enrollment, Course, Level,
                        ClassSeries, Modality, Material)
from app.services import materiales_archivos as ma

PW = "Clave123!"
M = pytest.mark.asyncio(loop_scope="module")

PDF = b"%PDF-1.4\n" + b"x" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
DOCX = b"PK\x03\x04" + b"\x00" * 100
DOC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100
MP3 = b"ID3" + b"\x00" * 100
WAV = b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE" + b"\x00" * 50
M4A = b"\x00\x00\x00\x20" + b"ftypM4A " + b"\x00" * 50


async def _usuario(db, email, nombre, rol):
    u = User(email=email, full_name=nombre, password_hash=hash_password(PW), role=rol,
             is_active=True, email_verified=True)
    db.add(u)
    await db.flush()
    return u


@pytest.fixture(scope="module")
def subidas():
    return []


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env(subidas):
    def falso(datos, public_id, resource_type):
        subidas.append((len(datos), public_id, resource_type))
        ext = f".{public_id.rsplit('.', 1)[1]}" if resource_type == "raw" else ""
        carpeta = {"image": "image", "video": "video", "raw": "raw", "auto": "image"}[resource_type]
        return {"url": f"https://res.cloudinary.com/nube-falsa/{carpeta}/upload/v1/dorismon/materials/{public_id}{ext}",
                "public_id": public_id}

    original = ma.subir_material_sync
    ma.subir_material_sync = falso

    await init_db()
    async with SessionLocal() as db:
        admin = await _usuario(db, "admin.mat@dorismon.do", "Admin", UserRole.super_admin)
        profe = await _usuario(db, "profe.mat@dorismon.do", "Profe", UserRole.teacher)
        ana = await _usuario(db, "ana.mat@dorismon.do", "Ana", UserRole.student)
        db.add(Teacher(user_id=profe.id))
        db.add(Student(user_id=ana.id, placement_done=True))
        await db.flush()
        c = Course(code="EN-MAT", name="Inglés", is_active=True)
        db.add(c)
        await db.flush()
        lv = Level(course_id=c.id, code="A1", name="Básico", order_index=1)
        db.add(lv)
        await db.flush()
        g = ClassSeries(name="A1", course_id=c.id, level_id=lv.id, teacher_id=profe.id,
                        days_of_week="mon", start_time_hhmm="08:00", start_date=date.today(),
                        modality=Modality.online)
        db.add(g)
        await db.flush()
        db.add(Enrollment(student_id=ana.id, teacher_id=profe.id, course_id=c.id, level_id=lv.id,
                          series_id=g.id, is_active=True))
        await db.commit()
        ids = {"level": lv.id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def login(email):
            r = await client.post("/auth/login", json={"email": email, "password": PW})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        ids["T"] = await login("profe.mat@dorismon.do")
        ids["ADM"] = await login("admin.mat@dorismon.do")
        ids["S"] = await login("ana.mat@dorismon.do")
        yield ids
    ma.subir_material_sync = original


async def _subir(env, quien, nombre, datos, mime="application/octet-stream"):
    return await env["client"].post("/teacher/materials/upload-file", headers=env[quien],
                                    files={"file": (nombre, datos, mime)})


@M
async def test_profesor_sube_pdf_y_lo_guarda_como_material(env, subidas):
    r = await _subir(env, "T", "Guía verbo to be.pdf", PDF, "application/pdf")
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["type"] == "pdf"
    assert d["file_name"] == "Guía verbo to be.pdf"
    assert d["file_size"] == len(PDF)
    assert d["url"].startswith(d["file_url"] + "#dm_name=")
    assert subidas[-1][2] == "auto"

    r = await env["client"].post("/teacher/materials", headers=env["T"], json={
        "title": "Guía verbo to be", "type": d["type"], "url": d["url"], "level_id": env["level"]})
    assert r.status_code == 201, r.text
    mid = r.json()["id"]

    lista = (await env["client"].get("/teacher/materials", headers=env["T"])).json()
    m = next(x for x in lista if x["id"] == mid)
    assert m["url"] == d["url"]
    assert m["file_name"] == "Guía verbo to be.pdf"
    assert m["file_size"] == len(PDF)
    assert m["is_upload"] is True

    bib = (await env["client"].get("/student/library", headers=env["S"])).json()
    bib = bib if isinstance(bib, list) else bib.get("items", [])
    s = next(x for x in bib if x["id"] == mid)
    assert s["file_name"] == "Guía verbo to be.pdf" and s["is_upload"] is True


@M
async def test_admin_tambien_puede_subir(env):
    r = await _subir(env, "ADM", "instituto.png", PNG, "image/png")
    assert r.status_code == 201, r.text
    assert r.json()["type"] == "image"


@M
@pytest.mark.parametrize("nombre,datos,tipo,rt", [
    ("hoja.docx", DOCX, "document", "raw"),
    ("diapos.pptx", DOCX, "document", "raw"),
    ("notas.xlsx", DOCX, "document", "raw"),
    ("viejo.doc", DOC, "document", "raw"),
    ("apuntes.txt", "hola clase\n".encode(), "document", "raw"),
    ("listening.mp3", MP3, "audio", "video"),
    ("pronunciacion.m4a", M4A, "audio", "video"),
    ("dialogo.wav", WAV, "audio", "video"),
    ("FOTO.JPG", b"\xff\xd8\xff\xe0" + b"x" * 20, "image", "image"),
])
async def test_tipos_permitidos(env, subidas, nombre, datos, tipo, rt):
    r = await _subir(env, "T", nombre, datos)
    assert r.status_code == 201, r.text
    assert r.json()["type"] == tipo
    assert subidas[-1][2] == rt


@M
async def test_material_por_enlace_sigue_igual(env):
    r = await env["client"].post("/teacher/materials", headers=env["T"], json={
        "title": "Video YouTube", "type": "video", "url": "https://youtu.be/abc123",
        "level_id": env["level"]})
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    lista = (await env["client"].get("/teacher/materials", headers=env["T"])).json()
    m = next(x for x in lista if x["id"] == mid)
    assert m["url"] == "https://youtu.be/abc123"
    assert m["file_name"] is None and m["is_upload"] is False
    bib = (await env["client"].get("/student/library", headers=env["S"])).json()
    bib = bib if isinstance(bib, list) else bib.get("items", [])
    assert next(x for x in bib if x["id"] == mid)["url"] == "https://youtu.be/abc123"
    # sigue exigiendo url
    r = await env["client"].post("/teacher/materials", headers=env["T"], json={"title": "x", "type": "pdf"})
    assert r.status_code == 400


@M
async def test_rechazos(env, subidas):
    n = len(subidas)
    r = await _subir(env, "T", "virus.exe", b"MZ" + b"x" * 50)
    assert r.status_code == 400 and "no permitido" in r.text
    r = await _subir(env, "T", "pagina.html", b"<html></html>")
    assert r.status_code == 400
    r = await _subir(env, "T", "sin_extension", PDF)
    assert r.status_code == 400
    r = await _subir(env, "T", "falso.pdf", b"MZ" + b"x" * 50)
    assert r.status_code == 400 and "no coincide" in r.text
    r = await _subir(env, "T", "vacio.pdf", b"")
    assert r.status_code == 400 and "vac" in r.text
    r = await _subir(env, "T", "grande.pdf", b"%PDF-" + b"0" * (20 * 1024 * 1024))
    assert r.status_code == 400 and "pesado" in r.text
    assert len(subidas) == n


@M
async def test_permisos(env, subidas):
    n = len(subidas)
    r = await _subir(env, "S", "a.pdf", PDF)
    assert r.status_code == 403
    r = await env["client"].post("/teacher/materials/upload-file", files={"file": ("a.pdf", PDF, "application/pdf")})
    assert r.status_code in (401, 403)
    assert len(subidas) == n


@M
async def test_sin_cloudinary_avisa_503(env, monkeypatch):
    import app.services.cloudinary_service as cs
    monkeypatch.setattr(cs, "cloudinary_ready", lambda: False)
    r = await _subir(env, "T", "a.pdf", PDF)
    assert r.status_code == 503


def test_metadatos_en_url():
    url = ma.url_con_metadatos("https://x/y.pdf", "Guía #1 & ñ.pdf", 1234)
    meta = ma.leer_metadatos(url)
    assert meta == {"file_name": "Guía #1 & ñ.pdf", "file_size": 1234, "is_upload": True}
    assert ma.leer_metadatos("https://youtu.be/abc")["is_upload"] is False
    assert ma.nombre_limpio("../../etc/passwd.txt") == "passwd.txt"
