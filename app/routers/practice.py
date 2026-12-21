"""Fase 2 — Práctica libre y Tutor IA para estudiantes (reutilizando Gemini).

Mantiene /ai/* exclusivo para el equipo (_solo_staff) y ofrece endpoints
dedicados para estudiantes con:
- Adaptación al nivel CEFR actual (Student.current_level_id)
- Límites diarios configurables por plan (PracticeUsage)
- Guardrails estrictos (solo inglés, apto para menores, sin notas oficiales)
- Tarjetas de vocabulario, ejercicios de escuchar y completar, y mini reto diario
- Resumen de práctica de últimos 7 días visible para el profesor
"""
import json
import os
from datetime import date, datetime, timedelta, timezone as tz
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.security import CurrentUser, get_current_user
from app.models import ClassSeries, Enrollment, Level, Plan, PracticeUsage, Student, User
from app.services.ai_service import ai_ready, generar_reto_diario, tutor_practica_ingles

router = APIRouter(prefix="/practice", tags=["practice"])


# Banco determinista por nivel CEFR (respaldo inmediato sin depender de cuota externa)
_VOCAB_BANK: dict[str, list[dict]] = {
    "A1": [
        {"word": "Good morning", "meaning_es": "Buenos días", "example_en": "Good morning! How are you today?", "pronunciation_tip_es": "Suena parecido a 'gud mór-ning'."},
        {"word": "Please / Thank you", "meaning_es": "Por favor / Gracias", "example_en": "A cup of coffee, please. Thank you!", "pronunciation_tip_es": "En 'thank', coloca la lengua suavemente entre los dientes."},
        {"word": "Schedule", "meaning_es": "Horario", "example_en": "My English class schedule is on Mondays and Wednesdays.", "pronunciation_tip_es": "En inglés americano suena 'ské-yul'."},
        {"word": "Where is...?", "meaning_es": "¿Dónde está...?", "example_en": "Excuse me, where is the bus stop?", "pronunciation_tip_es": "Suena 'uer is'."},
        {"word": "I would like", "meaning_es": "Me gustaría", "example_en": "I would like a glass of water, please.", "pronunciation_tip_es": "La 'l' en 'would' no se pronuncia ('wud')."},
        {"word": "Every day", "meaning_es": "Todos los días", "example_en": "I practice English every day for ten minutes.", "pronunciation_tip_es": "Pronuncia con ritmo suave: 'év-ri dei'."},
    ],
    "A2": [
        {"word": "Look forward to", "meaning_es": "Tener muchas ganas de / esperar con ilusión", "example_en": "I look forward to seeing you next week.", "pronunciation_tip_es": "Después de 'to' usa verbo en -ing."},
        {"word": "Commute", "meaning_es": "Traslado diario al trabajo o estudio", "example_en": "My morning commute takes thirty minutes.", "pronunciation_tip_es": "Acento en la segunda sílaba: 'ko-miút'."},
        {"word": "Available", "meaning_es": "Disponible", "example_en": "Are you available for a quick call tomorrow?", "pronunciation_tip_es": "Suena 'a-véi-la-bol'."},
        {"word": "Appointment", "meaning_es": "Cita (médica, profesional)", "example_en": "I have a dentist appointment at 4 p.m.", "pronunciation_tip_es": "Acento en 'point': 'a-póint-ment'."},
        {"word": "Actually", "meaning_es": "En realidad / de hecho", "example_en": "I thought it was hard, but it is actually very fun.", "pronunciation_tip_es": "No significa 'actualmente'; significa 'en realidad'."},
        {"word": "Catch up", "meaning_es": "Ponerse al día", "example_en": "Let's grab coffee and catch up soon!", "pronunciation_tip_es": "Une las dos palabras al hablar: 'kach-áp'."},
    ],
    "B1": [
        {"word": "Itinerary", "meaning_es": "Itinerario de viaje", "example_en": "Let's review our itinerary before going to the airport.", "pronunciation_tip_es": "En inglés de EE. UU.: 'ai-tí-ne-re-ri'."},
        {"word": "Deadline", "meaning_es": "Fecha límite", "example_en": "We finished the project two days before the deadline.", "pronunciation_tip_es": "Acento en la primera sílaba: 'déd-lain'."},
        {"word": "Reliable", "meaning_es": "Confiable", "example_en": "She is a very reliable teammate.", "pronunciation_tip_es": "Suena 'ri-lái-a-bol'."},
        {"word": "Figure out", "meaning_es": "Resolver / descifrar / entender", "example_en": "Don't worry, we will figure out a solution together.", "pronunciation_tip_es": "Phrasal verb muy usado en conversación diaria."},
        {"word": "Feedback", "meaning_es": "Retroalimentación / comentarios", "example_en": "Thank you for your helpful feedback on my presentation.", "pronunciation_tip_es": "Acento en 'feed': 'fíd-bak'."},
        {"word": "On the other hand", "meaning_es": "Por otro lado", "example_en": "Working from home saves time; on the other hand, I miss my colleagues.", "pronunciation_tip_es": "Conector excelente para comparar ideas."},
    ],
    "B2": [
        {"word": "Streamline", "meaning_es": "Agilizar / simplificar un proceso", "example_en": "The new software helped us streamline customer onboarding.", "pronunciation_tip_es": "Suena 'strím-lain'."},
        {"word": "Take into account", "meaning_es": "Tener en cuenta", "example_en": "We should take the local time zone into account.", "pronunciation_tip_es": "Úsalo para sonar más natural en reuniones."},
        {"word": "Outcome", "meaning_es": "Resultado final", "example_en": "We are optimistic about the outcome of the negotiation.", "pronunciation_tip_es": "Acento en 'out': 'áut-kom'."},
        {"word": "Compelling", "meaning_es": "Convincente / atractivo", "example_en": "She made a compelling argument for the proposal.", "pronunciation_tip_es": "Acento en 'pel': 'kom-pé-ling'."},
        {"word": "Trade-off", "meaning_es": "Equilibrio / concesión entre dos opciones", "example_en": "There is always a trade-off between speed and perfection.", "pronunciation_tip_es": "Une ambas palabras: 'tréid-of'."},
    ],
    "C1": [
        {"word": "Ubiquitous", "meaning_es": "Omnipresente / que está en todas partes", "example_en": "Smartphones have become ubiquitous in modern education.", "pronunciation_tip_es": "Suena 'iu-bí-kui-tos'."},
        {"word": "Nuance", "meaning_es": "Matiz sutil", "example_en": "Understanding cultural nuance improves international communication.", "pronunciation_tip_es": "Suena 'niú-ans'."},
        {"word": "Mitigate", "meaning_es": "Mitigar / reducir el impacto", "example_en": "Clear documentation helps mitigate operational risks.", "pronunciation_tip_es": "Acento en la primera sílaba: 'mí-ti-gueit'."},
        {"word": "Notwithstanding", "meaning_es": "A pesar de / no obstante", "example_en": "Notwithstanding the initial delays, the launch succeeded.", "pronunciation_tip_es": "Registro formal y profesional."},
    ],
}

_LISTENING_BANK: dict[str, list[dict]] = {
    "A1": [
        {"id": "a1-1", "audio_sentence_en": "I drink coffee every morning before work.", "masked_sentence_en": "I drink ___ every morning before work.", "missing_word": "coffee", "hint_es": "Bebida caliente muy popular en la mañana", "translation_es": "Tomo café todas las mañanas antes del trabajo."},
        {"id": "a1-2", "audio_sentence_en": "My English class starts at seven o'clock.", "masked_sentence_en": "My English class ___ at seven o'clock.", "missing_word": "starts", "hint_es": "Verbo 'comenzar' en tercera persona", "translation_es": "Mi clase de inglés comienza a las siete en punto."},
        {"id": "a1-3", "audio_sentence_en": "Can you repeat that slowly, please?", "masked_sentence_en": "Can you ___ that slowly, please?", "missing_word": "repeat", "hint_es": "Pedir que alguien diga algo de nuevo", "translation_es": "¿Puedes repetir eso despacio, por favor?"},
    ],
    "A2": [
        {"id": "a2-1", "audio_sentence_en": "I am looking forward to our next class.", "masked_sentence_en": "I am looking ___ to our next class.", "missing_word": "forward", "hint_es": "Parte de la expresión 'tener muchas ganas de'", "translation_es": "Tengo muchas ganas de nuestra próxima clase."},
        {"id": "a2-2", "audio_sentence_en": "She usually takes the bus to the office.", "masked_sentence_en": "She ___ takes the bus to the office.", "missing_word": "usually", "hint_es": "Adverbio de frecuencia ('normalmente')", "translation_es": "Ella normalmente toma el autobús a la oficina."},
        {"id": "a2-3", "audio_sentence_en": "We booked a hotel near the beach.", "masked_sentence_en": "We ___ a hotel near the beach.", "missing_word": "booked", "hint_es": "Pasado de reservar", "translation_es": "Reservamos un hotel cerca de la playa."},
    ],
    "B1": [
        {"id": "b1-1", "audio_sentence_en": "We finished the project before the deadline.", "masked_sentence_en": "We finished the project before the ___.", "missing_word": "deadline", "hint_es": "Fecha límite de entrega", "translation_es": "Terminamos el proyecto antes de la fecha límite."},
        {"id": "b1-2", "audio_sentence_en": "Thank you for your helpful feedback today.", "masked_sentence_en": "Thank you for your helpful ___ today.", "missing_word": "feedback", "hint_es": "Comentarios o retroalimentación", "translation_es": "Gracias por tus comentarios útiles hoy."},
        {"id": "b1-3", "audio_sentence_en": "Let's figure out the best schedule together.", "masked_sentence_en": "Let's ___ out the best schedule together.", "missing_word": "figure", "hint_es": "Parte de 'figure out' (resolver/encontrar)", "translation_es": "Encontremos juntos el mejor horario."},
    ],
    "B2": [
        {"id": "b2-1", "audio_sentence_en": "We should take the time difference into account.", "masked_sentence_en": "We should take the time difference into ___.", "missing_word": "account", "hint_es": "Expresión 'tener en cuenta'", "translation_es": "Deberíamos tener en cuenta la diferencia horaria."},
        {"id": "b2-2", "audio_sentence_en": "The new platform helped streamline our workflow.", "masked_sentence_en": "The new platform helped ___ our workflow.", "missing_word": "streamline", "hint_es": "Verbo para agilizar o simplificar", "translation_es": "La nueva plataforma ayudó a agilizar nuestro flujo de trabajo."},
    ],
    "C1": [
        {"id": "c1-1", "audio_sentence_en": "Clear communication helps mitigate potential misunderstandings.", "masked_sentence_en": "Clear communication helps ___ potential misunderstandings.", "missing_word": "mitigate", "hint_es": "Reducir o mitigar un riesgo", "translation_es": "Una comunicación clara ayuda a mitigar posibles malentendidos."},
        {"id": "c1-2", "audio_sentence_en": "She noticed every subtle nuance in the speaker's tone.", "masked_sentence_en": "She noticed every subtle ___ in the speaker's tone.", "missing_word": "nuance", "hint_es": "Matiz sutil", "translation_es": "Ella notó cada matiz sutil en el tono del hablante."},
    ],
}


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


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return [str(x) for x in val if x] if isinstance(val, list) else []
    except Exception:
        return []


def _append_capped(raw: str | None, item: str, max_items: int = 10) -> str:
    lst = _parse_json_list(raw)
    clean = item.strip()[:160]
    if clean:
        lst.append(clean)
    return json.dumps(lst[-max_items:], ensure_ascii=False)


async def _get_or_create_today_usage(db: AsyncSession, student_id: str, hoy: date) -> PracticeUsage:
    usage = (await db.execute(
        select(PracticeUsage).where(
            PracticeUsage.student_id == student_id,
            PracticeUsage.usage_date == hoy,
        )
    )).scalar_one_or_none()
    if not usage:
        usage = PracticeUsage(
            student_id=student_id,
            usage_date=hoy,
            messages_used=0,
            voice_turns_used=0,
            challenges_completed=0,
            exercises_completed=0,
            updated_at=datetime.now(tz.utc),
        )
        db.add(usage)
        await db.flush()
    return usage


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


@router.get("/vocabulary")
async def practice_vocabulary(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Tarjetas de vocabulario adaptadas al nivel CEFR del estudiante (respaldo offline determinista)."""
    _require_student(user)
    ctx = await _student_context(db, user.user_id)
    lvl = ctx["level_code"].upper()
    cards = _VOCAB_BANK.get(lvl) or _VOCAB_BANK["A1"]
    return {
        "level_code": lvl,
        "cards": cards,
        "is_official_grade": False,
    }


@router.get("/listening")
async def practice_listening(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Ejercicios cortos de escuchar y completar adaptados al nivel CEFR del estudiante."""
    _require_student(user)
    ctx = await _student_context(db, user.user_id)
    lvl = ctx["level_code"].upper()
    items = _LISTENING_BANK.get(lvl) or _LISTENING_BANK["A1"]
    return {
        "level_code": lvl,
        "items": items,
        "is_official_grade": False,
    }


@router.post("/activity")
async def log_practice_activity(
    body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Registra ejercicios de vocabulario, escucha o retos completados (no consume mensajes del tutor)."""
    _require_student(user)
    kind = str(body.get("kind") or "").strip().lower()
    if kind not in ("vocabulary", "listening", "challenge"):
        raise HTTPException(400, "Tipo de actividad inválido. Usa 'vocabulary', 'listening' o 'challenge'.")

    hoy = date.today()
    usage = await _get_or_create_today_usage(db, user.user_id, hoy)
    if kind == "challenge":
        usage.challenges_completed = (usage.challenges_completed or 0) + 1
    else:
        usage.exercises_completed = (usage.exercises_completed or 0) + 1
    topic = str(body.get("topic") or kind).strip()
    usage.recent_topics = _append_capped(usage.recent_topics, topic)
    usage.updated_at = datetime.now(tz.utc)
    await db.commit()
    return {
        "ok": True,
        "kind": kind,
        "challenges_completed": usage.challenges_completed,
        "exercises_completed": usage.exercises_completed,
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

    usage = await _get_or_create_today_usage(db, user.user_id, ctx["today"])
    usage.messages_used = (usage.messages_used or 0) + 1
    if used_voice:
        usage.voice_turns_used = (usage.voice_turns_used or 0) + 1
    mode_labels = {"free": "Conversación libre", "roleplay": "Situaciones reales", "grammar": "Gramática"}
    usage.recent_topics = _append_capped(usage.recent_topics, mode_labels.get(modo, modo))
    if respuesta.get("correction_es"):
        usage.frequent_corrections = _append_capped(usage.frequent_corrections, respuesta["correction_es"])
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


@router.get("/teacher/summary")
async def teacher_practice_summary(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Resumen de práctica libre (últimos 7 días) por estudiante para el profesor o Dirección."""
    if user.role not in ("teacher", "super_admin", "admin"):
        raise HTTPException(403, "Solo profesores y Dirección pueden consultar el resumen de práctica.")

    desde = date.today() - timedelta(days=6)

    # Estudiantes visibles para este profesor (o todos los activos para Dirección)
    stmt = (
        select(Enrollment, User, Level)
        .join(User, Enrollment.student_id == User.id)
        .outerjoin(Level, Enrollment.level_id == Level.id)
        .outerjoin(ClassSeries, Enrollment.series_id == ClassSeries.id)
        .where(Enrollment.is_active.is_(True))
    )
    if user.role == "teacher":
        stmt = stmt.where(
            or_(
                Enrollment.teacher_id == user.user_id,
                ClassSeries.teacher_id == user.user_id,
            )
        )

    enr_rows = (await db.execute(stmt)).all()
    students_map: dict[str, dict] = {}
    for enr, u, lvl in enr_rows:
        if u.id not in students_map:
            students_map[u.id] = {
                "student_id": u.id,
                "student_name": u.full_name,
                "student_email": u.email,
                "level_code": lvl.code if lvl else "A1",
                "messages_7d": 0,
                "voice_turns_7d": 0,
                "challenges_7d": 0,
                "exercises_7d": 0,
                "active_days_7d": 0,
                "recent_topics": [],
                "frequent_corrections": [],
            }

    if not students_map:
        return {"days": 7, "items": []}

    usage_rows = (await db.execute(
        select(PracticeUsage).where(
            PracticeUsage.student_id.in_(list(students_map.keys())),
            PracticeUsage.usage_date >= desde,
        ).order_by(PracticeUsage.usage_date.desc())
    )).scalars().all()

    for urow in usage_rows:
        entry = students_map.get(urow.student_id)
        if not entry:
            continue
        entry["messages_7d"] += urow.messages_used or 0
        entry["voice_turns_7d"] += urow.voice_turns_used or 0
        entry["challenges_7d"] += getattr(urow, "challenges_completed", 0) or 0
        entry["exercises_7d"] += getattr(urow, "exercises_completed", 0) or 0
        if (urow.messages_used or 0) > 0 or (getattr(urow, "exercises_completed", 0) or 0) > 0 or (getattr(urow, "challenges_completed", 0) or 0) > 0:
            entry["active_days_7d"] += 1
        for tp in _parse_json_list(getattr(urow, "recent_topics", None)):
            if tp not in entry["recent_topics"] and len(entry["recent_topics"]) < 5:
                entry["recent_topics"].append(tp)
        for corr in _parse_json_list(getattr(urow, "frequent_corrections", None)):
            if corr not in entry["frequent_corrections"] and len(entry["frequent_corrections"]) < 5:
                entry["frequent_corrections"].append(corr)

    items = sorted(
        students_map.values(),
        key=lambda x: (x["messages_7d"] + x["exercises_7d"] + x["challenges_7d"], x["student_name"]),
        reverse=True,
    )
    return {"days": 7, "items": items}
