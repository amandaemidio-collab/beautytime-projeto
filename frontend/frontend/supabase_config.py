"""Configuração do backend Supabase do BeautyTime.

Lê as variáveis de ambiente do projeto Supabase (plano gratuito):

- ``BEAUTYTIME_BACKEND`` — ``"xano"`` (padrão, o backend atual) ou
  ``"supabase"`` (o novo backend, após a migração).
- ``BEAUTYTIME_SUPABASE_URL`` — URL do projeto, ex.:
  ``https://abcdefgh.supabase.co``.
- ``BEAUTYTIME_SUPABASE_ANON_KEY`` — chave ``anon`` (pública) do
  projeto. Ela vai no frontend: é segura expor, porque o acesso aos
  dados é limitado pelo RLS do banco.

A chave ``service_role`` NUNCA vai para o frontend nem para este
arquivo: ela só é usada pelo script de lembretes que roda no servidor
(``supabase/reminders.py``), como variável de ambiente da VPS.
"""

import os

BACKEND = os.environ.get("BEAUTYTIME_BACKEND", "xano").strip().lower()

SUPABASE_URL = os.environ.get("BEAUTYTIME_SUPABASE_URL", "").strip()
SUPABASE_ANON_KEY = os.environ.get("BEAUTYTIME_SUPABASE_ANON_KEY", "").strip()


def supabase_configured() -> bool:
    """True quando o backend Supabase está selecionado e configurado."""
    return BACKEND == "supabase" and bool(SUPABASE_URL) and bool(SUPABASE_ANON_KEY)
