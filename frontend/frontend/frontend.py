"""Talkia Time booking, account, and public-company pages."""

import base64
import io
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, TypedDict
from urllib.parse import unquote, urlencode

import reflex as rx
import segno

from frontend.api_client import request_json, request_json_list
from frontend.api_config import api_url
from frontend.formatting import price_label as _price_label
from frontend.legal import privacidade_page, termos_page
from frontend.platform_panel import (
    PlatformState,
    platform_home_page,
    platform_login_page,
    platform_salon_page,
)
from frontend.theme import (
    BUTTON_STYLES,
    CALLOUT_STYLES,
    CARD_DEFAULT_PADDING,
    CARD_STYLE,
    COLORS,
    FORM_FIELD_STYLE,
    FONT_FAMILY,
    FONT_STYLESHEET,
    GLOBAL_STYLES,
    INTERACTIVE_CARD_STYLE,
    MAX_WIDTHS,
    METRIC_CARD_STYLE,
    MENU_STYLE,
    PAGE_STYLE,
    PAGE_SECTION_GAP,
    PANEL_STYLE,
    SHADOWS,
    TILE_STYLE,
    brand,
    empty_state,
    error_callout,
    field_label,
    loading_state,
    status_badge,
)

IDENTIFIER_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
TIME_PATTERN = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d\Z")
SAO_PAULO = timezone(timedelta(hours=-3), "America/Sao_Paulo")
WEEKDAY_SHORT = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
WEEKDAY_OPTIONS = [
    ("1", "Segunda-feira"),
    ("2", "Terça-feira"),
    ("3", "Quarta-feira"),
    ("4", "Quinta-feira"),
    ("5", "Sexta-feira"),
    ("6", "Sábado"),
    ("7", "Domingo"),
]


class SalonService(TypedDict):
    name: str
    duration_minutes: int
    duration_display: str
    price_cents: int
    price_display: str


class PublicSalon(TypedDict):
    name: str
    description: str
    location: str
    identifier: str
    services: list[SalonService]


class AdminDashboardService(TypedDict):
    service_name: str
    appointment_count: int


class AdminDashboardAppointment(TypedDict):
    id: int
    time_display: str
    service_name: str
    professional_name: str


class AdminDashboard(TypedDict):
    appointments_today: int
    appointments_week: int
    revenue_display: str
    cancellation_display: str
    top_services: list[AdminDashboardService]
    upcoming_today: list[AdminDashboardAppointment]
    # Talkia Time v3: mesma fonte das listas (bt_owner_dashboard).
    occupancy_display: str
    free_hours_display: str
    revenue_expected_display: str
    revenue_realized_display: str
    no_shows_30d: int
    cancellations_30d: int
    late_cancellations_30d: int
    expired_deposits_30d: int
    new_clients_30d: int
    returning_clients_30d: int
    revenue_by_service: list[dict[str, Any]]
    revenue_by_professional: list[dict[str, Any]]


def _empty_admin_dashboard() -> AdminDashboard:
    return {
        "appointments_today": 0,
        "appointments_week": 0,
        "revenue_display": _price_label(0),
        "cancellation_display": "0%",
        "top_services": [],
        "upcoming_today": [],
        "occupancy_display": "0%",
        "free_hours_display": "0 min livres",
        "revenue_expected_display": _price_label(0),
        "revenue_realized_display": _price_label(0),
        "no_shows_30d": 0,
        "cancellations_30d": 0,
        "late_cancellations_30d": 0,
        "expired_deposits_30d": 0,
        "new_clients_30d": 0,
        "returning_clients_30d": 0,
        "revenue_by_service": [],
        "revenue_by_professional": [],
    }


def _dashboard_int(data: dict[str, object], key: str) -> int:
    """Inteiro não negativo de uma chave opcional do dashboard (0 se ausente)."""
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _dashboard_ratio(data: dict[str, object], key: str) -> float:
    """Fração 0..1 de uma chave opcional do dashboard (0 se ausente)."""
    value = data.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        return 0.0
    return min(max(float(value), 0.0), 1.0)


def _free_minutes_label(minutes: int) -> str:
    hours, remainder = divmod(minutes, 60)
    if not hours:
        return f"{remainder} min livres"
    if not remainder:
        return f"{hours}h livres"
    return f"{hours}h {remainder}min livres"


def _parse_dashboard_revenue(
    items: object, name_key: str
) -> list[dict[str, Any]]:
    """Faturamento por serviço/profissional (30 dias) do dashboard."""
    parsed: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return parsed
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get(name_key), str)
            or not item[name_key].strip()
            or isinstance(item.get("revenue_cents"), bool)
            or not isinstance(item.get("revenue_cents"), int)
            or item["revenue_cents"] < 0
            or isinstance(item.get("appointment_count"), bool)
            or not isinstance(item.get("appointment_count"), int)
            or item["appointment_count"] < 0
        ):
            continue
        parsed.append(
            {
                name_key: item[name_key].strip(),
                "revenue_display": _price_label(item["revenue_cents"]),
                "appointment_count": item["appointment_count"],
            }
        )
    return parsed[:5]


def _duration_label(minutes: int) -> str:
    hours, remainder = divmod(minutes, 60)
    if not hours:
        return f"{minutes} min"
    if not remainder:
        return f"{hours}h"
    return f"{hours}h {remainder}min"


def _deposit_amount_cents(price_cents: int) -> int:
    """Default simulated deposit: 30% of the price, rounded to the cent."""
    return (price_cents * DEPOSIT_DEFAULT_PERCENT + 50) // 100


def _deposit_due_label(due_at: object) -> str:
    """Format a deposit deadline timestamp, or "" when absent/invalid."""
    try:
        due = _local_datetime(due_at)
    except (TypeError, ValueError, OverflowError):
        return ""
    return due.strftime("%d/%m/%Y às %H:%M")


def _parse_deposit(data: dict[str, object]) -> dict[str, str]:
    """Extract the deposit fields of an API appointment response.

    Missing or invalid fields mean the backend does not report a deposit
    yet; the caller then falls back to the simulated demo deposit instead
    of failing the whole screen.
    """
    amount = data.get("deposit_amount_cents")
    status = data.get("deposit_status")
    if (
        isinstance(amount, bool)
        or not isinstance(amount, int)
        or amount < 0
        or not isinstance(status, str)
        or status not in DEPOSIT_STATUS_LABELS
    ):
        return {}
    copy_paste = data.get("deposit_pix_copy_paste")
    provider = data.get("deposit_provider")
    return {
        "amount_display": _price_label(amount),
        "status": status,
        "status_label": DEPOSIT_STATUS_LABELS[status],
        "due_label": _deposit_due_label(data.get("deposit_due_at")),
        "copy_paste": copy_paste if isinstance(copy_paste, str) else "",
        "provider": provider if isinstance(provider, str) else "",
        "simulated": "true" if data.get("deposit_simulated") is True else "false",
    }


def _simulated_deposit(price_cents: int) -> dict[str, str]:
    """Demo deposit used while the API does not return deposit fields.

    No real charge exists: the amount follows the 30% default, the
    deadline is 2 hours from now and the copy-paste code is clearly
    marked as simulated. Used only for demonstration.
    """
    due = datetime.now(SAO_PAULO) + timedelta(minutes=DEPOSIT_DEADLINE_MINUTES)
    return {
        "amount_display": _price_label(_deposit_amount_cents(price_cents)),
        "status": "pendente",
        "status_label": DEPOSIT_STATUS_LABELS["pendente"],
        "due_label": due.strftime("%d/%m/%Y às %H:%M"),
        "copy_paste": (
            "PIX SIMULADO — Talkia Time — demonstração, sem pagamento real"
        ),
        "provider": "simulado",
        "simulated": "true",
    }


def _qr_data_uri(link: str) -> str:
    """QR code do link público como data URI SVG, gerado localmente."""
    try:
        qr = segno.make(link, error="m")
        buffer = io.BytesIO()
        qr.save(buffer, kind="svg", scale=4, border=1)
        return "data:image/svg+xml;base64," + base64.b64encode(
            buffer.getvalue()
        ).decode("ascii")
    except Exception:
        return ""


def _parse_public_salons(data: list[object]) -> list[PublicSalon] | None:
    salons: list[PublicSalon] = []
    account_fields = {
        "name",
        "description",
        "location",
        "public_identifier",
        "services",
    }
    service_fields = {"name", "duration_minutes", "price_cents"}
    for item in data:
        name = item.get("name") if isinstance(item, dict) else None
        identifier = item.get("public_identifier") if isinstance(item, dict) else None
        if (
            not isinstance(item, dict)
            or set(item) != account_fields
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(identifier, str)
            or not IDENTIFIER_PATTERN.fullmatch(identifier)
            or not (
                item.get("description") is None
                or isinstance(item.get("description"), str)
            )
            or not (
                item.get("location") is None
                or isinstance(item.get("location"), str)
            )
            or not isinstance(item.get("services"), list)
        ):
            return None

        services: list[SalonService] = []
        for service in item["services"]:
            if (
                not isinstance(service, dict)
                or set(service) != service_fields
                or not isinstance(service.get("name"), str)
                or not service["name"].strip()
                or isinstance(service.get("duration_minutes"), bool)
                or not isinstance(service.get("duration_minutes"), int)
                or service["duration_minutes"] < 15
                or service["duration_minutes"] > 480
                or service["duration_minutes"] % 15 != 0
                or isinstance(service.get("price_cents"), bool)
                or not isinstance(service.get("price_cents"), int)
                or service["price_cents"] < 0
            ):
                return None
            services.append(
                {
                    "name": service["name"].strip(),
                    "duration_minutes": service["duration_minutes"],
                    "duration_display": _duration_label(
                        service["duration_minutes"]
                    ),
                    "price_cents": service["price_cents"],
                    "price_display": _price_label(service["price_cents"]),
                }
            )
        salons.append(
            {
                "name": name.strip(),
                "description": item["description"] or "",
                "location": item["location"] or "",
                "identifier": identifier,
                "services": services,
            }
        )
    return salons


def _minute_label(minutes: int) -> str:
    if minutes == 1440:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _parse_time(value: str) -> int | None:
    if value == "24:00":
        return 1440
    if not TIME_PATTERN.fullmatch(value):
        return None
    hours, minutes = (int(part) for part in value.split(":"))
    return hours * 60 + minutes


def _local_datetime(value: object) -> datetime:
    if isinstance(value, bool):
        raise ValueError("Timestamp inválido.")
    if isinstance(value, (int, float)):
        timestamp = value / 1000 if abs(value) >= 100_000_000_000 else value
        return datetime.fromtimestamp(timestamp, tz=SAO_PAULO)
    if not isinstance(value, str) or not value:
        raise ValueError("Timestamp inválido.")
    try:
        timestamp = float(value)
    except ValueError:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=SAO_PAULO)
        return parsed.astimezone(SAO_PAULO)
    timestamp = timestamp / 1000 if abs(timestamp) >= 100_000_000_000 else timestamp
    return datetime.fromtimestamp(timestamp, tz=SAO_PAULO)


def _local_datetime_label(value: object) -> str:
    return _local_datetime(value).strftime("%d/%m/%Y às %H:%M")


def _parse_admin_dashboard(
    data: dict[str, object],
) -> AdminDashboard | None:
    appointments_today = data.get("appointments_today")
    appointments_week = data.get("appointments_week")
    revenue_cents = data.get("estimated_revenue_cents")
    cancellation_rate = data.get("cancellation_rate")
    top_services = data.get("top_services")
    upcoming_today = data.get("upcoming_today")
    if (
        isinstance(appointments_today, bool)
        or not isinstance(appointments_today, int)
        or appointments_today < 0
        or isinstance(appointments_week, bool)
        or not isinstance(appointments_week, int)
        or appointments_week < 0
        or isinstance(revenue_cents, bool)
        or not isinstance(revenue_cents, int)
        or revenue_cents < 0
        or isinstance(cancellation_rate, bool)
        or not isinstance(cancellation_rate, (int, float))
        or not math.isfinite(float(cancellation_rate))
        or not 0 <= cancellation_rate <= 1
        or not isinstance(top_services, list)
        or not isinstance(upcoming_today, list)
    ):
        return None

    parsed_services: list[AdminDashboardService] = []
    for service in top_services:
        if (
            not isinstance(service, dict)
            or not isinstance(service.get("service_name"), str)
            or not service["service_name"].strip()
            or isinstance(service.get("appointment_count"), bool)
            or not isinstance(service.get("appointment_count"), int)
            or service["appointment_count"] < 0
        ):
            return None
        parsed_services.append(
            {
                "service_name": service["service_name"].strip(),
                "appointment_count": service["appointment_count"],
            }
        )

    parsed_appointments: list[tuple[datetime, AdminDashboardAppointment]] = []
    for appointment in upcoming_today:
        if (
            not isinstance(appointment, dict)
            or isinstance(appointment.get("id"), bool)
            or not isinstance(appointment.get("id"), int)
            or isinstance(appointment.get("professional_id"), bool)
            or not isinstance(appointment.get("professional_id"), int)
            or not isinstance(appointment.get("service_name"), str)
            or not appointment["service_name"].strip()
            or not isinstance(appointment.get("professional_name"), str)
            or not appointment["professional_name"].strip()
        ):
            return None
        try:
            starts_at = _local_datetime(appointment.get("starts_at"))
            ends_at = _local_datetime(appointment.get("ends_at"))
        except (TypeError, ValueError, OverflowError):
            return None
        if ends_at <= starts_at:
            return None
        parsed_appointments.append(
            (
                starts_at,
                {
                    "id": appointment["id"],
                    "time_display": (
                        f"{starts_at:%H:%M} - {ends_at:%H:%M}"
                    ),
                    "service_name": appointment["service_name"].strip(),
                    "professional_name": appointment["professional_name"].strip(),
                },
            )
        )

    parsed_appointments.sort(key=lambda item: item[0])
    occupancy = _dashboard_ratio(data, "occupancy_today")
    return {
        "appointments_today": appointments_today,
        "appointments_week": appointments_week,
        "revenue_display": _price_label(revenue_cents),
        "cancellation_display": (
            f"{float(cancellation_rate) * 100:.1f}".rstrip("0").rstrip(".") + "%"
        ),
        "top_services": parsed_services[:5],
        "upcoming_today": [
            item for _, item in parsed_appointments[:5]
        ],
        "occupancy_display": f"{occupancy * 100:.0f}%",
        "free_hours_display": _free_minutes_label(
            _dashboard_int(data, "free_minutes_today")
        ),
        "revenue_expected_display": _price_label(
            _dashboard_int(data, "revenue_expected_cents")
        ),
        "revenue_realized_display": _price_label(
            _dashboard_int(data, "revenue_realized_cents")
        ),
        "no_shows_30d": _dashboard_int(data, "no_shows_30d"),
        "cancellations_30d": _dashboard_int(data, "cancellations_30d"),
        "late_cancellations_30d": _dashboard_int(
            data, "late_cancellations_30d"
        ),
        "expired_deposits_30d": _dashboard_int(data, "expired_deposits_30d"),
        "new_clients_30d": _dashboard_int(data, "new_clients_30d"),
        "returning_clients_30d": _dashboard_int(data, "returning_clients_30d"),
        "revenue_by_service": _parse_dashboard_revenue(
            data.get("revenue_by_service"), "service_name"
        ),
        "revenue_by_professional": _parse_dashboard_revenue(
            data.get("revenue_by_professional"), "professional_name"
        ),
    }


DURATION_OPTIONS = [
    (str(minutes), _duration_label(minutes)) for minutes in range(15, 481, 15)
]
HELPER_TEXT = "Exemplo: salao-da-ana"
IDENTIFIER_FORMAT_ERROR = (
    "Use de 3 a 40 caracteres: letras minúsculas, números e hífen, "
    "sem começar ou terminar com hífen."
)
BOOKING_WINDOW_DAYS = 30
# Regras de remarcação/cancelamento POR EMPRESA (decisão da Amanda,
# 08/12/2026): cada negócio define os próprios prazos e a taxa
# informativa nas configurações da empresa. Os valores abaixo são só os
# PADRÕES, usados enquanto a empresa não configurou nada (ou quando o
# backend não devolve os campos, ex.: modo Xano) — com eles, o
# comportamento é exatamente o histórico da plataforma.
DEFAULT_RESCHEDULE_MIN_HOURS = 8
DEFAULT_CANCEL_MIN_HOURS = 8
DEFAULT_LATE_CANCEL_FEE_CENTS = 500
LATE_CANCELLATION_SECONDS = DEFAULT_CANCEL_MIN_HOURS * 3600


def _policy_hours(item: dict, field: str, default: int) -> int:
    """Lê um campo de política (horas/centavos) com padrão seguro."""
    value = item.get(field) if isinstance(item, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return value


def _hours_phrase(hours: int) -> str:
    return "1 hora" if hours == 1 else f"{hours} horas"


def cancellation_policy_text(cancel_hours: int, fee_cents: int) -> str:
    """Política de cancelamento com os valores DA EMPRESA."""
    if cancel_hours <= 0:
        return (
            "Você pode cancelar gratuitamente a qualquer momento antes "
            "do início. Nenhum pagamento é processado pelo Talkia Time."
        )
    hours = _hours_phrase(cancel_hours)
    fee_part = (
        f", com taxa apenas informativa de {_price_label(fee_cents)}"
        if fee_cents > 0
        else ", sem taxa"
    )
    return (
        f"Cancelamento gratuito com {hours} ou mais de antecedência. "
        f"Com menos de {hours}, o cancelamento fica marcado como "
        f"tardio{fee_part}. Nenhum pagamento é processado pelo "
        "Talkia Time."
    )


def reschedule_policy_text(reschedule_hours: int) -> str:
    """Política de remarcação com o prazo DA EMPRESA."""
    if reschedule_hours <= 0:
        return (
            "Você pode remarcar pelo app a qualquer momento antes do "
            "início. O sinal já combinado não muda."
        )
    hours = _hours_phrase(reschedule_hours)
    return (
        f"Remarcar é gratuito com {hours} ou mais de antecedência. "
        f"Com menos de {hours} para o início, a remarcação pelo app "
        "não é permitida: fale com o salão. O sinal já combinado "
        "não muda."
    )


# Textos com os valores padrão (empresa que ainda não configurou).
CANCELLATION_POLICY = cancellation_policy_text(
    DEFAULT_CANCEL_MIN_HOURS, DEFAULT_LATE_CANCEL_FEE_CENTS
)
RESCHEDULE_POLICY = reschedule_policy_text(DEFAULT_RESCHEDULE_MIN_HOURS)
# Em "Meus agendamentos" a cliente pode ter reservas em vários salões,
# cada um com a sua regra: o aviso da página é neutro e a regra de cada
# salão aparece no cartão e nos diálogos daquele agendamento.
CLIENT_POLICY_NOTE = (
    "As regras de remarcação e cancelamento são definidas por cada "
    "salão e aparecem em cada agendamento abaixo."
)
# Sinal de reserva via Pix (ver docs/sinal-pix-e-lembretes.md). Estes valores
# são o padrão de demonstração do frontend, usado quando a API ainda não
# devolve a configuração do sinal; o valor oficial vem do backend (Xano),
# que calcula o sinal por serviço/empresa e devolve na resposta da reserva.
DEPOSIT_DEFAULT_PERCENT = 30
DEPOSIT_DEADLINE_MINUTES = 120
DEPOSIT_POLICY = (
    "Para garantir o horário, é pedido um sinal de 30% do valor do serviço "
    "via Pix, com prazo de 2 horas para pagar. Sem o pagamento no prazo, o "
    "horário é liberado automaticamente. O sinal é parte do valor do "
    "serviço e é descontado do total no dia do atendimento."
)
APPOINTMENT_STATUS_LABELS = {
    "agendado": "Agendado",
    "aguardando_sinal": "Aguardando sinal",
    "liberado": "Liberado",
    "cancelado": "Cancelado",
    "falta": "Falta",
}
PUBLIC_SITE_BASE = "https://talkiatime.onrender.com"
DIRECT_BOOKING_PARAM = "direto"


def _public_company_url(identifier: str) -> str:
    """Link da vitrine (página pública) de uma empresa."""
    return f"{PUBLIC_SITE_BASE}/agendar/{identifier}"


def _direct_booking_url(identifier: str) -> str:
    """Link direto de agendamento: abre a página pública já na reserva,
    sem passar pela vitrine (pedido da Amanda, 08/12/2026)."""
    return f"{_public_company_url(identifier)}?{DIRECT_BOOKING_PARAM}=1"


def _direct_booking_requested(query_parameters: dict) -> bool:
    """True quando a página pública foi aberta pelo link direto."""
    return str(query_parameters.get(DIRECT_BOOKING_PARAM, "")) == "1"
DEPOSIT_STATUS_LABELS = {
    "pendente": "Sinal pendente",
    "pago": "Sinal pago",
    "isento": "Sem sinal",
    "vencido": "Sinal vencido",
}


def _api_error(status: int, data: dict[str, object]) -> str:
    """Translate common Xano errors into concise Portuguese messages."""
    message = str(data.get("message", "")).lower()
    if status == 0:
        return str(data.get("message", "Não foi possível conectar à API."))
    if status == 429:
        return "Muitas tentativas em pouco tempo. Aguarde e tente novamente."
    if "already in use" in message:
        return "Este e-mail já está em uso."
    if "invalid credentials" in message:
        return "E-mail ou senha inválidos para este tipo de acesso."
    if status in (400, 422):
        return "Confira os dados informados e tente novamente."
    return f"Não foi possível concluir a solicitação (HTTP {status})."


def _hours_api_error(
    status: int,
    data: dict[str, object] | list[object],
    bulk: bool = False,
) -> str:
    """Name the conflicting day when the backend rejects an overlapping period."""
    message = str(data.get("message", "")) if isinstance(data, dict) else ""
    prefix = "hours_overlap:"
    if status == 400 and message.startswith(prefix):
        day_label = dict(WEEKDAY_OPTIONS).get(message[len(prefix):], "Um dos dias")
        text = f"{day_label} já tem um período que se sobrepõe a este horário."
        return f"{text} Nenhum período foi cadastrado." if bulk else text
    if not isinstance(data, dict):
        data = {}
    return _api_error(status, data)


def _identifier_error(data: dict[str, object]) -> str | None:
    """Return a field-specific message when Xano rejects a public identifier."""
    message = str(data.get("message", "")).lower()
    if "public identifier" not in message and "identifier" not in message:
        return None
    if "already in use" in message:
        return "Este endereço já está em uso. Escolha outro."
    return IDENTIFIER_FORMAT_ERROR


def _field(
    label: str,
    name: str,
    input_type: str = "text",
    placeholder: str = "",
    required: bool = True,
    **input_props: object,
) -> rx.Component:
    """Create a labeled form field without copying its value into app state."""
    return rx.vstack(
        field_label(label),
        rx.input(
            name=name,
            type=input_type,
            placeholder=placeholder,
            required=required,
            width="100%",
            size="3",
            style=FORM_FIELD_STYLE,
            **input_props,
        ),
        align="stretch",
        spacing="2",
        width="100%",
    )


def _identifier_field() -> rx.Component:
    return rx.vstack(
        field_label("Endereço público da empresa"),
        rx.input(
            name="public_identifier",
            type="text",
            placeholder=HELPER_TEXT.split(": ", maxsplit=1)[-1],
            required=True,
            min_length=3,
            max_length=40,
            pattern="[a-z0-9]+(-[a-z0-9]+)*",
            width="100%",
            size="3",
            style=FORM_FIELD_STYLE,
            aria_invalid=State.identifier_error != "",
            aria_describedby="public-identifier-help public-identifier-error",
        ),
        rx.text(
            HELPER_TEXT,
            id="public-identifier-help",
            size="2",
            color=COLORS["muted"],
        ),
        rx.text(
            State.identifier_error,
            id="public-identifier-error",
            role="alert",
            size="2",
            color=COLORS["error"],
        ),
        align="stretch",
        spacing="2",
        width="100%",
    )


def _form_page(
    title: str,
    description: str,
    submit_label: str,
    fields: list[rx.Component],
    handler: rx.EventHandler,
    footer: rx.Component,
) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.link(
                _brand(),
                href="/",
                underline="none",
            ),
            rx.box(
                rx.vstack(
                    rx.heading(
                        title,
                        size={"initial": "6", "sm": "8"},
                        color=COLORS["text"],
                        weight="bold",
                        overflow_wrap="anywhere",
                    ),
                    rx.text(description, color=COLORS["muted"], line_height="1.6"),
                    rx.form(
                        rx.vstack(
                            *fields,
                            error_callout(State.message),
                            rx.button(
                                submit_label,
                                type="submit",
                                width="100%",
                                size="3",
                                style=BUTTON_STYLES["primary"],
                                height="48px",
                            ),
                            align="stretch",
                            spacing="4",
                            width="100%",
                            font_family=FONT_FAMILY,
                        ),
                        on_submit=handler,
                        reset_on_submit=False,
                        width="100%",
                    ),
                    footer,
                    _legal_footer(),
                    align="stretch",
                    spacing="4",
                    width="100%",
                ),
                style=CARD_STYLE,
            ),
            align="center",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["auth"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def _brand() -> rx.Component:
    return brand()


def _legal_footer() -> rx.Component:
    """Rodapé com os links de LGPD, presente em todas as páginas públicas."""
    return rx.flex(
        rx.link(
            "Termos de Uso",
            href="/termos-de-uso",
            color=COLORS["accent_text"],
        ),
        rx.text("·", color=COLORS["muted"]),
        rx.link(
            "Política de Privacidade",
            href="/politica-de-privacidade",
            color=COLORS["accent_text"],
        ),
        rx.text("·", color=COLORS["muted"]),
        rx.link(
            "Excluir minha conta",
            href="/excluir-conta",
            color=COLORS["accent_text"],
        ),
        justify="center",
        wrap="wrap",
        gap="3",
        width="100%",
    )


def _consent_field() -> rx.Component:
    """Checkbox de consentimento LGPD, obrigatório nos cadastros."""
    return rx.flex(
        rx.checkbox(
            "",
            checked=State.consent_accepted,
            on_change=State.set_consent_accepted,
            color_scheme="green",
            size="3",
        ),
        rx.text(
            "Li e concordo com os ",
            rx.link(
                "Termos de Uso",
                href="/termos-de-uso",
                color=COLORS["accent_text"],
            ),
            " e a ",
            rx.link(
                "Política de Privacidade",
                href="/politica-de-privacidade",
                color=COLORS["accent_text"],
            ),
            " do Talkia Time.",
            color=COLORS["muted"],
            size="2",
            line_height="1.6",
        ),
        align="start",
        gap="3",
        width="100%",
    )


def _reminder_opt_in_field(
    checked: rx.Var[bool],
    on_change: rx.EventHandler,
) -> rx.Component:
    """Checkbox de opt-in para lembretes no WhatsApp (um dia antes).

    O WhatsApp é só lembrete: a confirmação do agendamento acontece no
    app. Sem o aceite, nenhum lembrete é enviado.
    """
    return rx.flex(
        rx.checkbox(
            "",
            checked=checked,
            on_change=on_change,
            color_scheme="green",
            size="3",
        ),
        rx.text(
            "Quero receber um lembrete no WhatsApp um dia antes do "
            "agendamento, no número cadastrado.",
            color=COLORS["muted"],
            size="2",
            line_height="1.6",
        ),
        align="start",
        gap="3",
        width="100%",
    )


class State(rx.State):
    """Frontend state; credentials and the Xano token remain backend-only."""

    _auth_token: str = ""

    message: str = ""
    consent_accepted: bool = False
    identifier_error: str = ""
    user_name: str = ""
    user_role: str = ""
    company_name: str = ""
    company_identifier: str = ""
    dashboard_loading: bool = False
    dashboard_error: str = ""
    admin_dashboard_loaded: bool = False
    admin_dashboard: AdminDashboard = _empty_admin_dashboard()
    public_link: str = ""
    clipboard_notice: str = ""
    public_company_name: str = ""
    public_company_initial: str = ""
    public_company_identifier: str = ""
    public_company_message: str = ""
    public_company_found: bool = False
    public_company_description: str = ""
    public_company_location: str = ""
    public_company_qr: str = ""
    booking_policy_text: str = CANCELLATION_POLICY
    public_professional_names: list[str] = []
    vitrine_copy_notice: str = ""
    direct_copy_notice: str = ""
    public_service_items: list[dict[str, Any]] = []
    public_services_loading: bool = False
    public_services_error: str = ""
    service_items: list[dict[str, Any]] = []
    services_loading: bool = False
    services_error: str = ""
    services_notice: str = ""
    services_search: str = ""
    services_sort: str = "name"
    editing_service_id: int = 0
    service_name: str = ""
    service_duration: str = ""
    service_price: str = ""
    service_name_error: str = ""
    service_duration_error: str = ""
    service_price_error: str = ""
    professionals_loading: bool = False
    professionals_error: str = ""
    professionals_notice: str = ""
    professional_items: list[dict[str, Any]] = []
    professionals_search: str = ""
    professionals_sort: str = "name"
    professional_service_options: list[dict[str, Any]] = []
    editing_professional_id: int = 0
    professional_name: str = ""
    professional_name_error: str = ""
    professional_service_ids: list[str] = []
    professional_original_service_ids: list[str] = []
    hours_loading: bool = False
    hours_error: str = ""
    hours_notice: str = ""
    hours_professional_options: list[dict[str, str]] = []
    selected_hours_professional_id: str = ""
    hour_items: list[dict[str, Any]] = []
    editing_hour_id: int = 0
    hours_day: str = "1"
    hours_days: list[str] = []
    hours_start: str = "09:00"
    hours_end: str = "18:00"
    agenda_loading: bool = False
    agenda_error: str = ""
    agenda_date: str = ""
    agenda_professional_options: list[dict[str, str]] = []
    agenda_professional_id: str = "all"
    agenda_items: list[dict[str, Any]] = []
    agenda_notice: str = ""
    booking_message: str = ""
    booking_identifier: str = ""
    booking_service_id: int = 0
    booking_service_name: str = ""
    booking_service_duration: str = ""
    booking_service_price: str = ""
    booking_professional_options: list[dict[str, str]] = []
    booking_professionals_loading: bool = False
    booking_professionals_error: str = ""
    booking_professional_id: str = ""
    booking_date: str = ""
    booking_date_min: str = ""
    booking_date_max: str = ""
    booking_days: list[dict[str, Any]] = []
    booking_days_loading: bool = False
    booking_days_error: str = ""
    booking_slots: list[dict[str, Any]] = []
    booking_slots_loading: bool = False
    booking_slots_error: str = ""
    booking_slot_start: int = 0
    booking_slot_label: str = ""
    booking_submitting: bool = False
    booking_resume: bool = False
    booking_direct: bool = False
    booking_confirmed: bool = False
    booking_confirmation: dict[str, str] = {}
    booking_reminder_opt_in: bool = True
    signup_reminder_opt_in: bool = True
    deposit_copy_notice: str = ""
    deposit_simulating: bool = False
    client_appointments_loading: bool = False
    client_appointments_error: str = ""
    client_notice: str = ""
    client_upcoming: list[dict[str, Any]] = []
    client_past: list[dict[str, Any]] = []
    cancel_dialog_open: bool = False
    cancel_target_id: int = 0
    cancel_target_label: str = ""
    cancel_target_late: bool = False
    cancel_target_min_hours: int = DEFAULT_CANCEL_MIN_HOURS
    cancel_target_late_text: str = ""
    cancel_target_free_text: str = ""
    cancel_submitting: bool = False
    cancel_error: str = ""
    reschedule_dialog_open: bool = False
    reschedule_target_id: int = 0
    reschedule_target_label: str = ""
    reschedule_target_policy: str = RESCHEDULE_POLICY
    reschedule_target_min_hours: int = DEFAULT_RESCHEDULE_MIN_HOURS
    reschedule_submitting: bool = False
    reschedule_error: str = ""
    settings_loading: bool = False
    settings_saving: bool = False
    settings_error: str = ""
    settings_notice: str = ""
    settings_reschedule_hours: str = str(DEFAULT_RESCHEDULE_MIN_HOURS)
    settings_cancel_hours: str = str(DEFAULT_CANCEL_MIN_HOURS)
    settings_late_fee: str = "5.00"
    settings_reschedule_error: str = ""
    settings_cancel_error: str = ""
    settings_fee_error: str = ""
    delete_confirmed: bool = False
    delete_account_loading: bool = False
    delete_account_message: str = ""
    delete_account_done: bool = False
    salons_search: str = ""
    salons_service: str = ""
    salons: list[PublicSalon] = []
    salons_loading: bool = False
    salons_error: str = ""

    @rx.var
    def client_signed_in(self) -> bool:
        return self.user_role == "client"

    @rx.var
    def booking_professional_label(self) -> str:
        for option in self.booking_professional_options:
            if option["id"] == self.booking_professional_id:
                return option["name"]
        return ""

    @rx.var
    def filtered_service_items(self) -> list[dict[str, Any]]:
        """Serviços filtrados por busca e ordenados (nome ou mais recentes)."""
        items = list(self.service_items)
        query = self.services_search.strip().lower()
        if query:
            items = [
                item
                for item in items
                if query in str(item.get("name", "")).lower()
            ]
        if self.services_sort == "recent":
            items.sort(key=lambda item: int(item.get("id", 0)), reverse=True)
        else:
            items.sort(key=lambda item: str(item.get("name", "")).lower())
        return items

    @rx.var
    def filtered_professional_items(self) -> list[dict[str, Any]]:
        """Profissionais filtrados por busca e ordenados (nome ou recentes)."""
        items = list(self.professional_items)
        query = self.professionals_search.strip().lower()
        if query:
            items = [
                item
                for item in items
                if query in str(item.get("name", "")).lower()
            ]
        if self.professionals_sort == "recent":
            items.sort(key=lambda item: int(item.get("id", 0)), reverse=True)
        else:
            items.sort(key=lambda item: str(item.get("name", "")).lower())
        return items

    @rx.event
    def clear_message(self):
        self.message = ""
        self.consent_accepted = False
        self.identifier_error = ""
        self.clipboard_notice = ""

    @rx.event
    def set_consent_accepted(self, checked: bool):
        self.consent_accepted = checked

    @rx.event
    def set_booking_reminder_opt_in(self, checked: bool):
        self.booking_reminder_opt_in = checked

    @rx.event
    def set_signup_reminder_opt_in(self, checked: bool):
        self.signup_reminder_opt_in = checked

    @rx.event
    def set_delete_confirmed(self, checked: bool):
        self.delete_confirmed = checked

    @rx.event
    def load_delete_account_page(self):
        """Abre a tela de exclusão de conta; exige login."""
        self.delete_confirmed = False
        self.delete_account_loading = False
        self.delete_account_message = ""
        self.delete_account_done = False
        if self.user_role == "":
            return rx.redirect("/")

    @rx.event
    def request_delete_account(self):
        """Exclui a própria conta via DELETE user/me (LGPD)."""
        if self.delete_account_done:
            return
        if not self.delete_confirmed:
            self.delete_account_message = (
                "Marque a confirmação para excluir a sua conta."
            )
            return
        if not self._auth_token or self.user_role == "":
            self.delete_account_message = (
                "Entre na sua conta antes de pedir a exclusão."
            )
            return
        self.delete_account_loading = True
        self.delete_account_message = ""
        status, data = request_json(
            "DELETE",
            api_url("members_accounts", "user/me"),
            token=self._auth_token,
        )
        self.delete_account_loading = False
        if status == 404:
            self.delete_account_message = (
                "A exclusão de conta ainda não está ativa: o endpoint "
                "DELETE user/me precisa ser criado no painel do Xano. "
                "Veja xano/api/members_accounts/user/delete_account_DELETE.xs "
                "e docs/deploy.md."
            )
            return
        if status != 200:
            self.delete_account_message = _api_error(status, data)
            return
        cancelled = data.get("cancelled_future_appointments", 0)
        anonymized = data.get("anonymized_past_appointments", 0)
        self.delete_account_done = True
        self.delete_account_message = (
            "Conta excluída. Seus dados pessoais foram apagados. "
            f"Agendamentos futuros cancelados: {cancelled}. "
            f"Agendamentos passados anonimizados: {anonymized}."
        )
        self._auth_token = ""
        self.user_role = ""
        self.user_name = ""
        self.company_name = ""
        self.company_identifier = ""

    def _set_session_from_identity(
        self,
        identity: dict[str, object],
        token: str,
        expected_role: str,
        fallback_name: str = "",
    ) -> bool:
        role = str(identity.get("role", ""))
        account_id = identity.get("account_id")
        if role != expected_role:
            self.message = "A conta não corresponde ao fluxo de acesso escolhido."
            return False
        if role == "client" and account_id not in (None, 0, "0", ""):
            self.message = "A conta de cliente possui um vínculo de empresa inválido."
            return False
        if role == "admin" and account_id in (None, 0, "0", ""):
            self.message = "A conta administradora não possui uma empresa associada."
            return False

        self._auth_token = token
        self.user_name = str(identity.get("name") or fallback_name)
        self.user_role = role
        # A preferência de lembrete salva na conta passa a ser o valor
        # inicial do opt-in no agendamento.
        opt_in = identity.get("whatsapp_reminder_opt_in")
        if isinstance(opt_in, bool):
            self.booking_reminder_opt_in = opt_in
            self.signup_reminder_opt_in = opt_in
        self.message = ""
        return True

    def _accept_signup(
        self,
        data: dict[str, object],
        expected_role: str,
        fallback_name: str,
    ) -> bool:
        token = str(data.get("authToken", ""))
        actual_role = str(data.get("user_type", ""))
        if not token or actual_role != expected_role:
            self.message = "A API não confirmou a criação da conta esperada."
            return False

        self._auth_token = token
        self.user_name = fallback_name
        self.user_role = expected_role
        self.message = ""
        return True

    def _load_identity(self, expected_role: str) -> bool:
        status, identity = request_json(
            "GET",
            api_url("authentication", "auth/me"),
            token=self._auth_token,
        )
        if status != 200:
            self._auth_token = ""
            self.user_role = ""
            self.user_name = ""
            self.message = _api_error(status, identity)
            return False
        return self._set_session_from_identity(
            identity,
            self._auth_token,
            expected_role,
        )

    @rx.event
    def client_signup(self, form_data: dict[str, Any]):
        name = form_data.get("name", "").strip()
        email = form_data.get("email", "").strip()
        phone = form_data.get("phone", "").strip()
        password = form_data.get("password", "")
        if not name or not email or not phone or not password:
            self.message = "Preencha todos os campos."
            return
        if not self.consent_accepted:
            self.message = (
                "Para criar a conta, leia e aceite os Termos de Uso e a "
                "Política de Privacidade."
            )
            return

        status, data = request_json(
            "POST",
            api_url("authentication", "auth/signup"),
            {
                "name": name,
                "email": email,
                "phone": phone,
                "password": password,
                "consent_accepted": True,
                "whatsapp_reminder_opt_in": self.signup_reminder_opt_in,
            },
        )
        if status not in (200, 201):
            self.message = _api_error(status, data)
            return
        if not self._accept_signup(data, "client", name):
            return
        return rx.redirect(self._client_destination())

    @rx.event
    def client_login(self, form_data: dict[str, Any]):
        email = form_data.get("email", "").strip()
        password = form_data.get("password", "")
        if not email or not password:
            self.message = "Informe seu e-mail e sua senha."
            return

        status, data = request_json(
            "POST",
            api_url("authentication", "auth/login"),
            {"email": email, "password": password},
        )
        if status != 200:
            self.message = _api_error(status, data)
            return
        token = str(data.get("authToken", ""))
        if not token:
            self.message = "A API não retornou uma sessão válida."
            return
        self._auth_token = token
        if not self._load_identity("client"):
            return
        return rx.redirect(self._client_destination())

    def _client_destination(self) -> str:
        """Return to the pending booking flow or to the client area."""
        if (
            self.booking_resume
            and IDENTIFIER_PATTERN.fullmatch(self.booking_identifier)
            and self.booking_service_id
        ):
            return f"/agendar/{self.booking_identifier}"
        self.booking_resume = False
        return "/meus-agendamentos"

    @rx.event
    def load_client_auth_page(self):
        """Keep the booking continuation only when the flow sent the client here."""
        self.clear_message()
        query = self.router.url.query_parameters
        if query.get("retomar") != "agendamento":
            self.booking_resume = False

    @rx.event
    def admin_signup(self, form_data: dict[str, Any]):
        self.message = ""
        self.identifier_error = ""
        name = form_data.get("name", "").strip()
        email = form_data.get("email", "").strip()
        password = form_data.get("password", "")
        company_name = form_data.get("company_name", "").strip()
        identifier = form_data.get("public_identifier", "").strip()
        if not name or not email or not password or not company_name or not identifier:
            self.message = "Preencha todos os campos obrigatórios."
            return
        if not self.consent_accepted:
            self.message = (
                "Para criar a empresa e a conta, leia e aceite os Termos de "
                "Uso e a Política de Privacidade."
            )
            return
        if not 3 <= len(identifier) <= 40 or not IDENTIFIER_PATTERN.fullmatch(
            identifier
        ):
            self.identifier_error = IDENTIFIER_FORMAT_ERROR
            return

        payload: dict[str, object] = {
            "name": name,
            "email": email,
            "phone": form_data.get("phone", "").strip(),
            "password": password,
            "company_name": company_name,
            "public_identifier": identifier,
            "description": form_data.get("description", "").strip(),
            "location": form_data.get("location", "").strip(),
            "consent_accepted": True,
        }
        status, data = request_json(
            "POST",
            api_url("authentication", "auth/admin/signup"),
            payload,
        )
        if status not in (200, 201):
            self.identifier_error = _identifier_error(data) or ""
            if not self.identifier_error:
                self.message = _api_error(status, data)
            return
        if not self._accept_signup(data, "admin", name):
            return

        company = data.get("company")
        if isinstance(company, dict):
            self.company_name = str(company.get("name", company_name))
            self.company_identifier = str(
                company.get("public_identifier", identifier)
            )
        else:
            self.company_name = company_name
            self.company_identifier = identifier
        return rx.redirect("/admin")

    @rx.event
    def admin_login(self, form_data: dict[str, Any]):
        email = form_data.get("email", "").strip()
        password = form_data.get("password", "")
        if not email or not password:
            self.message = "Informe seu e-mail e sua senha."
            return

        status, data = request_json(
            "POST",
            api_url("authentication", "auth/admin/login"),
            {"email": email, "password": password},
        )
        if status != 200:
            self.message = _api_error(status, data)
            return
        token = str(data.get("authToken", ""))
        if not token:
            self.message = "A API não retornou uma sessão válida."
            return
        self._auth_token = token
        if not self._load_identity("admin"):
            return
        return rx.redirect("/admin")

    @rx.event
    def logout(self):
        self._auth_token = ""
        self.user_name = ""
        self.user_role = ""
        self.company_name = ""
        self.company_identifier = ""
        self.admin_dashboard = _empty_admin_dashboard()
        self.admin_dashboard_loaded = False
        self.dashboard_error = ""
        self.public_link = ""
        self.professional_items = []
        self.professional_service_options = []
        self.service_items = []
        self.hour_items = []
        self.agenda_items = []
        self.hours_professional_options = []
        self.agenda_professional_options = []
        self.client_upcoming = []
        self.client_past = []
        self.client_notice = ""
        self.consent_accepted = False
        self.delete_confirmed = False
        self.delete_account_loading = False
        self.delete_account_message = ""
        self.delete_account_done = False
        self._reset_booking("")
        self.message = ""
        return rx.redirect("/")

    @rx.event
    def load_admin_dashboard(self):
        self.dashboard_loading = True
        self.dashboard_error = ""
        self.admin_dashboard_loaded = False
        self.admin_dashboard = _empty_admin_dashboard()
        self.clipboard_notice = ""
        if not self._auth_token or not self._load_identity("admin"):
            self.dashboard_loading = False
            return rx.redirect("/admin/login")
        if not self._refresh_admin_catalog():
            self.dashboard_loading = False
            self.dashboard_error = self.services_error
            return

        status, dashboard = request_json(
            "GET",
            api_url("catalogo", "admin/dashboard"),
            token=self._auth_token,
        )
        if status in (401, 403):
            self._auth_token = ""
            self.user_role = ""
            self.user_name = ""
            self.dashboard_loading = False
            return rx.redirect("/admin/login")
        if status != 200:
            self.dashboard_error = _api_error(status, dashboard)
            self.dashboard_loading = False
            return
        parsed_dashboard = _parse_admin_dashboard(dashboard)
        if parsed_dashboard is None:
            self.dashboard_error = (
                "A API retornou dados inválidos para os indicadores do salão."
            )
            self.dashboard_loading = False
            return
        self.admin_dashboard = parsed_dashboard
        self.admin_dashboard_loaded = True
        self.dashboard_loading = False
        return rx.call_script(
            "window.location.origin + '/agendar/' + "
            f"encodeURIComponent({json.dumps(self.company_identifier)})",
            callback=State.set_public_link,
        )

    @rx.event
    def set_public_link(self, link: str):
        self.public_link = link

    @rx.event
    def copy_public_link(self):
        self.clipboard_notice = ""
        if not self.public_link:
            self.clipboard_notice = (
                "O link público ainda não está disponível para cópia."
            )
            return
        return rx.call_script(
            "navigator.clipboard.writeText("
            f"{json.dumps(self.public_link)}"
            ").then(() => true).catch(() => false)",
            callback=State.handle_clipboard_result,
        )

    @rx.event
    def handle_clipboard_result(self, copied: bool):
        self.clipboard_notice = (
            "Link copiado."
            if copied
            else "Não foi possível copiar. Selecione e copie o link exibido."
        )

    @rx.var
    def direct_public_link(self) -> str:
        """Link direto de agendamento do painel do dono: mesma origem do
        link público exibido, já caindo na reserva (?direto=1)."""
        if not self.public_link:
            return ""
        return f"{self.public_link}?{DIRECT_BOOKING_PARAM}=1"

    @rx.event
    def copy_direct_public_link(self):
        self.clipboard_notice = ""
        if not self.direct_public_link:
            self.clipboard_notice = (
                "O link direto ainda não está disponível para cópia."
            )
            return
        return rx.call_script(
            "navigator.clipboard.writeText("
            f"{json.dumps(self.direct_public_link)}"
            ").then(() => true).catch(() => false)",
            callback=State.handle_clipboard_result,
        )

    @rx.var
    def vitrine_link(self) -> str:
        if not self.public_company_identifier:
            return ""
        return _public_company_url(self.public_company_identifier)

    @rx.var
    def direct_booking_link(self) -> str:
        if not self.public_company_identifier:
            return ""
        return _direct_booking_url(self.public_company_identifier)

    @rx.event
    def copy_vitrine_link(self):
        self.vitrine_copy_notice = ""
        if not self.vitrine_link:
            return
        return rx.call_script(
            "navigator.clipboard.writeText("
            f"{json.dumps(self.vitrine_link)}"
            ").then(() => true).catch(() => false)",
            callback=State.handle_vitrine_copy_result,
        )

    @rx.event
    def handle_vitrine_copy_result(self, copied: bool):
        self.vitrine_copy_notice = (
            "Link copiado."
            if copied
            else "Não foi possível copiar o link."
        )

    @rx.event
    def copy_direct_link(self):
        self.direct_copy_notice = ""
        if not self.direct_booking_link:
            return
        return rx.call_script(
            "navigator.clipboard.writeText("
            f"{json.dumps(self.direct_booking_link)}"
            ").then(() => true).catch(() => false)",
            callback=State.handle_direct_copy_result,
        )

    @rx.event
    def handle_direct_copy_result(self, copied: bool):
        self.direct_copy_notice = (
            "Link direto copiado."
            if copied
            else "Não foi possível copiar o link direto."
        )

    @rx.event
    def set_settings_reschedule_hours(self, value: str):
        self.settings_reschedule_hours = value

    @rx.event
    def set_settings_cancel_hours(self, value: str):
        self.settings_cancel_hours = value

    @rx.event
    def set_settings_late_fee(self, value: str):
        self.settings_late_fee = value

    @rx.event
    def load_admin_settings(self):
        self.settings_loading = True
        self.settings_error = ""
        self.settings_notice = ""
        self.settings_reschedule_error = ""
        self.settings_cancel_error = ""
        self.settings_fee_error = ""
        if not self._auth_token or not self._load_identity("admin"):
            self.settings_loading = False
            return rx.redirect("/admin/login")
        status, data = request_json(
            "GET",
            api_url("members_accounts", "admin/company"),
            token=self._auth_token,
        )
        if status in (401, 403):
            self._auth_token = ""
            self.user_role = ""
            self.settings_loading = False
            return rx.redirect("/admin/login")
        if status != 200 or not isinstance(data, dict):
            self.settings_error = (
                "As configurações da empresa ficam disponíveis com o "
                "backend Supabase."
                if status == 501
                else "Não foi possível carregar as configurações."
            )
            self.settings_loading = False
            return
        self.company_name = str(data.get("name", ""))
        self.settings_reschedule_hours = str(
            _policy_hours(
                data,
                "reschedule_min_hours",
                DEFAULT_RESCHEDULE_MIN_HOURS,
            )
        )
        self.settings_cancel_hours = str(
            _policy_hours(
                data, "cancel_min_hours", DEFAULT_CANCEL_MIN_HOURS
            )
        )
        fee_cents = _policy_hours(
            data, "late_cancel_fee_cents", DEFAULT_LATE_CANCEL_FEE_CENTS
        )
        self.settings_late_fee = f"{fee_cents // 100}.{fee_cents % 100:02d}"
        self.settings_loading = False

    @rx.event
    def save_admin_settings(self, form_data: dict[str, Any]):
        self.settings_notice = ""
        self.settings_error = ""
        self.settings_reschedule_error = ""
        self.settings_cancel_error = ""
        self.settings_fee_error = ""
        self.settings_reschedule_hours = str(
            form_data.get("reschedule_min_hours", "")
        ).strip()
        self.settings_cancel_hours = str(
            form_data.get("cancel_min_hours", "")
        ).strip()
        self.settings_late_fee = str(
            form_data.get("late_cancel_fee", "")
        ).strip()

        def _parse_hours(text: str) -> int | None:
            try:
                value = Decimal(text)
            except InvalidOperation:
                return None
            if (
                not value.is_finite()
                or value != value.to_integral_value()
                or value < 0
                or value > 720
            ):
                return None
            return int(value)

        reschedule_hours = _parse_hours(self.settings_reschedule_hours)
        if reschedule_hours is None:
            self.settings_reschedule_error = (
                "Informe um número inteiro de horas entre 0 e 720."
            )
        cancel_hours = _parse_hours(self.settings_cancel_hours)
        if cancel_hours is None:
            self.settings_cancel_error = (
                "Informe um número inteiro de horas entre 0 e 720."
            )
        fee_cents: int | None = None
        try:
            fee = Decimal(self.settings_late_fee.replace(",", "."))
            if (
                fee.is_finite()
                and fee >= 0
                and fee <= Decimal("99999.99")
                and fee == fee.quantize(Decimal("0.01"))
            ):
                fee_cents = int(fee * 100)
        except InvalidOperation:
            fee_cents = None
        if fee_cents is None:
            self.settings_fee_error = (
                "Informe um valor entre R$ 0,00 e R$ 99.999,99."
            )
        if (
            self.settings_reschedule_error
            or self.settings_cancel_error
            or self.settings_fee_error
        ):
            return

        self.settings_saving = True
        yield
        status, data = request_json(
            "PATCH",
            api_url("members_accounts", "admin/company"),
            {
                "reschedule_min_hours": reschedule_hours,
                "cancel_min_hours": cancel_hours,
                "late_cancel_fee_cents": fee_cents,
            },
            token=self._auth_token,
        )
        self.settings_saving = False
        if status in (401, 403):
            self._auth_token = ""
            self.user_role = ""
            return rx.redirect("/admin/login")
        if status != 200:
            self.settings_error = (
                "As configurações da empresa ficam disponíveis com o "
                "backend Supabase."
                if status == 501
                else _api_error(
                    status, data if isinstance(data, dict) else {}
                )
            )
            return
        self.settings_notice = (
            "Configurações salvas. As novas regras já valem para as "
            "clientes a partir de agora."
        )

    @rx.var
    def settings_cancellation_preview(self) -> str:
        try:
            hours = int(Decimal(self.settings_cancel_hours))
            fee = int(
                Decimal(self.settings_late_fee.replace(",", ".")) * 100
            )
        except (InvalidOperation, ValueError):
            return ""
        if hours < 0 or fee < 0:
            return ""
        return cancellation_policy_text(hours, fee)

    @rx.var
    def settings_reschedule_preview(self) -> str:
        try:
            hours = int(Decimal(self.settings_reschedule_hours))
        except (InvalidOperation, ValueError):
            return ""
        if hours < 0:
            return ""
        return reschedule_policy_text(hours)

    def _refresh_admin_catalog(self) -> bool:
        status, data = request_json(
            "GET",
            api_url("catalogo", "admin/services"),
            token=self._auth_token,
        )
        if status != 200:
            self.services_error = _api_error(status, data)
            self.service_items = []
            return False

        company = data.get("company")
        services = data.get("services")
        if not isinstance(company, dict) or not isinstance(services, list):
            self.services_error = "A API retornou dados inválidos para o catálogo."
            self.service_items = []
            return False

        self.company_name = str(company.get("name", ""))
        self.company_identifier = str(company.get("public_identifier", ""))
        self.service_items = []
        for item in services:
            if not isinstance(item, dict):
                continue
            duration = int(item["duration_minutes"])
            price_cents = int(item["price_cents"])
            self.service_items.append(
                {
                    **item,
                    "duration_display": _duration_label(duration),
                    "price_display": _price_label(price_cents),
                }
            )
        self.services_error = ""
        return True

    @rx.event
    def load_admin_services(self):
        self.services_loading = True
        self.services_error = ""
        self.services_notice = ""
        if not self._auth_token:
            self.service_items = []
            self.services_loading = False
            return rx.redirect("/admin/login")
        if not self._load_identity("admin"):
            self.service_items = []
            self.services_loading = False
            return rx.redirect("/admin/login")

        self._refresh_admin_catalog()
        self.services_loading = False

    @rx.event
    def begin_service_edit(
        self,
        service_id: int,
        name: str,
        duration_minutes: int,
        price_cents: int,
    ):
        self.editing_service_id = service_id
        self.service_name = name
        self.service_duration = str(duration_minutes)
        self.service_price = (
            f"{price_cents // 100}.{price_cents % 100:02d}"
        )
        self.services_notice = ""
        self.service_name_error = ""
        self.service_duration_error = ""
        self.service_price_error = ""

    @rx.event
    def cancel_service_edit(self):
        self.editing_service_id = 0
        self.service_name = ""
        self.service_duration = ""
        self.service_price = ""
        self.service_name_error = ""
        self.service_duration_error = ""
        self.service_price_error = ""
        self.services_notice = ""

    @rx.event
    def duplicate_service(self, service_id: int):
        """Preenche o formulário como cópia do serviço; salvar cria o novo."""
        service = next(
            (
                item
                for item in self.service_items
                if item["id"] == service_id
            ),
            None,
        )
        if service is None:
            return
        self.editing_service_id = 0
        self.service_name = f"{service['name']} (cópia)"[:80].strip()
        self.service_duration = str(service["duration_minutes"])
        self.service_price = (
            f"{int(service['price_cents']) // 100}"
            f".{int(service['price_cents']) % 100:02d}"
        )
        self.services_notice = (
            "Cópia pronta no formulário acima. Ajuste o nome e salve."
        )
        self.service_name_error = ""
        self.service_duration_error = ""
        self.service_price_error = ""

    @rx.event
    def set_service_name(self, value: str):
        self.service_name = value

    @rx.event
    def set_service_duration(self, value: str):
        self.service_duration = value

    @rx.event
    def set_service_price(self, value: str):
        self.service_price = value

    @rx.event
    def submit_service(self, form_data: dict[str, Any]):
        self.services_notice = ""
        self.services_error = ""
        self.service_name = str(form_data.get("service_name", "")).strip()
        self.service_duration = str(form_data.get("service_duration", "")).strip()
        self.service_price = str(form_data.get("service_price", "")).strip()
        self.service_name_error = ""
        self.service_duration_error = ""
        self.service_price_error = ""

        name = self.service_name
        if not 2 <= len(name) <= 80:
            self.service_name_error = "Use um nome de 2 a 80 caracteres."

        try:
            duration = Decimal(self.service_duration)
            if (
                not duration.is_finite()
                or duration != duration.to_integral_value()
                or duration < 15
                or duration > 480
                or duration % 15 != 0
            ):
                self.service_duration_error = (
                    "Informe um número inteiro múltiplo de 15, entre 15 e 480."
                )
        except InvalidOperation:
            self.service_duration_error = (
                "Informe um número inteiro múltiplo de 15, entre 15 e 480."
            )

        price_text = self.service_price.replace(",", ".")
        try:
            price = Decimal(price_text)
            if (
                not price.is_finite()
                or price < 0
                or price > Decimal("99999.99")
                or price != price.quantize(Decimal("0.01"))
            ):
                self.service_price_error = (
                    "Informe um preço entre R$ 0,00 e R$ 99.999,99."
                )
        except InvalidOperation:
            self.service_price_error = (
                "Informe um preço entre R$ 0,00 e R$ 99.999,99."
            )

        if (
            self.service_name_error
            or self.service_duration_error
            or self.service_price_error
        ):
            return

        payload = {
            "name": name,
            "duration_minutes": int(duration),
            "price_cents": int(price * 100),
        }
        if self.editing_service_id:
            method = "PATCH"
            path = f"admin/services/{self.editing_service_id}"
        else:
            method = "POST"
            path = "admin/services"

        status, data = request_json(
            method,
            api_url("catalogo", path),
            payload,
            token=self._auth_token,
        )
        if status not in (200, 201):
            error = str(data.get("message", ""))
            if error == "service_name_taken":
                self.service_name_error = "Este nome já está em uso nesta empresa."
            elif error == "service_name_invalid":
                self.service_name_error = "Use um nome de 2 a 80 caracteres."
            elif error == "service_duration_invalid":
                self.service_duration_error = (
                    "Informe um número inteiro múltiplo de 15, entre 15 e 480."
                )
            elif error == "service_price_invalid":
                self.service_price_error = (
                    "Informe um preço entre R$ 0,00 e R$ 99.999,99."
                )
            else:
                self.services_error = _api_error(status, data)
            return

        self.services_notice = (
            "Serviço atualizado com sucesso."
            if method == "PATCH"
            else "Serviço cadastrado com sucesso."
        )
        self.editing_service_id = 0
        self.service_name = ""
        self.service_duration = ""
        self.service_price = ""
        self._refresh_admin_catalog()

    @rx.event
    def toggle_service_status(self, service_id: int):
        service = next(
            (
                item
                for item in self.service_items
                if item.get("id") == service_id
            ),
            None,
        )
        if service is None:
            self.services_error = "O serviço não está mais disponível na lista."
            return

        status, data = request_json(
            "PATCH",
            api_url("catalogo", f"admin/services/{service_id}/status"),
            {"is_active": not bool(service.get("is_active"))},
            token=self._auth_token,
        )
        if status != 200:
            self.services_error = _api_error(status, data)
            return

        self.services_notice = (
            "Serviço ativado."
            if data.get("is_active")
            else "Serviço desativado."
        )
        self._refresh_admin_catalog()

    def _refresh_professional_catalog(self) -> bool:
        status, data = request_json(
            "GET",
            api_url("catalogo", "admin/professionals"),
            token=self._auth_token,
        )
        if status != 200:
            self.professionals_error = _api_error(status, data)
            self.professional_items = []
            self.professional_service_options = []
            return False

        professionals = data.get("professionals")
        services = data.get("services")
        associations = data.get("service_associations")
        if not all(
            isinstance(value, list)
            for value in (professionals, services, associations)
        ):
            self.professionals_error = (
                "A API retornou dados inválidos para os profissionais."
            )
            self.professional_items = []
            self.professional_service_options = []
            return False

        self.professional_service_options = []
        for service in services:
            if (
                not isinstance(service, dict)
                or not isinstance(service.get("id"), int)
                or isinstance(service.get("id"), bool)
                or not isinstance(service.get("name"), str)
            ):
                self.professionals_error = (
                    "A API retornou um serviço inválido para seleção."
                )
                self.professional_service_options = []
                return False
            self.professional_service_options.append(
                {"id": str(service["id"]), "name": service["name"]}
            )

        associations_by_professional: dict[int, list[dict[str, Any]]] = {}
        for association in associations:
            if (
                not isinstance(association, dict)
                or not isinstance(association.get("professional_id"), int)
                or not isinstance(association.get("service_id"), int)
                or not isinstance(association.get("service_name"), str)
                or not isinstance(association.get("service_is_active"), bool)
            ):
                self.professionals_error = (
                    "A API retornou uma associação de serviço inválida."
                )
                self.professional_items = []
                return False
            associations_by_professional.setdefault(
                association["professional_id"], []
            ).append(association)

        self.professional_items = []
        for professional in professionals:
            if (
                not isinstance(professional, dict)
                or not isinstance(professional.get("id"), int)
                or not isinstance(professional.get("name"), str)
                or not isinstance(professional.get("is_active"), bool)
            ):
                self.professionals_error = (
                    "A API retornou um profissional inválido."
                )
                self.professional_items = []
                return False

            linked_services = associations_by_professional.get(
                professional["id"], []
            )
            service_names = [
                f"{item['service_name']}{'' if item['service_is_active'] else ' (inativo)'}"
                for item in linked_services
            ]
            self.professional_items.append(
                {
                    "id": professional["id"],
                    "name": professional["name"],
                    "is_active": professional["is_active"],
                    "service_ids": [
                        str(item["service_id"])
                        for item in linked_services
                        if item["service_is_active"]
                    ],
                    "services_label": ", ".join(service_names)
                    or "Nenhum serviço associado.",
                }
            )

        self.professionals_error = ""
        return True

    @rx.event
    def load_admin_professionals(self):
        self._reset_professional_form()
        self.professionals_loading = True
        self.professionals_error = ""
        self.professionals_notice = ""
        if not self._auth_token or not self._load_identity("admin"):
            self.professional_items = []
            self.professional_service_options = []
            self.professionals_loading = False
            return rx.redirect("/admin/login")

        if not self._refresh_admin_catalog():
            self.professional_items = []
            self.professional_service_options = []
            self.professionals_error = self.services_error
            self.professionals_loading = False
            return

        self._refresh_professional_catalog()
        self.professionals_loading = False

    @rx.event
    def load_admin_hours(self):
        self.hours_loading = True
        self.hours_error = ""
        self.hours_notice = ""
        if not self._auth_token or not self._load_identity("admin"):
            self.hours_professional_options = []
            self.hour_items = []
            self.hours_loading = False
            return rx.redirect("/admin/login")
        if not self._refresh_admin_catalog():
            self.hours_error = self.services_error
            self.hours_loading = False
            return
        if not self._refresh_professional_catalog():
            self.hours_error = self.professionals_error
            self.hours_loading = False
            return

        self.hours_professional_options = [
            {"id": str(item["id"]), "name": item["name"]}
            for item in self.professional_items
            if item["is_active"]
        ]
        if not self.hours_professional_options:
            self.selected_hours_professional_id = ""
            self.hour_items = []
            self.hours_loading = False
            return

        professional_ids = {
            item["id"] for item in self.hours_professional_options
        }
        if self.selected_hours_professional_id not in professional_ids:
            self.selected_hours_professional_id = (
                self.hours_professional_options[0]["id"]
            )
        self.hours_loading = False
        return State.load_professional_hours(
            int(self.selected_hours_professional_id)
        )

    @rx.event
    def set_hours_professional(self, professional_id: str):
        if not any(
            item["id"] == professional_id
            for item in self.hours_professional_options
        ):
            self.hours_error = "Selecione um profissional ativo da empresa."
            return
        self.selected_hours_professional_id = professional_id
        self.hours_notice = ""
        self._reset_hours_form()
        return State.load_professional_hours(int(professional_id))

    def _reset_hours_form(self):
        self.editing_hour_id = 0
        self.hours_day = "1"
        self.hours_days = []
        self.hours_start = "09:00"
        self.hours_end = "18:00"

    @rx.var
    def hours_all_days(self) -> bool:
        return len(set(self.hours_days)) == len(WEEKDAY_OPTIONS)

    @rx.event
    def toggle_hours_day(self, day: str, checked: bool):
        if day not in dict(WEEKDAY_OPTIONS):
            return
        selected = set(self.hours_days)
        if checked:
            selected.add(day)
        else:
            selected.discard(day)
        self.hours_days = sorted(selected, key=int)

    @rx.event
    def toggle_all_hours_days(self, checked: bool):
        self.hours_days = [value for value, _ in WEEKDAY_OPTIONS] if checked else []

    @rx.event
    def load_professional_hours(self, professional_id: int):
        self.hours_loading = True
        self.hours_error = ""
        status, data = request_json_list(
            "GET",
            api_url(
                "agenda",
                f"admin/professionals/{professional_id}/hours",
            ),
            token=self._auth_token,
        )
        self.hours_loading = False
        if status != 200:
            self.hour_items = []
            self.hours_error = _api_error(status, data)
            return
        if not isinstance(data, list):
            self.hour_items = []
            self.hours_error = "A API retornou horários em formato inválido."
            return

        items: list[dict[str, Any]] = []
        weekday_labels = dict(WEEKDAY_OPTIONS)
        for item in data:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), int)
                or isinstance(item.get("id"), bool)
                or not isinstance(item.get("day_of_week"), int)
                or isinstance(item.get("day_of_week"), bool)
                or not isinstance(item.get("start_minute"), int)
                or isinstance(item.get("start_minute"), bool)
                or not isinstance(item.get("end_minute"), int)
                or isinstance(item.get("end_minute"), bool)
                or str(item["day_of_week"]) not in weekday_labels
            ):
                self.hour_items = []
                self.hours_error = (
                    "A API retornou um período de atendimento inválido."
                )
                return
            items.append(
                {
                    **item,
                    "day_name": weekday_labels[str(item["day_of_week"])],
                    "start_label": _minute_label(item["start_minute"]),
                    "end_label": _minute_label(item["end_minute"]),
                }
            )
        self.hour_items = sorted(
            items,
            key=lambda item: (
                item["day_of_week"],
                item["start_minute"],
            ),
        )

    @rx.event
    def begin_hour_edit(
        self,
        hour_id: int,
        day_of_week: int,
        start_minute: int,
        end_minute: int,
    ):
        if not any(item["id"] == hour_id for item in self.hour_items):
            self.hours_error = "O período não está mais disponível na lista."
            return
        self.editing_hour_id = hour_id
        self.hours_day = str(day_of_week)
        self.hours_start = _minute_label(start_minute)
        self.hours_end = _minute_label(end_minute)
        self.hours_error = ""
        self.hours_notice = ""

    @rx.event
    def cancel_hour_edit(self):
        self._reset_hours_form()
        self.hours_error = ""
        self.hours_notice = ""

    @rx.event
    def set_hours_day(self, value: str):
        self.hours_day = value

    @rx.event
    def set_hours_start(self, value: str):
        self.hours_start = value

    @rx.event
    def set_hours_end(self, value: str):
        self.hours_end = value

    @rx.event
    def submit_hour(self, form_data: dict[str, Any]):
        self.hours_error = ""
        self.hours_notice = ""
        editing = bool(self.editing_hour_id)
        day = str(form_data.get("day_of_week", self.hours_day))
        days = [value for value, _ in WEEKDAY_OPTIONS if value in self.hours_days]
        start_text = str(form_data.get("start_time", self.hours_start)).strip()
        end_text = str(form_data.get("end_time", self.hours_end)).strip()
        start_minute = _parse_time(start_text)
        end_minute = _parse_time(end_text)
        if editing and day not in dict(WEEKDAY_OPTIONS):
            self.hours_error = "Selecione um dia da semana válido."
            return
        if not editing and not days:
            self.hours_error = "Marque ao menos um dia da semana."
            return
        if (
            start_minute is None
            or end_minute is None
            or start_minute >= 1440
            or start_minute >= end_minute
        ):
            self.hours_error = (
                "Informe horários válidos e um término posterior ao início."
            )
            return
        if not self.selected_hours_professional_id:
            self.hours_error = "Selecione um profissional ativo."
            return

        base_path = f"admin/professionals/{self.selected_hours_professional_id}/hours"
        if editing:
            status, data = request_json(
                "PATCH",
                api_url("agenda", f"{base_path}/{self.editing_hour_id}"),
                {
                    "day_of_week": int(day),
                    "start_minute": start_minute,
                    "end_minute": end_minute,
                },
                token=self._auth_token,
            )
        else:
            # One request for all marked days; the backend creates all or none.
            status, data = request_json_list(
                "POST",
                api_url("agenda", f"{base_path}/bulk"),
                {
                    "days_of_week": [int(value) for value in days],
                    "start_minute": start_minute,
                    "end_minute": end_minute,
                },
                token=self._auth_token,
            )
        if status not in (200, 201):
            self.hours_error = _hours_api_error(status, data, bulk=not editing)
            return

        if editing:
            self.hours_notice = "Período atualizado com sucesso."
        elif len(days) == 1:
            self.hours_notice = "Período cadastrado com sucesso."
        else:
            self.hours_notice = f"Período cadastrado em {len(days)} dias."
        self._reset_hours_form()
        return State.load_professional_hours(
            int(self.selected_hours_professional_id)
        )

    @rx.event
    def remove_hour(self, hour_id: int):
        if not any(item["id"] == hour_id for item in self.hour_items):
            self.hours_error = "O período não está mais disponível na lista."
            return
        status, data = request_json(
            "DELETE",
            api_url(
                "agenda",
                f"admin/professionals/{self.selected_hours_professional_id}"
                f"/hours/{hour_id}",
            ),
            token=self._auth_token,
        )
        if status != 200:
            self.hours_error = _api_error(status, data)
            return
        self.hours_notice = "Período removido."
        if self.editing_hour_id == hour_id:
            self.cancel_hour_edit()
        return State.load_professional_hours(
            int(self.selected_hours_professional_id)
        )

    @rx.event
    def load_admin_agenda(self):
        self.agenda_loading = True
        self.agenda_error = ""
        if not self._auth_token or not self._load_identity("admin"):
            self.agenda_items = []
            self.agenda_professional_options = []
            self.agenda_loading = False
            return rx.redirect("/admin/login")
        if not self._refresh_admin_catalog():
            self.agenda_error = self.services_error
            self.agenda_loading = False
            return
        if not self._refresh_professional_catalog():
            self.agenda_error = self.professionals_error
            self.agenda_loading = False
            return

        self.agenda_professional_options = [
            {"id": "all", "name": "Todos os profissionais"}
        ] + [
            {
                "id": str(item["id"]),
                "name": (
                    item["name"]
                    if item["is_active"]
                    else f"{item['name']} (inativo)"
                ),
            }
            for item in self.professional_items
        ]
        if not self.agenda_date:
            self.agenda_date = datetime.now(SAO_PAULO).date().isoformat()
        self.agenda_loading = False
        return State.refresh_admin_agenda()

    @rx.event
    def set_agenda_date(self, value: str):
        self.agenda_date = value
        return State.refresh_admin_agenda()

    @rx.event
    def set_agenda_professional(self, value: str):
        self.agenda_professional_id = value
        return State.refresh_admin_agenda()

    @rx.event
    def refresh_admin_agenda(self):
        self.agenda_loading = True
        self.agenda_error = ""
        self.agenda_items = []
        if not self._auth_token or not self._load_identity("admin"):
            self.agenda_loading = False
            return rx.redirect("/admin/login")
        try:
            selected_date = date.fromisoformat(self.agenda_date)
        except ValueError:
            self.agenda_loading = False
            self.agenda_error = "Selecione uma data válida."
            return
        query: dict[str, str] = {
            "appointment_date": selected_date.isoformat()
        }
        if self.agenda_professional_id != "all":
            if not self.agenda_professional_id.isdigit():
                self.agenda_loading = False
                self.agenda_error = "Selecione um profissional válido."
                return
            query["professional_id"] = self.agenda_professional_id
        status, data = request_json_list(
            "GET",
            f"{api_url('agenda', 'admin/appointments')}?{urlencode(query)}",
            token=self._auth_token,
        )
        self.agenda_loading = False
        if status != 200:
            self.agenda_error = _api_error(status, data)
            return
        if not isinstance(data, list):
            self.agenda_error = "A API retornou a agenda em formato inválido."
            return

        items: list[dict[str, Any]] = []
        for item in data:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), int)
                or isinstance(item.get("id"), bool)
                or not isinstance(item.get("client_name"), str)
                or not isinstance(item.get("professional_name"), str)
                or not isinstance(item.get("service_name"), str)
                or not isinstance(item.get("status"), str)
                or not isinstance(item.get("is_late_cancellation"), bool)
            ):
                self.agenda_error = (
                    "A API retornou um agendamento em formato inválido."
                )
                return
            try:
                start_label = _local_datetime_label(item.get("starts_at"))
                end_label = _local_datetime_label(item.get("ends_at"))
            except (TypeError, ValueError, OverflowError):
                self.agenda_error = (
                    "A API retornou um horário de agendamento inválido."
                )
                return
            deposit = _parse_deposit(item)
            start_dt = _local_datetime(item.get("starts_at"))
            items.append(
                {
                    **item,
                    "start_label": start_label,
                    "end_label": end_label,
                    "can_mark_no_show": (
                        item["status"] == "agendado"
                        and start_dt < datetime.now(SAO_PAULO)
                    ),
                    "status_label": APPOINTMENT_STATUS_LABELS.get(
                        item["status"], "Agendado"
                    ),
                    "deposit_status": deposit.get("status", ""),
                    "deposit_status_label": deposit.get("status_label", ""),
                    "deposit_amount_display": deposit.get("amount_display", ""),
                    "deposit_due_label": deposit.get("due_label", ""),
                }
            )
        self.agenda_items = items

    @rx.event
    def mark_no_show(self, appointment_id: int):
        """Marca falta em agendamento passado confirmado (só o dono)."""
        self.agenda_notice = ""
        self.agenda_error = ""
        status, data = request_json(
            "POST",
            api_url("agenda", f"admin/appointments/{appointment_id}/no-show"),
            {},
            token=self._auth_token,
        )
        if status == 200:
            self.agenda_notice = "Falta registrada."
            return State.refresh_admin_agenda()
        message = str(data.get("message", "")) if isinstance(data, dict) else ""
        if status == 404 or "appointment_not_found" in message:
            # Aviso (não erro): refresh_admin_agenda limpa agenda_error.
            self.agenda_notice = (
                "Este agendamento não pode ser marcado como falta."
            )
            return State.refresh_admin_agenda()
        self.agenda_error = _api_error(status, data)

    @rx.event
    def begin_professional_edit(self, professional_id: int):
        professional = next(
            (
                item
                for item in self.professional_items
                if item["id"] == professional_id
            ),
            None,
        )
        if professional is None:
            self.professionals_error = (
                "O profissional não está mais disponível na lista."
            )
            return

        self.editing_professional_id = professional_id
        self.professional_name = professional["name"]
        self.professional_name_error = ""
        self.professional_service_ids = list(professional["service_ids"])
        self.professional_service_ids = sorted(self.professional_service_ids)
        self.professional_original_service_ids = sorted(
        professional["service_ids"]
        )
        self.professionals_error = ""
        self.professionals_notice = ""

    def _reset_professional_form(self):
        self.editing_professional_id = 0
        self.professional_name = ""
        self.professional_name_error = ""
        self.professional_service_ids = []
        self.professional_original_service_ids = []

    @rx.event
    def cancel_professional_edit(self):
        self._reset_professional_form()
        self.professionals_error = ""
        self.professionals_notice = ""

    @rx.event
    def duplicate_professional(self, professional_id: int):
        """Preenche o formulário como cópia; salvar cria o novo profissional."""
        professional = next(
            (
                item
                for item in self.professional_items
                if item["id"] == professional_id
            ),
            None,
        )
        if professional is None:
            return
        self.editing_professional_id = 0
        self.professional_name = f"{professional['name']} (cópia)"
        self.professional_name_error = ""
        self.professional_service_ids = sorted(
            list(professional["service_ids"])
        )
        self.professional_original_service_ids = []
        self.professionals_notice = (
            "Cópia pronta no formulário acima. Ajuste o nome e salve."
        )
        self.professionals_error = ""

    @rx.event
    def set_professional_name(self, value: str):
        self.professional_name = value

    @rx.event
    def set_professional_service_ids(self, service_ids: list[str]):
        self.professional_service_ids = sorted(set(service_ids))

    @rx.event
    def toggle_professional_service_selection(
        self,
        service_id: str,
        checked: bool,
    ):
        selected = set(self.professional_service_ids)
        if checked:
            selected.add(service_id)
        else:
            selected.discard(service_id)
        self.professional_service_ids = sorted(selected)

    @rx.event
    def submit_professional(self, form_data: dict[str, Any]):
        self.professionals_error = ""
        self.professionals_notice = ""
        self.professional_name = str(
            form_data.get("professional_name", self.professional_name)
        ).strip()
        self.professional_name_error = ""

        if not self.professional_name:
            self.professional_name_error = "Informe o nome do profissional."
            return

        selected_service_ids = sorted(set(self.professional_service_ids))
        if self.editing_professional_id:
            services_changed = (
                selected_service_ids != self.professional_original_service_ids
            )
        else:
            services_changed = True

        if services_changed and not selected_service_ids:
            self.professionals_error = (
                "Selecione pelo menos um serviço ativo da sua empresa."
            )
            return
        if not self.editing_professional_id and not self.professional_service_options:
            self.professionals_error = (
                "Cadastre um serviço ativo antes de criar um profissional."
            )
            return

        try:
            service_ids = [int(service_id) for service_id in selected_service_ids]
        except ValueError:
            self.professionals_error = (
                "A seleção de serviços contém um identificador inválido."
            )
            return

        if self.editing_professional_id:
            payload: dict[str, object] = {"name": self.professional_name}
            if services_changed:
                payload["service_ids"] = service_ids
            method = "PATCH"
            path = (
                "admin/professionals/"
                f"{self.editing_professional_id}"
            )
        else:
            payload = {
                "name": self.professional_name,
                "service_ids": service_ids,
            }
            method = "POST"
            path = "admin/professionals"

        status, data = request_json(
            method,
            api_url("catalogo", path),
            payload,
            token=self._auth_token,
        )
        if status not in (200, 201):
            error = str(data.get("message", ""))
            if error == "professional_name_required":
                self.professional_name_error = (
                    "Informe o nome do profissional."
                )
            elif error in (
                "professional_requires_service",
                "professional_service_invalid",
                "professional_service_duplicate",
            ):
                self.professionals_error = (
                    "Selecione somente serviços ativos da sua empresa."
                )
            else:
                self.professionals_error = _api_error(status, data)
            return

        self._reset_professional_form()
        self.professionals_notice = (
            "Profissional atualizado com sucesso."
            if method == "PATCH"
            else "Profissional cadastrado com sucesso."
        )
        self._refresh_professional_catalog()

    @rx.event
    def toggle_professional_status(self, professional_id: int):
        professional = next(
            (
                item
                for item in self.professional_items
                if item["id"] == professional_id
            ),
            None,
        )
        if professional is None:
            self.professionals_error = (
                "O profissional não está mais disponível na lista."
            )
            return

        status, data = request_json(
            "PATCH",
            api_url(
                "catalogo",
                f"admin/professionals/{professional_id}/status",
            ),
            {"is_active": not professional["is_active"]},
            token=self._auth_token,
        )
        if status != 200:
            self.professionals_error = _api_error(status, data)
            return

        self.professionals_notice = (
            "Profissional reativado."
            if data.get("is_active")
            else "Profissional desativado."
        )
        self._refresh_professional_catalog()

    @rx.event
    def load_public_company(self):
        path = str(self.router.url.path).rstrip("/")
        identifier = unquote(path.rsplit("/", 1)[-1]).strip()
        resuming = (
            identifier == self.booking_identifier
            and self.booking_service_id != 0
            and not self.booking_confirmed
        )
        if not resuming:
            self._reset_booking(identifier)
            self.booking_direct = _direct_booking_requested(
                self.router.url.query_parameters
            )
        self.booking_resume = False
        today = datetime.now(SAO_PAULO).date()
        self.booking_date_min = today.isoformat()
        self.booking_date_max = (
            today + timedelta(days=BOOKING_WINDOW_DAYS)
        ).isoformat()
        self.message = ""
        self.identifier_error = ""
        self.public_company_name = ""
        self.public_company_identifier = ""
        self.public_company_found = False
        self.public_company_message = ""
        self.booking_policy_text = CANCELLATION_POLICY
        self.public_service_items = []
        self.public_services_loading = False
        self.public_services_error = ""
        if (
            not 3 <= len(identifier) <= 40
            or not IDENTIFIER_PATTERN.fullmatch(identifier)
        ):
            self.public_company_message = "Empresa não encontrada"
            return

        query = urlencode({"public_identifier": identifier})
        status, data = request_json(
            "GET",
            f"{api_url('members_accounts', 'company/public')}?{query}",
        )
        if status == 404:
            self.public_company_message = "Empresa não encontrada"
            return
        if status != 200:
            self.public_company_message = (
                "Não foi possível carregar os dados públicos da empresa."
            )
            return

        self.public_company_name = str(data.get("name", ""))
        self.public_company_initial = self.public_company_name[:1].upper()
        self.public_company_identifier = str(data.get("public_identifier", ""))
        self.public_company_description = str(data.get("description") or "")
        self.public_company_location = str(data.get("location") or "")
        self.booking_policy_text = cancellation_policy_text(
            _policy_hours(
                data, "cancel_min_hours", DEFAULT_CANCEL_MIN_HOURS
            ),
            _policy_hours(
                data,
                "late_cancel_fee_cents",
                DEFAULT_LATE_CANCEL_FEE_CENTS,
            ),
        )
        self.public_company_qr = _qr_data_uri(
            f"{PUBLIC_SITE_BASE}/agendar/{self.public_company_identifier}"
        )
        self.public_company_found = bool(
            self.public_company_name and self.public_company_identifier
        )
        if not self.public_company_found:
            self.public_company_message = "Não foi possível carregar os dados públicos."
            return

        self.public_services_loading = True
        return State.load_public_services(identifier)

    @rx.event
    def load_public_services(self, identifier: str):
        query = urlencode({"public_identifier": identifier})
        status, data = request_json_list(
            "GET",
            f"{api_url('catalogo', 'public/services')}?{query}",
        )
        self.public_services_loading = False
        if status != 200:
            self.public_services_error = (
                "Não foi possível carregar os serviços desta empresa."
            )
            return
        if not isinstance(data, list):
            self.public_services_error = (
                "Não foi possível carregar os serviços desta empresa."
            )
            return

        for item in data:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), int)
                or isinstance(item.get("id"), bool)
                or not isinstance(item.get("name"), str)
                or not isinstance(item.get("duration_minutes"), int)
                or isinstance(item.get("duration_minutes"), bool)
                or not isinstance(item.get("price_cents"), int)
                or isinstance(item.get("price_cents"), bool)
            ):
                self.public_service_items = []
                self.public_services_error = (
                    "Não foi possível carregar os serviços desta empresa."
                )
                return
            duration = item["duration_minutes"]
            price_cents = item["price_cents"]
            self.public_service_items.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "duration_display": _duration_label(duration),
                    "price_display": _price_label(price_cents),
                }
            )
        # Profissionais da vitrine: nomes únicos de todos os serviços.
        names: list[str] = []
        for service in self.public_service_items:
            _status, _data = request_json_list(
                "GET",
                api_url(
                    "agenda",
                    f"public/{identifier}/services/"
                    f"{service['id']}/professionals",
                ),
            )
            if _status != 200 or not isinstance(_data, list):
                continue
            for option in _data:
                if isinstance(option, dict) and isinstance(
                    option.get("name"), str
                ):
                    name = option["name"].strip()
                    if name and name not in names:
                        names.append(name)
        self.public_professional_names = names
        if self.booking_service_id:
            return State.resume_booking

    @rx.event
    def start_fresh_booking(self, identifier: str):
        """Open a salon's booking page with no choices carried over."""
        if not IDENTIFIER_PATTERN.fullmatch(identifier):
            return
        self._reset_booking(identifier)
        return rx.redirect(f"/agendar/{identifier}")

    def _reset_booking(self, identifier: str):
        self.booking_identifier = identifier
        self.booking_direct = False
        self.booking_message = ""
        self.booking_confirmed = False
        self.booking_confirmation = {}
        self.booking_submitting = False
        self.deposit_copy_notice = ""
        self.deposit_simulating = False
        self._clear_booking_service()

    def _clear_booking_service(self):
        self.booking_service_id = 0
        self.booking_service_name = ""
        self.booking_service_duration = ""
        self.booking_service_price = ""
        self.booking_professional_options = []
        self.booking_professionals_loading = False
        self.booking_professionals_error = ""
        self.booking_professional_id = ""
        self.booking_days = []
        self.booking_days_loading = False
        self.booking_days_error = ""
        self._clear_booking_date()

    def _clear_booking_date(self):
        self.booking_date = ""
        self.booking_slots = []
        self.booking_slots_loading = False
        self.booking_slots_error = ""
        self._clear_booking_slot()

    def _clear_booking_slot(self):
        self.booking_slot_start = 0
        self.booking_slot_label = ""

    def _load_booking_professionals(self) -> bool:
        self.booking_professionals_loading = False
        self.booking_professionals_error = ""
        self.booking_professional_options = []
        status, data = request_json_list(
            "GET",
            api_url(
                "agenda",
                f"public/{self.booking_identifier}/services/"
                f"{self.booking_service_id}/professionals",
            ),
        )
        if status != 200 or not isinstance(data, list):
            self.booking_professionals_error = (
                "Não foi possível carregar os profissionais deste serviço."
                if status != 404
                else "Este serviço não está mais disponível."
            )
            return False
        options = [{"id": "any", "name": "Sem preferência"}]
        for item in data:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), int)
                or isinstance(item.get("id"), bool)
                or not isinstance(item.get("name"), str)
            ):
                self.booking_professionals_error = (
                    "Não foi possível carregar os profissionais deste serviço."
                )
                return False
            options.append({"id": str(item["id"]), "name": item["name"]})
        if len(options) == 1:
            self.booking_professionals_error = (
                "Nenhum profissional realiza este serviço no momento. "
                "Escolha outro serviço ou entre em contato com a empresa."
            )
            return False
        self.booking_professional_options = options
        return True

    def _load_booking_days(self) -> bool:
        """Mark which days of the booking window have at least one free start."""
        self.booking_days_loading = False
        self.booking_days_error = ""
        self.booking_days = []
        query: dict[str, str] = {"service_id": str(self.booking_service_id)}
        if self.booking_professional_id != "any":
            query["professional_id"] = self.booking_professional_id
        status, data = request_json_list(
            "GET",
            api_url("agenda", f"public/{self.booking_identifier}/available_days")
            + f"?{urlencode(query)}",
        )
        if status != 200 or not isinstance(data, list):
            self.booking_days_error = (
                _api_error(status, data)
                if status == 429
                else "Não foi possível carregar os dias disponíveis."
            )
            return False
        available = {item for item in data if isinstance(item, str)}
        first_day = date.fromisoformat(self.booking_date_min)
        days: list[dict[str, Any]] = []
        for offset in range(BOOKING_WINDOW_DAYS + 1):
            day = first_day + timedelta(days=offset)
            days.append(
                {
                    "date": day.isoformat(),
                    "weekday": WEEKDAY_SHORT[day.isoweekday() - 1],
                    "label": day.strftime("%d/%m"),
                    "available": day.isoformat() in available,
                }
            )
        self.booking_days = days
        return True

    def _booking_day_available(self, value: str) -> bool:
        return any(
            day["date"] == value and day["available"] for day in self.booking_days
        )

    def _load_booking_slots(self):
        self.booking_slots_loading = False
        self.booking_slots_error = ""
        self.booking_slots = []
        query: dict[str, str] = {
            "service_id": str(self.booking_service_id),
            "appointment_date": self.booking_date,
        }
        if self.booking_professional_id != "any":
            query["professional_id"] = self.booking_professional_id
        status, data = request_json_list(
            "GET",
            api_url("agenda", f"public/{self.booking_identifier}/availability")
            + f"?{urlencode(query)}",
        )
        if status != 200 or not isinstance(data, list):
            self.booking_slots_error = (
                _api_error(status, data)
                if status == 429
                else "Não foi possível carregar os horários deste dia."
            )
            return
        starts: dict[int, str] = {}
        for item in data:
            try:
                start = _local_datetime(item.get("starts_at"))
            except (AttributeError, TypeError, ValueError, OverflowError):
                self.booking_slots_error = (
                    "A API retornou um horário em formato inválido."
                )
                return
            starts[int(start.timestamp() * 1000)] = start.strftime("%H:%M")
        self.booking_slots = [
            {"starts_at": value, "label": label}
            for value, label in sorted(starts.items())
        ]

    @rx.event
    def resume_booking(self):
        """Revalidate choices kept across login or signup."""
        service = next(
            (
                item
                for item in self.public_service_items
                if item["id"] == self.booking_service_id
            ),
            None,
        )
        if service is None:
            self._clear_booking_service()
            self.booking_message = "O serviço escolhido não está mais disponível."
            return
        selected_professional = self.booking_professional_id
        selected_slot = self.booking_slot_start
        if not self._load_booking_professionals():
            return
        option_ids = [option["id"] for option in self.booking_professional_options]
        if selected_professional not in option_ids:
            self.booking_professional_id = ""
            self._clear_booking_date()
            if selected_professional:
                self.booking_message = (
                    "O profissional escolhido não está mais disponível."
                )
            return
        if not self._load_booking_days():
            return
        if not self.booking_date:
            return
        if not self._booking_day_available(self.booking_date):
            self._clear_booking_date()
            self.booking_message = (
                "O dia escolhido não tem mais horários livres. Escolha outro."
            )
            return
        self._load_booking_slots()
        if selected_slot and not any(
            slot["starts_at"] == selected_slot for slot in self.booking_slots
        ):
            self._clear_booking_slot()
            self.booking_message = (
                "O horário escolhido não está mais disponível. Escolha outro."
            )

    @rx.event
    def select_booking_service(self, service_id: int):
        service = next(
            (item for item in self.public_service_items if item["id"] == service_id),
            None,
        )
        if service is None:
            return
        self.booking_message = ""
        self.booking_confirmed = False
        self.booking_confirmation = {}
        self._clear_booking_service()
        self.booking_service_id = service_id
        self.booking_service_name = service["name"]
        self.booking_service_duration = service["duration_display"]
        self.booking_service_price = service["price_display"]
        self.booking_professionals_loading = True
        yield
        self._load_booking_professionals()

    @rx.event
    def select_booking_professional(self, professional_id: str):
        if professional_id not in [
            option["id"] for option in self.booking_professional_options
        ]:
            return
        self.booking_message = ""
        self.booking_professional_id = professional_id
        self._clear_booking_slot()
        self.booking_days_loading = True
        yield
        if not self._load_booking_days():
            self._clear_booking_date()
            return
        if not self._booking_day_available(self.booking_date):
            self._clear_booking_date()
            return
        self._load_booking_slots()

    @rx.event
    def set_booking_date(self, value: str):
        self.booking_message = ""
        self._clear_booking_date()
        try:
            selected = date.fromisoformat(value)
        except ValueError:
            return
        if not (
            date.fromisoformat(self.booking_date_min)
            <= selected
            <= date.fromisoformat(self.booking_date_max)
        ):
            self.booking_slots_error = (
                "Escolha um dia entre hoje e os próximos 30 dias."
            )
            return
        if not self._booking_day_available(selected.isoformat()):
            self.booking_slots_error = "Este dia não tem horários livres."
            return
        self.booking_date = selected.isoformat()
        self.booking_slots_loading = True
        yield
        self._load_booking_slots()

    @rx.event
    def select_booking_slot(self, starts_at: int, label: str):
        self.booking_message = ""
        self.booking_slot_start = starts_at
        self.booking_slot_label = label

    @rx.event
    def start_booking_auth(self, target: str):
        """Send the client to login or signup and come back to this flow."""
        if target not in ("login", "cadastro") or not self.booking_slot_start:
            return
        self.booking_resume = True
        return rx.redirect(f"/clientes/{target}?retomar=agendamento")

    @rx.event
    def confirm_booking(self):
        if (
            not self.booking_service_id
            or not self.booking_professional_id
            or not self.booking_slot_start
        ):
            self.booking_message = "Escolha serviço, profissional, dia e horário."
            return
        if not self._auth_token or self.user_role != "client":
            self.booking_message = "Entre ou crie sua conta de cliente para confirmar."
            return
        self.booking_submitting = True
        self.booking_message = ""
        yield
        payload: dict[str, object] = {
            "identifier": self.booking_identifier,
            "service_id": self.booking_service_id,
            "professional_id": (
                None
                if self.booking_professional_id == "any"
                else int(self.booking_professional_id)
            ),
            "starts_at": self.booking_slot_start,
            "whatsapp_reminder_opt_in": self.booking_reminder_opt_in,
        }
        status, data = request_json(
            "POST",
            api_url("agenda", "client/appointments"),
            payload,
            token=self._auth_token,
        )
        self.booking_submitting = False
        if status in (401, 403):
            self._auth_token = ""
            self.user_role = ""
            self.user_name = ""
            self.booking_message = (
                "Sua sessão de cliente não é válida. Entre novamente para confirmar."
            )
            return
        if status not in (200, 201):
            self.booking_message = (
                _api_error(status, data)
                if status in (0, 429)
                else "A reserva não foi concluída: o horário pode ter ficado "
                "indisponível. Escolha outro horário."
            )
            self._clear_booking_slot()
            if status != 0:
                self._load_booking_slots()
            return
        try:
            start = _local_datetime(data.get("starts_at"))
            duration = int(data["service_duration_minutes"])
            price = int(data["service_price_cents"])
        except (KeyError, TypeError, ValueError, OverflowError):
            self.booking_message = (
                "A reserva foi registrada, mas não foi possível exibir o resumo. "
                "Confira em Meus agendamentos."
            )
            return
        professional_name = next(
            (
                option["name"]
                for option in self.booking_professional_options
                if option["id"] == str(data.get("professional_id"))
            ),
            "",
        )
        # Sinal de reserva via Pix: usa os campos devolvidos pela API; se
        # a API ainda não os devolver, usa o sinal simulado de demonstração
        # (30% do preço, prazo de 2h), claramente marcado como simulação.
        deposit = _parse_deposit(data)
        deposit_from_api = bool(deposit)
        if not deposit:
            deposit = _simulated_deposit(price)
        appointment_id = data.get("id")
        self.booking_confirmation = {
            "appointment_id": (
                str(appointment_id)
                if isinstance(appointment_id, int) and not isinstance(appointment_id, bool)
                else ""
            ),
            "company_name": str(data.get("company_name") or self.public_company_name),
            "service_name": str(data.get("service_name", "")),
            "professional_name": professional_name,
            "start_label": start.strftime("%d/%m/%Y às %H:%M"),
            "duration_display": _duration_label(duration),
            "price_display": _price_label(price),
            "appointment_status": (
                "aguardando_sinal"
                if deposit["status"] == "pendente"
                else str(data.get("status", "agendado"))
            ),
            "deposit_amount_display": deposit["amount_display"],
            "deposit_status": deposit["status"],
            "deposit_status_label": deposit["status_label"],
            "deposit_due_label": deposit["due_label"],
            "deposit_copy_paste": deposit["copy_paste"],
            "deposit_simulated": deposit["simulated"],
            "deposit_from_api": "true" if deposit_from_api else "false",
            "reminder_opt_in": "true" if self.booking_reminder_opt_in else "false",
        }
        self.booking_confirmed = True

    @rx.event
    def copy_deposit_code(self):
        """Copy the Pix copy-paste code of the confirmed booking."""
        code = self.booking_confirmation.get("deposit_copy_paste", "")
        self.deposit_copy_notice = ""
        if not code:
            self.deposit_copy_notice = (
                "O código Pix não está disponível para este agendamento."
            )
            return
        return rx.call_script(
            "navigator.clipboard.writeText("
            f"{json.dumps(code)}"
            ").then(() => true).catch(() => false)",
            callback=State.handle_deposit_copy_result,
        )

    @rx.event
    def handle_deposit_copy_result(self, copied: bool):
        self.deposit_copy_notice = (
            "Código Pix copiado."
            if copied
            else "Não foi possível copiar. Selecione e copie o código exibido."
        )

    @rx.event
    def copy_appointment_deposit_code(self, appointment_id: int):
        """Copy the Pix copy-paste code of an appointment from the list."""
        appointment = next(
            (
                item
                for item in self.client_upcoming + self.client_past
                if item["id"] == appointment_id
            ),
            None,
        )
        code = (appointment or {}).get("deposit_copy_paste", "")
        self.deposit_copy_notice = ""
        if not code:
            self.deposit_copy_notice = (
                "O código Pix não está disponível para este agendamento."
            )
            return
        return rx.call_script(
            "navigator.clipboard.writeText("
            f"{json.dumps(code)}"
            ").then(() => true).catch(() => false)",
            callback=State.handle_deposit_copy_result,
        )

    @rx.event
    def simulate_deposit_payment(self):
        """Simulate the Pix deposit payment (demo mode only).

        With the new backend and a simulated provider, confirms through
        the Xano simulation endpoint. With the old backend (local demo
        deposit), updates only the local state. Never used with a real
        Pix provider.
        """
        if self.booking_confirmation.get("deposit_simulated") != "true":
            return
        if self.booking_confirmation.get("deposit_status") != "pendente":
            return
        self.deposit_simulating = True
        self.deposit_copy_notice = ""
        yield
        if self.booking_confirmation.get("deposit_from_api") == "true":
            appointment_id = self.booking_confirmation.get("appointment_id", "")
            status, _data = request_json(
                "POST",
                api_url(
                    "agenda",
                    f"client/appointments/{appointment_id}/deposit/simulate",
                ),
                token=self._auth_token,
            )
            self.deposit_simulating = False
            if status != 200:
                self.deposit_copy_notice = (
                    "A simulação não foi confirmada pela API. O sinal "
                    "continua pendente — confira em Meus agendamentos."
                )
                return
        else:
            self.deposit_simulating = False
        self.booking_confirmation = {
            **self.booking_confirmation,
            "appointment_status": "agendado",
            "deposit_status": "pago",
            "deposit_status_label": DEPOSIT_STATUS_LABELS["pago"],
        }
        self.deposit_copy_notice = (
            "Sinal confirmado (simulação). Seu horário está garantido."
        )

    @rx.event
    def new_booking(self):
        self._reset_booking(self.booking_identifier)

    @rx.event
    def load_client_appointments(self):
        self.client_appointments_loading = True
        self.client_appointments_error = ""
        self.cancel_dialog_open = False
        if not self._auth_token or not self._load_identity("client"):
            self.client_upcoming = []
            self.client_past = []
            self.client_appointments_loading = False
            return rx.redirect("/clientes/login")
        yield
        self._refresh_client_appointments()

    @rx.event
    def set_services_search(self, value: str):
        self.services_search = value

    @rx.event
    def set_services_sort(self, value: str):
        self.services_sort = value if value in ("name", "recent") else "name"

    @rx.event
    def set_professionals_search(self, value: str):
        self.professionals_search = value

    @rx.event
    def set_professionals_sort(self, value: str):
        self.professionals_sort = (
            value if value in ("name", "recent") else "name"
        )

    @rx.event
    def set_salons_search(self, value: str):
        self.salons_search = value

    @rx.event
    def set_salons_service(self, value: str):
        self.salons_service = value

    @rx.event
    def load_salons(self):
        """Load the public list of salons that accept bookings."""
        self.salons = []
        self.salons_error = ""
        self.salons_loading = True
        yield

        filters = {
            key: value
            for key, value in {
                "search": self.salons_search.strip(),
                "service": self.salons_service.strip(),
            }.items()
            if value
        }
        endpoint = api_url("members_accounts", "public/accounts")
        query = urlencode(filters)
        if query:
            endpoint = f"{endpoint}?{query}"

        status, data = request_json_list(
            "GET", endpoint
        )
        if status != 200 or not isinstance(data, list):
            self.salons_error = (
                _api_error(status, data)
                if status == 429
                else "Não foi possível carregar os salões. Recarregue a página "
                "para tentar novamente."
            )
            self.salons_loading = False
            return

        salons = _parse_public_salons(data)
        if salons is None:
            self.salons_error = (
                "A lista de salões veio em formato inválido. Recarregue a "
                "página para tentar novamente."
            )
            self.salons_loading = False
            return
        self.salons = salons
        self.salons_loading = False

    def _refresh_client_appointments(self):
        self.client_appointments_loading = False
        status, data = request_json_list(
            "GET",
            api_url("agenda", "client/appointments"),
            token=self._auth_token,
        )
        if status in (401, 403):
            self._auth_token = ""
            self.user_role = ""
            self.client_appointments_error = "Sua sessão expirou. Entre novamente."
            return
        if status != 200 or not isinstance(data, list):
            self.client_appointments_error = (
                "Não foi possível carregar seus agendamentos."
            )
            return
        now = datetime.now(SAO_PAULO)
        upcoming: list[dict[str, Any]] = []
        past: list[dict[str, Any]] = []
        for item in data:
            try:
                if not isinstance(item, dict) or isinstance(item.get("id"), bool):
                    raise ValueError
                start = _local_datetime(item.get("starts_at"))
                deposit = _parse_deposit(item)
                appointment = {
                    "id": int(item["id"]),
                    "company_name": str(item["company_name"]),
                    "public_identifier": str(item.get("public_identifier") or ""),
                    "professional_id": int(item.get("professional_id") or 0),
                    "service_id": int(item.get("service_id") or 0),
                    "professional_name": str(item["professional_name"]),
                    "service_name": str(item["service_name"]),
                    "duration_display": _duration_label(
                        int(item["service_duration_minutes"])
                    ),
                    "price_display": _price_label(int(item["service_price_cents"])),
                    "start_label": start.strftime("%d/%m/%Y às %H:%M"),
                    "starts_at": int(start.timestamp() * 1000),
                    "status": str(item["status"]),
                    "is_late_cancellation": bool(item.get("is_late_cancellation")),
                    "deposit_status": deposit.get("status", ""),
                    "deposit_status_label": deposit.get("status_label", ""),
                    "deposit_amount_display": deposit.get("amount_display", ""),
                    "deposit_due_label": deposit.get("due_label", ""),
                    "deposit_copy_paste": deposit.get("copy_paste", ""),
                    "deposit_simulated": deposit.get("simulated", "false"),
                }
            except (KeyError, TypeError, ValueError, OverflowError):
                self.client_appointments_error = (
                    "A API retornou um agendamento em formato inválido."
                )
                return
            # Regras da empresa DESTE agendamento (padrões quando o
            # backend não devolve os campos).
            reschedule_hours = _policy_hours(
                item, "reschedule_min_hours", DEFAULT_RESCHEDULE_MIN_HOURS
            )
            cancel_hours = _policy_hours(
                item, "cancel_min_hours", DEFAULT_CANCEL_MIN_HOURS
            )
            late_fee_cents = _policy_hours(
                item,
                "late_cancel_fee_cents",
                DEFAULT_LATE_CANCEL_FEE_CENTS,
            )
            appointment["reschedule_min_hours"] = reschedule_hours
            appointment["cancel_min_hours"] = cancel_hours
            appointment["late_cancel_fee_cents"] = late_fee_cents
            appointment["late_cancel_text"] = (
                "Cancelamento tardio: taxa informativa de "
                f"{_price_label(late_fee_cents)}."
                if late_fee_cents > 0
                else "Cancelamento tardio registrado (sem taxa)."
            )
            appointment["reschedule_hint_text"] = (
                "Para remarcar com menos de "
                f"{_hours_phrase(reschedule_hours)} de antecedência, "
                "fale com o salão."
                if reschedule_hours > 0
                else ""
            )
            appointment["status_label"] = APPOINTMENT_STATUS_LABELS.get(
                appointment["status"], "Agendado"
            )
            appointment["can_cancel"] = (
                appointment["status"] in ("agendado", "aguardando_sinal")
                and start > now
            )
            # Remarcar: prazo mínimo definido pela empresa do
            # agendamento (padrão 8h).
            appointment["can_reschedule"] = (
                appointment["status"] in ("agendado", "aguardando_sinal")
                and (start - now).total_seconds() >= reschedule_hours * 3600
            )
            (upcoming if start > now else past).append(appointment)
        upcoming.sort(key=lambda appointment: appointment["starts_at"])
        past.sort(key=lambda appointment: appointment["starts_at"], reverse=True)
        self.client_upcoming = upcoming
        self.client_past = past

    @rx.event
    def open_cancel_dialog(self, appointment_id: int):
        appointment = next(
            (
                item
                for item in self.client_upcoming
                if item["id"] == appointment_id and item["can_cancel"]
            ),
            None,
        )
        if appointment is None:
            return
        seconds_left = (
            appointment["starts_at"] / 1000 - datetime.now(SAO_PAULO).timestamp()
        )
        cancel_hours = int(appointment["cancel_min_hours"])
        late_fee_cents = int(appointment["late_cancel_fee_cents"])
        self.client_notice = ""
        self.cancel_error = ""
        self.cancel_target_id = appointment_id
        self.cancel_target_label = (
            f"{appointment['service_name']} em {appointment['start_label']}"
        )
        self.cancel_target_min_hours = cancel_hours
        self.cancel_target_late = seconds_left < cancel_hours * 3600
        hours = _hours_phrase(cancel_hours)
        self.cancel_target_late_text = (
            f"Faltam menos de {hours} para o início. O cancelamento "
            "será marcado como tardio"
            + (
                f", com taxa apenas informativa de "
                f"{_price_label(late_fee_cents)}"
                if late_fee_cents > 0
                else ""
            )
            + ". Nenhum pagamento é processado."
        )
        self.cancel_target_free_text = (
            f"O cancelamento é gratuito porque faltam {hours} ou "
            "mais para o início."
            if cancel_hours > 0
            else "O cancelamento é gratuito: esta empresa não exige "
            "antecedência mínima."
        )
        self.cancel_dialog_open = True

    @rx.event
    def set_cancel_dialog_open(self, is_open: bool):
        if self.cancel_submitting:
            return
        self.cancel_dialog_open = is_open
        if not is_open:
            self.cancel_target_id = 0
            self.cancel_error = ""

    @rx.event
    def confirm_cancel(self):
        if not self.cancel_target_id:
            return
        self.cancel_submitting = True
        self.cancel_error = ""
        yield
        status, data = request_json(
            "PATCH",
            api_url(
                "agenda",
                f"client/appointments/{self.cancel_target_id}/cancel",
            ),
            {"confirm_late_cancellation": self.cancel_target_late},
            token=self._auth_token,
        )
        self.cancel_submitting = False
        message = str(data.get("message", ""))
        if status == 200:
            self.cancel_dialog_open = False
            self.cancel_target_id = 0
            self.client_notice = (
                "Agendamento cancelado. O cancelamento foi registrado como tardio."
                if data.get("is_late_cancellation")
                else "Agendamento cancelado sem taxa."
            )
            self._refresh_client_appointments()
            return
        if "late_cancellation_confirmation_required" in message:
            self.cancel_target_late = True
            self.cancel_error = (
                "Agora faltam menos de "
                f"{_hours_phrase(self.cancel_target_min_hours)} para o "
                "início. Confirme novamente ciente da taxa informativa."
            )
            return
        if "appointment_cannot_be_cancelled" in message or status == 404:
            self.cancel_dialog_open = False
            self.cancel_target_id = 0
            self.client_notice = "Este agendamento não pode mais ser cancelado."
            self._refresh_client_appointments()
            return
        self.cancel_error = _api_error(status, data)

    @rx.event
    def open_reschedule_dialog(self, appointment_id: int):
        """Abre a remarcação com o mesmo serviço e profissional."""
        appointment = next(
            (
                item
                for item in self.client_upcoming
                if item["id"] == appointment_id and item["can_reschedule"]
            ),
            None,
        )
        if appointment is None:
            return
        self.client_notice = ""
        self.reschedule_error = ""
        self.reschedule_target_id = appointment_id
        self.reschedule_target_label = (
            f"{appointment['service_name']} em {appointment['start_label']}"
        )
        self.reschedule_target_min_hours = int(
            appointment["reschedule_min_hours"]
        )
        self.reschedule_target_policy = reschedule_policy_text(
            self.reschedule_target_min_hours
        )
        today = datetime.now(SAO_PAULO).date()
        self.booking_identifier = str(
            appointment["public_identifier"]
        )
        self.booking_service_id = int(appointment["service_id"])
        self.booking_service_name = str(appointment["service_name"])
        self.booking_service_duration = str(
            appointment["duration_display"]
        )
        self.booking_service_price = str(appointment["price_display"])
        self.booking_professional_id = str(
            appointment["professional_id"]
        )
        self.booking_professional_options = [
            {
                "id": str(appointment["professional_id"]),
                "name": str(appointment["professional_name"]),
            }
        ]
        self.booking_date_min = today.isoformat()
        self.booking_date_max = (
            today + timedelta(days=BOOKING_WINDOW_DAYS)
        ).isoformat()
        self.booking_date = ""
        self.booking_slot_start = 0
        self.booking_slot_label = ""
        self.booking_days = []
        self.booking_slots = []
        self.booking_days_error = ""
        self.booking_slots_error = ""
        self._load_booking_days()
        self.reschedule_dialog_open = True

    @rx.event
    def set_reschedule_dialog_open(self, is_open: bool):
        if self.reschedule_submitting:
            return
        self.reschedule_dialog_open = is_open
        if not is_open:
            self.reschedule_target_id = 0
            self.reschedule_error = ""

    @rx.event
    def confirm_reschedule(self):
        if not self.reschedule_target_id or not self.booking_slot_start:
            self.reschedule_error = "Escolha um dia e um horário."
            return
        self.reschedule_submitting = True
        self.reschedule_error = ""
        yield
        status, data = request_json(
            "PATCH",
            api_url(
                "agenda",
                f"client/appointments/{self.reschedule_target_id}/reschedule",
            ),
            {"starts_at": self.booking_slot_start},
            token=self._auth_token,
        )
        self.reschedule_submitting = False
        message = (
            str(data.get("message", ""))
            if isinstance(data, dict)
            else ""
        )
        if status == 200:
            try:
                new_start = _local_datetime(data.get("starts_at"))
                new_label = new_start.strftime("%d/%m/%Y às %H:%M")
            except (TypeError, ValueError, OverflowError):
                new_label = self.booking_slot_label
            self.reschedule_dialog_open = False
            self.reschedule_target_id = 0
            self.client_notice = (
                f"Agendamento remarcado para {new_label}. "
                "O sinal já combinado não mudou."
            )
            self._refresh_client_appointments()
            return
        if "reschedule_too_late" in message:
            self.reschedule_error = (
                "Agora faltam menos de "
                f"{_hours_phrase(self.reschedule_target_min_hours)} "
                "para o início original. Fale com o salão para remarcar."
            )
            return
        if "slot_unavailable" in message:
            self.reschedule_error = (
                "Este horário ficou indisponível. Escolha outro."
            )
            self._clear_booking_slot()
            self._load_booking_slots()
            return
        if "outside_working_hours" in message:
            self.reschedule_error = (
                "Este horário está fora do atendimento do profissional."
            )
            return
        if status == 404 or "appointment_not_found" in message:
            self.reschedule_dialog_open = False
            self.reschedule_target_id = 0
            self.client_notice = (
                "Este agendamento não pode mais ser remarcado."
            )
            self._refresh_client_appointments()
            return
        self.reschedule_error = _api_error(status, data)


def index() -> rx.Component:
    return rx.box(
        rx.vstack(
            _brand(),
            rx.text(
                "Agende seu horário em poucos toques.",
                color=COLORS["muted"],
                size="4",
                text_align="center",
            ),
            rx.flex(
                _entry_card(
                    "Sou cliente",
                    "Acesse sua conta global ou crie uma nova.",
                    "/clientes/login",
                    "/clientes/cadastro",
                ),
                _entry_card(
                    "Tenho um salão",
                    "Entre na sua empresa ou cadastre uma nova.",
                    "/admin/login",
                    "/admin/cadastro",
                ),
                direction={"initial": "column", "md": "row"},
                align="stretch",
                spacing="4",
                width="100%",
            ),
            rx.link(
                rx.button(
                    "Encontrar salões",
                    width="100%",
                    height="48px",
                    background_color=COLORS["accent"],
                    color=COLORS["surface"],
                ),
                href="/saloes",
                width={"initial": "100%", "sm": "auto"},
            ),
            _legal_footer(),
            align="center",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["home"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def _entry_card(
    title: str,
    description: str,
    login_route: str,
    signup_route: str,
) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.heading(title, size="5", color=COLORS["text"]),
            rx.text(description, color=COLORS["muted"], line_height="1.6"),
            rx.link(
                rx.button(
                    "Entrar",
                    width="100%",
                    height="48px",
                    background_color=COLORS["accent"],
                    color=COLORS["surface"],
                    _hover={"background_color": COLORS["accent_hover"]},
                ),
                href=login_route,
                width="100%",
            ),
            rx.link("Criar conta", href=signup_route, color=COLORS["accent_text"]),
            align="stretch",
            spacing="4",
            width="100%",
        ),
        flex="1",
        padding=CARD_DEFAULT_PADDING,
        border=f"1px solid {COLORS['border']}",
        border_radius="12px",
        background_color=COLORS["surface"],
        box_shadow=SHADOWS["soft"],
    )


def client_signup_page() -> rx.Component:
    return _form_page(
        "Criar conta de cliente",
        "Sua conta é global e não fica vinculada a uma empresa.",
        "Criar conta",
        [
            _field("Nome", "name", placeholder="Seu nome"),
            _field("E-mail", "email", input_type="email", placeholder="voce@exemplo.com"),
            _field("Telefone", "phone", input_type="tel", placeholder="(00) 00000-0000"),
            _field(
                "Senha",
                "password",
                input_type="password",
                placeholder="Mínimo de 8 caracteres",
                min_length=8,
            ),
            _consent_field(),
            _reminder_opt_in_field(
                State.signup_reminder_opt_in,
                State.set_signup_reminder_opt_in,
            ),
        ],
        State.client_signup,
        rx.link(
            "Já tem conta? Entrar",
            href=rx.cond(
                State.booking_resume,
                "/clientes/login?retomar=agendamento",
                "/clientes/login",
            ),
            color=COLORS["accent_text"],
        ),
    )


def client_login_page() -> rx.Component:
    return _form_page(
        "Entrar como cliente",
        "Use a mesma conta em todas as empresas da plataforma.",
        "Entrar",
        [
            _field("E-mail", "email", input_type="email", placeholder="voce@exemplo.com"),
            _field(
                "Senha",
                "password",
                input_type="password",
                placeholder="Sua senha",
            ),
        ],
        State.client_login,
        rx.link(
            "Ainda não tem conta? Cadastre-se",
            href=rx.cond(
                State.booking_resume,
                "/clientes/cadastro?retomar=agendamento",
                "/clientes/cadastro",
            ),
            color=COLORS["accent_text"],
        ),
    )


def admin_signup_page() -> rx.Component:
    return _form_page(
        "Cadastrar empresa",
        "Crie sua conta administradora junto com a empresa.",
        "Criar empresa e conta",
        [
            _field("Seu nome", "name", placeholder="Nome da administradora"),
            _field("E-mail", "email", input_type="email", placeholder="voce@exemplo.com"),
            _field(
                "Senha",
                "password",
                input_type="password",
                placeholder="Mínimo de 8 caracteres",
                min_length=8,
            ),
            _field("Telefone (opcional)", "phone", input_type="tel", required=False),
            _field("Nome da empresa", "company_name", placeholder="Nome do salão"),
            _identifier_field(),
            _field(
                "Descrição (opcional)",
                "description",
                required=False,
                placeholder="Conte um pouco sobre a empresa",
            ),
            _field("Localização (opcional)", "location", required=False),
            _consent_field(),
        ],
        State.admin_signup,
        rx.link(
            "Já tem conta administradora? Entrar",
            href="/admin/login",
            color=COLORS["accent_text"],
        ),
    )


def admin_login_page() -> rx.Component:
    return _form_page(
        "Entrar como administradora",
        "Acesse a conta vinculada à sua empresa.",
        "Entrar",
        [
            _field("E-mail", "email", input_type="email", placeholder="voce@exemplo.com"),
            _field(
                "Senha",
                "password",
                input_type="password",
                placeholder="Sua senha",
            ),
        ],
        State.admin_login,
        rx.link(
            "Ainda não tem empresa? Cadastre-se",
            href="/admin/cadastro",
            color=COLORS["accent_text"],
        ),
    )


def _panel(*children: rx.Component, **props: object) -> rx.Component:
    """White bordered panel used by the client and booking pages."""
    return rx.box(
        rx.vstack(*children, align="stretch", spacing="3", width="100%"),
        style=PANEL_STYLE,
        **props,
    )


def _empty_box(text: str) -> rx.Component:
    return empty_state(text)


def _policy_callout(
    text: str | rx.Var[str] = CANCELLATION_POLICY,
) -> rx.Component:
    return rx.callout(
        text,
        icon="info",
        style=CALLOUT_STYLES["info"],
        width="100%",
    )


def _appointment_status_badge(
    appointment: rx.Var[dict[str, Any]],
) -> rx.Component:
    """Status badge: green when confirmed, gray while awaiting the deposit."""
    return rx.cond(
        appointment["status"] == "aguardando_sinal",
        status_badge(
            appointment["status_label"], False, neutral_when_inactive=True
        ),
        status_badge(
            appointment["status_label"],
            appointment["status"] == "agendado",
        ),
    )


def _client_appointment_card(appointment: rx.Var[dict[str, Any]]) -> rx.Component:
    return _panel(
        rx.flex(
            rx.vstack(
                rx.heading(
                    appointment["service_name"],
                    size="4",
                    color=COLORS["text"],
                    overflow_wrap="anywhere",
                ),
                rx.text(
                    appointment["start_label"],
                    color=COLORS["text"],
                    weight="bold",
                ),
                align="start",
                spacing="2",
                flex="1",
                min_width="0",
            ),
            _appointment_status_badge(appointment),
            direction={"initial": "column", "sm": "row"},
            align={"initial": "start", "sm": "center"},
            justify="between",
            spacing="3",
            width="100%",
        ),
        rx.text(
            f"{appointment['company_name']} · {appointment['professional_name']}",
            color=COLORS["muted"],
            overflow_wrap="anywhere",
        ),
        rx.text(
            f"{appointment['duration_display']} · {appointment['price_display']}",
            color=COLORS["muted"],
        ),
        rx.cond(
            appointment["deposit_status"] != "",
            rx.vstack(
                rx.text(
                    f"Sinal: {appointment['deposit_status_label']} · "
                    f"{appointment['deposit_amount_display']}",
                    color=COLORS["muted"],
                ),
                rx.cond(
                    appointment["deposit_due_label"] != "",
                    rx.text(
                        f"Pagar até {appointment['deposit_due_label']}.",
                        color=COLORS["muted"],
                        size="2",
                    ),
                    rx.fragment(),
                ),
                rx.cond(
                    appointment["deposit_status"] == "pendente",
                    rx.cond(
                        appointment["deposit_copy_paste"] != "",
                        rx.button(
                            "Copiar código Pix",
                            on_click=State.copy_appointment_deposit_code(
                                appointment["id"]
                            ),
                            style=BUTTON_STYLES["secondary"],
                            width={"initial": "100%", "sm": "auto"},
                            height="40px",
                        ),
                        rx.fragment(),
                    ),
                    rx.fragment(),
                ),
                align="stretch",
                spacing="2",
                width="100%",
            ),
            rx.fragment(),
        ),
        rx.cond(
            appointment["is_late_cancellation"],
            rx.callout(
                appointment["late_cancel_text"],
                icon="info",
                style=CALLOUT_STYLES["warning"],
                width="100%",
            ),
            rx.fragment(),
        ),
        rx.cond(
            appointment["can_reschedule"],
            rx.flex(
                rx.button(
                    "Remarcar",
                    on_click=State.open_reschedule_dialog(
                        appointment["id"]
                    ),
                    style=BUTTON_STYLES["secondary"],
                    width={"initial": "100%", "sm": "auto"},
                    height="48px",
                ),
                rx.fragment(),
                direction={"initial": "column", "sm": "row"},
                spacing="3",
                width="100%",
            ),
            rx.cond(
                appointment["can_cancel"],
                rx.text(
                    appointment["reschedule_hint_text"],
                    color=COLORS["muted"],
                    size="2",
                ),
                rx.fragment(),
            ),
        ),
        rx.flex(
            rx.cond(
                appointment["public_identifier"] != "",
                rx.button(
                    "Agendar de novo",
                    on_click=State.start_fresh_booking(
                        appointment["public_identifier"]
                    ),
                    style=BUTTON_STYLES["secondary"],
                    width={"initial": "100%", "sm": "auto"},
                    height="48px",
                    aria_label=f"Agendar de novo em {appointment['company_name']}",
                ),
                rx.fragment(),
            ),
            rx.cond(
                appointment["can_cancel"],
                rx.button(
                    "Cancelar agendamento",
                    on_click=State.open_cancel_dialog(appointment["id"]),
                    style=BUTTON_STYLES["danger_outline"],
                    width={"initial": "100%", "sm": "auto"},
                    height="48px",
                ),
                rx.fragment(),
            ),
            direction={"initial": "column", "sm": "row"},
            spacing="3",
            width="100%",
        ),
    )


def _client_appointment_list(
    title: str,
    items: rx.Var[list[dict[str, Any]]],
    empty_text: str,
) -> rx.Component:
    return rx.vstack(
        rx.heading(title, size="5", color=COLORS["text"]),
        rx.cond(
            items.length() == 0,
            _empty_box(empty_text),
            rx.vstack(
                rx.foreach(items, _client_appointment_card),
                align="stretch",
                spacing="3",
                width="100%",
            ),
        ),
        align="stretch",
        spacing="3",
        width="100%",
    )


def _cancel_dialog() -> rx.Component:
    return rx.alert_dialog.root(
        rx.alert_dialog.content(
            rx.alert_dialog.title(
                rx.cond(
                    State.cancel_target_late,
                    "Cancelamento tardio",
                    "Cancelar agendamento",
                )
            ),
            rx.alert_dialog.description(
                rx.text(State.cancel_target_label, weight="medium"),
            ),
            rx.vstack(
                rx.cond(
                    State.cancel_target_late,
                    rx.callout(
                        State.cancel_target_late_text,
                        icon="triangle_alert",
                        style=CALLOUT_STYLES["warning"],
                        width="100%",
                    ),
                    rx.text(
                        State.cancel_target_free_text,
                        color=COLORS["muted"],
                    ),
                ),
                error_callout(State.cancel_error),
                align="stretch",
                spacing="3",
                margin_top="12px",
            ),
            rx.flex(
                rx.alert_dialog.cancel(
                    rx.button(
                        "Manter agendamento",
                        style=BUTTON_STYLES["soft"],
                        disabled=State.cancel_submitting,
                    ),
                ),
                rx.button(
                    rx.cond(
                        State.cancel_target_late,
                        "Confirmar cancelamento tardio",
                        "Confirmar cancelamento",
                    ),
                    on_click=State.confirm_cancel,
                    loading=State.cancel_submitting,
                    style=BUTTON_STYLES["danger"],
                ),
                direction={"initial": "column-reverse", "sm": "row"},
                justify="end",
                spacing="3",
                margin_top="16px",
            ),
            width="calc(100% - 40px)",
            max_width="448px",
        ),
        open=State.cancel_dialog_open,
        on_open_change=State.set_cancel_dialog_open,
    )


def _reschedule_dialog() -> rx.Component:
    """Diálogo de remarcação: dia e horário, com a política da empresa."""
    return rx.alert_dialog.root(
        rx.alert_dialog.content(
            rx.alert_dialog.title("Remarcar agendamento"),
            rx.alert_dialog.description(
                rx.text(State.reschedule_target_label, weight="medium"),
            ),
            rx.vstack(
                rx.callout(
                    State.reschedule_target_policy,
                    icon="info",
                    style=CALLOUT_STYLES["info"],
                    width="100%",
                ),
                _booking_day_step(),
                error_callout(State.reschedule_error),
                align="stretch",
                spacing="3",
                margin_top="12px",
            ),
            rx.flex(
                rx.alert_dialog.cancel(
                    rx.button(
                        "Manter como está",
                        style=BUTTON_STYLES["soft"],
                        disabled=State.reschedule_submitting,
                    ),
                ),
                rx.button(
                    "Confirmar remarcação",
                    on_click=State.confirm_reschedule,
                    loading=State.reschedule_submitting,
                    disabled=State.booking_slot_start == 0,
                    style=BUTTON_STYLES["primary"],
                ),
                direction={"initial": "column-reverse", "sm": "row"},
                justify="end",
                spacing="3",
                margin_top="16px",
            ),
            width="calc(100% - 40px)",
            max_width="560px",
        ),
        open=State.reschedule_dialog_open,
        on_open_change=State.set_reschedule_dialog_open,
    )


def client_appointments_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.flex(
                rx.link(_brand(), href="/", underline="none"),
                rx.button(
                    "Sair",
                    on_click=State.logout,
                    style=BUTTON_STYLES["ghost"],
                ),
                justify="between",
                align="center",
                width="100%",
            ),
            _panel(
                rx.heading(
                    "Meus agendamentos",
                    size={"initial": "6", "sm": "7"},
                    color=COLORS["text"],
                ),
                rx.cond(
                    State.user_name != "",
                    rx.text(f"Olá, {State.user_name}.", color=COLORS["muted"]),
                    rx.fragment(),
                ),
                rx.link(
                    rx.button(
                        "Novo agendamento",
                        width="100%",
                        height="48px",
                        background_color=COLORS["accent"],
                        color=COLORS["surface"],
                    ),
                    href="/saloes",
                    width={"initial": "100%", "sm": "auto"},
                ),
                rx.link(
                    "Encontrar salões",
                    href="/saloes",
                    color=COLORS["accent_text"],
                ),
                rx.link(
                    "Excluir minha conta e meus dados",
                    href="/excluir-conta",
                    color=COLORS["accent_text"],
                ),
                _policy_callout(CLIENT_POLICY_NOTE),
            ),
            rx.cond(
                State.client_notice != "",
                rx.callout(
                    State.client_notice,
                    icon="info",
                    style=CALLOUT_STYLES["success"],
                    width="100%",
                ),
                rx.fragment(),
            ),
            rx.cond(
                State.deposit_copy_notice != "",
                rx.callout(
                    State.deposit_copy_notice,
                    icon="info",
                    style=CALLOUT_STYLES["success"],
                    width="100%",
                ),
                rx.fragment(),
            ),
            rx.cond(
                State.client_appointments_loading,
                loading_state("Carregando agendamentos..."),
                rx.cond(
                    State.client_appointments_error != "",
                    rx.text(
                        State.client_appointments_error,
                        role="alert",
                        color=COLORS["error"],
                    ),
                    rx.vstack(
                        _client_appointment_list(
                            "Próximos",
                            State.client_upcoming,
                            "Você não tem agendamentos futuros. Use “Novo "
                            "agendamento” para encontrar um salão.",
                        ),
                        _client_appointment_list(
                            "Passados",
                            State.client_past,
                            "Nenhum agendamento passado.",
                        ),
                        align="stretch",
                        spacing=PAGE_SECTION_GAP,
                        width="100%",
                    ),
                ),
            ),
            _cancel_dialog(),
            _reschedule_dialog(),
            _legal_footer(),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["client"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def _salon_service_row(service: rx.Var[SalonService]) -> rx.Component:
    return rx.flex(
        rx.vstack(
            rx.text(service["name"], color=COLORS["text"], weight="medium"),
            rx.text(service["duration_display"], color=COLORS["muted"], size="2"),
            align="start",
            spacing="1",
            min_width="0",
        ),
        rx.text(
            service["price_display"],
            color=COLORS["text"],
            weight="bold",
            white_space="nowrap",
        ),
        justify="between",
        align="center",
        width="100%",
        gap="3",
    )


def _salon_card(salon: rx.Var[PublicSalon]) -> rx.Component:
    return _panel(
        rx.vstack(
            rx.flex(
                rx.heading(
                    salon["name"],
                    size="4",
                    color=COLORS["text"],
                    overflow_wrap="anywhere",
                    flex="1",
                    min_width="0",
                ),
                rx.button(
                    "Agendar",
                    on_click=State.start_fresh_booking(salon["identifier"]),
                    width={"initial": "100%", "sm": "auto"},
                    height="48px",
                    background_color=COLORS["accent"],
                    color=COLORS["surface"],
                    aria_label=f"Agendar em {salon['name']}",
                ),
                direction={"initial": "column", "sm": "row"},
                align={"initial": "stretch", "sm": "center"},
                justify="between",
                spacing="3",
                width="100%",
            ),
            rx.cond(
                salon["location"] != "",
                rx.text(salon["location"], color=COLORS["muted"]),
                rx.fragment(),
            ),
            rx.text("Serviços ativos", size="2", weight="bold", color=COLORS["text"]),
            rx.cond(
                salon["services"].length() == 0,
                rx.text(
                    "Nenhum serviço disponível no momento.",
                    color=COLORS["muted"],
                    size="2",
                ),
                rx.vstack(
                    rx.foreach(salon["services"], _salon_service_row),
                    align="stretch",
                    spacing="3",
                    width="100%",
                ),
            ),
            align="stretch",
            spacing="4",
            width="100%",
        ),
    )


def salons_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.flex(
                rx.link(_brand(), href="/", underline="none"),
                rx.cond(
                    State.client_signed_in,
                    rx.link("Meus agendamentos", href="/meus-agendamentos"),
                    rx.fragment(),
                ),
                justify="between",
                align="center",
                width="100%",
            ),
            _panel(
                rx.heading(
                    "Encontrar salões",
                    size={"initial": "6", "sm": "7"},
                    color=COLORS["text"],
                ),
                rx.text(
                    "Escolha um salão para ver os serviços e agendar seu horário.",
                    color=COLORS["muted"],
                ),
            ),
            _panel(
                rx.flex(
                    rx.input(
                        value=State.salons_search,
                        on_change=State.set_salons_search,
                        placeholder="Nome do salão",
                        type="search",
                        aria_label="Buscar salão por nome",
                        width="100%",
                        size="3",
                        style=FORM_FIELD_STYLE,
                    ),
                    rx.input(
                        value=State.salons_service,
                        on_change=State.set_salons_service,
                        placeholder="Nome do serviço",
                        aria_label="Filtrar por serviço",
                        width="100%",
                        size="3",
                        style=FORM_FIELD_STYLE,
                    ),
                    rx.button(
                        "Buscar",
                        on_click=State.load_salons,
                        width={"initial": "100%", "sm": "auto"},
                        height="48px",
                        background_color=COLORS["accent"],
                        color=COLORS["surface"],
                    ),
                    direction={"initial": "column", "md": "row"},
                    align="stretch",
                    spacing="3",
                    width="100%",
                ),
            ),
            rx.cond(
                State.salons_loading,
                loading_state("Carregando salões..."),
                rx.cond(
                    State.salons_error != "",
                    rx.text(
                        State.salons_error,
                        role="alert",
                        color=COLORS["error"],
                    ),
                    rx.cond(
                        State.salons.length() == 0,
                        _empty_box(
                            "Ainda não há salões disponíveis para agendamento. "
                            "Tente novamente mais tarde ou acesse pelo link "
                            "direto da empresa."
                        ),
                        rx.vstack(
                            rx.foreach(State.salons, _salon_card),
                            align="stretch",
                            spacing="3",
                            width="100%",
                        ),
                    ),
                ),
            ),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["client"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def _service_form_field(
    label: str,
    name: str,
    value: rx.Var[str],
    on_change: rx.EventHandler,
    error: rx.Var[str],
    **input_props: object,
) -> rx.Component:
    error_id = f"{name}-error"
    return rx.vstack(
        field_label(label),
        rx.input(
            name=name,
            value=value,
            on_change=on_change,
            width="100%",
            size="3",
            style=FORM_FIELD_STYLE,
            aria_invalid=error != "",
            aria_describedby=error_id,
            **input_props,
        ),
        rx.text(
            error,
            id=error_id,
            role="alert",
            size="2",
            color=COLORS["error"],
        ),
        align="stretch",
        spacing="2",
        width="100%",
    )


def _service_duration_field(
    value: rx.Var[str],
    on_change: rx.EventHandler,
    error: rx.Var[str],
) -> rx.Component:
    return rx.vstack(
        field_label("Duração"),
        rx.select.root(
            rx.select.trigger(
                placeholder="Selecione a duração",
                width="100%",
                style=FORM_FIELD_STYLE,
            ),
            rx.select.content(
                rx.select.group(
                    *[
                        rx.select.item(label, value=minutes)
                        for minutes, label in DURATION_OPTIONS
                    ]
                )
            ),
            name="service_duration",
            value=value,
            on_change=on_change,
            size="3",
            width="100%",
        ),
        rx.text(
            error,
            role="alert",
            size="2",
            color=COLORS["error"],
        ),
        align="stretch",
        spacing="2",
        width="100%",
    )


def _service_card(service: rx.Var[dict[str, Any]]) -> rx.Component:
    return rx.box(
        rx.flex(
            rx.vstack(
                rx.flex(
                    rx.heading(
                        service["name"],
                        size="4",
                        color=COLORS["text"],
                        min_width=0,
                        overflow_wrap="anywhere",
                    ),
                    status_badge(
                        rx.cond(service["is_active"], "Ativo", "Inativo"),
                        service["is_active"],
                        neutral_when_inactive=True,
                    ),
                    align="center",
                    wrap="wrap",
                    spacing="3",
                ),
                rx.text(
                    service["duration_display"],
                    color=COLORS["muted"],
                    size="2",
                ),
                rx.text(
                    service["price_display"],
                    color=COLORS["text"],
                    weight="bold",
                    size="4",
                ),
                align="start",
                spacing="2",
                flex="1",
            ),
            rx.flex(
                rx.button(
                    "Editar",
                    on_click=State.begin_service_edit(
                        service["id"],
                        service["name"],
                        service["duration_minutes"],
                        service["price_cents"],
                    ),
                    style=BUTTON_STYLES["secondary"],
                    height="48px",
                    _hover={"background_color": COLORS["background"]},
                ),
                rx.button(
                    "Duplicar",
                    on_click=State.duplicate_service(service["id"]),
                    style=BUTTON_STYLES["secondary"],
                    height="48px",
                ),
                rx.button(
                    rx.cond(service["is_active"], "Desativar", "Reativar"),
                    on_click=State.toggle_service_status(service["id"]),
                    height="48px",
                    background_color=COLORS["accent"],
                    color=COLORS["surface"],
                    _hover={"background_color": COLORS["accent_hover"]},
                ),
                direction={"initial": "column", "sm": "row"},
                spacing="2",
                width={"initial": "100%", "sm": "auto"},
                justify="end",
            ),
            direction={"initial": "column", "sm": "row"},
            align={"initial": "stretch", "sm": "center"},
            spacing="4",
            width="100%",
        ),
        width="100%",
        padding=CARD_DEFAULT_PADDING,
        border=f"1px solid {COLORS['border']}",
        border_radius="12px",
        background_color=COLORS["linen"],
        box_shadow=SHADOWS["soft"],
    )


def _admin_header() -> rx.Component:
    def nav_link(label: str, href: str) -> rx.Component:
        active = State.router.url.path == href
        return rx.link(
            label,
            href=href,
            color=rx.cond(
                active,
                COLORS["primary_foreground"],
                COLORS["muted"],
            ),
            font_size="14px",
            font_weight="600",
            background_color=rx.cond(
                active,
                COLORS["accent"],
                "transparent",
            ),
            padding="8px 16px",
            border_radius="999px",
            min_height="40px",
            display="flex",
            align_items="center",
            white_space="nowrap",
            text_decoration="none",
            aria_current=rx.cond(active, "page", "false"),
        )

    logout_button = rx.button(
        "Sair",
        on_click=State.logout,
        style=BUTTON_STYLES["ghost"],
        width={"initial": "auto", "sm": "auto"},
    )
    navigation = rx.flex(
        nav_link("Painel", "/admin"),
        nav_link("Serviços", "/admin/servicos"),
        nav_link("Profissionais", "/admin/profissionais"),
        nav_link("Horários", "/admin/horarios"),
        nav_link("Agenda", "/admin/agenda"),
        nav_link("Configurações", "/admin/configuracoes"),
        direction="row",
        align="center",
        wrap="nowrap",
        spacing="2",
        width={"initial": "100%", "sm": "auto"},
        overflow_x="auto",
        style=MENU_STYLE,
    )
    return rx.vstack(
        rx.flex(
            _brand(),
            logout_button,
            align="center",
            justify="between",
            width="100%",
        ),
        navigation,
        align="stretch",
        spacing="3",
        width="100%",
    )


def _hour_card(hour: rx.Var[dict[str, Any]]) -> rx.Component:
    return rx.box(
        rx.flex(
            rx.vstack(
                rx.heading(
                    hour["day_name"],
                    size="4",
                    color=COLORS["text"],
                ),
                rx.text(
                    f"{hour['start_label']} – {hour['end_label']}",
                    color=COLORS["muted"],
                ),
                align="start",
                spacing="2",
                flex="1",
            ),
            rx.flex(
                rx.button(
                    "Editar",
                    on_click=State.begin_hour_edit(
                        hour["id"],
                        hour["day_of_week"],
                        hour["start_minute"],
                        hour["end_minute"],
                    ),
                    style=BUTTON_STYLES["secondary"],
                    height="48px",
                    width={"initial": "100%", "sm": "auto"},
                ),
                rx.button(
                    "Remover",
                    on_click=State.remove_hour(hour["id"]),
                    style=BUTTON_STYLES["danger_outline"],
                    height="48px",
                    width={"initial": "100%", "sm": "auto"},
                ),
                direction={"initial": "column", "sm": "row"},
                spacing="2",
                width={"initial": "100%", "sm": "auto"},
                justify="end",
            ),
            direction={"initial": "column", "sm": "row"},
            align={"initial": "stretch", "sm": "center"},
            spacing="4",
            width="100%",
        ),
        width="100%",
        padding=CARD_DEFAULT_PADDING,
        border=f"1px solid {COLORS['border']}",
        border_radius="12px",
        background_color=COLORS["linen"],
        box_shadow=SHADOWS["soft"],
    )


def _agenda_card(appointment: rx.Var[dict[str, Any]]) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.flex(
                rx.vstack(
                    rx.heading(
                        appointment["service_name"],
                        size="4",
                        color=COLORS["text"],
                        min_width="0",
                        overflow_wrap="anywhere",
                    ),
                    rx.text(
                        appointment["start_label"],
                        color=COLORS["text"],
                        weight="bold",
                    ),
                    align="start",
                    spacing="2",
                    flex="1",
                    min_width="0",
                ),
                _appointment_status_badge(appointment),
                direction={"initial": "column", "sm": "row"},
                align={"initial": "start", "sm": "center"},
                justify="between",
                spacing="3",
                width="100%",
            ),
            rx.text(
                f"Cliente: {appointment['client_name']}",
                color=COLORS["text"],
                overflow_wrap="anywhere",
            ),
            rx.text(
                f"Profissional: {appointment['professional_name']}",
                color=COLORS["muted"],
                overflow_wrap="anywhere",
            ),
            rx.text(
                f"Término: {appointment['end_label']}",
                color=COLORS["muted"],
            ),
            rx.cond(
                appointment["deposit_status"] != "",
                rx.text(
                    f"Sinal: {appointment['deposit_status_label']} · "
                    f"{appointment['deposit_amount_display']}",
                    color=COLORS["muted"],
                ),
                rx.fragment(),
            ),
            rx.cond(
                appointment["deposit_due_label"] != "",
                rx.text(
                    f"Prazo do sinal: {appointment['deposit_due_label']}",
                    color=COLORS["muted"],
                    size="2",
                ),
                rx.fragment(),
            ),
            rx.cond(
                appointment["is_late_cancellation"],
                rx.callout(
                    "Cancelamento tardio",
                    icon="info",
                    style=CALLOUT_STYLES["warning"],
                    width="100%",
                ),
                rx.box(),
            ),
            rx.cond(
                appointment["can_mark_no_show"],
                rx.button(
                    "Marcar falta",
                    on_click=State.mark_no_show(appointment["id"]),
                    style=BUTTON_STYLES["danger_outline"],
                    width={"initial": "100%", "sm": "auto"},
                    height="40px",
                ),
                rx.fragment(),
            ),
            align="stretch",
            spacing="3",
            width="100%",
        ),
        width="100%",
        padding=CARD_DEFAULT_PADDING,
        border=f"1px solid {COLORS['border']}",
        border_radius="12px",
        background_color=COLORS["linen"],
        box_shadow=SHADOWS["soft"],
    )


def _hours_single_day_field() -> rx.Component:
    """Day picker used when editing one existing period."""
    return rx.vstack(
        field_label("Dia da semana"),
        rx.select.root(
            rx.select.trigger(
                width="100%",
                min_width="0",
                style=FORM_FIELD_STYLE,
            ),
            rx.select.content(
                rx.select.group(
                    *[
                        rx.select.item(label, value=value)
                        for value, label in WEEKDAY_OPTIONS
                    ]
                )
            ),
            name="day_of_week",
            value=State.hours_day,
            on_change=State.set_hours_day,
            size="3",
            width="100%",
            min_width="0",
        ),
        align="stretch",
        spacing="2",
        width="100%",
    )


def _hours_days_field() -> rx.Component:
    """Day checkboxes used when creating the same period on several days."""
    return rx.vstack(
        field_label("Dias da semana"),
        rx.checkbox(
            "Todos os dias",
            checked=State.hours_all_days,
            on_change=State.toggle_all_hours_days,
            color_scheme="green",
            size="3",
        ),
        rx.grid(
            *[
                rx.checkbox(
                    label,
                    checked=State.hours_days.contains(value),
                    on_change=State.toggle_hours_day(value),
                    color_scheme="green",
                    size="3",
                )
                for value, label in WEEKDAY_OPTIONS
            ],
            columns=rx.breakpoints(initial="2", sm="4"),
            spacing="3",
            width="100%",
        ),
        rx.text(
            "Marque um ou mais dias para cadastrar o mesmo horário em todos eles.",
            size="2",
            color=COLORS["muted"],
        ),
        align="stretch",
        spacing="3",
        width="100%",
    )


def admin_hours_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            _admin_header(),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Horários de atendimento",
                        size={"initial": "6", "sm": "7"},
                        color=COLORS["text"],
                    ),
                    rx.text(State.company_name, color=COLORS["muted"]),
                    rx.vstack(
                        field_label("Profissional"),
                        rx.select.root(
                            rx.select.trigger(
                                placeholder="Selecione um profissional",
                                width="100%",
                                min_width="0",
                                style=FORM_FIELD_STYLE,
                            ),
                            rx.select.content(
                                rx.foreach(
                                    State.hours_professional_options,
                                    lambda professional: rx.select.item(
                                        professional["name"],
                                        value=professional["id"],
                                    ),
                                )
                            ),
                            value=State.selected_hours_professional_id,
                            on_change=State.set_hours_professional,
                            size="3",
                            width="100%",
                            min_width="0",
                        ),
                        align="stretch",
                        spacing="2",
                        width="100%",
                        min_width="0",
                    ),
                    align="stretch",
                    spacing="3",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["tile"],
            ),
            rx.box(
                rx.vstack(
                    rx.heading(
                        rx.cond(
                            State.editing_hour_id > 0,
                            "Editar período",
                            "Cadastrar período",
                        ),
                        size="5",
                        color=COLORS["text"],
                    ),
                    rx.form(
                        rx.vstack(
                            rx.cond(
                                State.editing_hour_id > 0,
                                _hours_single_day_field(),
                                _hours_days_field(),
                            ),
                            rx.flex(
                                rx.vstack(
                                    field_label("Início"),
                                    rx.input(
                                        name="start_time",
                                        type="text",
                                        value=State.hours_start,
                                        on_change=State.set_hours_start,
                                        placeholder="09:00",
                                        pattern="(?:[01][0-9]|2[0-3]):[0-5][0-9]",
                                        required=True,
                                        width="100%",
                                        min_width="0",
                                        size="3",
                                        style=FORM_FIELD_STYLE,
                                    ),
                                    align="stretch",
                                    spacing="2",
                                    width="100%",
                                    min_width="0",
                                    flex={"initial": "unset", "sm": "1"},
                                ),
                                rx.vstack(
                                    field_label("Término"),
                                    rx.input(
                                        name="end_time",
                                        type="text",
                                        value=State.hours_end,
                                        on_change=State.set_hours_end,
                                        placeholder="18:00",
                                        pattern="(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00",
                                        required=True,
                                        width="100%",
                                        min_width="0",
                                        size="3",
                                        style=FORM_FIELD_STYLE,
                                    ),
                                    align="stretch",
                                    spacing="2",
                                    width="100%",
                                    min_width="0",
                                    flex={"initial": "unset", "sm": "1"},
                                ),
                                direction={"initial": "column", "sm": "row"},
                                spacing="4",
                                width="100%",
                                min_width="0",
                            ),
                            rx.text(
                                "Use o formato HH:MM. Para encerrar à meia-noite, use 24:00.",
                                size="2",
                                color=COLORS["muted"],
                            ),
                            rx.text(
                                State.hours_error,
                                role="alert",
                                color=COLORS["error"],
                                size="2",
                            ),
                            rx.text(
                                State.hours_notice,
                                role="status",
                                color=COLORS["success"],
                                size="2",
                            ),
                            rx.flex(
                                rx.button(
                                    rx.cond(
                                        State.editing_hour_id > 0,
                                        "Salvar alterações",
                                        "Cadastrar período",
                                    ),
                                    type="submit",
                                    height="48px",
                                    width={"initial": "100%", "sm": "auto"},
                                    disabled=(
                                        State.selected_hours_professional_id
                                        == ""
                                    ),
                                    background_color=COLORS["accent"],
                                    color=COLORS["surface"],
                                    _hover={
                                        "background_color": COLORS[
                                            "accent_hover"
                                        ]
                                    },
                                ),
                                rx.cond(
                                    State.editing_hour_id > 0,
                                    rx.button(
                                        "Cancelar edição",
                                        type="button",
                                        on_click=State.cancel_hour_edit,
                                        style=BUTTON_STYLES["secondary"],
                                        height="48px",
                                        width={"initial": "100%", "sm": "auto"},
                                    ),
                                    rx.box(),
                                ),
                                direction={"initial": "column", "sm": "row"},
                                spacing="3",
                                width="100%",
                            ),
                            align="stretch",
                            spacing="4",
                            width="100%",
                        ),
                        id="hours-form",
                        on_submit=State.submit_hour,
                        reset_on_submit=False,
                        width="100%",
                    ),
                    align="stretch",
                    spacing="4",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["card"],
            ),
            rx.vstack(
                rx.heading("Períodos semanais", size="5", color=COLORS["text"]),
                rx.cond(
                    State.hours_loading,
                    loading_state("Carregando horários..."),
                    rx.cond(
                        State.hours_error != "",
                        rx.text(
                            State.hours_error,
                            role="alert",
                            color=COLORS["error"],
                        ),
                        rx.cond(
                            State.hours_professional_options.length() == 0,
                            rx.text(
                                "Cadastre e ative um profissional antes de configurar horários.",
                                color=COLORS["muted"],
                            ),
                            rx.cond(
                                State.hour_items.length() == 0,
                                empty_state(
                                    "Este profissional ainda não tem períodos "
                                    "de atendimento. Cadastre um período no "
                                    "formulário acima."
                                ),
                                rx.vstack(
                                    rx.foreach(State.hour_items, _hour_card),
                                    align="stretch",
                                    spacing="3",
                                    width="100%",
                                ),
                            ),
                        ),
                    ),
                ),
                align="stretch",
                spacing="4",
                width="100%",
            ),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["admin"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def admin_agenda_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            _admin_header(),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Agenda do salão",
                        size={"initial": "6", "sm": "7"},
                        color=COLORS["text"],
                    ),
                    rx.text(State.company_name, color=COLORS["muted"]),
                    rx.flex(
                        rx.vstack(
                            field_label("Dia"),
                            rx.input(
                                type="date",
                                value=State.agenda_date,
                                on_change=State.set_agenda_date,
                                width="100%",
                                min_width="0",
                                size="3",
                                style=FORM_FIELD_STYLE,
                            ),
                            align="stretch",
                            spacing="2",
                            width="100%",
                            min_width="0",
                            flex={"initial": "unset", "sm": "1"},
                        ),
                        rx.vstack(
                            field_label("Profissional"),
                            rx.select.root(
                                rx.select.trigger(
                                    placeholder="Todos os profissionais",
                                    width="100%",
                                    min_width="0",
                                    style=FORM_FIELD_STYLE,
                                ),
                                rx.select.content(
                                    rx.foreach(
                                        State.agenda_professional_options,
                                        lambda professional: rx.select.item(
                                            professional["name"],
                                            value=professional["id"],
                                        ),
                                    )
                                ),
                                value=State.agenda_professional_id,
                                on_change=State.set_agenda_professional,
                                size="3",
                                width="100%",
                                min_width="0",
                            ),
                            align="stretch",
                            spacing="2",
                            width="100%",
                            min_width="0",
                            flex={"initial": "unset", "sm": "1"},
                        ),
                        direction={"initial": "column", "sm": "row"},
                        spacing="4",
                        width="100%",
                        min_width="0",
                    ),
                    align="stretch",
                    spacing="3",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["tile"],
            ),
            rx.cond(
                State.agenda_notice != "",
                rx.callout(
                    State.agenda_notice,
                    icon="info",
                    style=CALLOUT_STYLES["success"],
                    width="100%",
                ),
                rx.fragment(),
            ),
            rx.vstack(
                rx.cond(
                    State.agenda_loading,
                    loading_state("Carregando agenda..."),
                    rx.cond(
                        State.agenda_error != "",
                        rx.text(
                            State.agenda_error,
                            role="alert",
                            color=COLORS["error"],
                        ),
                        rx.cond(
                            State.agenda_items.length() == 0,
                            empty_state(
                                "Não há reservas para este dia e filtro.",
                                "Selecione outra data ou outro profissional.",
                            ),
                            rx.vstack(
                                rx.foreach(State.agenda_items, _agenda_card),
                                align="stretch",
                                spacing="3",
                                width="100%",
                            ),
                        ),
                    ),
                ),
                align="stretch",
                spacing="4",
                width="100%",
            ),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["admin"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def _admin_area_card(
    title: str,
    description: str,
    href: str = "",
) -> rx.Component:
    content = rx.vstack(
        rx.heading(title, size="4", color=COLORS["text"]),
        rx.text(description, color=COLORS["muted"], line_height="1.6"),
        align="start",
        spacing="2",
        width="100%",
    )
    card = rx.box(
        content,
        width="100%",
        min_height="112px",
        style=INTERACTIVE_CARD_STYLE,
        cursor="pointer" if href else "default",
    )
    if href:
        return rx.link(card, href=href, width="100%", underline="none")
    return card


def _admin_metric_card(title: str, value: rx.Var[Any]) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.text(
                title,
                color=COLORS["muted"],
                font_size="11px",
                font_weight="700",
                letter_spacing="0.16em",
                text_transform="uppercase",
            ),
            rx.heading(
                value,
                size="5",
                font_size="38px",
                font_weight="600",
                line_height="1",
                color=COLORS["accent"],
            ),
            align="start",
            spacing="3",
            width="100%",
        ),
        style=METRIC_CARD_STYLE,
    )


def _admin_dashboard_details() -> rx.Component:
    return rx.grid(
        rx.box(
            rx.vstack(
                rx.heading("Serviços mais agendados na semana", size="4"),
                rx.cond(
                    State.admin_dashboard["top_services"].length() > 0,
                    rx.foreach(
                        State.admin_dashboard["top_services"],
                        lambda service: rx.flex(
                            rx.text(service["service_name"]),
                            rx.text(
                                rx.cond(
                                    service["appointment_count"] == 1,
                                    f"{service['appointment_count']} agendamento",
                                    f"{service['appointment_count']} agendamentos",
                                ),
                                color=COLORS["muted"],
                            ),
                            justify="between",
                            width="100%",
                            gap="3",
                        ),
                    ),
                    rx.text("Sem agendamentos nesta semana.", color=COLORS["muted"]),
                ),
                align="stretch",
                spacing="3",
                width="100%",
            ),
            style=PANEL_STYLE,
        ),
        rx.box(
            rx.vstack(
                rx.heading("Faturamento por serviço (30 dias)", size="4"),
                rx.cond(
                    State.admin_dashboard["revenue_by_service"].length() > 0,
                    rx.foreach(
                        State.admin_dashboard["revenue_by_service"],
                        lambda item: rx.flex(
                            rx.text(item["service_name"]),
                            rx.text(
                                item["revenue_display"],
                                color=COLORS["text"],
                                weight="bold",
                            ),
                            justify="between",
                            width="100%",
                            gap="3",
                        ),
                    ),
                    rx.text("Sem faturamento neste período.", color=COLORS["muted"]),
                ),
                align="stretch",
                spacing="3",
                width="100%",
            ),
            style=PANEL_STYLE,
        ),
        rx.box(
            rx.vstack(
                rx.heading("Faturamento por profissional (30 dias)", size="4"),
                rx.cond(
                    State.admin_dashboard["revenue_by_professional"].length() > 0,
                    rx.foreach(
                        State.admin_dashboard["revenue_by_professional"],
                        lambda item: rx.flex(
                            rx.text(item["professional_name"]),
                            rx.text(
                                item["revenue_display"],
                                color=COLORS["text"],
                                weight="bold",
                            ),
                            justify="between",
                            width="100%",
                            gap="3",
                        ),
                    ),
                    rx.text("Sem faturamento neste período.", color=COLORS["muted"]),
                ),
                align="stretch",
                spacing="3",
                width="100%",
            ),
            style=PANEL_STYLE,
        ),
        rx.box(
            rx.vstack(
                rx.heading("Próximos horários de hoje", size="4"),
                rx.cond(
                    State.admin_dashboard["upcoming_today"].length() > 0,
                    rx.foreach(
                        State.admin_dashboard["upcoming_today"],
                        lambda appointment: rx.box(
                            rx.text(
                                appointment["time_display"],
                                weight="bold",
                                color=COLORS["text"],
                            ),
                            rx.text(appointment["service_name"]),
                            rx.text(
                                appointment["professional_name"],
                                color=COLORS["muted"],
                            ),
                            padding_y="2",
                            border_bottom=f"1px solid {COLORS['border']}",
                        ),
                    ),
                    rx.text("Não há próximos horários hoje.", color=COLORS["muted"]),
                ),
                align="stretch",
                spacing="3",
                width="100%",
            ),
            style=PANEL_STYLE,
        ),
        columns={"initial": "1", "md": "2"},
        spacing="3",
        width="100%",
    )


def _admin_dashboard_metrics() -> rx.Component:
    return rx.cond(
        State.dashboard_loading,
        loading_state("Carregando indicadores..."),
        rx.cond(
            State.dashboard_error != "",
            rx.text(
                State.dashboard_error,
                role="alert",
                color=COLORS["error"],
            ),
            rx.cond(
                State.admin_dashboard_loaded,
                rx.vstack(
                    rx.grid(
                        _admin_metric_card(
                            "Agendamentos hoje",
                            State.admin_dashboard["appointments_today"],
                        ),
                        _admin_metric_card(
                            "Agendamentos na semana",
                            State.admin_dashboard["appointments_week"],
                        ),
                        _admin_metric_card(
                            "Faturamento estimado",
                            State.admin_dashboard["revenue_display"],
                        ),
                        _admin_metric_card(
                            "Taxa de cancelamento",
                            State.admin_dashboard["cancellation_display"],
                        ),
                        columns={"initial": "1", "sm": "2", "lg": "4"},
                        spacing="4",
                        width="100%",
                    ),
                    rx.grid(
                        _admin_metric_card(
                            "Ocupação hoje",
                            State.admin_dashboard["occupancy_display"],
                        ),
                        _admin_metric_card(
                            "Horários livres hoje",
                            State.admin_dashboard["free_hours_display"],
                        ),
                        _admin_metric_card(
                            "Faltas (30 dias)",
                            State.admin_dashboard["no_shows_30d"],
                        ),
                        _admin_metric_card(
                            "Cancelamentos (30 dias)",
                            State.admin_dashboard["cancellations_30d"],
                        ),
                        columns={"initial": "1", "sm": "2", "lg": "4"},
                        spacing="4",
                        width="100%",
                    ),
                    rx.grid(
                        _admin_metric_card(
                            "A receber (mês)",
                            State.admin_dashboard["revenue_expected_display"],
                        ),
                        _admin_metric_card(
                            "Realizado (mês)",
                            State.admin_dashboard["revenue_realized_display"],
                        ),
                        _admin_metric_card(
                            "Clientes novos (30 dias)",
                            State.admin_dashboard["new_clients_30d"],
                        ),
                        _admin_metric_card(
                            "Clientes recorrentes (30 dias)",
                            State.admin_dashboard["returning_clients_30d"],
                        ),
                        columns={"initial": "1", "sm": "2", "lg": "4"},
                        spacing="4",
                        width="100%",
                    ),
                    _admin_dashboard_details(),
                    align="stretch",
                    spacing="4",
                    width="100%",
                ),
                rx.box(),
            ),
        ),
    )


def admin_dashboard_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            _admin_header(),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Painel administrativo",
                        size={"initial": "6", "sm": "7"},
                        color=COLORS["text"],
                    ),
                    rx.text(State.company_name, color=COLORS["muted"]),
                    align="stretch",
                    spacing="2",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["tile"],
            ),
            _admin_dashboard_metrics(),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Link público do salão",
                        size="5",
                        color=COLORS["text"],
                    ),
                    rx.cond(
                        State.public_link != "",
                        rx.link(
                            State.public_link,
                            href=State.public_link,
                            color=COLORS["accent_text"],
                            word_break="break-all",
                        ),
                        rx.text(
                            "Preparando o link público...",
                            color=COLORS["muted"],
                        ),
                    ),
                    rx.button(
                        "Copiar link",
                        on_click=State.copy_public_link,
                        disabled=State.public_link == "",
                        height="48px",
                        width={"initial": "100%", "sm": "auto"},
                        background_color=COLORS["accent"],
                        color=COLORS["surface"],
                        _hover={"background_color": COLORS["accent_hover"]},
                    ),
                    rx.text(
                        State.clipboard_notice,
                        role="status",
                        color=COLORS["muted"],
                        size="2",
                    ),
                    rx.divider(color=COLORS["border"]),
                    rx.text(
                        "Link direto de agendamento",
                        color=COLORS["text"],
                        weight="bold",
                    ),
                    rx.text(
                        "Vai direto pra reserva; o link acima mostra a "
                        "página do salão.",
                        color=COLORS["muted"],
                        size="2",
                    ),
                    rx.cond(
                        State.direct_public_link != "",
                        rx.link(
                            State.direct_public_link,
                            href=State.direct_public_link,
                            color=COLORS["accent_text"],
                            word_break="break-all",
                        ),
                        rx.text(
                            "Preparando o link direto...",
                            color=COLORS["muted"],
                        ),
                    ),
                    rx.button(
                        "Copiar link direto",
                        on_click=State.copy_direct_public_link,
                        disabled=State.direct_public_link == "",
                        style=BUTTON_STYLES["secondary"],
                        height="40px",
                        width={"initial": "100%", "sm": "auto"},
                    ),
                    align="stretch",
                    spacing="3",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["tile"],
            ),
            rx.grid(
                _admin_area_card(
                    "Serviços",
                    "Cadastre e mantenha o catálogo da empresa.",
                    "/admin/servicos",
                ),
                _admin_area_card(
                    "Profissionais",
                    "Gerencie a equipe e os serviços realizados.",
                    "/admin/profissionais",
                ),
                _admin_area_card(
                    "Horários",
                    "Configure os períodos semanais de cada profissional.",
                    "/admin/horarios",
                ),
                _admin_area_card(
                    "Agenda",
                    "Consulte os agendamentos por dia e profissional.",
                    "/admin/agenda",
                ),
                _admin_area_card(
                    "Configurações",
                    "Defina os prazos de remarcação e cancelamento "
                    "da sua empresa.",
                    "/admin/configuracoes",
                ),
                columns={"initial": "1", "sm": "2"},
                spacing="4",
                width="100%",
            ),
            rx.link(
                "Excluir minha conta e meus dados",
                href="/excluir-conta",
                color=COLORS["accent_text"],
            ),
            _legal_footer(),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["admin"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def _professional_card(
    professional: rx.Var[dict[str, Any]],
) -> rx.Component:
    return rx.box(
        rx.flex(
            rx.vstack(
                rx.flex(
                    rx.heading(
                        professional["name"],
                        size="4",
                        color=COLORS["text"],
                        min_width=0,
                        overflow_wrap="anywhere",
                    ),
                    status_badge(
                        rx.cond(
                            professional["is_active"],
                            "Ativo",
                            "Inativo",
                        ),
                        professional["is_active"],
                        neutral_when_inactive=True,
                    ),
                    align="center",
                    wrap="wrap",
                    spacing="3",
                ),
                rx.text(
                    professional["services_label"],
                    color=COLORS["muted"],
                    size="2",
                    overflow_wrap="anywhere",
                ),
                align="start",
                spacing="2",
                flex="1",
                min_width="0",
            ),
            rx.flex(
                rx.button(
                    "Editar",
                    on_click=State.begin_professional_edit(
                        professional["id"]
                    ),
                    style=BUTTON_STYLES["secondary"],
                    height="48px",
                    width={"initial": "100%", "sm": "auto"},
                ),
                rx.button(
                    "Duplicar",
                    on_click=State.duplicate_professional(
                        professional["id"]
                    ),
                    style=BUTTON_STYLES["secondary"],
                    height="48px",
                    width={"initial": "100%", "sm": "auto"},
                ),
                rx.button(
                    rx.cond(
                        professional["is_active"],
                        "Desativar",
                        "Reativar",
                    ),
                    on_click=State.toggle_professional_status(
                        professional["id"]
                    ),
                    height="48px",
                    color=COLORS["surface"],
                    background_color=COLORS["accent"],
                    _hover={"background_color": COLORS["accent_hover"]},
                    width={"initial": "100%", "sm": "auto"},
                ),
                direction={"initial": "column", "sm": "row"},
                spacing="2",
                width={"initial": "100%", "sm": "auto"},
                justify="end",
            ),
            direction={"initial": "column", "sm": "row"},
            align={"initial": "stretch", "sm": "center"},
            spacing="4",
            width="100%",
            min_width="0",
        ),
        width="100%",
        min_width="0",
        padding=CARD_DEFAULT_PADDING,
        border=f"1px solid {COLORS['border']}",
        border_radius="12px",
        background_color=COLORS["linen"],
        box_shadow=SHADOWS["soft"],
    )


def _settings_field(
    label: str,
    name: str,
    value: rx.Var[str],
    on_change: Any,
    error: rx.Var[str],
    error_id: str,
    help_text: str,
    placeholder: str,
) -> rx.Component:
    return rx.vstack(
        field_label(label),
        rx.input(
            name=name,
            type="text",
            input_mode="decimal",
            value=value,
            on_change=on_change,
            placeholder=placeholder,
            required=True,
            width="100%",
            size="3",
            style=FORM_FIELD_STYLE,
            aria_invalid=error != "",
            aria_describedby=error_id,
        ),
        rx.text(
            help_text,
            size="2",
            color=COLORS["muted"],
        ),
        rx.text(
            error,
            id=error_id,
            role="alert",
            size="2",
            color=COLORS["error"],
        ),
        align="stretch",
        spacing="2",
        width="100%",
    )


def admin_settings_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            _admin_header(),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Configurações da empresa",
                        size={"initial": "6", "sm": "7"},
                        color=COLORS["text"],
                    ),
                    rx.text(State.company_name, color=COLORS["muted"]),
                    rx.text(
                        "Defina as regras de remarcação e cancelamento "
                        "da sua empresa. Elas valem para as clientes no "
                        "agendamento, em Meus agendamentos e nos avisos "
                        "de política.",
                        color=COLORS["muted"],
                    ),
                    align="stretch",
                    spacing="3",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["tile"],
            ),
            rx.cond(
                State.settings_loading,
                loading_state("Carregando configurações..."),
                rx.box(
                    rx.form(
                        rx.vstack(
                            _settings_field(
                                "Prazo mínimo para remarcar (horas)",
                                "reschedule_min_hours",
                                State.settings_reschedule_hours,
                                State.set_settings_reschedule_hours,
                                State.settings_reschedule_error,
                                "settings-reschedule-error",
                                "Com menos do que isso para o início, a "
                                "cliente não remarca pelo app e fala com "
                                "o salão. Use 0 para permitir remarcar "
                                "a qualquer momento.",
                                "8",
                            ),
                            _settings_field(
                                "Prazo mínimo para cancelar sem taxa "
                                "(horas)",
                                "cancel_min_hours",
                                State.settings_cancel_hours,
                                State.set_settings_cancel_hours,
                                State.settings_cancel_error,
                                "settings-cancel-error",
                                "Com menos do que isso para o início, o "
                                "cancelamento é marcado como tardio. "
                                "Use 0 para nunca marcar como tardio.",
                                "8",
                            ),
                            _settings_field(
                                "Taxa de cancelamento tardio (R$)",
                                "late_cancel_fee",
                                State.settings_late_fee,
                                State.set_settings_late_fee,
                                State.settings_fee_error,
                                "settings-fee-error",
                                "A taxa é apenas informativa: nenhum "
                                "pagamento é processado pelo Talkia "
                                "Time. Use 0 para não cobrar taxa.",
                                "5.00",
                            ),
                            rx.vstack(
                                rx.text(
                                    "Como fica para a cliente:",
                                    weight="bold",
                                    color=COLORS["text"],
                                ),
                                rx.text(
                                    State.settings_reschedule_preview,
                                    color=COLORS["muted"],
                                ),
                                rx.text(
                                    State.settings_cancellation_preview,
                                    color=COLORS["muted"],
                                ),
                                align="stretch",
                                spacing="2",
                                width="100%",
                            ),
                            rx.text(
                                State.settings_error,
                                role="alert",
                                color=COLORS["error"],
                                size="2",
                            ),
                            rx.text(
                                State.settings_notice,
                                role="status",
                                color=COLORS["success"],
                                size="2",
                            ),
                            rx.button(
                                "Salvar configurações",
                                type="submit",
                                loading=State.settings_saving,
                                height="48px",
                                width={"initial": "100%", "sm": "auto"},
                                background_color=COLORS["accent"],
                                color=COLORS["surface"],
                                _hover={
                                    "background_color":
                                        COLORS["accent_hover"]
                                },
                            ),
                            align="stretch",
                            spacing="4",
                            width="100%",
                        ),
                        on_submit=State.save_admin_settings,
                        reset_on_submit=False,
                    ),
                    width="100%",
                    padding=CARD_DEFAULT_PADDING,
                    border=f"1px solid {COLORS['border']}",
                    border_radius="12px",
                    background_color=COLORS["surface"],
                    box_shadow=SHADOWS["tile"],
                ),
            ),
            _legal_footer(),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["admin"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def admin_professionals_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            _admin_header(),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Profissionais da empresa",
                        size={"initial": "6", "sm": "7"},
                        color=COLORS["text"],
                    ),
                    rx.text(State.company_name, color=COLORS["muted"]),
                    align="stretch",
                    spacing="2",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["tile"],
            ),
            rx.box(
                rx.vstack(
                    rx.heading(
                        rx.cond(
                            State.editing_professional_id > 0,
                            "Editar profissional",
                            "Cadastrar profissional",
                        ),
                        size="5",
                        color=COLORS["text"],
                    ),
                    rx.cond(
                        (State.professional_service_options.length() == 0)
                        & (State.editing_professional_id == 0),
                        rx.callout(
                            "Cadastre um serviço ativo antes de criar um profissional.",
                            icon="info",
                            style=CALLOUT_STYLES["info"],
                        ),
                        rx.box(),
                    ),
                    rx.form(
                        rx.vstack(
                            rx.vstack(
                                field_label("Nome"),
                                rx.input(
                                    name="professional_name",
                                    value=State.professional_name,
                                    on_change=State.set_professional_name,
                                    required=True,
                                    width="100%",
                                    size="3",
                                    style=FORM_FIELD_STYLE,
                                    placeholder="Nome do profissional",
                                    aria_invalid=(
                                        State.professional_name_error != ""
                                    ),
                                    aria_describedby=(
                                        "professional-name-error"
                                    ),
                                ),
                                rx.text(
                                    State.professional_name_error,
                                    id="professional-name-error",
                                    role="alert",
                                    size="2",
                                    color=COLORS["error"],
                                ),
                                align="stretch",
                                spacing="2",
                                width="100%",
                            ),
                            rx.vstack(
                                field_label("Serviços que realiza"),
                                rx.cond(
                                    State.professional_service_options.length()
                                    > 0,
                                    rx.vstack(
                                        rx.foreach(
                                            State.professional_service_options,
                                            lambda service: rx.checkbox(
                                                service["name"],
                                                value=service["id"],
                                                name="service_ids",
                                                checked=State.professional_service_ids.contains(
                                                    service["id"]
                                                ),
                                                on_change=State.toggle_professional_service_selection(
                                                    service["id"]
                                                ),
                                                color_scheme="green",
                                            ),
                                        ),
                                        align="stretch",
                                        spacing="3",
                                        width="100%",
                                    ),
                                    rx.text(
                                        "Não há serviços ativos para selecionar.",
                                        color=COLORS["muted"],
                                        size="2",
                                    ),
                                ),
                                align="stretch",
                                spacing="3",
                                width="100%",
                            ),
                            rx.text(
                                State.professionals_error,
                                role="alert",
                                color=COLORS["error"],
                                size="2",
                            ),
                            rx.text(
                                State.professionals_notice,
                                role="status",
                                color=COLORS["success"],
                                size="2",
                            ),
                            rx.flex(
                                rx.button(
                                    rx.cond(
                                        State.editing_professional_id > 0,
                                        "Salvar alterações",
                                        "Cadastrar profissional",
                                    ),
                                    type="submit",
                                    height="48px",
                                    width={"initial": "100%", "sm": "auto"},
                                    disabled=(
                                        (State.professional_service_options.length()
                                        == 0)
                                        & (State.editing_professional_id == 0)
                                    ),
                                    background_color=COLORS["accent"],
                                    color=COLORS["surface"],
                                    _hover={
                                        "background_color": COLORS[
                                            "accent_hover"
                                        ]
                                    },
                                ),
                                rx.cond(
                                    State.editing_professional_id > 0,
                                    rx.button(
                                        "Cancelar edição",
                                        type="button",
                                        on_click=State.cancel_professional_edit,
                                        style=BUTTON_STYLES["secondary"],
                                        height="48px",
                                        width={"initial": "100%", "sm": "auto"},
                                        border_color=COLORS["border"],
                                    ),
                                    rx.box(),
                                ),
                                direction={"initial": "column", "sm": "row"},
                                spacing="3",
                                width="100%",
                            ),
                            align="stretch",
                            spacing="4",
                            width="100%",
                        ),
                        id="professional-form",
                        on_submit=State.submit_professional,
                        reset_on_submit=False,
                        width="100%",
                    ),
                    align="stretch",
                    spacing="4",
                    width="100%",
                ),
                width="100%",
                min_width="0",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["card"],
            ),
            rx.vstack(
                rx.heading(
                    "Equipe",
                    size="5",
                    color=COLORS["text"],
                ),
                rx.flex(
                    rx.input(
                        placeholder="Buscar profissional...",
                        value=State.professionals_search,
                        on_change=State.set_professionals_search,
                        style=FORM_FIELD_STYLE,
                        width="100%",
                        min_width="0",
                        flex="1",
                    ),
                    rx.select.root(
                        rx.select.trigger(
                            width="100%",
                            min_width="0",
                            style=FORM_FIELD_STYLE,
                        ),
                        rx.select.content(
                            rx.select.item("Nome (A–Z)", value="name"),
                            rx.select.item("Mais recentes", value="recent"),
                        ),
                        value=State.professionals_sort,
                        on_change=State.set_professionals_sort,
                        size="3",
                        width={"initial": "100%", "sm": "220px"},
                    ),
                    direction={"initial": "column", "sm": "row"},
                    spacing="3",
                    width="100%",
                ),
                rx.cond(
                    State.professionals_loading,
                    loading_state("Carregando profissionais..."),
                    rx.cond(
                        State.professionals_error != "",
                        rx.text(
                            State.professionals_error,
                            role="alert",
                            color=COLORS["error"],
                        ),
                        rx.cond(
                            State.professional_items.length() == 0,
                            empty_state(
                                "Sua empresa ainda não tem profissionais cadastrados.",
                                action=rx.link(
                                    rx.button(
                                        "Cadastrar o primeiro profissional",
                                        height="48px",
                                        width="100%",
                                        style=BUTTON_STYLES["primary"],
                                    ),
                                    href="#professional-form",
                                    width="100%",
                                ),
                            ),
                            rx.cond(
                                State.filtered_professional_items.length() == 0,
                                empty_state(
                                    "Nenhum profissional encontrado para esta busca."
                                ),
                                rx.vstack(
                                    rx.foreach(
                                        State.filtered_professional_items,
                                        _professional_card,
                                    ),
                                    align="stretch",
                                    spacing="3",
                                    width="100%",
                                ),
                            ),
                        ),
                    ),
                ),
                align="stretch",
                spacing="4",
                width="100%",
            ),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["admin"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def admin_services_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            _admin_header(),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Serviços da empresa",
                        size={"initial": "6", "sm": "7"},
                        color=COLORS["text"],
                    ),
                    rx.text(State.company_name, color=COLORS["muted"]),
                    align="stretch",
                    spacing="2",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["tile"],
            ),
            rx.box(
                rx.vstack(
                    rx.heading(
                        rx.cond(
                            State.editing_service_id > 0,
                            "Editar serviço",
                            "Cadastrar serviço",
                        ),
                        size="5",
                        color=COLORS["text"],
                    ),
                    rx.form(
                        rx.vstack(
                            _service_form_field(
                                "Nome",
                                "service_name",
                                State.service_name,
                                State.set_service_name,
                                State.service_name_error,
                                type="text",
                                min_length=2,
                                max_length=80,
                                placeholder="Ex.: Corte feminino",
                            ),
                            _service_duration_field(
                                State.service_duration,
                                State.set_service_duration,
                                State.service_duration_error,
                            ),
                            _service_form_field(
                                "Preço (R$)",
                                "service_price",
                                State.service_price,
                                State.set_service_price,
                                State.service_price_error,
                                type="number",
                                min=0,
                                max="99999.99",
                                step="0.01",
                                placeholder="Ex.: 75,00",
                            ),
                            rx.text(
                                State.services_error,
                                role="alert",
                                color=COLORS["error"],
                                size="2",
                            ),
                            rx.text(
                                State.services_notice,
                                role="status",
                                color=COLORS["success"],
                                size="2",
                            ),
                            rx.flex(
                                rx.button(
                                    rx.cond(
                                        State.editing_service_id > 0,
                                        "Salvar alterações",
                                        "Cadastrar serviço",
                                    ),
                                    type="submit",
                                    height="48px",
                                    width={"initial": "100%", "sm": "auto"},
                                    background_color=COLORS["accent"],
                                    color=COLORS["surface"],
                                    _hover={
                                        "background_color": COLORS["accent_hover"]
                                    },
                                ),
                                rx.cond(
                                    State.editing_service_id > 0,
                                    rx.button(
                                        "Cancelar edição",
                                        type="button",
                                        on_click=State.cancel_service_edit,
                                        style=BUTTON_STYLES["secondary"],
                                        height="48px",
                                        width={"initial": "100%", "sm": "auto"},
                                        border_color=COLORS["border"],
                                    ),
                                    rx.box(),
                                ),
                                direction={"initial": "column", "sm": "row"},
                                spacing="3",
                                width="100%",
                            ),
                            align="stretch",
                            spacing="4",
                            width="100%",
                        ),
                        id="service-form",
                        on_submit=State.submit_service,
                        reset_on_submit=False,
                        width="100%",
                    ),
                    align="stretch",
                    spacing="4",
                    width="100%",
                ),
                width="100%",
                padding=CARD_DEFAULT_PADDING,
                border=f"1px solid {COLORS['border']}",
                border_radius="12px",
                background_color=COLORS["surface"],
                box_shadow=SHADOWS["card"],
            ),
            rx.vstack(
                rx.heading("Catálogo", size="5", color=COLORS["text"]),
                rx.flex(
                    rx.input(
                        placeholder="Buscar serviço...",
                        value=State.services_search,
                        on_change=State.set_services_search,
                        style=FORM_FIELD_STYLE,
                        width="100%",
                        min_width="0",
                        flex="1",
                    ),
                    rx.select.root(
                        rx.select.trigger(
                            width="100%",
                            min_width="0",
                            style=FORM_FIELD_STYLE,
                        ),
                        rx.select.content(
                            rx.select.item("Nome (A–Z)", value="name"),
                            rx.select.item("Mais recentes", value="recent"),
                        ),
                        value=State.services_sort,
                        on_change=State.set_services_sort,
                        size="3",
                        width={"initial": "100%", "sm": "220px"},
                    ),
                    direction={"initial": "column", "sm": "row"},
                    spacing="3",
                    width="100%",
                ),
                rx.cond(
                    State.services_loading,
                    loading_state("Carregando serviços..."),
                    rx.cond(
                        State.services_error != "",
                        rx.text(
                            State.services_error,
                            role="alert",
                            color=COLORS["error"],
                        ),
                        rx.cond(
                            State.service_items.length() == 0,
                            empty_state(
                                "Sua empresa ainda não tem serviços cadastrados.",
                                action=rx.link(
                                    rx.button(
                                        "Cadastrar o primeiro serviço",
                                        height="48px",
                                        style=BUTTON_STYLES["primary"],
                                    ),
                                    href="#service-form",
                                    width="100%",
                                ),
                            ),
                            rx.cond(
                                State.filtered_service_items.length() == 0,
                                empty_state(
                                    "Nenhum serviço encontrado para esta busca."
                                ),
                                rx.vstack(
                                    rx.foreach(
                                        State.filtered_service_items, _service_card
                                    ),
                                    align="stretch",
                                    spacing="3",
                                    width="100%",
                                ),
                            ),
                        ),
                    ),
                ),
                align="stretch",
                spacing="4",
                width="100%",
            ),
            align="stretch",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["admin"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def _public_service_card(service: rx.Var[dict[str, Any]]) -> rx.Component:
    selected = State.booking_service_id == service["id"]
    return rx.box(
        rx.flex(
            rx.vstack(
                rx.heading(
                    service["name"],
                    size="4",
                    color=COLORS["text"],
                    min_width=0,
                    overflow_wrap="anywhere",
                ),
                rx.text(
                    f"{service['duration_display']} · {service['price_display']}",
                    color=COLORS["muted"],
                    size="2",
                ),
                align="start",
                spacing="2",
                flex="1",
                min_width="0",
            ),
            rx.button(
                rx.cond(selected, "Selecionado", "Escolher"),
                on_click=State.select_booking_service(service["id"]),
                variant=rx.cond(selected, "solid", "outline"),
                color_scheme="green",
                width={"initial": "100%", "sm": "auto"},
                height="48px",
            ),
            direction={"initial": "column", "sm": "row"},
            align={"initial": "stretch", "sm": "center"},
            justify="between",
            spacing="3",
            width="100%",
        ),
        border=rx.cond(
            selected,
            f"2px solid {COLORS['accent']}",
            f"1px solid {COLORS['border']}",
        ),
        style=TILE_STYLE,
    )


def _booking_step(number: str, title: str, *children: rx.Component) -> rx.Component:
    return rx.vstack(
        rx.divider(color=COLORS["border"]),
        rx.heading(f"{number}. {title}", size="5", color=COLORS["text"]),
        *children,
        align="stretch",
        spacing="3",
        width="100%",
    )


def _choice_button(
    label: rx.Var[str],
    selected: rx.Var[bool],
    on_click: Any,
) -> rx.Component:
    return rx.button(
        label,
        on_click=on_click,
        variant=rx.cond(selected, "solid", "outline"),
        color_scheme="green",
        height="48px",
        min_width="88px",
    )


def _booking_professional_step() -> rx.Component:
    return _booking_step(
        "2",
        "Profissional",
        rx.cond(
            State.booking_professionals_loading,
            loading_state("Carregando profissionais..."),
            rx.cond(
                State.booking_professionals_error != "",
                rx.text(
                    State.booking_professionals_error,
                    role="alert",
                    color=COLORS["error"],
                ),
                rx.flex(
                    rx.foreach(
                        State.booking_professional_options,
                        lambda option: _choice_button(
                            option["name"],
                            State.booking_professional_id == option["id"],
                            State.select_booking_professional(option["id"]),
                        ),
                    ),
                    wrap="wrap",
                    spacing="2",
                    width="100%",
                ),
            ),
        ),
    )


def _booking_day_button(day: rx.Var[dict[str, Any]]) -> rx.Component:
    selected = State.booking_date == day["date"]
    return rx.button(
        rx.vstack(
            rx.text(day["weekday"], size="1"),
            rx.text(day["label"], size="2", weight="bold"),
            spacing="0",
            align="center",
        ),
        on_click=State.set_booking_date(day["date"]),
        disabled=~day["available"].to(bool),
        variant=rx.cond(selected, "solid", "outline"),
        color_scheme=rx.cond(day["available"].to(bool), "brown", "gray"),
        text_decoration=rx.cond(day["available"].to(bool), "none", "line-through"),
        aria_label=rx.cond(
            day["available"].to(bool),
            f"{day['weekday']} {day['label']}",
            f"{day['weekday']} {day['label']} indisponível",
        ),
        height="56px",
        width="100%",
    )


def _booking_day_step() -> rx.Component:
    return _booking_step(
        "3",
        "Dia e horário",
        rx.text(
            "Escolha um dia entre hoje e os próximos 30 dias. Dias riscados "
            "não têm horários livres.",
            color=COLORS["muted"],
            size="2",
        ),
        rx.cond(
            State.booking_days_loading,
            loading_state("Carregando dias disponíveis..."),
            rx.cond(
                State.booking_days_error != "",
                rx.text(
                    State.booking_days_error,
                    role="alert",
                    color=COLORS["error"],
                ),
                rx.grid(
                    rx.foreach(State.booking_days, _booking_day_button),
                    columns={"initial": "4", "sm": "7"},
                    spacing="2",
                    width="100%",
                ),
            ),
        ),
        rx.cond(
            State.booking_slots_loading,
            loading_state("Carregando horários..."),
            rx.cond(
                State.booking_slots_error != "",
                rx.text(
                    State.booking_slots_error,
                    role="alert",
                    color=COLORS["error"],
                ),
                rx.cond(
                    State.booking_date == "",
                    rx.fragment(),
                    rx.cond(
                        State.booking_slots.length() == 0,
                        _empty_box(
                            "Dia indisponível: não há horários livres. "
                            "Escolha outro dia."
                        ),
                        rx.flex(
                            rx.foreach(
                                State.booking_slots,
                                lambda slot: _choice_button(
                                    slot["label"],
                                    State.booking_slot_start == slot["starts_at"],
                                    State.select_booking_slot(
                                        slot["starts_at"], slot["label"]
                                    ),
                                ),
                            ),
                            wrap="wrap",
                            spacing="2",
                            width="100%",
                        ),
                    ),
                ),
            ),
        ),
    )


def _booking_summary_step() -> rx.Component:
    return _booking_step(
        "4",
        "Confirmação",
        _panel(
            rx.text(
                f"{State.booking_service_name} · {State.booking_service_duration}"
                f" · {State.booking_service_price}",
                weight="bold",
                color=COLORS["text"],
                overflow_wrap="anywhere",
            ),
            rx.text(
                f"Profissional: {State.booking_professional_label}",
                color=COLORS["muted"],
            ),
            rx.text(
                f"Dia {State.booking_date} às {State.booking_slot_label}",
                color=COLORS["muted"],
            ),
        ),
        _policy_callout(State.booking_policy_text),
        rx.callout(
            DEPOSIT_POLICY,
            icon="info",
            style=CALLOUT_STYLES["info"],
            width="100%",
        ),
        _reminder_opt_in_field(
            State.booking_reminder_opt_in,
            State.set_booking_reminder_opt_in,
        ),
        rx.cond(
            State.client_signed_in,
            rx.button(
                "Confirmar agendamento",
                on_click=State.confirm_booking,
                loading=State.booking_submitting,
                width="100%",
                height="48px",
                background_color=COLORS["accent"],
                color=COLORS["surface"],
                _hover={"background_color": COLORS["accent_hover"]},
            ),
            rx.vstack(
                rx.text(
                    "Entre ou crie sua conta de cliente para confirmar. Suas "
                    "escolhas serão mantidas.",
                    color=COLORS["muted"],
                ),
                rx.flex(
                    rx.button(
                        "Entrar para confirmar",
                        on_click=State.start_booking_auth("login"),
                        flex="1",
                        height="48px",
                        background_color=COLORS["accent"],
                        color=COLORS["surface"],
                        _hover={"background_color": COLORS["accent_hover"]},
                    ),
                    rx.button(
                        "Criar conta",
                        on_click=State.start_booking_auth("cadastro"),
                        flex="1",
                        height="48px",
                        style=BUTTON_STYLES["secondary"],
                    ),
                    direction={"initial": "column", "sm": "row"},
                    spacing="3",
                    width="100%",
                ),
                align="stretch",
                spacing="3",
                width="100%",
            ),
        ),
    )


def _deposit_panel() -> rx.Component:
    """Pix deposit panel shown after a booking: amount, deadline, code."""
    confirmation = State.booking_confirmation
    return rx.cond(
        confirmation["deposit_status"] == "isento",
        rx.callout(
            "Este agendamento não exige sinal de reserva.",
            icon="info",
            style=CALLOUT_STYLES["info"],
            width="100%",
        ),
        _panel(
            rx.heading("Sinal via Pix", size="4", color=COLORS["text"]),
            rx.text(
                f"{confirmation['deposit_amount_display']} · "
                f"{confirmation['deposit_status_label']}",
                weight="bold",
                color=COLORS["text"],
            ),
            rx.cond(
                confirmation["deposit_due_label"] != "",
                rx.text(
                    f"Pague até {confirmation['deposit_due_label']} para "
                    "garantir o horário. Sem o pagamento no prazo, o horário "
                    "é liberado automaticamente.",
                    color=COLORS["muted"],
                ),
                rx.fragment(),
            ),
            rx.cond(
                confirmation["deposit_copy_paste"] != "",
                rx.vstack(
                    rx.text(
                        "Código Pix (copia e cola):",
                        size="2",
                        weight="bold",
                        color=COLORS["text"],
                    ),
                    rx.text(
                        confirmation["deposit_copy_paste"],
                        size="2",
                        color=COLORS["muted"],
                        overflow_wrap="anywhere",
                    ),
                    rx.button(
                        "Copiar código Pix",
                        on_click=State.copy_deposit_code,
                        style=BUTTON_STYLES["secondary"],
                        width={"initial": "100%", "sm": "auto"},
                        height="48px",
                    ),
                    align="stretch",
                    spacing="2",
                    width="100%",
                ),
                rx.fragment(),
            ),
            rx.cond(
                confirmation["deposit_simulated"] == "true",
                rx.callout(
                    "Demonstração: nenhum pagamento real é processado. O QR "
                    "Code do Pix aparece aqui quando o provedor Pix estiver "
                    "configurado no salão.",
                    icon="info",
                    style=CALLOUT_STYLES["warning"],
                    width="100%",
                ),
                rx.fragment(),
            ),
            rx.cond(
                confirmation["deposit_status"] == "pendente",
                rx.cond(
                    confirmation["deposit_simulated"] == "true",
                    rx.button(
                        "Simular pagamento do sinal",
                        on_click=State.simulate_deposit_payment,
                        loading=State.deposit_simulating,
                        width="100%",
                        height="48px",
                        background_color=COLORS["accent"],
                        color=COLORS["surface"],
                    ),
                    rx.fragment(),
                ),
                rx.fragment(),
            ),
            rx.cond(
                State.deposit_copy_notice != "",
                rx.callout(
                    State.deposit_copy_notice,
                    icon="info",
                    style=CALLOUT_STYLES["success"],
                    width="100%",
                ),
                rx.fragment(),
            ),
        ),
    )


def _booking_confirmation() -> rx.Component:
    confirmation = State.booking_confirmation
    return rx.vstack(
        rx.callout(
            rx.cond(
                confirmation["appointment_status"] == "aguardando_sinal",
                "Agendamento criado — falta pagar o sinal!",
                "Agendamento confirmado!",
            ),
            icon="info",
            style=CALLOUT_STYLES["success"],
            width="100%",
        ),
        _panel(
            rx.heading(
                confirmation["service_name"],
                size="5",
                color=COLORS["text"],
                overflow_wrap="anywhere",
            ),
            rx.text(confirmation["start_label"], weight="bold"),
            rx.text(
                f"Empresa: {confirmation['company_name']}",
                color=COLORS["muted"],
            ),
            rx.text(
                f"Profissional: {confirmation['professional_name']}",
                color=COLORS["muted"],
            ),
            rx.text(
                f"Duração: {confirmation['duration_display']} · "
                f"Preço: {confirmation['price_display']}",
                color=COLORS["muted"],
            ),
        ),
        _deposit_panel(),
        rx.cond(
            confirmation["reminder_opt_in"] == "true",
            rx.callout(
                "Você receberá um lembrete no WhatsApp um dia antes do "
                "agendamento, no número cadastrado. A confirmação deste "
                "agendamento fica aqui no app.",
                icon="info",
                style=CALLOUT_STYLES["info"],
                width="100%",
            ),
            rx.callout(
                "Você optou por não receber o lembrete no WhatsApp. A "
                "confirmação deste agendamento fica aqui no app, em "
                "Meus agendamentos.",
                icon="info",
                style=CALLOUT_STYLES["info"],
                width="100%",
            ),
        ),
        _policy_callout(State.booking_policy_text),
        rx.flex(
            rx.link(
                rx.button(
                    "Ver meus agendamentos",
                    width="100%",
                    height="48px",
                    background_color=COLORS["accent"],
                    color=COLORS["surface"],
                ),
                href="/meus-agendamentos",
                flex="1",
            ),
            rx.button(
                "Fazer outro agendamento",
                on_click=State.new_booking,
                flex="1",
                height="48px",
                style=BUTTON_STYLES["secondary"],
            ),
            direction={"initial": "column", "sm": "row"},
            spacing="3",
            width="100%",
        ),
        align="stretch",
        spacing="4",
        width="100%",
    )


def _booking_flow() -> rx.Component:
    return rx.vstack(
        rx.heading("1. Serviço", size="5", color=COLORS["text"]),
        rx.cond(
            State.public_services_loading,
            loading_state("Carregando serviços..."),
            rx.cond(
                State.public_services_error != "",
                rx.text(
                    State.public_services_error,
                    role="alert",
                    color=COLORS["error"],
                ),
                rx.cond(
                    State.public_service_items.length() == 0,
                    empty_state(
                        "Esta empresa ainda não tem serviços disponíveis.",
                        "Entre em contato com o salão para saber quando novos "
                        "serviços estarão disponíveis.",
                    ),
                    rx.vstack(
                        rx.foreach(
                            State.public_service_items,
                            _public_service_card,
                        ),
                        align="stretch",
                        spacing="3",
                        width="100%",
                    ),
                ),
            ),
        ),
        rx.cond(
            State.booking_service_id != 0,
            _booking_professional_step(),
            rx.fragment(),
        ),
        rx.cond(
            State.booking_professional_id != "",
            _booking_day_step(),
            rx.fragment(),
        ),
        rx.cond(
            State.booking_slot_start != 0,
            _booking_summary_step(),
            rx.fragment(),
        ),
        rx.cond(
            State.booking_message != "",
            rx.callout(
                State.booking_message,
                icon="triangle_alert",
                style=CALLOUT_STYLES["error"],
                role="alert",
                width="100%",
            ),
            rx.fragment(),
        ),
        align="stretch",
        spacing="4",
        width="100%",
    )


def _vitrine_showcase() -> rx.Component:
    """Vitrine do salão: capa, descrição, endereço, profissionais e QR."""
    return rx.box(
        rx.vstack(
            rx.hstack(
                rx.box(
                    rx.text(
                        State.public_company_initial,
                        color="#FFFFFF",
                        font_size="30px",
                        font_weight="800",
                    ),
                    display="flex",
                    align_items="center",
                    justify_content="center",
                    width="64px",
                    height="64px",
                    flex_shrink="0",
                    border_radius="999px",
                    background_color=COLORS["accent"],
                ),
                rx.vstack(
                    rx.heading(
                        State.public_company_name,
                        size="6",
                        color="#FFFFFF",
                        overflow_wrap="anywhere",
                    ),
                    rx.cond(
                        State.public_company_location != "",
                        rx.text(
                            State.public_company_location,
                            color="#C9D4D1",
                            size="2",
                        ),
                        rx.fragment(),
                    ),
                    align="start",
                    spacing="1",
                    min_width="0",
                ),
                align="center",
                spacing="4",
                width="100%",
            ),
            rx.cond(
                State.public_company_description != "",
                rx.text(
                    State.public_company_description,
                    color="#FFFFFF",
                    line_height="1.6",
                ),
                rx.fragment(),
            ),
            rx.cond(
                State.public_professional_names.length() > 0,
                rx.vstack(
                    rx.text(
                        "Profissionais",
                        color="#C9D4D1",
                        size="2",
                        weight="bold",
                    ),
                    rx.flex(
                        rx.foreach(
                            State.public_professional_names,
                            lambda name: rx.badge(
                                name,
                                background_color="rgba(255, 255, 255, 0.14)",
                                color="#FFFFFF",
                                border_radius="999px",
                            ),
                        ),
                        wrap="wrap",
                        gap="2",
                        width="100%",
                    ),
                    align="start",
                    spacing="2",
                    width="100%",
                ),
                rx.fragment(),
            ),
            align="stretch",
            spacing="4",
            width="100%",
        ),
        width="100%",
        padding=CARD_DEFAULT_PADDING,
        border_radius="12px",
        background_color=COLORS["detail"],
        box_shadow=SHADOWS["card"],
    )


def _vitrine_direct_header() -> rx.Component:
    """Cabeçalho enxuto do link direto: só o nome do salão e a reserva,
    sem a apresentação da vitrine."""
    return rx.hstack(
        rx.box(
            rx.text(
                State.public_company_initial,
                color="#FFFFFF",
                font_size="20px",
                font_weight="800",
            ),
            display="flex",
            align_items="center",
            justify_content="center",
            width="44px",
            height="44px",
            flex_shrink="0",
            border_radius="999px",
            background_color=COLORS["accent"],
        ),
        rx.vstack(
            rx.heading(
                State.public_company_name,
                size="5",
                color=COLORS["text"],
                overflow_wrap="anywhere",
            ),
            rx.text(
                "Agendamento online",
                color=COLORS["muted"],
                size="2",
            ),
            align="start",
            spacing="0",
            min_width="0",
        ),
        align="center",
        spacing="3",
        width="100%",
    )


def _vitrine_share_card() -> rx.Component:
    """QR code + link público para compartilhar o salão."""
    return rx.box(
        rx.vstack(
            rx.heading("Compartilhar este salão", size="4", color=COLORS["text"]),
            rx.cond(
                State.public_company_qr != "",
                rx.image(
                    src=State.public_company_qr,
                    width="148px",
                    height="148px",
                    alt="QR code do link público do salão",
                ),
                rx.text(
                    "QR code indisponível no momento. Use o link abaixo.",
                    color=COLORS["muted"],
                    size="2",
                ),
            ),
            rx.text(
                "Aponte a câmera para o QR code ou copie o link:",
                color=COLORS["muted"],
                size="2",
            ),
            rx.text(
                State.vitrine_link,
                color=COLORS["accent_text"],
                size="2",
                word_break="break-all",
            ),
            rx.button(
                "Copiar link",
                on_click=State.copy_vitrine_link,
                style=BUTTON_STYLES["secondary"],
                height="40px",
                width={"initial": "100%", "sm": "auto"},
            ),
            rx.text(
                State.vitrine_copy_notice,
                role="status",
                color=COLORS["muted"],
                size="2",
            ),
            rx.divider(color=COLORS["border"]),
            rx.text(
                "Link direto de agendamento",
                color=COLORS["text"],
                size="3",
                weight="bold",
            ),
            rx.text(
                "Vai direto pra reserva. O QR code e o link acima "
                "mostram a página do salão.",
                color=COLORS["muted"],
                size="2",
                text_align="center",
            ),
            rx.text(
                State.direct_booking_link,
                color=COLORS["accent_text"],
                size="2",
                word_break="break-all",
            ),
            rx.button(
                "Copiar link direto",
                on_click=State.copy_direct_link,
                style=BUTTON_STYLES["secondary"],
                height="40px",
                width={"initial": "100%", "sm": "auto"},
            ),
            rx.text(
                State.direct_copy_notice,
                role="status",
                color=COLORS["muted"],
                size="2",
            ),
            align="center",
            spacing="3",
            width="100%",
        ),
        width="100%",
        padding=CARD_DEFAULT_PADDING,
        border=f"1px solid {COLORS['border']}",
        border_radius="12px",
        background_color=COLORS["surface"],
        box_shadow=SHADOWS["soft"],
    )


def public_company_page() -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.flex(
                rx.link(_brand(), href="/", underline="none"),
                rx.cond(
                    State.client_signed_in,
                    rx.link("Meus agendamentos", href="/meus-agendamentos"),
                    rx.fragment(),
                ),
                justify="between",
                align="center",
                width="100%",
            ),
            rx.cond(
                State.public_company_found & ~State.booking_direct,
                rx.vstack(
                    _vitrine_showcase(),
                    _vitrine_share_card(),
                    align="stretch",
                    spacing=PAGE_SECTION_GAP,
                    width="100%",
                ),
                rx.fragment(),
            ),
            rx.cond(
                State.public_company_found & State.booking_direct,
                _vitrine_direct_header(),
                rx.fragment(),
            ),
            rx.box(
                rx.vstack(
                    rx.cond(
                        State.public_company_found,
                        rx.vstack(
                            rx.heading(
                                "Agendar",
                                size="7",
                                color=COLORS["text"],
                                overflow_wrap="anywhere",
                            ),
                            rx.text(
                                "Escolha o serviço, o profissional, o dia e o "
                                "horário para fazer seu agendamento.",
                                color=COLORS["muted"],
                            ),
                            rx.cond(
                                State.booking_confirmed,
                                _booking_confirmation(),
                                _booking_flow(),
                            ),
                            align="stretch",
                            spacing="4",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.heading("Empresa", size="7", color=COLORS["text"]),
                            rx.text(
                                State.public_company_message,
                                color=COLORS["muted"],
                            ),
                            align="stretch",
                            spacing="4",
                        ),
                    ),
                    align="stretch",
                    width="100%",
                ),
                style={**PANEL_STYLE, "max_width": MAX_WIDTHS["client"]},
                id="agendar",
            ),
            rx.cond(
                State.public_company_found & ~State.booking_confirmed
                & ~State.booking_direct,
                rx.box(
                    rx.link(
                        rx.button(
                            "Agendar",
                            width="100%",
                            height="48px",
                            background_color=COLORS["accent"],
                            color=COLORS["surface"],
                            _hover={"background_color": COLORS["accent_hover"]},
                        ),
                        href="#agendar",
                        width="100%",
                        max_width=MAX_WIDTHS["client"],
                    ),
                    position="fixed",
                    bottom="0",
                    left="0",
                    right="0",
                    display="flex",
                    justify_content="center",
                    padding="12px 20px",
                    background_color=COLORS["surface"],
                    border_top=f"1px solid {COLORS['border']}",
                    z_index="10",
                ),
                rx.fragment(),
            ),
            rx.box(height="72px"),
            _legal_footer(),
            align="center",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["client"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


def delete_account_page() -> rx.Component:
    """Tela 'Excluir minha conta' (LGPD): confirmação e exclusão."""
    return rx.box(
        rx.vstack(
            rx.link(_brand(), href="/", underline="none"),
            rx.box(
                rx.vstack(
                    rx.heading(
                        "Excluir minha conta",
                        size={"initial": "6", "sm": "7"},
                        color=COLORS["text"],
                    ),
                    rx.cond(
                        State.delete_account_done,
                        rx.vstack(
                            rx.text(
                                State.delete_account_message,
                                color=COLORS["muted"],
                                line_height="1.6",
                            ),
                            rx.link(
                                "Voltar para a página inicial",
                                href="/",
                                color=COLORS["accent_text"],
                            ),
                            align="stretch",
                            spacing="3",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.text(
                                "A exclusão apaga os seus dados pessoais (nome, "
                                "e-mail, telefone e senha) e encerra o seu login "
                                "imediatamente. Ela é irreversível.",
                                color=COLORS["muted"],
                                line_height="1.6",
                            ),
                            rx.text(
                                "Se você é cliente, os seus agendamentos futuros "
                                "serão cancelados e os horários voltarão a ficar "
                                "livres. Os agendamentos passados serão "
                                "anonimizados: o salão continua vendo o "
                                "agendamento, mas sem saber que foi você.",
                                color=COLORS["muted"],
                                line_height="1.6",
                            ),
                            rx.text(
                                "Se você administra um salão, somente a sua conta "
                                "pessoal será excluída. O salão, os serviços, os "
                                "profissionais e os agendamentos serão "
                                "preservados, e o salão ficará sem administrador "
                                "até que a equipe do Talkia Time indique outra "
                                "pessoa.",
                                color=COLORS["muted"],
                                line_height="1.6",
                            ),
                            rx.flex(
                                rx.checkbox(
                                    "",
                                    checked=State.delete_confirmed,
                                    on_change=State.set_delete_confirmed,
                                    color_scheme="green",
                                    size="3",
                                ),
                                rx.text(
                                    "Entendi que a exclusão é irreversível e "
                                    "quero excluir a minha conta e os meus dados.",
                                    color=COLORS["muted"],
                                    size="2",
                                    line_height="1.6",
                                ),
                                align="start",
                                gap="3",
                                width="100%",
                            ),
                            error_callout(State.delete_account_message),
                            rx.button(
                                "Excluir minha conta e meus dados",
                                on_click=State.request_delete_account,
                                disabled=State.delete_account_loading,
                                width="100%",
                                size="3",
                                height="48px",
                                background_color=COLORS["error"],
                                color=COLORS["surface"],
                            ),
                            rx.link(
                                "Voltar para Meus agendamentos",
                                href="/meus-agendamentos",
                                color=COLORS["accent_text"],
                            ),
                            align="stretch",
                            spacing="4",
                            width="100%",
                        ),
                    ),
                    align="stretch",
                    spacing="4",
                    width="100%",
                ),
                style=CARD_STYLE,
            ),
            _legal_footer(),
            align="center",
            spacing=PAGE_SECTION_GAP,
            width="100%",
            max_width=MAX_WIDTHS["auth"],
        ),
        display="flex",
        justify_content="center",
        style=PAGE_STYLE,
    )


app = rx.App(
    stylesheets=[FONT_STYLESHEET],
    style=GLOBAL_STYLES,
)
app.add_page(index, route="/", title="Talkia Time")
app.add_page(
    client_signup_page,
    route="/clientes/cadastro",
    title="Criar conta de cliente",
    on_load=State.load_client_auth_page,
)
app.add_page(
    client_login_page,
    route="/clientes/login",
    title="Entrar como cliente",
    on_load=State.load_client_auth_page,
)
app.add_page(
    admin_signup_page,
    route="/admin/cadastro",
    title="Cadastrar empresa",
    on_load=State.clear_message,
)
app.add_page(
    admin_login_page,
    route="/admin/login",
    title="Entrar como administradora",
    on_load=State.clear_message,
)
app.add_page(
    admin_dashboard_page,
    route="/admin",
    title="Painel administrativo",
    on_load=State.load_admin_dashboard,
)
app.add_page(
    admin_services_page,
    route="/admin/servicos",
    title="Serviços da empresa",
    on_load=State.load_admin_services,
)
app.add_page(
    admin_professionals_page,
    route="/admin/profissionais",
    title="Profissionais da empresa",
    on_load=State.load_admin_professionals,
)
app.add_page(
    admin_hours_page,
    route="/admin/horarios",
    title="Horários de atendimento",
    on_load=State.load_admin_hours,
)
app.add_page(
    admin_agenda_page,
    route="/admin/agenda",
    title="Agenda do salão",
    on_load=State.load_admin_agenda,
)
app.add_page(
    admin_settings_page,
    route="/admin/configuracoes",
    title="Configurações da empresa",
    on_load=State.load_admin_settings,
)
app.add_page(
    client_appointments_page,
    route="/meus-agendamentos",
    title="Meus agendamentos",
    on_load=State.load_client_appointments,
)
app.add_page(
    salons_page,
    route="/saloes",
    title="Encontrar salões",
    on_load=State.load_salons,
)
app.add_page(
    client_appointments_page,
    route="/boas-vindas",
    title="Meus agendamentos",
    on_load=rx.redirect("/meus-agendamentos"),
)
app.add_page(
    public_company_page,
    route="/agendar/[identificador]",
    title="Página pública da empresa",
    on_load=State.load_public_company,
)
app.add_page(
    termos_page,
    route="/termos-de-uso",
    title="Termos de Uso — Talkia Time",
)
app.add_page(
    privacidade_page,
    route="/politica-de-privacidade",
    title="Política de Privacidade — Talkia Time",
)
app.add_page(
    delete_account_page,
    route="/excluir-conta",
    title="Excluir minha conta — Talkia Time",
    on_load=State.load_delete_account_page,
)
app.add_page(
    platform_login_page,
    route="/platform/login",
    title="Acesso da plataforma",
    on_load=PlatformState.load_login,
)
app.add_page(
    platform_home_page,
    route="/platform",
    title="Salões da plataforma",
    on_load=PlatformState.load_home,
)
app.add_page(
    platform_salon_page,
    route="/platform/saloes/[account_id]",
    title="Detalhe do salão",
    on_load=PlatformState.load_salon,
)
