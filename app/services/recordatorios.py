"""Recordatorios automáticos de Dorismon (barrido único).

Este módulo concentra TODO el barrido de recordatorios que antes vivía dentro
de `POST /admin/send-class-reminders`. Ahora lo llaman dos caminos:

  1. El endpoint `POST /admin/send-class-reminders` (cron externo / manual).
  2. El planificador interno (`bucle_recordatorios`), que corre dentro del
     propio servidor cada REMINDER_INTERVAL_MINUTES minutos.

Como ambos usan la misma función y cada aviso se deduplica (columnas
`reminder_*_sent_at` en las clases y `Notification.link` con una clave única
por actividad+estudiante), da igual quién lo dispare: nadie recibe el mismo
aviso dos veces.

Incluye:
  - Clase en 24 h (correo + campana + teléfono), con la hora en hora de RD.
  - Tareas que vencen mañana, respetando la audiencia real (1-a-1, grupo,
    profesor+nivel) con la MISMA regla que `GET /student/assignments`.
  - Quizzes publicados que vencen en las próximas 24 h (si el quiz tiene
    fecha límite), respetando audiencia y saltando a quien ya lo entregó.
  - Aviso de 30 min antes de la clase.
  - Alerta de profesor que no entró a la clase.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone as tz
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("dorismon.recordatorios")

RD = ZoneInfo("America/Santo_Domingo")

# Un solo barrido a la vez dentro del mismo proceso (cron externo + interno).
_candado = asyncio.Lock()


def _utc(dt: datetime | None) -> datetime | None:
    """SQLite devuelve fechas sin zona; se guardan en UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz.utc)
    return dt


def formatear_hora_rd(dt: datetime | None, con_fecha: bool = True) -> str:
    """Hora de República Dominicana (UTC-4) en formato 12 h, p. ej.
    '25/12/2026 a las 7:30 PM (hora RD)'. Antes el correo de 24 h decía la
    hora en UTC, 4 horas adelantada."""
    dt = _utc(dt)
    if dt is None:
        return ""
    local = dt.astimezone(RD)
    hora = local.strftime("%I:%M %p").lstrip("0")
    if con_fecha:
        return f"{local.strftime('%d/%m/%Y')} a las {hora} (hora RD)"
    return hora


def formatear_corta_rd(dt: datetime | None) -> str:
    """'25/12 07:30 PM' en hora RD (mismo formato que ya usaba el aviso de tareas)."""
    dt = _utc(dt)
    if dt is None:
        return ""
    return dt.astimezone(RD).strftime("%d/%m %I:%M %p")


async def _destinatarios_reales(db: AsyncSession, recurso, tipo: str) -> set[str]:
    """A quiénes les toca una tarea o un quiz, con la MISMA regla que usa el
    estudiante para verlos (audiencia individual 1-a-1, varios grupos, un
    grupo, profesor+nivel o institucional), incluido el filtro por nivel."""
    from app.services.audience import destinatarios_de_actividad, puede_acceder_a_tarea
    from app.models import User

    candidatos = await destinatarios_de_actividad(db, recurso, tipo=tipo)
    reales: set[str] = set()
    for sid in candidatos:
        if await puede_acceder_a_tarea(db, sid, recurso, tipo=tipo):
            reales.add(sid)
    if not reales:
        return reales
    activos = (await db.execute(
        select(User.id).where(User.id.in_(reales), User.is_active.is_(True))
    )).all()
    return {x for (x,) in activos}


async def _ya_avisado(db: AsyncSession, user_id: str, clave: str) -> bool:
    from app.models import Notification
    fila = (await db.execute(
        select(Notification.id).where(
            Notification.user_id == user_id,
            Notification.link == clave,
        ).limit(1)
    )).first()
    return fila is not None


async def _push(db, user_id, titulo, cuerpo, url, tag):
    try:
        from app.services.push_service import notify_user
        await notify_user(db, user_id, titulo, cuerpo, url, tag)
    except Exception:
        pass


# ============================================================================
# Barrido completo
# ============================================================================

async def ejecutar_barrido_recordatorios(db: AsyncSession) -> dict:
    async with _candado:
        return await _barrido(db)


async def _barrido(db: AsyncSession) -> dict:
    from app.models import (
        User, UserRole, Branch, Classroom, ClassSession, Enrollment,
        Assignment, AssignmentSubmission, Quiz, QuizAttempt,
        SessionStatus, Notification, NotificationType,
    )
    from app.services.audience import destinatarios_de_clase, tiene_entrada_online
    from app.services.email_service import send_class_reminder_24h_email

    now = datetime.now(tz.utc)
    window_start = now + timedelta(hours=23)
    window_end = now + timedelta(hours=25)

    sessions = (await db.execute(
        select(ClassSession).where(
            ClassSession.starts_at_utc >= window_start,
            ClassSession.starts_at_utc <= window_end,
            ClassSession.reminder_24h_sent_at.is_(None),
            ClassSession.status == SessionStatus.scheduled,
        )
    )).scalars().all()

    total_emails_sent = 0
    sessions_processed = 0

    for s in sessions:
        # Reserva atómica: si otro barrido (cron externo u otra instancia) ya
        # la tomó, no se vuelve a avisar.
        reservado = await db.execute(
            update(ClassSession)
            .where(ClassSession.id == s.id, ClassSession.reminder_24h_sent_at.is_(None))
            .values(reminder_24h_sent_at=now)
        )
        if not reservado.rowcount:
            continue
        await db.commit()
        await db.refresh(s)

        teacher_user = await db.get(User, s.teacher_id) if s.teacher_id else None
        teacher_name = teacher_user.full_name if teacher_user else "Tu profesor"
        # Hora de RD, no UTC
        when_local = formatear_hora_rd(s.starts_at_utc)
        classroom_info = None
        if s.classroom_id:
            cr = await db.get(Classroom, s.classroom_id)
            br = await db.get(Branch, cr.branch_id) if cr and cr.branch_id else None
            if cr and br:
                classroom_info = f"{br.name} — Aula {cr.name}"
                if br.address:
                    classroom_info += f" ({br.address})"

        student_ids = await destinatarios_de_clase(db, s)

        for sid in student_ids:
            stu = await db.get(User, sid)
            if not stu or not stu.is_active:
                continue
            db.add(Notification(
                user_id=sid,
                type=NotificationType.class_reminder_24h if hasattr(NotificationType, "class_reminder_24h") else NotificationType.reminder,
                title="Recordatorio: tu clase es mañana",
                body=f"'{s.title}' — {when_local} — con {teacher_name}",
                link=f"/dashboard/student/sessions/{s.id}",
            ))
            if stu.email_verified:
                try:
                    sent = await send_class_reminder_24h_email(
                        to_email=stu.email,
                        student_name=stu.full_name,
                        class_title=s.title,
                        when_local=when_local,
                        teacher_name=teacher_name,
                        meeting_url=(s.meeting_url if tiene_entrada_online(s) else None),
                        classroom_info=classroom_info,
                    )
                    if sent:
                        total_emails_sent += 1
                except Exception:
                    pass

        try:
            _hora = formatear_hora_rd(s.starts_at_utc, con_fecha=False)
            for _sid in student_ids:
                await _push(db, _sid, "📚 Tu clase es mañana",
                            f"{s.title} — mañana a las {_hora}",
                            "/dashboard/student", f"clase:{s.id}")
        except Exception:
            pass

        s.reminder_24h_sent_at = now
        sessions_processed += 1

    await db.commit()

    # ── TAREAS que vencen mañana ──
    # Antes se avisaba a TODOS los inscritos del nivel, ignorando la audiencia
    # individual (1-a-1) y el grupo. Ahora se usa la audiencia real.
    tasks_processed = 0
    task_notifs = 0
    try:
        due_assignments = (await db.execute(
            select(Assignment).where(
                Assignment.due_at.is_not(None),
                Assignment.due_at >= window_start,
                Assignment.due_at <= window_end,
            )
        )).scalars().all()
        for a in due_assignments:
            student_ids = await _destinatarios_reales(db, a, "assignment")
            if not student_ids:
                tasks_processed += 1
                continue
            # Excluir quienes YA entregaron (una fila con solo viewed_at no es entrega)
            subs = (await db.execute(
                select(AssignmentSubmission.student_id).where(
                    AssignmentSubmission.assignment_id == a.id,
                    AssignmentSubmission.submitted_at.is_not(None),
                )
            )).all()
            pendientes = student_ids - {x for (x,) in subs}
            due_txt = formatear_corta_rd(a.due_at)
            for st_id in pendientes:
                clave = f"taskrem:{a.id}"
                if await _ya_avisado(db, st_id, clave):
                    continue
                db.add(Notification(
                    user_id=st_id, type=NotificationType.info,
                    title="📝 Tu tarea vence mañana",
                    body=f"'{a.title}' vence el {due_txt}. ¡Aún estás a tiempo de entregarla!",
                    link=clave,
                ))
                await _push(db, st_id, "📝 Tu tarea vence mañana",
                            f"{a.title} — vence el {due_txt}",
                            "/dashboard/student/assignments", f"tarea:{a.id}")
                task_notifs += 1
            tasks_processed += 1
        await db.commit()
    except Exception:
        log.exception("Fallo en recordatorio de tareas")
        await db.rollback()

    # ── QUIZZES publicados que vencen en las próximas 24 h ──
    quizzes_processed = 0
    quiz_notifs = 0
    try:
        if hasattr(Quiz, "due_at"):
            q_end = now + timedelta(hours=24)
            due_quizzes = (await db.execute(
                select(Quiz).where(
                    Quiz.is_published.is_(True),
                    Quiz.due_at.is_not(None),
                    Quiz.due_at > now,
                    Quiz.due_at <= q_end,
                )
            )).scalars().all()
            for q in due_quizzes:
                student_ids = await _destinatarios_reales(db, q, "quiz")
                quizzes_processed += 1
                if not student_ids:
                    continue
                hechos = (await db.execute(
                    select(QuizAttempt.student_id).where(
                        QuizAttempt.quiz_id == q.id,
                        QuizAttempt.submitted_at.is_not(None),
                    )
                )).all()
                pendientes = student_ids - {x for (x,) in hechos}
                due_txt = formatear_corta_rd(q.due_at)
                for st_id in pendientes:
                    clave = f"quizrem:{q.id}"
                    if await _ya_avisado(db, st_id, clave):
                        continue
                    db.add(Notification(
                        user_id=st_id, type=NotificationType.info,
                        title="🧩 Tu quiz vence pronto",
                        body=f"'{q.title}' vence el {due_txt} (hora RD). ¡Aún estás a tiempo de hacerlo!",
                        link=clave,
                    ))
                    await _push(db, st_id, "🧩 Tu quiz vence pronto",
                                f"{q.title} — vence el {due_txt}",
                                "/dashboard/student/quizzes", f"quiz:{q.id}")
                    quiz_notifs += 1
            await db.commit()
    except Exception:
        log.exception("Fallo en recordatorio de quizzes")
        await db.rollback()

    # ── AVISO DE 30 MINUTOS ANTES ──
    pronto_procesadas = 0
    pronto_avisos = 0
    try:
        desde = now + timedelta(minutes=10)
        hasta = now + timedelta(minutes=45)
        proximas = (await db.execute(
            select(ClassSession).where(
                ClassSession.starts_at_utc >= desde,
                ClassSession.starts_at_utc <= hasta,
                ClassSession.status == SessionStatus.scheduled,
                ClassSession.reminder_30m_sent_at.is_(None),
            )
        )).scalars().all()

        for s in proximas:
            reservado = await db.execute(
                update(ClassSession)
                .where(ClassSession.id == s.id, ClassSession.reminder_30m_sent_at.is_(None))
                .values(reminder_30m_sent_at=now)
            )
            if not reservado.rowcount:
                continue
            await db.commit()
            await db.refresh(s)

            _st = _utc(s.starts_at_utc)
            minutos = int((_st - now).total_seconds() // 60) if _st else 30
            hora_txt = formatear_hora_rd(_st, con_fecha=False)
            destinatarios = await destinatarios_de_clase(db, s)

            cuerpo = f"'{s.title}' empieza a las {hora_txt}. ¡Prepárate!"
            for uid in destinatarios:
                db.add(Notification(
                    user_id=uid, type=NotificationType.info,
                    title=f"⏰ Tu clase empieza en {minutos} minutos",
                    body=cuerpo, link="/dashboard/student",
                ))
                await _push(db, uid, f"⏰ Tu clase empieza en {minutos} minutos",
                            cuerpo, "/dashboard/student", f"pronto:{s.id}")
                pronto_avisos += 1

            if s.teacher_id:
                db.add(Notification(
                    user_id=s.teacher_id, type=NotificationType.info,
                    title=f"⏰ Tu clase empieza en {minutos} minutos",
                    body=cuerpo, link="/dashboard/teacher",
                ))
                await _push(db, s.teacher_id, f"⏰ Tu clase empieza en {minutos} minutos",
                            cuerpo, "/dashboard/teacher", f"pronto:{s.id}")
                pronto_avisos += 1

            s.reminder_30m_sent_at = now
            pronto_procesadas += 1
        await db.commit()
    except Exception:
        log.exception("Fallo en aviso de 30 minutos")
        await db.rollback()

    # ── Profesor que no entró a la clase (solo alerta) ──
    alertas_profe = 0
    try:
        from app.models import VideoPresence
        from app.routers.admin import MINUTOS_PARA_ALERTA_PROFESOR
        _lim = now - timedelta(minutes=MINUTOS_PARA_ALERTA_PROFESOR)
        _ses = (await db.execute(
            select(ClassSession).where(
                ClassSession.starts_at_utc <= _lim,
                ClassSession.ends_at_utc >= now,
                ClassSession.status == SessionStatus.scheduled,
                ClassSession.teacher_absent_alert_at.is_(None),
            )
        )).scalars().all()
        for _s in _ses:
            if not _s.teacher_id:
                continue
            _entro = (await db.execute(
                select(VideoPresence).where(
                    VideoPresence.session_id == _s.id,
                    VideoPresence.user_id == _s.teacher_id,
                )
            )).scalar_one_or_none()
            if _entro:
                continue
            _profe = await db.get(User, _s.teacher_id)
            _cuerpo = (f"'{_s.title}' ya empezó y "
                       f"{_profe.full_name if _profe else 'el profesor'} no ha entrado.")
            for _a in (await db.execute(
                select(User).where(User.role == UserRole.super_admin)
            )).scalars().all():
                db.add(Notification(
                    user_id=_a.id, type=NotificationType.reminder,
                    title="🚨 URGENTE: clase sin iniciar", body=_cuerpo,
                    link="/dashboard/admin/sessions",
                ))
            db.add(Notification(
                user_id=_s.teacher_id, type=NotificationType.reminder,
                title="⏰ Tu clase ya empezó",
                body=f"'{_s.title}' ya empezó. Entra cuanto antes.",
                link="/dashboard/teacher",
            ))
            _s.teacher_absent_alert_at = now
            alertas_profe += 1
        await db.commit()
    except Exception:
        log.exception("Fallo en alerta de profesor ausente")
        await db.rollback()

    return {
        "ok": True,
        "teacher_absent_alerts": alertas_profe,
        "sessions_processed": sessions_processed,
        "emails_sent": total_emails_sent,
        "task_reminders": {"assignments": tasks_processed, "notified": task_notifs},
        "quiz_reminders": {"quizzes": quizzes_processed, "notified": quiz_notifs},
        "starting_soon": {"classes": pronto_procesadas, "notified": pronto_avisos},
        "now_utc": now.isoformat(),
    }


# ============================================================================
# Planificador interno
# ============================================================================

def intervalo_recordatorios_minutos() -> float:
    raw = (os.getenv("REMINDER_INTERVAL_MINUTES") or "15").strip()
    try:
        val = float(raw)
    except ValueError:
        val = 15.0
    return val if val > 0 else 15.0


def planificador_habilitado() -> bool:
    """Apagado en tests (ENVIRONMENT=test) o si REMINDER_SCHEDULER_ENABLED=false."""
    if (os.getenv("ENVIRONMENT") or "").strip().lower() == "test":
        return False
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    if (os.getenv("REMINDER_SCHEDULER_ENABLED") or "true").strip().lower() in {"0", "false", "no", "off"}:
        return False
    return True


async def bucle_recordatorios(espera_inicial_seg: float = 60.0) -> None:
    from app.core.db import SessionLocal
    intervalo = intervalo_recordatorios_minutos() * 60
    await asyncio.sleep(espera_inicial_seg)
    while True:
        try:
            async with SessionLocal() as db:
                res = await ejecutar_barrido_recordatorios(db)
            log.info("Recordatorios automáticos: %s", {k: v for k, v in res.items() if k != "now_utc"})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Fallo en el barrido automático de recordatorios")
        await asyncio.sleep(intervalo)


def iniciar_planificador() -> asyncio.Task | None:
    if not planificador_habilitado():
        return None
    log.info("Planificador de recordatorios activo (cada %s min)", intervalo_recordatorios_minutos())
    return asyncio.create_task(bucle_recordatorios())


async def detener_planificador(tarea: asyncio.Task | None) -> None:
    if tarea is None:
        return
    tarea.cancel()
    try:
        await tarea
    except (asyncio.CancelledError, Exception):
        pass
