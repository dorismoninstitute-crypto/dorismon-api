"""Certificado PDF con QR: descarga directa, horas por defecto, correo y aviso de plan.

Corre sobre SQLite temporal:
  /workspace/dori-work/api-venv/bin/python -m pytest tests/test_certificado_pdf.py -v
"""
import datetime as dt
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import pytest
import pytest_asyncio
import httpx

_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_certpdf_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-certpdf-very-long-1234567890")

from sqlalchemy import select
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (
    User, UserRole, Student, Course, Level, Plan, PlanFeature, Enrollment, Modality, Certificate,
)
from app.services import email_service
from app.services.certificado_pdf import fecha_es, generar_certificado_pdf, datos_certificado


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        pw = hash_password("Clave123!")
        admin = User(email="admin.cert@dorismon.do", full_name="Admin Cert", password_hash=pw,
                     role=UserRole.super_admin, is_active=True)
        db.add(admin)
        estudiantes = {}
        for clave, nombre in (("kiaraly", "Kiaraly Martínez"), ("jose", "José Peña"),
                              ("starter", "Ana Starter"), ("rapido", "Luis Rápido")):
            u = User(email=f"{clave}.cert@dorismon.do", full_name=nombre, password_hash=pw,
                     role=UserRole.student, is_active=True)
            db.add(u)
            await db.flush()
            db.add(Student(user_id=u.id, placement_done=True))
            estudiantes[clave] = u.id
        course = Course(code="EN-GEN", name="Inglés General", is_active=True)
        db.add(course)
        await db.flush()
        lvl = Level(course_id=course.id, code="B1", name="Intermedio", order_index=3)
        db.add(lvl)
        starter = Plan(code="starter", name="Starter", price=1500, duration_months=1)
        pro = Plan(code="professional", name="Professional", price=3000, duration_months=1)
        db.add_all([starter, pro])
        await db.flush()
        db.add_all([
            PlanFeature(plan_id=starter.id, feature="Certificado al final del nivel", is_included=False,
                        feature_key="certificates", order_index=20),
            PlanFeature(plan_id=pro.id, feature="Certificado al final del nivel", is_included=True,
                        feature_key="certificates", order_index=20),
        ])
        await db.flush()
        enrs = {}
        for clave, plan in (("kiaraly", pro), ("jose", pro), ("starter", starter), ("rapido", pro)):
            e = Enrollment(student_id=estudiantes[clave], course_id=course.id, level_id=lvl.id,
                           plan_id=plan.id, modality=Modality.online, is_active=False,
                           academic_status="completed", completed_at=dt.datetime.now(dt.timezone.utc))
            db.add(e)
            await db.flush()
            enrs[clave] = e.id
        await db.commit()
        ids = {"course_id": course.id, "level_id": lvl.id, "stu": estudiantes, "enr": enrs}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/auth/login", json={"email": "admin.cert@dorismon.do", "password": "Clave123!"})
        assert r.status_code == 200, r.text
        ids["AH"] = {"Authorization": f"Bearer {r.json()['access_token']}"}
        ids["client"] = client
        yield ids
    try:
        os.unlink(_TMP_DB.name)
    except OSError:
        pass


@pytest.fixture
def correos(monkeypatch):
    enviados = []

    async def fake_send_email(to, subject, html, text=""):
        enviados.append({"to": to, "subject": subject, "html": html})
        return True

    monkeypatch.setattr(email_service, "send_email", fake_send_email)
    return enviados


async def _emitir(env, clave, **extra):
    body = {"student_id": env["stu"][clave], "course_id": env["course_id"],
            "level_id": env["level_id"], "enrollment_id": env["enr"][clave], **extra}
    return await env["client"].post("/admin/certificates", headers=env["AH"], json=body)


def _texto_pdf(pdf: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(pdf)
        f.flush()
        try:
            return subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True).stdout
        except FileNotFoundError:
            return ""


# ───────────────────────── emisión: horas, correo, aviso de plan ─────────────────────────

@pytest.mark.asyncio(loop_scope="module")
async def test_emision_manual_horas_120_y_correo(env, correos):
    r = await _emitir(env, "kiaraly", final_grade=92)
    assert r.status_code == 201, r.text
    data = r.json()
    env["code_kiaraly"] = data["code"]
    assert "warning" not in data  # Professional sí incluye certificado
    async with SessionLocal() as db:
        cert = (await db.execute(select(Certificate).where(Certificate.code == data["code"]))).scalar_one()
        assert cert.hours == 120
        cert.issued_at = dt.date(2026, 12, 24)
        await db.commit()
    assert [c["to"] for c in correos] == ["kiaraly.cert@dorismon.do"]
    assert data["code"] in correos[0]["html"]


@pytest.mark.asyncio(loop_scope="module")
async def test_emision_rapida_horas_por_defecto_120(env, correos):
    r = await env["client"].post(f"/admin/certification-candidates/{env['enr']['rapido']}/issue",
                                 headers=env["AH"], json={})
    assert r.status_code in (200, 201), r.text
    async with SessionLocal() as db:
        cert = (await db.execute(select(Certificate).where(Certificate.code == r.json()["code"]))).scalar_one()
        assert cert.hours == 120
    assert len(correos) == 1


@pytest.mark.asyncio(loop_scope="module")
async def test_emision_no_falla_si_el_correo_falla(env, monkeypatch):
    async def explota(*a, **k):
        raise RuntimeError("Resend caído")

    monkeypatch.setattr(email_service, "send_email", explota)
    r = await _emitir(env, "jose")  # sin final_grade
    assert r.status_code == 201, r.text
    env["code_jose"] = r.json()["code"]


@pytest.mark.asyncio(loop_scope="module")
async def test_starter_recibe_aviso_pero_se_emite(env, correos):
    r = await _emitir(env, "starter", final_grade=85)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["plan_incluye_certificado"] is False
    assert "Starter" in data["warning"] and "no incluye certificado" in data["warning"]


# ───────────────────────── descarga del PDF ─────────────────────────

@pytest.mark.asyncio(loop_scope="module")
async def test_descarga_pdf_publica(env):
    code = env["code_kiaraly"]
    r = await env["client"].get(f"/certificate/{code}/pdf")  # sin sesión
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/pdf")
    assert r.headers["content-disposition"] == f'attachment; filename="Certificado-Dorismon-{code}.pdf"'
    assert r.content.startswith(b"%PDF-")
    assert len(r.content) > 10_000
    texto = _texto_pdf(r.content)
    if texto:
        assert "Kiaraly Martínez" in texto
        assert "24 de diciembre de 2026" in texto
        assert "92/100" in texto
        assert f"dorismon.com/certificate/{code}" in texto
        assert "Luis Dorismon" in texto

    ri = await env["client"].get(f"/certificate/{code}/pdf?inline=1")
    assert ri.status_code == 200
    assert ri.headers["content-disposition"].startswith("inline;")


@pytest.mark.asyncio(loop_scope="module")
async def test_pdf_sin_calificacion_y_con_acentos(env):
    code = env["code_jose"]
    r = await env["client"].get(f"/certificate/{code}/pdf")
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF-")
    texto = _texto_pdf(r.content)
    if texto:
        assert "José Peña" in texto
        assert "CALIFICACIÓN" not in texto


@pytest.mark.asyncio(loop_scope="module")
async def test_pdf_codigo_invalido_o_anulado_da_404(env):
    c = env["client"]
    assert (await c.get("/certificate/NOEXISTE123/pdf")).status_code == 404
    code = env["code_kiaraly"]
    async with SessionLocal() as db:
        cert = (await db.execute(select(Certificate).where(Certificate.code == code))).scalar_one()
        cert_id = cert.id
    rv = await c.post(f"/admin/certificates/{cert_id}/revoke", headers=env["AH"], json={"reason": "prueba"})
    assert rv.status_code == 200, rv.text
    r = await c.get(f"/certificate/{code}/pdf")
    assert r.status_code == 404
    assert (await c.get(f"/certificate/verify/{code}")).status_code == 404
    await c.post(f"/admin/certificates/{cert_id}/restore", headers=env["AH"])
    assert (await c.get(f"/certificate/{code}/pdf")).status_code == 200


# ───────────────────────── generador ─────────────────────────

def test_fecha_es_sin_corrimiento():
    assert fecha_es(dt.date(2026, 12, 24)) == "24 de diciembre de 2026"
    assert fecha_es("2026-01-01") == "1 de enero de 2026"
    assert fecha_es("2026-12-24T00:00:00") == "24 de diciembre de 2026"
    assert fecha_es(None) == ""


def test_generador_una_pagina_y_qr_correcto():
    pdf = generar_certificado_pdf(student_name="José Peña", level_code="A2", level_name="Elemental",
                                  course_name="Inglés General", hours=120, final_grade=None,
                                  issued_at=dt.date(2026, 12, 24), code="ABC123XYZ789")
    assert pdf.startswith(b"%PDF-")
    d = datos_certificado(student_name="José Peña", level_code="A2", level_name="Elemental",
                          course_name="Inglés General", hours=120, final_grade=None,
                          issued_at=dt.date(2026, 12, 24), code="ABC123XYZ789")
    assert d["verify_url"] == "https://dorismon.com/certificate/ABC123XYZ789"
    assert [x[0] for x in d["info"]] == ["Duración", "Fecha de emisión"]
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "c.pdf"
        p.write_bytes(pdf)
        info = subprocess.run(["pdfinfo", str(p)], capture_output=True, text=True)
        if info.returncode == 0:
            assert "Pages:           1" in info.stdout
            assert "792 x 612" in info.stdout
        subprocess.run(["pdftoppm", "-r", "150", "-png", str(p), str(Path(tmp) / "c")], capture_output=True)
        png = Path(tmp) / "c-1.png"
        if png.exists():
            z = subprocess.run(["zbarimg", "-q", "--raw", str(png)], capture_output=True, text=True)
            if z.returncode == 0:
                assert z.stdout.strip() == "https://dorismon.com/certificate/ABC123XYZ789"
