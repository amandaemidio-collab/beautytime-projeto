"""Cliente do backend Supabase do BeautyTime.

Tradutor entre o frontend Reflex e o Supabase (PostgREST + Auth +
funções RPC do Postgres). Ele recebe as MESMAS rotas que o frontend
já chama no Xano (``grupo`` + ``caminho``) e devolve as MESMAS
respostas que o frontend já espera — por isso nenhuma tela precisou
mudar: a troca de backend é só a variável ``BEAUTYTIME_BACKEND``.

Como cada rota do Xano vira Supabase:

- Auth (cadastro/login/identidade) -> Supabase Auth (GoTrue REST)
  + tabela ``profiles`` + RPC ``bt_client_signup`` / ``bt_admin_signup``.
- Leitura de catálogo público -> PostgREST com a chave ``anon``.
- Agendamento, cancelamento, sinal e dashboard -> funções RPC
  ``bt_*`` (as regras ficam no banco, não no frontend).
- CRUD do dono (serviços, profissionais, horários) -> PostgREST com
  o token do usuário; o RLS garante o isolamento por empresa.
- Lembretes e liberação de sinal vencido -> ``supabase/reminders.py``
  (cron na VPS, com a service_role key). Não passam pelo frontend.

Formato das respostas: igual ao do Xano, porque o frontend valida
os campos (ex.: ``id`` inteiro, ``authToken`` e ``user_type`` no
login, ``company`` no cadastro do dono). As tabelas de negócio usam
``bigint`` justamente para o ``id`` continuar inteiro.

Rotas ainda NÃO migradas (fase 2, voltam erro 501): painel da
plataforma, redefinição de senha, magic link, e-mail de boas-vindas
e agente de demonstração. Com ``BEAUTYTIME_BACKEND=xano`` (padrão)
nada muda: essas rotas continuam no Xano.
"""

import json
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from frontend.supabase_config import SUPABASE_ANON_KEY, SUPABASE_URL

_REST = "/rest/v1"
_AUTH = "/auth/v1"

_NOT_MIGRATED = (
    "Esta função ainda usa o Xano e será migrada na fase 2. "
    "Volte o backend para BEAUTYTIME_BACKEND=xano para usá-la."
)


# ----------------------------------------------------------------------
# HTTP baixo nível (só stdlib, igual ao api_client.py)
# ----------------------------------------------------------------------

def _http(
    method: str,
    url: str,
    payload: dict | list | None = None,
    token: str | None = None,
    extra_headers: dict | None = None,
) -> tuple[int, object]:
    headers = {"Accept": "application/json", "apikey": SUPABASE_ANON_KEY}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    else:
        headers["Authorization"] = f"Bearer {SUPABASE_ANON_KEY}"
    if extra_headers:
        headers.update(extra_headers)
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=20) as response:
            raw = response.read()
            status = response.status
    except HTTPError as error:
        status = error.code
        raw = error.read()
    except (URLError, TimeoutError) as error:
        return 0, {"message": f"Não foi possível conectar ao Supabase: {error}"}
    if not raw:
        return status, {}
    try:
        return status, json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return status, {"message": "O Supabase retornou uma resposta inválida."}


def _rest(
    method: str,
    path: str,
    payload: dict | list | None = None,
    token: str | None = None,
    params: dict | None = None,
    prefer: str | None = None,
) -> tuple[int, object]:
    url = f"{SUPABASE_URL}{_REST}/{path.lstrip('/')}"
    if params:
        url += f"?{urlencode(params)}"
    headers = {}
    if prefer:
        headers["Prefer"] = prefer
    return _http(method, url, payload, token, headers)


def _rpc(
    name: str, args: dict, token: str | None = None
) -> tuple[int, object]:
    return _rest("POST", f"rpc/{name}", args, token)


def _auth(
    method: str,
    path: str,
    payload: dict | None = None,
    token: str | None = None,
) -> tuple[int, object]:
    return _http(method, f"{SUPABASE_URL}{_AUTH}/{path.lstrip('/')}", payload, token)


def _epoch_ms_to_iso(value: object) -> object:
    """Converte epoch (ms ou s) para ISO 8601 com fuso; o resto passa.

    O frontend monta os horários como epoch em milissegundos (int) —
    formato que o endpoint do Xano aceitava. As RPCs
    ``bt_create_appointment`` e ``bt_reschedule_appointment`` recebem
    ``timestamptz`` e o PostgREST rejeita número JSON nesse parâmetro
    (bug corrigido em 08/12/2026: TODA reserva falhava no backend
    Supabase). A conversão fica só nesta camada; o contrato com o
    frontend e com o modo Xano não muda.

    O critério de magnitude é o mesmo de ``_local_datetime`` no
    frontend.py: ``abs >= 100_000_000_000`` é milissegundos; abaixo
    disso, segundos. Strings (já em ISO) e ``None`` voltam como estão.
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    seconds = value / 1000 if abs(value) >= 100_000_000_000 else value
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


# ----------------------------------------------------------------------
# Identidade (perfil do usuário logado)
# ----------------------------------------------------------------------

def _profile(token: str) -> tuple[int, dict]:
    status, data = _rest(
        "GET", "profiles",
        token=token,
        params={"select": "id,name,email,phone,role,account_id,"
                "whatsapp_reminder_opt_in",
                "id": "eq." + _user_id(token)},
    )
    if status != 200 or not isinstance(data, list) or not data:
        return status, {}
    row = data[0]
    return 200, {
        "id": row.get("id"),
        "role": row.get("role", ""),
        "account_id": row.get("account_id"),
        "name": row.get("name", ""),
        "whatsapp_reminder_opt_in": bool(row.get("whatsapp_reminder_opt_in")),
    }


def _user_id(token: str) -> str:
    status, data = _auth("GET", "user", token=token)
    if status == 200 and isinstance(data, dict):
        return str(data.get("id", ""))
    return ""


def _identity(token: str) -> tuple[int, dict]:
    return _profile(token)


def _login(email: str, password: str, expected_role: str) -> tuple[int, dict]:
    status, data = _auth(
        "POST", "token?grant_type=password",
        {"email": email, "password": password},
    )
    if status != 200 or not isinstance(data, dict):
        message = data.get("message", "") if isinstance(data, dict) else ""
        if "Invalid login credentials" in str(message):
            return 401, {"message": "Invalid login credentials."}
        return status, data if isinstance(data, dict) else {"message": "Falha no login."}
    token = str(data.get("access_token", ""))
    if not token:
        return 401, {"message": "Invalid login credentials."}
    status, identity = _identity(token)
    if status != 200:
        return status, identity
    if identity.get("role") != expected_role:
        return 403, {"message": "A conta não corresponde ao fluxo de acesso escolhido."}
    return 200, {"authToken": token, "user_type": identity["role"]}


def _signup(
    name: str, email: str, password: str, phone: str
) -> tuple[int, dict, str]:
    """Cria o usuário no Supabase Auth. Devolve (status, data, token)."""
    status, data = _auth(
        "POST", "signup",
        {"email": email, "password": password,
         "data": {"name": name, "phone": phone}},
    )
    if status not in (200, 201) or not isinstance(data, dict):
        message = data.get("message", "") if isinstance(data, dict) else ""
        if "already registered" in str(message).lower():
            return 400, {"message": "User already registered."}, ""
        return status, data if isinstance(data, dict) else {}, ""
    token = ""
    session = data.get("session")
    if isinstance(session, dict):
        token = str(session.get("access_token", ""))
    if not token:
        # E-mail de confirmação ativo: o usuário precisa confirmar antes
        # de entrar. O frontend mostra a mensagem da API.
        return 200, {"message": "Confirme seu e-mail para ativar a conta."}, ""
    return status, data, token


# ----------------------------------------------------------------------
# Formatação das respostas (mesmo formato que o Xano devolve)
# ----------------------------------------------------------------------

# Regras de remarcação/cancelamento por empresa (decisão da Amanda,
# 08/12/2026): cada negócio define os próprios prazos nas configurações.
# Estes são só os padrões, usados quando a empresa ainda não configurou
# (ou quando o backend não devolve os campos, ex.: modo Xano).
DEFAULT_RESCHEDULE_MIN_HOURS = 8
DEFAULT_CANCEL_MIN_HOURS = 8
DEFAULT_LATE_CANCEL_FEE_CENTS = 500
MAX_POLICY_HOURS = 720

_POLICY_FIELDS = (
    "reschedule_min_hours", "cancel_min_hours", "late_cancel_fee_cents",
)


def _policy_int(acc: dict, field: str, default: int) -> int:
    value = acc.get(field) if isinstance(acc, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return value


def _validate_company_settings(
    payload: dict | None,
) -> tuple[dict | None, str]:
    """Valida os campos de política da empresa (PATCH admin/company).

    Devolve ``(campos_limpos, "")`` ou ``(None, mensagem_de_erro)``.
    Só os três campos de política são aceitos; qualquer outro é ignorado.
    """
    if not isinstance(payload, dict):
        return None, "Dados inválidos."
    clean: dict[str, int] = {}
    for field in ("reschedule_min_hours", "cancel_min_hours"):
        if field not in payload:
            continue
        value = payload.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            return None, "Os prazos devem ser números inteiros de horas."
        if value < 0 or value > MAX_POLICY_HOURS:
            return None, "Os prazos devem ficar entre 0 e 720 horas."
        clean[field] = value
    if "late_cancel_fee_cents" in payload:
        value = payload.get("late_cancel_fee_cents")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None, "A taxa de cancelamento tardio deve ser zero ou maior."
        clean["late_cancel_fee_cents"] = value
    if not clean:
        return None, "Nenhuma configuração foi informada."
    return clean, ""


def _appointment_view(row: dict, account: dict | None = None) -> dict:
    professional = row.get("professionals") or {}
    acc = account or row.get("accounts") or {}
    return {
        "id": row.get("id"),
        "account_id": row.get("account_id"),
        "client_id": row.get("client_id"),
        "professional_id": row.get("professional_id"),
        "professional_name": professional.get("name", "")
        if isinstance(professional, dict) else "",
        "service_id": row.get("service_id"),
        "service_name": row.get("service_name", ""),
        "service_duration_minutes": row.get("service_duration_minutes"),
        "service_price_cents": row.get("service_price_cents"),
        "starts_at": row.get("starts_at"),
        "ends_at": row.get("ends_at"),
        "status": row.get("status"),
        "is_late_cancellation": bool(row.get("is_late_cancellation")),
        "company_name": acc.get("name", "") if isinstance(acc, dict) else "",
        "public_identifier": acc.get("public_identifier", "")
        if isinstance(acc, dict) else "",
        "reschedule_min_hours": _policy_int(
            acc, "reschedule_min_hours", DEFAULT_RESCHEDULE_MIN_HOURS),
        "cancel_min_hours": _policy_int(
            acc, "cancel_min_hours", DEFAULT_CANCEL_MIN_HOURS),
        "late_cancel_fee_cents": _policy_int(
            acc, "late_cancel_fee_cents", DEFAULT_LATE_CANCEL_FEE_CENTS),
        "deposit_amount_cents": row.get("deposit_amount_cents", 0),
        "deposit_status": row.get("deposit_status", "isento"),
        "deposit_due_at": row.get("deposit_due_at"),
        "deposit_provider": "simulado",
        "deposit_pix_copy_paste": "",
        "deposit_simulated": True,
    }


def _client_appointments(token: str) -> tuple[int, object]:
    status, data = _rest(
        "GET", "appointments",
        token=token,
        params={
            "select": "*,accounts(name,public_identifier,"
                      "reschedule_min_hours,cancel_min_hours,"
                      "late_cancel_fee_cents),professionals(name)",
            "client_id": "eq." + _user_id(token),
            "order": "starts_at.asc",
        },
    )
    if status != 200 or not isinstance(data, list):
        return status, data
    return 200, [_appointment_view(row) for row in data]


# ----------------------------------------------------------------------
# Roteador: (grupo, caminho) do Xano -> Supabase
# ----------------------------------------------------------------------

def supabase_request(
    method: str,
    group: str,
    path: str,
    payload: dict | None = None,
    token: str | None = None,
    query: dict | None = None,
) -> tuple[int, object]:
    """Atende uma chamada do frontend no backend Supabase.

    ``group`` e ``path`` são os mesmos que o frontend passa para
    ``api_url`` no Xano. ``query`` são os parâmetros da URL.
    Devolve ``(status_http, corpo)`` no formato que o frontend espera.
    """
    query = query or {}
    parts = [p for p in path.split("/") if p]

    # ------------------------- autenticação -------------------------
    if group == "authentication" and parts == ["auth", "signup"] and method == "POST":
        payload = payload or {}
        status, _data, token = _signup(
            str(payload.get("name", "")), str(payload.get("email", "")),
            str(payload.get("password", "")), str(payload.get("phone", "")),
        )
        if status not in (200, 201) or not token:
            return status, _data
        status, data = _rpc("bt_client_signup", {
            "p_name": payload.get("name", ""),
            "p_phone": payload.get("phone", ""),
            "p_whatsapp_reminder_opt_in": bool(
                payload.get("whatsapp_reminder_opt_in", False)),
        }, token)
        if status != 200:
            return status, {"message": "Não foi possível criar o perfil."}
        return 200, {"authToken": token, "user_type": "client"}

    if group == "authentication" and parts == ["auth", "login"] and method == "POST":
        payload = payload or {}
        return _login(str(payload.get("email", "")),
                      str(payload.get("password", "")), "client")

    if group == "authentication" and parts == ["auth", "admin", "signup"] \
            and method == "POST":
        payload = payload or {}
        status, _data, token = _signup(
            str(payload.get("name", "")), str(payload.get("email", "")),
            str(payload.get("password", "")), str(payload.get("phone", "")),
        )
        if status not in (200, 201) or not token:
            return status, _data
        status, data = _rpc("bt_admin_signup", {
            "p_name": payload.get("name", ""),
            "p_phone": payload.get("phone", ""),
            "p_company_name": payload.get("company_name", ""),
            "p_public_identifier": payload.get("public_identifier", ""),
            "p_description": payload.get("description", ""),
            "p_location": payload.get("location", ""),
        }, token)
        if status != 200:
            message = data.get("message", "") if isinstance(data, dict) else ""
            if "duplicate key" in str(message) or "public_identifier" in str(message):
                return 400, {"message": "public identifier already in use"}
            return status, {"message": "Não foi possível criar a empresa."}
        company = data.get("company", {}) if isinstance(data, dict) else {}
        return 200, {
            "authToken": token, "user_type": "admin", "company": company,
        }

    if group == "authentication" and parts == ["auth", "admin", "login"] \
            and method == "POST":
        payload = payload or {}
        return _login(str(payload.get("email", "")),
                      str(payload.get("password", "")), "admin")

    if group == "authentication" and parts == ["auth", "platform", "login"] \
            and method == "POST":
        payload = payload or {}
        return _login(str(payload.get("email", "")),
                      str(payload.get("password", "")), "platform_admin")

    if group == "authentication" and parts == ["auth", "me"] and method == "GET":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _identity(token)

    if group == "authentication":
        return 501, {"message": _NOT_MIGRATED}

    # ------------------------- empresa pública -------------------------
    if group == "members_accounts" and parts == ["company", "public"] \
            and method == "GET":
        identifier = str(query.get("public_identifier", [""])[0])
        status, data = _rest("GET", "accounts", params={
            "select": "name,public_identifier,description,location,"
                      "reschedule_min_hours,cancel_min_hours,"
                      "late_cancel_fee_cents",
            "public_identifier": f"eq.{identifier.lower()}",
            "limit": "1",
        })
        if status != 200 or not isinstance(data, list) or not data:
            return 404, {"message": "Company not found."}
        return 200, data[0]

    # ------------- configurações da empresa (dono logado) -------------
    if group == "members_accounts" and parts == ["admin", "company"] \
            and method in ("GET", "PATCH"):
        if not token:
            return 401, {"message": "Invalid login credentials."}
        status, identity = _identity(token)
        if status != 200:
            return status, identity
        if identity.get("role") != "admin":
            return 403, {"message": "Apenas o dono da empresa."}
        account_id = identity["account_id"]
        if method == "GET":
            status, data = _rest("GET", "accounts", token=token, params={
                "select": "name,public_identifier,description,location,"
                          "reschedule_min_hours,cancel_min_hours,"
                          "late_cancel_fee_cents",
                "id": f"eq.{account_id}",
                "limit": "1",
            })
            if status != 200 or not isinstance(data, list) or not data:
                return 404, {"message": "Company not found."}
            return 200, data[0]
        clean, error = _validate_company_settings(payload)
        if clean is None:
            return 400, {"message": error}
        status, data = _rest("PATCH", "accounts", clean, token,
                             params={"id": f"eq.{account_id}"},
                             prefer="return=representation")
        if status == 200 and isinstance(data, list) and data:
            return 200, data[0]
        return status, data

    if group == "members_accounts" and parts == ["public", "accounts"] \
            and method == "GET":
        status, data = _rest("GET", "accounts", params={
            "select": "name,description,location,public_identifier,"
                      "services(name,duration_minutes,price_cents)",
            "accepts_reservations": "eq.true",
            "services.is_active": "eq.true",
            "order": "name.asc",
        })
        if status != 200 or not isinstance(data, list):
            return status, data
        salons = []
        for row in data:
            services = [
                {"name": s.get("name"),
                 "duration_minutes": s.get("duration_minutes"),
                 "price_cents": s.get("price_cents")}
                for s in (row.get("services") or [])
                if isinstance(s, dict)
            ]
            if not services:
                continue
            salons.append({
                "name": row.get("name"),
                "description": row.get("description"),
                "location": row.get("location"),
                "public_identifier": row.get("public_identifier"),
                "services": services,
            })
        return 200, salons

    if group == "members_accounts" and parts == ["user", "me"] \
            and method == "DELETE":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _rpc("bt_delete_account", {}, token)

    if group == "members_accounts":
        return 501, {"message": _NOT_MIGRATED}

    # ------------------------- catálogo -------------------------
    if group == "catalogo" and parts == ["public", "services"] \
            and method == "GET":
        identifier = str(query.get("public_identifier", [""])[0])
        status, data = _rest("GET", "accounts", params={
            "select": "id",
            "public_identifier": f"eq.{identifier.lower()}",
            "limit": "1",
        })
        if status != 200 or not isinstance(data, list) or not data:
            return 404, {"message": "Company not found."}
        account_id = data[0]["id"]
        status, services = _rest("GET", "services", params={
            "select": "id,name,duration_minutes,price_cents",
            "account_id": f"eq.{account_id}",
            "is_active": "eq.true",
            "order": "name.asc",
        })
        return status, services

    if group == "catalogo" and parts == ["admin", "dashboard"] \
            and method == "GET":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _rpc("bt_owner_dashboard", {}, token)

    if group == "catalogo" and parts == ["admin", "services"] \
            and method == "GET":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        status, identity = _identity(token)
        if status != 200:
            return status, identity
        status, company = _rest("GET", "accounts", token=token, params={
            "select": "name,public_identifier",
            "id": f"eq.{identity['account_id']}",
            "limit": "1",
        })
        status, services = _rest("GET", "services", token=token, params={
            "select": "id,account_id,name,duration_minutes,price_cents,"
                      "is_active,deposit_mode,deposit_percent,"
                      "deposit_fixed_cents",
            "account_id": f"eq.{identity['account_id']}",
            "order": "name.asc",
        })
        if status != 200:
            return status, services
        company_row = company[0] if isinstance(company, list) and company else {}
        return 200, {"company": company_row, "services": services}

    if group == "catalogo" and parts == ["admin", "services"] \
            and method == "POST":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        status, identity = _identity(token)
        if status != 200:
            return status, identity
        payload = dict(payload or {})
        payload["account_id"] = identity["account_id"]
        payload["name_key"] = str(payload.get("name", "")).strip().lower()
        return _rest("POST", "services", payload, token,
                     prefer="return=representation")

    if group == "catalogo" and len(parts) == 3 \
            and parts[:2] == ["admin", "services"] and method == "PATCH":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        service_id = parts[2]
        return _rest("PATCH", "services", payload, token,
                     params={"id": f"eq.{service_id}"},
                     prefer="return=representation")

    if group == "catalogo" and len(parts) == 4 \
            and parts[:2] == ["admin", "services"] \
            and parts[3] == "status" and method == "PATCH":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        service_id = parts[2]
        status, data = _rest("PATCH", "services", payload, token,
                             params={"id": f"eq.{service_id}"},
                             prefer="return=representation")
        if status == 200 and isinstance(data, list) and data:
            return 200, data[0]
        return status, data

    if group == "catalogo" and parts == ["admin", "professionals"] \
            and method == "GET":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        status, identity = _identity(token)
        if status != 200:
            return status, identity
        account_id = identity["account_id"]
        status, professionals = _rest("GET", "professionals", token=token,
                                      params={
                                          "account_id": f"eq.{account_id}",
                                          "order": "name.asc"})
        status, services = _rest("GET", "services", token=token, params={
            "select": "id,name", "account_id": f"eq.{account_id}",
            "order": "name.asc"})
        status, links = _rest("GET", "professional_services", token=token,
                              params={
                                  "select": "professional_id,service_id",
                                  "service_id": f"in.({','.join(str(s['id']) for s in services)})"
                                  if isinstance(services, list) and services else "in.(0)"})
        if status != 200:
            return status, professionals
        return 200, {
            "professionals": professionals if isinstance(professionals, list) else [],
            "services": services if isinstance(services, list) else [],
            "service_associations": links if isinstance(links, list) else [],
        }

    if group == "catalogo" and parts == ["admin", "professionals"] \
            and method == "POST":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        status, identity = _identity(token)
        if status != 200:
            return status, identity
        payload = dict(payload or {})
        payload["account_id"] = identity["account_id"]
        service_ids = payload.pop("service_ids", None)
        status, data = _rest("POST", "professionals", payload, token,
                             prefer="return=representation")
        if status not in (200, 201) or not isinstance(data, list) or not data:
            return status, data
        professional = data[0]
        if service_ids:
            for service_id in service_ids:
                _rest("POST", "professional_services",
                      {"professional_id": professional["id"],
                       "service_id": service_id}, token)
        return 201, professional

    if group == "catalogo" and len(parts) == 3 \
            and parts[:2] == ["admin", "professionals"] and method == "PATCH":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        professional_id = parts[2]
        payload = dict(payload or {})
        service_ids = payload.pop("service_ids", None)
        status, data = _rest("PATCH", "professionals", payload, token,
                             params={"id": f"eq.{professional_id}"},
                             prefer="return=representation")
        if service_ids is not None:
            _rest("DELETE", "professional_services", token=token,
                  params={"professional_id": f"eq.{professional_id}"})
            for service_id in service_ids:
                _rest("POST", "professional_services",
                      {"professional_id": int(professional_id),
                       "service_id": service_id}, token)
        if status == 200 and isinstance(data, list) and data:
            return 200, data[0]
        return status, data

    if group == "catalogo" and len(parts) == 4 \
            and parts[:2] == ["admin", "professionals"] \
            and parts[3] == "status" and method == "PATCH":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        professional_id = parts[2]
        status, data = _rest("PATCH", "professionals", payload, token,
                             params={"id": f"eq.{professional_id}"},
                             prefer="return=representation")
        if status == 200 and isinstance(data, list) and data:
            return 200, data[0]
        return status, data

    if group == "catalogo":
        return 501, {"message": _NOT_MIGRATED}

    # ------------------------- agenda -------------------------
    if group == "agenda" and len(parts) == 5 \
            and parts[0] == "public" and parts[2] == "services" \
            and parts[4] == "professionals" and method == "GET":
        identifier, service_id = parts[1], parts[3]
        status, data = _rest("GET", "professional_services", params={
            "select": "professionals(id,name,is_active)",
            "service_id": f"eq.{service_id}",
        })
        if status != 200 or not isinstance(data, list):
            return status, data
        # Filtra pelo salão do identificador (o vínculo já é por serviço).
        professionals = []
        for link in data:
            prof = link.get("professionals") or {}
            if isinstance(prof, dict) and prof.get("is_active"):
                professionals.append(
                    {"id": prof.get("id"), "name": prof.get("name")})
        return 200, professionals

    if group == "agenda" and len(parts) == 3 \
            and parts[0] == "public" and parts[2] == "available_days" \
            and method == "GET":
        identifier = parts[1]
        service_id = int(query.get("service_id", ["0"])[0])
        professional_id = query.get("professional_id", [None])[0]
        status, data = _rpc("bt_available_days", {
            "p_identifier": identifier,
            "p_service_id": service_id,
            "p_professional_id": (int(professional_id)
                                  if professional_id else None),
        })
        if status != 200 or not isinstance(data, list):
            return status, data
        return 200, [str(day) for day in data]

    if group == "agenda" and len(parts) == 3 \
            and parts[0] == "public" and parts[2] == "availability" \
            and method == "GET":
        identifier = parts[1]
        service_id = int(query.get("service_id", ["0"])[0])
        professional_id = query.get("professional_id", [None])[0]
        date = str(query.get("appointment_date", [""])[0])
        status, data = _rpc("bt_available_slots", {
            "p_identifier": identifier,
            "p_service_id": service_id,
            "p_professional_id": (int(professional_id)
                                  if professional_id else None),
            "p_date": date,
        })
        if status != 200 or not isinstance(data, list):
            return status, data
        return 200, [{"starts_at": str(slot)} for slot in data]

    if group == "agenda" and parts == ["client", "appointments"] \
            and method == "GET":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _client_appointments(token)

    if group == "agenda" and parts == ["client", "appointments"] \
            and method == "POST":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        payload = payload or {}
        professional_id = payload.get("professional_id")
        return _rpc("bt_create_appointment", {
            "p_identifier": payload.get("identifier", ""),
            "p_service_id": payload.get("service_id"),
            "p_professional_id": (int(professional_id)
                                  if professional_id is not None else None),
            "p_starts_at": _epoch_ms_to_iso(payload.get("starts_at")),
            "p_whatsapp_reminder_opt_in":
                payload.get("whatsapp_reminder_opt_in"),
        }, token)

    if group == "agenda" and len(parts) == 4 \
            and parts[:2] == ["client", "appointments"] \
            and parts[3] == "cancel" and method == "PATCH":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _rpc("bt_cancel_appointment", {
            "p_appointment_id": int(parts[2]),
            "p_confirm_late": bool((payload or {}).get(
                "confirm_late_cancellation", False)),
        }, token)

    if group == "agenda" and len(parts) == 4 \
            and parts[:2] == ["client", "appointments"] \
            and parts[3] == "reschedule" and method == "PATCH":
        # Remarcação: o prazo mínimo é o `reschedule_min_hours` da
        # empresa (padrão 8h), aplicado no backend por
        # bt_reschedule_appointment.
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _rpc("bt_reschedule_appointment", {
            "p_appointment_id": int(parts[2]),
            "p_starts_at": _epoch_ms_to_iso((payload or {}).get("starts_at")),
        }, token)

    if group == "agenda" and len(parts) == 4 \
            and parts[:2] == ["admin", "appointments"] \
            and parts[3] == "no-show" and method == "POST":
        # Marcar falta (Talkia Time v3): só o dono, via bt_mark_no_show.
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _rpc("bt_mark_no_show", {
            "p_appointment_id": int(parts[2]),
        }, token)

    if group == "agenda" and len(parts) == 4 \
            and parts[:2] == ["client", "appointments"] \
            and parts[3] == "deposit" and method == "POST":
        # O sinal é criado junto com a reserva (bt_create_appointment).
        # Aqui só devolve a cobrança atual do agendamento.
        if not token:
            return 401, {"message": "Invalid login credentials."}
        status, data = _rest("GET", "deposit_payments", token=token, params={
            "select": "id,appointment_id,amount_cents,status,provider,"
                      "pix_copy_paste,expires_at",
            "appointment_id": f"eq.{parts[2]}",
            "order": "created_at.desc",
            "limit": "1",
        })
        if status == 200 and isinstance(data, list) and data:
            return 200, data[0]
        return status, data

    if group == "agenda" and len(parts) == 5 \
            and parts[:2] == ["client", "appointments"] \
            and parts[3] == "deposit" and parts[4] == "simulate" \
            and method == "POST":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        return _rpc("bt_deposit_simulate",
                    {"p_appointment_id": int(parts[2])}, token)

    if group == "agenda" and parts == ["admin", "appointments"] \
            and method == "GET":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        status, identity = _identity(token)
        if status != 200:
            return status, identity
        date = str(query.get("appointment_date", [""])[0])
        params = {
            "select": "*,accounts(name,public_identifier),"
                      "professionals(name),profiles!appointments_client_id_fkey(name)",
            "account_id": f"eq.{identity['account_id']}",
            "starts_at": f"gte.{date}T00:00:00-03:00",
            "order": "starts_at.asc",
        }
        professional_id = query.get("professional_id", [None])[0]
        if professional_id:
            params["professional_id"] = f"eq.{professional_id}"
        status, data = _rest("GET", "appointments", token=token, params=params)
        if status != 200 or not isinstance(data, list):
            return status, data
        items = []
        for row in data:
            if str(row.get("starts_at", ""))[:10] != date:
                continue
            view = _appointment_view(row)
            profile = row.get("profiles") or {}
            view["client_name"] = profile.get("name", "") \
                if isinstance(profile, dict) else ""
            items.append(view)
        return 200, items

    if group == "agenda" and len(parts) >= 4 \
            and parts[:2] == ["admin", "professionals"] \
            and parts[3] == "hours":
        if not token:
            return 401, {"message": "Invalid login credentials."}
        professional_id = parts[2]
        if method == "GET":
            return _rest("GET", "professional_hours", token=token, params={
                "professional_id": f"eq.{professional_id}",
                "order": "day_of_week.asc,start_minute.asc",
            })
        if method == "POST" and len(parts) == 4:
            payload = dict(payload or {})
            payload["professional_id"] = int(professional_id)
            return _rest("POST", "professional_hours", payload, token,
                         prefer="return=representation")
        if method == "POST" and len(parts) == 5 and parts[4] == "bulk":
            created = []
            for item in (payload or {}).get("hours", []):
                item = dict(item)
                item["professional_id"] = int(professional_id)
                status, data = _rest(
                    "POST", "professional_hours", item, token,
                    prefer="return=representation")
                if status not in (200, 201):
                    return status, data
                if isinstance(data, list):
                    created.extend(data)
            return 201, created
        if method == "PATCH" and len(parts) == 5:
            hour_id = parts[4]
            status, data = _rest("PATCH", "professional_hours", payload,
                                 token, params={"id": f"eq.{hour_id}"},
                                 prefer="return=representation")
            if status == 200 and isinstance(data, list) and data:
                return 200, data[0]
            return status, data
        if method == "DELETE" and len(parts) == 5:
            hour_id = parts[4]
            return _rest("DELETE", "professional_hours", token=token,
                         params={"id": f"eq.{hour_id}"})

    if group == "agenda":
        return 501, {"message": _NOT_MIGRATED}

    # ------------------------- plataforma (fase 2) -------------------------
    if group == "platform":
        return 501, {"message": _NOT_MIGRATED}

    return 404, {"message": "Rota desconhecida."}


def dispatch_supabase_url(
    method: str,
    url: str,
    payload: dict | None = None,
    token: str | None = None,
) -> tuple[int, object]:
    """Atende uma URL ``supabase://grupo/caminho?query``.

    É o ponto de entrada usado por ``api_client.py`` quando
    ``BEAUTYTIME_BACKEND=supabase``.
    """
    parsed = urlparse(url)
    group = parsed.netloc
    path = parsed.path.lstrip("/")
    query = parse_qs(parsed.query)
    return supabase_request(method, group, path, payload, token, query)
