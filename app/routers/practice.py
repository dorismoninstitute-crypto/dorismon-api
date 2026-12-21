"""Fase 2 — Práctica libre y Tutor IA para estudiantes (reutilizando Gemini).

Mantiene /ai/* exclusivo para el equipo (_solo_staff) y ofrece endpoints
dedicados para estudiantes con:
- Adaptación al nivel CEFR actual (Student.current_level_id)
- Límites diarios configurables por plan (PracticeUsage)
- Guardrails estrictos (solo inglés, apto para menores, sin notas oficiales)
"""
import os
from datetime import date, datetime, timezone as tz
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.security import CurrentUser, get_current_user
from app.models import Enrollment, Level, Plan, PracticeUsage, Student
from app.services.ai_service import ai_ready, generar_reto_diario, tutor_practica_ingles

router = APIRouter(prefix="/practice", tags=["practice"])


def _daily_limit_for_plan(plan_code: str | None) -> int:
    code = (plan_code or "").strip().lower()
    defaults = {
        "starter": int(os.getenv("PRACTICE_LIMIT_STARTER", "15")),
        "professional": int(os.getenv("PRACTICE_LIMIT_PROFESSIONAL", "40")),
        "academy": int(os.getenv("PRACTICE_LIMIT_ACADEMY", "100")),
    }
    if code in defaults:
        return defaults[code]
    return int(os.getenv("PRACTICE_LIMIT_FREE", "8"))


def _require_student(user: CurrentUser) -> None:
    if user.role != "student":
        raise HTTPException(403, "La práctica libre y el Tutor IA están disponibles para cuentas de estudiante.")


async def _student_context(db: AsyncSession, student_id: str) -> dict:
    student = await db.get(Student, student_id)
    if not student:
        raise HTTPException(404, "Perfil de estudiante no encontrado.")

    level_code = "A1"
    level_name = "Principiante"
    if student.current_level_id:
        lvl = await db.get(Level, student.current_level_id)
        if lvl:
            level_code = lvl.code
            level_name = lvl.name

    # Plan activo con mayor límite diario (si tiene varios)
    rows = (await db.execute(
        select(Enrollment, Plan)
        .outerjoin(Plan, Enrollment.plan_id == Plan.id)
        .where(
            Enrollment.student_id == student_id,
            Enrollment.is_active.is_(True),
        )
    )).all()

    plan_code = None
    plan_name = "Prueba / Sin plan activo"
    daily_limit = _daily_limit_for_plan(None)
    for _enr, pl in rows:
        if not pl:
            continue
        lim = _daily_limit_for_plan(pl.code)
        if plan_code is None or lim >= daily_limit:
            plan_code = pl.code
            plan_name = pl.name
            daily_limit = lim

    hoy = date.today()
    usage = (await db.execute(
        select(PracticeUsage).where(
            PracticeUsage.student_id == student_id,
            PracticeUsage.usage_date == hoy,
        )
    )).scalar_one_or_none()

    used = usage.messages_used if usage else 0
    voice_used = usage.voice_turns_used if usage else 0

    return {
        "level_code": level_code,
        "level_name": level_name,
        "plan_code": plan_code,
        "plan_name": plan_name,
        "daily_limit": daily_limit,
        "messages_used": used,
        "voice_turns_used": voice_used,
        "remaining": max(0, daily_limit - used),
        "usage_row": usage,
        "today": hoy,
    }


@router.get("/status")
async def practice_status(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Estado de la práctica libre y cuota diaria del estudiante."""
    _require_student(user)
    ctx = await _student_context(db, user.user_id)
    return {
        "ai_ready": ai_ready(),
        "level_code": ctx["level_code"],
        "level_name": ctx["level_name"],
        "plan_code": ctx["plan_code"],
        "plan_name": ctx["plan_name"],
        "messages_used": ctx["messages_used"],
        "voice_turns_used": ctx["voice_turns_used"],
        "daily_limit": ctx["daily_limit"],
        "remaining": ctx["remaining"],
        "is_official_grade": False,
    }


@router.post("/tutor")
async def practice_tutor(
    body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Envía un turno al Tutor IA de inglés (texto o voz) respetando nivel y cuota diaria."""
    _require_student(user)

    mensaje = str(body.get("message") or "").strip()
    if not mensaje:
        raise HTTPException(400, "Escribe o dicta un mensaje para practicar.")
    if len(mensaje) > 1000:
        raise HTTPException(400, "El mensaje es demasiado largo (máximo 1000 caracteres).")

    modo = str(body.get("mode") or "free").strip().lower()
    if modo not in ("free", "roleplay", "grammar"):
        raise HTTPException(400, "Modo inválido. Usa 'free', 'roleplay' o 'grammar'.")

    used_voice = bool(body.get("used_voice", False))
    historial = body.get("history") if isinstance(body.get("history"), list) else []

    ctx = await _student_context(db, user.user_id)
    if ctx["messages_used"] >= ctx["daily_limit"]:
        raise HTTPException(
            429,
            f"Alcanzaste tu límite diario de {ctx['daily_limit']} mensajes de práctica ({ctx['plan_name']}). "
            "Vuelve mañana o mejora tu plan para practicar más.",
        )

    try:
        respuesta = await tutor_practica_ingles(
            nivel=ctx["level_code"],
            mensaje=mensaje,
            modo=modo,
            historial=historial,
        )
    except RuntimeError as e:
        raise HTTPException(503, str(e))

    usage = ctx["usage_row"]
    if not usage:
        usage = PracticeUsage(
            student_id=user.user_id,
            usage_date=ctx["today"],
            messages_used=1,
            voice_turns_used=1 if used_voice else 0,
            updated_at=datetime.now(tz.utc),
        )
        db.add(usage)
    else:
        usage.messages_used = (usage.messages_used or 0) + 1
        if used_voice:
            usage.voice_turns_used = (usage.voice_turns_used or 0) + 1
        usage.updated_at = datetime.now(tz.utc)

    await db.commit()

    new_used = usage.messages_used
    new_voice = usage.voice_turns_used
    return {
        "reply_en": respuesta["reply_en"],
        "correction_es": respuesta["correction_es"],
        "tip_es": respuesta["tip_es"],
        "follow_up_en": respuesta["follow_up_en"],
        "level_code": ctx["level_code"],
        "mode": modo,
        "is_official_grade": False,
        "usage": {
            "messages_used": new_used,
            "voice_turns_used": new_voice,
            "daily_limit": ctx["daily_limit"],
            "remaining": max(0, ctx["daily_limit"] - new_used),
        },
    }


@router.post("/daily-challenge")
async def practice_daily_challenge(
    body: dict | None = None,
    user: Annotated[CurrentUser, Depends(get_current_user)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Genera un mini reto diario adaptado al nivel CEFR del estudiante."""
    _require_student(user)
    ctx = await _student_context(db, user.user_id)
    tema = str((body or {}).get("topic") or "").strip()[:120] or None

    try:
        reto = await generar_reto_diario(nivel=ctx["level_code"], tema=tema)
    except RuntimeError as e:
        raise HTTPException(503, str(e))

    return {
        "level_code": ctx["level_code"],
        "challenge": reto,
        "is_official_grade": False,
        "usage": {
            "messages_used": ctx["messages_used"],
            "voice_turns_used": ctx["voice_turns_used"],
            "daily_limit": ctx["daily_limit"],
            "remaining": ctx["remaining"],
        },
    }
