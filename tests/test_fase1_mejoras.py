"""Pruebas de integración para Fase 1 de mejoras en dorismon-api.

Corre de forma aislada sobre una base SQLite temporal (sin tocar producción).
Ejecutar con: pytest tests/test_fase1_mejoras.py -v
"""
import datetime as dt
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

# Configurar SQLite temporal ANTES de importar app
_TMP_DB = tempfile.NamedTemporaryFile(prefix="dorismon_fase1_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.name}"
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-fase1-very-long-1234567890")

from sqlalchemy import select
from app.main import app
from app.core.db import init_db, SessionLocal
from app.core.security import hash_password
from app.models import (
    User, UserRole, Student, Teacher, Course, Level, Plan, PlanFeature,
    Enrollment, Modality, PaymentProof, PaymentProofStatus, TrialClass,
    Branch, Classroom, ClassSeries, ClassSession, SessionStatus, MakeupRequest,
)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    await init_db()
    async with SessionLocal() as db:
        # Admin, Teacher, Students
        admin = User(
            email="admin.f1@dorismon.do",
            full_name="Admin Fase1",
            password_hash=hash_password("AdminPass123!"),
            role=UserRole.super_admin,
            is_active=True,
        )
        teacher_u = User(
            email="prof.f1@dorismon.do",
            full_name="Prof Fase1",
            password_hash=hash_password("ProfPass123!"),
            role=UserRole.teacher,
            is_active=True,
        )
        stu1_u = User(
            email="stu1.f1@dorismon.do",
            full_name="Estudiante Uno",
            password_hash=hash_password("StuPass123!"),
            role=UserRole.student,
            is_active=True,
        )
        stu2_u = User(
            email="stu2.f1@dorismon.do",
            full_name="Estudiante Dos",
            password_hash=hash_password("StuPass123!"),
            role=UserRole.student,
            is_active=True,
        )
        stu3_u = User(
            email="stu3.f1@dorismon.do",
            full_name="Estudiante Tres",
            password_hash=hash_password("StuPass123!"),
            role=UserRole.student,
            is_active=True,
        )
        db.add_all([admin, teacher_u, stu1_u, stu2_u, stu3_u])
        await db.flush()

        db.add(Teacher(user_id=teacher_u.id))
        db.add(Student(user_id=stu1_u.id, placement_done=False))
        db.add(Student(user_id=stu2_u.id, placement_done=False))
        db.add(Student(user_id=stu3_u.id, placement_done=False))

        course = Course(code="EN-GEN", name="Inglés General", is_active=True)
        db.add(course)
        await db.flush()

        lvl_a1 = Level(course_id=course.id, code="A1", name="Principiante", order_index=1)
        lvl_a2 = Level(course_id=course.id, code="A2", name="Elemental", order_index=2)
        db.add_all([lvl_a1, lvl_a2])
        await db.flush()

        plan_starter = Plan(code="starter", name="Starter", price=1500.00, duration_months=1)
        plan_pro = Plan(code="professional", name="Professional", price=3000.00, duration_months=1)
        plan_acad = Plan(code="academy", name="Academy", price=5000.00, duration_months=1)
        db.add_all([plan_starter, plan_pro, plan_acad])
        await db.flush()

        db.add_all([
            PlanFeature(plan_id=plan_starter.id, feature="Modalidad: solo online", is_included=True, order_index=0),
            PlanFeature(plan_id=plan_pro.id, feature="Modalidad: online + híbrida", is_included=True, order_index=0),
            PlanFeature(plan_id=plan_acad.id, feature="Modalidad: online + presencial + híbrida", is_included=True, order_index=0),
        ])

        branch = Branch(name="Sede Central", address="Av. Winston Churchill, Santo Domingo", is_active=True)
        db.add(branch)
        await db.flush()

        aula_peq = Classroom(branch_id=branch.id, name="Aula 101", capacity=1)
        db.add(aula_peq)
        await db.flush()

        await db.commit()

        ids = {
            "admin_id": admin.id,
            "teacher_id": teacher_u.id,
            "stu1_id": stu1_u.id,
            "stu2_id": stu2_u.id,
            "stu3_id": stu3_u.id,
            "course_id": course.id,
            "lvl_a1_id": lvl_a1.id,
            "lvl_a2_id": lvl_a2.id,
            "plan_starter_id": plan_starter.id,
            "plan_pro_id": plan_pro.id,
            "plan_acad_id": plan_acad.id,
            "branch_id": branch.id,
            "classroom_id": aula_peq.id,
        }

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def tok(email, pw):
            r = await client.post("/auth/login", json={"email": email, "password": pw})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}

        ids["AH"] = await tok("admin.f1@dorismon.do", "AdminPass123!")
        ids["SH1"] = await tok("stu1.f1@dorismon.do", "StuPass123!")
        ids["SH2"] = await tok("stu2.f1@dorismon.do", "StuPass123!")
        ids["SH3"] = await tok("stu3.f1@dorismon.do", "StuPass123!")
        ids["client"] = client
        yield ids

    try:
        os.unlink(_TMP_DB.name)
    except OSError:
        pass


@pytest.mark.asyncio(loop_scope="module")
async def test_moneda_dop_por_defecto(env):
    c = env["client"]
    # 1. Plan creado en modelo sin currency usa DOP
    async with SessionLocal() as db:
        p = await db.get(Plan, env["plan_starter_id"])
        assert p.currency == "DOP"

    # 2. POST /admin/plans sin currency usa DOP
    r = await c.post("/admin/plans", headers=env["AH"], json={
        "code": "custom_f1", "name": "Plan Custom", "price": 2500.00
    })
    assert r.status_code == 201, r.text
    plan_id = r.json()["id"]
    async with SessionLocal() as db:
        p2 = await db.get(Plan, plan_id)
        assert p2.currency == "DOP"

    # 3. GET /plans devuelve allowed_modalities
    rp = await c.get("/plans")
    assert rp.status_code == 200
    by_code = {x["code"]: x for x in rp.json()}
    assert by_code["starter"]["allowed_modalities"] == ["online"]
    assert by_code["professional"]["allowed_modalities"] == ["online", "hibrida"]
    assert by_code["academy"]["allowed_modalities"] == ["online", "presencial", "hibrida"]


@pytest.mark.asyncio(loop_scope="module")
async def test_pagos_qik_validaciones_y_aprobacion_sin_duplicados(env):
    c = env["client"]
    base_payload = {
        "plan_id": env["plan_starter_id"],
        "course_id": env["course_id"],
        "level_id": env["lvl_a1_id"],
        "amount": 1500.00,
        "payment_date": dt.date.today().isoformat(),
        "reference_number": "QIK-REF-001",
        "voucher_url": "data:image/png;base64,iVBORw0KGgo=",
        "modality": "online",
        "payment_kind": "nueva",
    }

    # Monto incorrecto → 400
    r = await c.post("/payments/submit-proof", headers=env["SH1"], json={**base_payload, "amount": 1499.99})
    assert r.status_code == 400
    assert "no coincide" in r.json()["detail"].lower()

    # Modalidad inválida (sin fallback a online) → 400
    r = await c.post("/payments/submit-proof", headers=env["SH1"], json={**base_payload, "modality": "telepatia"})
    assert r.status_code == 400
    assert "modalidad inválida" in r.json()["detail"].lower()

    # Modalidad no incluida en Starter (presencial) → 400
    r = await c.post("/payments/submit-proof", headers=env["SH1"], json={**base_payload, "modality": "presencial"})
    assert r.status_code == 400
    assert "no está incluida" in r.json()["detail"].lower()

    # payment_kind inválido → 400
    r = await c.post("/payments/submit-proof", headers=env["SH1"], json={**base_payload, "payment_kind": "regalo"})
    assert r.status_code == 400

    # Envío válido → 201
    r = await c.post("/payments/submit-proof", headers=env["SH1"], json=base_payload)
    assert r.status_code == 201, r.text
    proof1_id = r.json()["id"]

    # Segundo comprobante pendiente del mismo estudiante para el mismo plan → 400
    r = await c.post("/payments/submit-proof", headers=env["SH1"], json={**base_payload, "reference_number": "QIK-REF-002"})
    assert r.status_code == 400
    assert "pendiente" in r.json()["detail"].lower()

    # Referencia repetida por otro estudiante → 400
    r = await c.post("/payments/submit-proof", headers=env["SH2"], json={**base_payload, "reference_number": "qik-ref-001"})
    assert r.status_code == 400
    assert "referencia" in r.json()["detail"].lower()

    # Aprobar comprobante 1 → crea UNA matrícula y NO marca placement_done=True
    ra = await c.post(f"/admin/payment-proofs/{proof1_id}/approve", headers=env["AH"], json={})
    assert ra.status_code == 200, ra.text

    async with SessionLocal() as db:
        stu1 = await db.get(Student, env["stu1_id"])
        assert stu1.placement_done is False
        enrs = (await db.execute(
            select(Enrollment).where(Enrollment.student_id == env["stu1_id"])
        )).scalars().all()
        assert len(enrs) == 1
        enr1_id = enrs[0].id
        p1 = await db.get(PaymentProof, proof1_id)
        assert p1.enrollment_id == enr1_id
        assert p1.payment_kind == "nueva"

    # Renovación mensual del mismo estudiante → reutiliza la matrícula existente, NO duplica
    r_ren = await c.post("/payments/submit-proof", headers=env["SH1"], json={
        **base_payload,
        "reference_number": "QIK-REF-REN-001",
        "payment_kind": "renovacion",
    })
    assert r_ren.status_code == 201, r_ren.text
    proof_ren_id = r_ren.json()["id"]

    ra2 = await c.post(f"/admin/payment-proofs/{proof_ren_id}/approve", headers=env["AH"], json={})
    assert ra2.status_code == 200, ra2.text

    async with SessionLocal() as db:
        enrs = (await db.execute(
            select(Enrollment).where(Enrollment.student_id == env["stu1_id"])
        )).scalars().all()
        assert len(enrs) == 1
        p_ren = await db.get(PaymentProof, proof_ren_id)
        assert p_ren.enrollment_id == enr1_id
        assert p_ren.payment_kind == "renovacion"


@pytest.mark.asyncio(loop_scope="module")
async def test_cierre_nivel_al_promover_y_certificados_y_siguiente_nivel(env):
    c = env["client"]
    # Crear matrícula lista para aprobación de finalización
    async with SessionLocal() as db:
        enr = Enrollment(
            student_id=env["stu2_id"],
            course_id=env["course_id"],
            level_id=env["lvl_a1_id"],
            plan_id=env["plan_acad_id"],
            modality=Modality.presencial,
            is_active=True,
            academic_status="completion_review",
        )
        db.add(enr)
        await db.commit()
        enr_id = enr.id

    # Aprobar finalización (con excepción porque no hay asistencias en el fixture)
    r_comp = await c.post(f"/admin/enrollments/{enr_id}/approve-completion", headers=env["AH"], json={
        "approve_exception": True,
        "exception_reason": "Evaluación aprobada en prueba Fase 1",
        "final_score": 92.5,
    })
    assert r_comp.status_code == 200, r_comp.text

    async with SessionLocal() as db:
        enr_db = await db.get(Enrollment, enr_id)
        assert enr_db.academic_status == "completed"
        assert enr_db.is_active is False
        assert enr_db.completion_snapshot is not None

    # POST /admin/certification-candidates/{id}/issue funciona con is_active=False
    r_issue = await c.post(f"/admin/certification-candidates/{enr_id}/issue", headers=env["AH"], json={
        "final_grade": 92.5,
    })
    assert r_issue.status_code in (200, 201), r_issue.text

    # POST /admin/certificates también funciona sobre una matrícula completada con is_active=False
    async with SessionLocal() as db:
        enr_c = Enrollment(
            student_id=env["stu3_id"],
            course_id=env["course_id"],
            level_id=env["lvl_a1_id"],
            plan_id=env["plan_acad_id"],
            modality=Modality.online,
            is_active=False,
            academic_status="completed",
            completed_at=dt.datetime.now(dt.timezone.utc),
        )
        db.add(enr_c)
        await db.commit()
        enr_c_id = enr_c.id

    r_cert = await c.post("/admin/certificates", headers=env["AH"], json={
        "student_id": env["stu3_id"],
        "course_id": env["course_id"],
        "level_id": env["lvl_a1_id"],
        "enrollment_id": enr_c_id,
        "final_grade": 90,
    })
    assert r_cert.status_code == 201, r_cert.text

    # POST /admin/enrollments/{id}/next-level funciona con is_active=False
    r_next = await c.post(f"/admin/enrollments/{enr_id}/next-level", headers=env["AH"], json={})
    assert r_next.status_code == 201, r_next.text
    assert r_next.json()["level_code"] == "A2"


@pytest.mark.asyncio(loop_scope="module")
async def test_grupos_modalidad_y_capacidad_aula(env):
    c = env["client"]
    async with SessionLocal() as db:
        # Grupo presencial con aula de capacidad 1
        serie_pres = ClassSeries(
            name="Grupo Presencial A1",
            course_id=env["course_id"],
            level_id=env["lvl_a1_id"],
            teacher_id=env["teacher_id"],
            modality=Modality.presencial,
            branch_id=env["branch_id"],
            classroom_id=env["classroom_id"],
            days_of_week="mon,wed",
            start_date=dt.date.today(),
            start_time_hhmm="18:00",
            duration_min=60,
            capacity=5,  # capacidad del grupo mayor que el aula (1)
        )
        # Grupo online A2 para probar next-level mismatch
        serie_online_a2 = ClassSeries(
            name="Grupo Online A2",
            course_id=env["course_id"],
            level_id=env["lvl_a2_id"],
            teacher_id=env["teacher_id"],
            modality=Modality.online,
            days_of_week="tue,thu",
            start_date=dt.date.today(),
            start_time_hhmm="19:00",
            duration_min=60,
            capacity=6,
        )
        db.add_all([serie_pres, serie_online_a2])
        await db.flush()

        # Matrícula online en A1 (no debe entrar en grupo presencial)
        enr_online = Enrollment(
            student_id=env["stu3_id"],
            course_id=env["course_id"],
            level_id=env["lvl_a1_id"],
            plan_id=env["plan_starter_id"],
            modality=Modality.online,
            is_active=True,
        )
        # Dos matrículas presenciales en A1 (el aula tiene capacidad 1)
        enr_p1 = Enrollment(
            student_id=env["stu1_id"],
            course_id=env["course_id"],
            level_id=env["lvl_a1_id"],
            plan_id=env["plan_acad_id"],
            modality=Modality.presencial,
            is_active=True,
        )
        enr_p2 = Enrollment(
            student_id=env["stu2_id"],
            course_id=env["course_id"],
            level_id=env["lvl_a1_id"],
            plan_id=env["plan_acad_id"],
            modality=Modality.presencial,
            is_active=True,
        )
        db.add_all([enr_online, enr_p1, enr_p2])
        await db.commit()
        s_pres_id = serie_pres.id
        s_on_a2_id = serie_online_a2.id
        e_on_id, e_p1_id, e_p2_id = enr_online.id, enr_p1.id, enr_p2.id

    # Modalidad distinta → 400
    r = await c.post(f"/admin/enrollments/{e_on_id}/assign-group", headers=env["AH"], json={"series_id": s_pres_id})
    assert r.status_code == 400
    assert "modalidad" in r.json()["detail"].lower()

    # Primera matrícula presencial cabe en el aula (capacidad 1) → 200
    r1 = await c.post(f"/admin/enrollments/{e_p1_id}/assign-group", headers=env["AH"], json={"series_id": s_pres_id})
    assert r1.status_code == 200, r1.text

    # Segunda matrícula presencial excede Classroom.capacity=1 → 400
    r2 = await c.post(f"/admin/enrollments/{e_p2_id}/assign-group", headers=env["AH"], json={"series_id": s_pres_id})
    assert r2.status_code == 400
    assert "capacidad máxima" in r2.json()["detail"].lower()

    # next-level con grupo de modalidad distinta → 400
    async with SessionLocal() as db:
        enr_done = Enrollment(
            student_id=env["stu1_id"],
            course_id=env["course_id"],
            level_id=env["lvl_a1_id"],
            plan_id=env["plan_acad_id"],
            modality=Modality.presencial,
            is_active=False,
            academic_status="completed",
        )
        db.add(enr_done)
        await db.commit()
        done_id = enr_done.id

    rn = await c.post(f"/admin/enrollments/{done_id}/next-level", headers=env["AH"], json={
        "level_id": env["lvl_a2_id"],
        "series_id": s_on_a2_id,
    })
    assert rn.status_code == 400


@pytest.mark.asyncio(loop_scope="module")
async def test_video_dorismon_sedes_privadas_trial_y_reposiciones(env, monkeypatch):
    c = env["client"]
    monkeypatch.setenv("LIVEKIT_URL", "wss://test.livekit.cloud")
    monkeypatch.setenv("LIVEKIT_API_KEY", "testkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "testsecret")

    fut = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)).isoformat()

    # 1. Trial presencial sin branch_id → 400; con branch_id → 200 y guarda branch_id + dorismon
    async with SessionLocal() as db:
        tc_pres = TrialClass(student_id=env["stu1_id"], modality=Modality.presencial, preferred_level="A1")
        tc_on = TrialClass(student_id=env["stu2_id"], modality=Modality.online, preferred_level="A1")
        db.add_all([tc_pres, tc_on])
        await db.commit()
        tc_pres_id, tc_on_id = tc_pres.id, tc_on.id

    r_bad = await c.post(f"/admin/trial-classes/{tc_pres_id}/schedule", headers=env["AH"], json={
        "teacher_id": env["teacher_id"], "scheduled_at": fut,
    })
    assert r_bad.status_code == 400

    r_ok_pres = await c.post(f"/admin/trial-classes/{tc_pres_id}/schedule", headers=env["AH"], json={
        "teacher_id": env["teacher_id"], "scheduled_at": fut,
        "branch_id": env["branch_id"], "classroom_id": env["classroom_id"],
    })
    assert r_ok_pres.status_code == 200, r_ok_pres.text

    r_ok_on = await c.post(f"/admin/trial-classes/{tc_on_id}/schedule", headers=env["AH"], json={
        "teacher_id": env["teacher_id"], "scheduled_at": fut,
    })
    assert r_ok_on.status_code == 200, r_ok_on.text

    async with SessionLocal() as db:
        t1 = await db.get(TrialClass, tc_pres_id)
        s1 = await db.get(ClassSession, t1.session_id)
        assert s1.branch_id == env["branch_id"]
        assert s1.classroom_id == env["classroom_id"]

        t2 = await db.get(TrialClass, tc_on_id)
        s2 = await db.get(ClassSession, t2.session_id)
        assert s2.video_provider == "dorismon"

    # 2. Clase privada presencial sin sede → 400; con sede → 201
    r_priv_bad = await c.post("/admin/private-classes", headers=env["AH"], json={
        "student_id": env["stu1_id"], "teacher_id": env["teacher_id"],
        "course_id": env["course_id"], "level_id": env["lvl_a1_id"],
        "title": "Privada Presencial Sin Sede", "starts_at_utc": fut,
        "modality": "presencial",
    })
    assert r_priv_bad.status_code == 400

    r_priv_ok = await c.post("/admin/private-classes", headers=env["AH"], json={
        "student_id": env["stu1_id"], "teacher_id": env["teacher_id"],
        "course_id": env["course_id"], "level_id": env["lvl_a1_id"],
        "title": "Privada Híbrida Con Sede", "starts_at_utc": fut,
        "modality": "hibrida", "branch_id": env["branch_id"], "classroom_id": env["classroom_id"],
    })
    assert r_priv_ok.status_code == 201, r_priv_ok.text
    priv_id = r_priv_ok.json()["session_id"]

    async with SessionLocal() as db:
        sp = await db.get(ClassSession, priv_id)
        assert sp.video_provider == "dorismon"
        assert sp.branch_id == env["branch_id"]
        assert sp.classroom_id == env["classroom_id"]

    # 3. schedule_makeup y create_makeup_direct copian branch_id y classroom_id de la clase original
    async with SessionLocal() as db:
        mk_req = MakeupRequest(
            student_id=env["stu1_id"],
            original_session_id=priv_id,
            status="pending",
            reason="Falta justificada",
        )
        db.add(mk_req)
        await db.commit()
        mk_req_id = mk_req.id

    fut2 = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)).isoformat()
    r_mk = await c.post(f"/admin/makeup-requests/{mk_req_id}/schedule", headers=env["AH"], json={
        "starts_at_utc": fut2,
    })
    assert r_mk.status_code == 200, r_mk.text

    fut3 = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=4)).isoformat()
    r_mk_dir = await c.post("/admin/makeup-requests/direct", headers=env["AH"], json={
        "student_id": env["stu1_id"],
        "original_session_id": priv_id,
        "starts_at_utc": fut3,
    })
    assert r_mk_dir.status_code == 201, r_mk_dir.text

    async with SessionLocal() as db:
        mreq = await db.get(MakeupRequest, mk_req_id)
        smk1 = await db.get(ClassSession, mreq.makeup_session_id)
        assert smk1.branch_id == env["branch_id"]
        assert smk1.classroom_id == env["classroom_id"]

        dir_sess_id = r_mk_dir.json().get("session_id") or r_mk_dir.json().get("makeup_session_id")
        if dir_sess_id:
            smk2 = await db.get(ClassSession, dir_sess_id)
        else:
            all_dir = (await db.execute(
                select(MakeupRequest).where(MakeupRequest.created_by == "admin")
            )).scalars().all()
            smk2 = await db.get(ClassSession, all_dir[-1].makeup_session_id)
        assert smk2.branch_id == env["branch_id"]
        assert smk2.classroom_id == env["classroom_id"]


# ───────────── Fase 1: planes confirmados por Luis (precios RD$, clases y certificado) ─────────────

def _seed_plans_ast():
    """Lee del código de seed.py los Plan(...) iniciales y sus PlanFeature estructuradas."""
    import ast
    tree = ast.parse((Path(ROOT) / "seed.py").read_text(encoding="utf-8"))
    plans, feats = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "plans" for t in node.targets):
            if isinstance(node.value, ast.List):
                for el in node.value.elts:
                    if isinstance(el, ast.Call) and getattr(el.func, "id", "") == "Plan":
                        kw = {k.arg: ast.literal_eval(k.value) for k in el.keywords}
                        plans[kw["code"]] = kw
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "plan_features_data" for t in node.targets):
            feats = ast.literal_eval(node.value)
    return plans, feats


def test_seed_planes_confirmados_por_luis():
    plans, feats = _seed_plans_ast()
    esperado = {
        "starter": (1500.00, "8 clases grupales al mes", False),
        "professional": (3000.00, "16 clases grupales al mes", True),
        "academy": (5000.00, "24 clases grupales al mes", True),
    }
    assert set(plans) == set(esperado)
    for code, (precio, clases, cert) in esperado.items():
        p = plans[code]
        assert p["price"] == precio, (code, p["price"])
        assert p.get("currency") == "DOP", (code, p.get("currency"))
        assert p["description"] == clases, (code, p["description"])
        texto = (p["description"] + " " + p.get("features", "")).lower()
        assert "ilimitad" not in texto, code
        # La cifra de clases coincide con la feature estructurada "N clases grupales al mes"
        grupales = [f for f in feats[code] if f[3] == "grupal_classes"]
        assert grupales and grupales[0][0].startswith(clases), (code, grupales)
        # Certificado según PlanFeature
        certs = [f for f in feats[code] if f[3] == "certificates"]
        assert len(certs) == 1 and certs[0][1] is cert, (code, certs)
    # Sin contradicciones viejas
    fuente = (Path(ROOT) / "seed.py").read_text(encoding="utf-8")
    for viejo in ('description="4 clases al mes"', 'description="8 clases al mes"', 'description="Clases ilimitadas"'):
        assert viejo not in fuente, viejo


@pytest.mark.asyncio(loop_scope="module")
async def test_certificado_respeta_plan_feature(env):
    from app.services.feature_gates import SIEMPRE_INCLUIDAS, student_has_feature, user_has_feature

    assert "certificates" not in SIEMPRE_INCLUIDAS

    c = env["client"]
    async with SessionLocal() as db:
        # Asegurar la feature "certificates" tal como la confirmó Luis
        for plan_id, incluido in ((env["plan_starter_id"], False), (env["plan_pro_id"], True), (env["plan_acad_id"], True)):
            ya = (await db.execute(select(PlanFeature).where(
                PlanFeature.plan_id == plan_id, PlanFeature.feature_key == "certificates"))).scalars().first()
            if not ya:
                db.add(PlanFeature(plan_id=plan_id, feature="Certificado al final del nivel",
                                   is_included=incluido, order_index=20, feature_key="certificates"))
        usuarios = {}
        for clave in ("starter", "pro", "acad"):
            u = User(email=f"cert.{clave}.f1@dorismon.do", full_name=f"Cert {clave}",
                     password_hash=hash_password("StuPass123!"), role=UserRole.student, is_active=True)
            db.add(u)
            await db.flush()
            db.add(Student(user_id=u.id, placement_done=True))
            usuarios[clave] = u.id
        await db.flush()
        for clave, plan_id in (("starter", env["plan_starter_id"]), ("pro", env["plan_pro_id"]), ("acad", env["plan_acad_id"])):
            db.add(Enrollment(student_id=usuarios[clave], course_id=env["course_id"], level_id=env["lvl_a1_id"],
                              plan_id=plan_id, modality=Modality.online, is_active=True))
        await db.commit()

        assert await student_has_feature(db, usuarios["starter"], "certificates") is False
        assert await student_has_feature(db, usuarios["pro"], "certificates") is True
        assert await student_has_feature(db, usuarios["acad"], "certificates") is True
        # Lo que sigue siendo básico para todos los planes no cambia
        assert await student_has_feature(db, usuarios["starter"], "quizzes") is True
        # Dirección conserva acceso total
        assert await user_has_feature(db, env["admin_id"], "certificates") is True

    # /auth/me/features (lo que usa el frontend) coincide
    for clave, esperado in (("starter", False), ("pro", True), ("acad", True)):
        r = await c.post("/auth/login", json={"email": f"cert.{clave}.f1@dorismon.do", "password": "StuPass123!"})
        assert r.status_code == 200, r.text
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        f = await c.get("/auth/me/features", headers=h)
        assert f.status_code == 200, f.text
        assert ("certificates" in f.json()["features"]) is esperado, (clave, f.json())

    # El flujo de certificados de Dirección sigue funcionando aunque el estudiante sea Starter
    async with SessionLocal() as db:
        enr = (await db.execute(select(Enrollment).where(
            Enrollment.student_id == usuarios["starter"]))).scalars().first()
        enr.is_active = False
        enr.academic_status = "completed"
        enr.completed_at = dt.datetime.now(dt.timezone.utc)
        await db.commit()
        enr_id = enr.id
    rc = await c.post("/admin/certificates", headers=env["AH"], json={
        "student_id": usuarios["starter"], "course_id": env["course_id"], "level_id": env["lvl_a1_id"],
        "enrollment_id": enr_id, "final_grade": 88,
    })
    assert rc.status_code == 201, rc.text
