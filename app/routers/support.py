"""Soporte público sin autenticación (alumnos que perdieron su correo o no pueden entrar).

Guarda cada solicitud directamente en el sistema de Tickets del admin (`messages` con `is_ticket=True`),
crea notificación para Dirección y envía aviso opcional por email vía Resend (no bloqueante).
"""
from collections import defaultdict, deque
import html
import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models import (
    InstituteSetting,
    Message,
    MessageCategory,
    MessagePriority,
    MessageStatus,
    Notification,
    NotificationType,
    User,
    UserRole,
)
from app.services.email_service import send_email

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/support", tags=["support"])

# Rate limit ligero por IP en memoria: máx. 5 solicitudes por ventana de 15 minutos
_RATE_WINDOW_SEC = 900
_RATE_MAX_REQ = 5
_IP_HITS: dict[str, deque[float]] = defaultdict(deque)

_CATEGORY_META: dict[str, tuple[str, MessageCategory, MessagePriority]] = {
    "lost_email": ("Perdió acceso a su correo", MessageCategory.urgent, MessagePriority.high),
    "login_issue": ("Problema para iniciar sesión", MessageCategory.urgent, MessagePriority.high),
    "other": ("Consulta de soporte", MessageCategory.request, MessagePriority.normal),
}


def _check_public_rate_limit(ip: str) -> None:
    now = time.monotonic()
    q = _IP_HITS[ip]
    while q and (now - q[0]) > _RATE_WINDOW_SEC:
        q.popleft()
    if len(q) >= _RATE_MAX_REQ:
        raise HTTPException(
            status_code=429,
            detail="Has enviado varias solicitudes de soporte recientemente. Espera unos minutos antes de volver a intentar.",
        )
    q.append(now)


class PublicSupportRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    contact_email: EmailStr
    phone: str | None = Field(default=None, max_length=40)
    account_email: str | None = Field(default=None, max_length=160)
    category: Literal["lost_email", "login_issue", "other"] = "lost_email"
    message: str = Field(min_length=10, max_length=3000)


@router.post("/public", status_code=201)
async def submit_public_support(
    body: PublicSupportRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Recibe una solicitud de soporte público y la registra como Ticket para el admin."""
    client_ip = (
        request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        or (request.client.host if request.client else "unknown")
    )
    _check_public_rate_limit(client_ip)

    admin_user = (
        await db.execute(
            select(User)
            .where(User.role == UserRole.super_admin, User.is_active.is_(True))
            .limit(1)
        )
    ).scalar_one_or_none()
    if not admin_user:
        raise HTTPException(500, "No hay administrador disponible para recibir solicitudes en este momento.")

    # Si el correo de cuenta o contacto coincide con un usuario existente, lo asociamos para trazabilidad;
    # si no, usamos el admin como emisor técnico (sin alterar FK ni crear usuarios falsos).
    matched_user = None
    candidate_emails = [
        e.strip().lower()
        for e in (body.account_email, str(body.contact_email))
        if e and e.strip()
    ]
    for em in candidate_emails:
        u = (await db.execute(select(User).where(User.email == em).limit(1))).scalar_one_or_none()
        if u:
            matched_user = u
            break

    cat_label, msg_cat, msg_prio = _CATEGORY_META[body.category]
    clean_name = body.full_name.strip()
    clean_phone = (body.phone or "").strip() or "No indicado"
    clean_old_email = (body.account_email or "").strip() or "No indicado"
    clean_msg = body.message.strip()

    subject = f"[Soporte público] {cat_label} — {clean_name}"[:200]
    ticket_body = (
        f"Solicitud enviada desde el formulario público de soporte (/soporte)\n"
        f"• Nombre: {clean_name}\n"
        f"• Correo de contacto actual: {body.contact_email}\n"
        f"• Teléfono / WhatsApp: {clean_phone}\n"
        f"• Correo de la cuenta anterior: {clean_old_email}\n"
        f"• Motivo: {cat_label}\n\n"
        f"Detalle del estudiante:\n{clean_msg}"
    )

    ticket = Message(
        from_user_id=matched_user.id if matched_user else admin_user.id,
        to_user_id=admin_user.id,
        subject=subject,
        body=ticket_body,
        is_ticket=True,
        category=msg_cat,
        priority=msg_prio,
        status=MessageStatus.open,
    )
    db.add(ticket)
    await db.flush()

    db.add(
        Notification(
            user_id=admin_user.id,
            type=NotificationType.info,
            title="🆘 Soporte público: " + cat_label,
            body=f"{clean_name} ({body.contact_email}): {clean_msg[:120]}",
            link="/dashboard/admin/tickets",
        )
    )
    await db.commit()
    await db.refresh(ticket)

    # Aviso opcional por correo al email del instituto o al admin (no bloqueante)
    email_sent = False
    try:
        inst = await db.get(InstituteSetting, 1)
        target_email = (inst.contact_email.strip() if inst and inst.contact_email else "") or admin_user.email
        if target_email:
            safe_name = html.escape(clean_name)
            safe_contact = html.escape(str(body.contact_email))
            safe_phone = html.escape(clean_phone)
            safe_old = html.escape(clean_old_email)
            safe_msg = html.escape(clean_msg).replace("\n", "<br/>")
            email_html = (
                f"<h2>Nueva solicitud de soporte público — Dorismon</h2>"
                f"<p><strong>Motivo:</strong> {html.escape(cat_label)}</p>"
                f"<p><strong>Nombre:</strong> {safe_name}<br/>"
                f"<strong>Correo de contacto:</strong> {safe_contact}<br/>"
                f"<strong>Teléfono / WhatsApp:</strong> {safe_phone}<br/>"
                f"<strong>Correo de cuenta anterior:</strong> {safe_old}</p>"
                f"<hr/><p>{safe_msg}</p>"
                f"<p style='color:#64748b;font-size:12px;'>También quedó registrado como Ticket en tu panel de administración (/dashboard/admin/tickets).</p>"
            )
            email_sent = await send_email(
                to=target_email,
                subject=subject,
                html=email_html,
                text=ticket_body,
            )
    except Exception as exc:
        logger.warning(f"[SUPPORT] Error no bloqueante al enviar correo de aviso: {exc}")

    return {
        "ok": True,
        "ticket_id": ticket.id,
        "email_notified": email_sent,
        "message": "Recibimos tu solicitud. Nuestro equipo te contactará pronto por el correo o teléfono que indicaste.",
    }
