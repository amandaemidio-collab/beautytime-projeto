"""Central configuration for the Xano API groups used by the frontend.

As URLs de cada grupo da API do Xano são lidas de variáveis de ambiente:

- ``BEAUTYTIME_XANO_AUTH_URL`` — grupo ``authentication``
- ``BEAUTYTIME_XANO_MEMBERS_URL`` — grupo ``members_accounts``
- ``BEAUTYTIME_XANO_CATALOG_URL`` — grupo ``catalogo``
- ``BEAUTYTIME_XANO_AGENDA_URL`` — grupo ``agenda``
- ``BEAUTYTIME_XANO_PLATFORM_URL`` — grupo ``platform``

Exemplo local (arquivo ``frontend/.env.example``; nunca versione valores
reais nem o arquivo ``.env``):

.. code-block:: bash

    export BEAUTYTIME_XANO_AUTH_URL="https://SEU-WORKSPACE.n7.xano.io/api:SEU-GRUPO-AUTH"
    # ... demais grupos

Fallback documentado: se uma variável não estiver definida, o código usa a
URL do ambiente de demonstração abaixo e imprime um aviso. O fallback existe
somente para que o projeto continue rodando localmente sem configuração
extra. Em produção, defina todas as variáveis e ative o modo estrito com
``BEAUTYTIME_REQUIRE_XANO_ENV=1`` — nesse modo, a falta de qualquer variável
interrompe a inicialização em vez de usar o fallback. O ideal, antes do
primeiro cliente pagante, é remover o fallback e as URLs de demonstração
deste arquivo.
"""

import os
import sys

_ENV_VARS = {
    "authentication": "BEAUTYTIME_XANO_AUTH_URL",
    "members_accounts": "BEAUTYTIME_XANO_MEMBERS_URL",
    "catalogo": "BEAUTYTIME_XANO_CATALOG_URL",
    "agenda": "BEAUTYTIME_XANO_AGENDA_URL",
    "platform": "BEAUTYTIME_XANO_PLATFORM_URL",
}

# Fallback de demonstração (ver o aviso no docstring). São URLs de grupo de
# API do Xano, sem senhas nem tokens; mesmo assim, não dependa delas em
# produção: defina as variáveis de ambiente.
_DEMO_FALLBACK_URLS = {
    "authentication": "https://x8ki-letl-twmt.n7.xano.io/api:2v0zlfeT",
    "members_accounts": "https://x8ki-letl-twmt.n7.xano.io/api:EYm7vjJ1",
    "catalogo": "https://x8ki-letl-twmt.n7.xano.io/api:beautytime-catalogo",
    "agenda": "https://x8ki-letl-twmt.n7.xano.io/api:beautytime-agenda",
    "platform": "https://x8ki-letl-twmt.n7.xano.io/api:beautytime-platform",
}


def _load_base_urls() -> dict[str, str]:
    """Read the Xano group URLs from the environment, with demo fallback."""
    require_env = os.environ.get("BEAUTYTIME_REQUIRE_XANO_ENV", "") == "1"
    urls: dict[str, str] = {}
    missing: list[str] = []
    for group, env_var in _ENV_VARS.items():
        value = os.environ.get(env_var, "").strip()
        if value:
            urls[group] = value
        elif require_env:
            missing.append(env_var)
        else:
            urls[group] = _DEMO_FALLBACK_URLS[group]
            missing.append(env_var)
    if missing and require_env:
        raise RuntimeError(
            "Variáveis de ambiente do Xano ausentes: "
            + ", ".join(missing)
            + ". Defina-as antes de iniciar o BeautyTime "
            "(ver frontend/.env.example)."
        )
    if missing:
        print(
            "AVISO: usando URL de demonstração do Xano para os grupos: "
            + ", ".join(
                group for group, var in _ENV_VARS.items() if var in missing
            )
            + ". Defina as variáveis de ambiente (ver frontend/.env.example).",
            file=sys.stderr,
        )
    return urls


API_BASE_URLS = _load_base_urls()


def backend_is_supabase() -> bool:
    """True quando BEAUTYTIME_BACKEND=supabase (migração do Xano).

    Nesse caso, ``api_url`` devolve uma URL ``supabase://grupo/caminho``
    e ``api_client`` despacha a chamada para o tradutor Supabase
    (``frontend/supabase_client.py``) em vez de chamar o Xano. Com
    qualquer outro valor, o comportamento é o de antes (Xano).
    """
    from frontend.supabase_config import BACKEND

    return BACKEND == "supabase"


def api_url(api_group: str, path: str) -> str:
    """Build a URL for an endpoint in a configured Xano API group."""
    if backend_is_supabase():
        return f"supabase://{api_group}/{path.lstrip('/')}"
    return f"{API_BASE_URLS[api_group].rstrip('/')}/{path.lstrip('/')}"
