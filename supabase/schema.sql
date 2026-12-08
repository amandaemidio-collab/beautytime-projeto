-- =====================================================================
-- BeautyTime — esquema Supabase (plano GRATUITO)
-- =====================================================================
-- Como usar: a Amanda cria o projeto gratuito em https://supabase.com
-- (ver docs/migracao-supabase.md) e roda este arquivo inteiro no
-- SQL Editor do Supabase. Nada aqui cobra nada: é Postgres + Auth +
-- PostgREST, tudo incluído no plano gratuito.
--
-- Decisões de migração (Xano -> Supabase):
-- * Tabelas de negócio usam `bigint generated always as identity` para
--   o `id`, porque o frontend Reflex exige id inteiro em todas as
--   respostas (ex.: `isinstance(item.get("id"), int)`).
-- * Só o vínculo com o login usa UUID: `profiles.id` referencia
--   `auth.users(id)`. O Supabase Auth substitui o login do Xano.
-- * As regras de negócio que precisam ser atômicas (reserva sem
--   sobreposição, cancelamento/remarcação com os prazos configurados
--   por empresa, cálculo do sinal, dashboard do dono) vivem em funções
--   Postgres SECURITY DEFINER
--   (`bt_*`), chamadas via PostgREST `/rpc/...`. O frontend só exibe
--   dados e chama a API — nenhuma regra fica no frontend.
-- * O isolamento por empresa é garantido por RLS em todas as tabelas.
-- * Horários sempre em `timestamptz`; o fuso do negócio é
--   America/Sao_Paulo (as funções convertem na comparação de datas).
-- =====================================================================

-- Extensões necessárias (disponíveis no Supabase gratuito).
create extension if not exists "pgcrypto";
create extension if not exists "btree_gist";  -- para a constraint de
-- exclusão de horários sobrepostos em professional_hours.

-- ---------------------------------------------------------------------
-- 1. Tabelas
-- ---------------------------------------------------------------------

-- Empresa / salão. `public_identifier` é o identificador do link
-- público /agendar/{identificador}.
create table if not exists public.accounts (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  name text not null,
  public_identifier text not null unique,
  description text,
  location text,
  deposit_mode text not null default 'percentual'
    check (deposit_mode in ('percentual', 'fixo', 'isento')),
  deposit_percent int not null default 30
    check (deposit_percent >= 0 and deposit_percent <= 100),
  deposit_fixed_cents int not null default 0
    check (deposit_fixed_cents >= 0),
  deposit_deadline_minutes int not null default 120
    check (deposit_deadline_minutes > 0),
  reschedule_min_hours int not null default 8
    check (reschedule_min_hours between 0 and 720),
  cancel_min_hours int not null default 8
    check (cancel_min_hours between 0 and 720),
  late_cancel_fee_cents int not null default 500
    check (late_cancel_fee_cents >= 0),
  pix_provider text not null default 'simulado',
  whatsapp_provider text not null default 'simulado',
  accepts_reservations boolean not null default true,
  constraint accounts_identifier_format
    check (public_identifier ~ '^[a-z0-9]+(-[a-z0-9]+)*$'
           and char_length(public_identifier) between 3 and 40)
);
create index if not exists accounts_created_at_idx
  on public.accounts (created_at desc);

-- Regras de remarcação/cancelamento POR EMPRESA (decisão da Amanda,
-- 08/12/2026): cada negócio define os próprios prazos e a taxa
-- informativa de cancelamento tardio nas suas configurações. Os valores
-- abaixo são só o padrão de quem ainda não configurou (o comportamento
-- histórico da plataforma: 8h e R$ 5,00). Idempotente para bancos que já
-- foram criados sem estas colunas.
alter table public.accounts
  add column if not exists reschedule_min_hours int not null default 8
    check (reschedule_min_hours between 0 and 720);
alter table public.accounts
  add column if not exists cancel_min_hours int not null default 8
    check (cancel_min_hours between 0 and 720);
alter table public.accounts
  add column if not exists late_cancel_fee_cents int not null default 500
    check (late_cancel_fee_cents >= 0);

-- Perfil do usuário logado (cliente, dono ou admin da plataforma).
-- O login em si é o Supabase Auth; aqui ficam os dados do domínio.
create table if not exists public.profiles (
  id uuid primary key references auth.users (id) on delete cascade,
  created_at timestamptz not null default now(),
  name text not null,
  email text not null,
  phone text,
  role text not null default 'client'
    check (role in ('client', 'admin', 'platform_admin')),
  account_id bigint references public.accounts (id) on delete set null,
  consent_accepted boolean not null default false,
  consent_at timestamptz,
  whatsapp_reminder_opt_in boolean not null default false,
  whatsapp_reminder_opt_in_at timestamptz,
  deleted_at timestamptz,
  constraint profiles_admin_has_account
    check (role <> 'admin' or account_id is not null),
  constraint profiles_client_no_account
    check (role <> 'client' or account_id is null)
);
create index if not exists profiles_account_idx on public.profiles (account_id);
create index if not exists profiles_email_idx on public.profiles (email);

-- Serviço oferecido por uma empresa.
create table if not exists public.services (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  account_id bigint not null references public.accounts (id) on delete cascade,
  name text not null,
  name_key text not null,
  duration_minutes int not null
    check (duration_minutes between 15 and 480 and duration_minutes % 15 = 0),
  price_cents int not null check (price_cents between 0 and 9999999),
  is_active boolean not null default true,
  deposit_mode text not null default 'percentual'
    check (deposit_mode in ('percentual', 'fixo', 'isento')),
  deposit_percent int not null default 30
    check (deposit_percent >= 0 and deposit_percent <= 100),
  deposit_fixed_cents int not null default 0
    check (deposit_fixed_cents >= 0),
  constraint services_name_unique_per_account
    unique (account_id, name_key)
);
create index if not exists services_account_idx on public.services (account_id);

-- Profissional de uma empresa.
create table if not exists public.professionals (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  account_id bigint not null references public.accounts (id) on delete cascade,
  name text not null,
  is_active boolean not null default true
);
create index if not exists professionals_account_idx
  on public.professionals (account_id);

-- Horário de atendimento de um profissional.
-- day_of_week: 0 = domingo ... 6 = sábado.
-- start_minute / end_minute: minutos desde 00:00.
create table if not exists public.professional_hours (
  id bigint generated always as identity primary key,
  professional_id bigint not null
    references public.professionals (id) on delete cascade,
  day_of_week int not null check (day_of_week between 0 and 6),
  start_minute int not null check (start_minute between 0 and 1439),
  end_minute int not null check (end_minute between 1 and 1440),
  constraint professional_hours_valid_range check (end_minute > start_minute),
  constraint professional_hours_no_overlap
    exclude using gist (
      professional_id with =,
      day_of_week with =,
      int4range(start_minute, end_minute) with &&
    )
);
create index if not exists professional_hours_professional_idx
  on public.professional_hours (professional_id);

-- Vínculo profissional <-> serviço (um profissional realiza o serviço).
create table if not exists public.professional_services (
  id bigint generated always as identity primary key,
  professional_id bigint not null
    references public.professionals (id) on delete cascade,
  service_id bigint not null
    references public.services (id) on delete cascade,
  constraint professional_service_unique
    unique (professional_id, service_id)
);
create index if not exists professional_services_service_idx
  on public.professional_services (service_id);

-- Agendamento. Os valores do serviço no momento da reserva são
-- copiados (service_name, duration, price) para o histórico não
-- mudar se o serviço for editado depois.
create table if not exists public.appointments (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  account_id bigint not null references public.accounts (id) on delete cascade,
  client_id uuid not null references public.profiles (id) on delete cascade,
  professional_id bigint not null
    references public.professionals (id) on delete restrict,
  service_id bigint not null references public.services (id) on delete restrict,
  starts_at timestamptz not null,
  ends_at timestamptz not null,
  status text not null default 'agendado'
    check (status in ('agendado', 'aguardando_sinal', 'cancelado', 'liberado', 'falta')),
  is_late_cancellation boolean not null default false,
  service_name text not null,
  service_duration_minutes int not null,
  service_price_cents int not null,
  deposit_amount_cents int not null default 0 check (deposit_amount_cents >= 0),
  deposit_status text not null default 'isento'
    check (deposit_status in ('pendente', 'pago', 'isento', 'vencido')),
  deposit_due_at timestamptz,
  deposit_paid_at timestamptz,
  deposit_provider_ref text,
  constraint appointments_valid_range check (ends_at > starts_at)
);
create index if not exists appointments_account_starts_idx
  on public.appointments (account_id, starts_at);
create index if not exists appointments_client_starts_idx
  on public.appointments (client_id, starts_at);
create index if not exists appointments_professional_starts_idx
  on public.appointments (professional_id, starts_at);
create index if not exists appointments_status_starts_idx
  on public.appointments (status, starts_at);
create index if not exists appointments_deposit_idx
  on public.appointments (deposit_status, deposit_due_at);

-- Cobrança do sinal via Pix de um agendamento.
create table if not exists public.deposit_payments (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  appointment_id bigint not null
    references public.appointments (id) on delete cascade,
  account_id bigint not null references public.accounts (id) on delete cascade,
  amount_cents int not null check (amount_cents >= 0),
  status text not null default 'pendente'
    check (status in ('pendente', 'pago', 'vencido')),
  provider text not null default 'simulado',
  provider_ref text,
  pix_copy_paste text,
  expires_at timestamptz,
  paid_at timestamptz
);
create index if not exists deposit_payments_appointment_idx
  on public.deposit_payments (appointment_id);

-- Registro de cada lembrete enviado (idempotência: um lembrete por
-- agendamento e canal).
create table if not exists public.reminder_logs (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  appointment_id bigint not null
    references public.appointments (id) on delete cascade,
  client_id uuid not null references public.profiles (id) on delete cascade,
  channel text not null default 'whatsapp',
  status text not null default 'enviado'
    check (status in ('enviado', 'simulado', 'falhou')),
  provider text not null default 'simulado',
  message_text text,
  sent_at timestamptz,
  constraint reminder_log_unique_per_appointment
    unique (appointment_id, channel)
);
create index if not exists reminder_logs_appointment_idx
  on public.reminder_logs (appointment_id);

-- Auditoria: quem fez o quê (cadastros e alterações da plataforma).
create table if not exists public.event_logs (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  user_id uuid references public.profiles (id) on delete set null,
  account_id bigint references public.accounts (id) on delete set null,
  action text,
  details jsonb
);
create index if not exists event_logs_account_idx
  on public.event_logs (account_id, created_at desc);

-- ---------------------------------------------------------------------
-- 2. RLS (Row Level Security) — isolamento por empresa
-- ---------------------------------------------------------------------

alter table public.accounts enable row level security;
alter table public.profiles enable row level security;
alter table public.services enable row level security;
alter table public.professionals enable row level security;
alter table public.professional_hours enable row level security;
alter table public.professional_services enable row level security;
alter table public.appointments enable row level security;
alter table public.deposit_payments enable row level security;
alter table public.reminder_logs enable row level security;
alter table public.event_logs enable row level security;

-- Função auxiliar: perfil do usuário logado (evita recursão nas policies).
create or replace function public.bt_my_profile()
returns public.profiles
language sql stable security definer
set search_path = public
as $$
  select * from public.profiles where id = auth.uid() limit 1;
$$;

create or replace function public.bt_is_platform_admin()
returns boolean
language sql stable security definer
set search_path = public
as $$
  select exists (
    select 1 from public.profiles
    where id = auth.uid() and role = 'platform_admin' and deleted_at is null
  );
$$;

-- Catálogo público: qualquer pessoa (sem login) vê empresas que aceitam
-- reservas e os serviços/profissionais/horários ativos delas.
create policy "public_accounts_read" on public.accounts
  for select using (accepts_reservations = true);
create policy "public_services_read" on public.services
  for select using (is_active = true);
create policy "public_professionals_read" on public.professionals
  for select using (is_active = true);
create policy "public_professional_hours_read" on public.professional_hours
  for select using (true);
create policy "public_professional_services_read" on public.professional_services
  for select using (true);

-- Dono da empresa: lê e escreve tudo da própria empresa.
create policy "admin_accounts_all" on public.accounts
  for all using (
    id = (select account_id from public.bt_my_profile())
  );
create policy "admin_services_all" on public.services
  for all using (
    account_id = (select account_id from public.bt_my_profile())
  );
create policy "admin_professionals_all" on public.professionals
  for all using (
    account_id = (select account_id from public.bt_my_profile())
  );
create policy "admin_professional_hours_all" on public.professional_hours
  for all using (
    professional_id in (
      select id from public.professionals
      where account_id = (select account_id from public.bt_my_profile())
    )
  );
create policy "admin_professional_services_all" on public.professional_services
  for all using (
    service_id in (
      select id from public.services
      where account_id = (select account_id from public.bt_my_profile())
    )
  );
create policy "admin_appointments_all" on public.appointments
  for all using (
    account_id = (select account_id from public.bt_my_profile())
  );
create policy "admin_deposit_payments_read" on public.deposit_payments
  for select using (
    account_id = (select account_id from public.bt_my_profile())
  );
create policy "admin_reminder_logs_read" on public.reminder_logs
  for select using (
    appointment_id in (
      select id from public.appointments
      where account_id = (select account_id from public.bt_my_profile())
    )
  );

-- Cliente: lê o próprio perfil e os próprios agendamentos.
create policy "profiles_own_read" on public.profiles
  for select using (id = auth.uid());
create policy "profiles_own_update" on public.profiles
  for update using (id = auth.uid()) with check (id = auth.uid());
create policy "client_appointments_read" on public.appointments
  for select using (client_id = auth.uid());
create policy "client_deposit_payments_read" on public.deposit_payments
  for select using (
    appointment_id in (
      select id from public.appointments where client_id = auth.uid()
    )
  );

-- Admin da plataforma: lê tudo (painel da plataforma — fase 2).
create policy "platform_admin_read_all" on public.accounts
  for select using (public.bt_is_platform_admin());
create policy "platform_admin_services_read" on public.services
  for select using (public.bt_is_platform_admin());
create policy "platform_admin_professionals_read" on public.professionals
  for select using (public.bt_is_platform_admin());
create policy "platform_admin_appointments_read" on public.appointments
  for select using (public.bt_is_platform_admin());
create policy "platform_admin_profiles_read" on public.profiles
  for select using (public.bt_is_platform_admin());
create policy "platform_admin_event_logs_read" on public.event_logs
  for select using (public.bt_is_platform_admin());

-- ---------------------------------------------------------------------
-- 3. Funções de negócio (RPC) — as regras ficam aqui, não no frontend
-- ---------------------------------------------------------------------

-- Cálculo do sinal: o serviço sobrescreve a empresa; sem definição,
-- vale o padrão de 30% com prazo de 2 horas.
create or replace function public.bt_calculate_deposit(
  p_account_id bigint, p_service_id bigint, p_price_cents int
)
returns jsonb
language plpgsql stable security definer
set search_path = public
as $$
declare
  v_mode text; v_percent int; v_fixed int; v_deadline int;
  v_amount int := 0; v_requires boolean := false;
begin
  select s.deposit_mode, s.deposit_percent, s.deposit_fixed_cents,
         a.deposit_deadline_minutes
    into v_mode, v_percent, v_fixed, v_deadline
    from public.services s
    join public.accounts a on a.id = s.account_id
   where s.id = p_service_id and s.account_id = p_account_id;
  if not found then
    raise exception 'service_not_found';
  end if;
  if v_mode = 'percentual' then
    v_amount := (p_price_cents * v_percent + 50) / 100;
  elsif v_mode = 'fixo' then
    v_amount := v_fixed;
  else
    v_amount := 0;
  end if;
  v_requires := v_amount > 0;
  return jsonb_build_object(
    'requires_payment', v_requires,
    'amount_cents', v_amount,
    'mode', v_mode,
    'deadline_minutes', v_deadline
  );
end;
$$;

-- Cadastro do dono + empresa em uma transação só. Chamado logo depois
-- do signUp do Supabase Auth, com o token do usuário recém-criado.
create or replace function public.bt_admin_signup(
  p_name text, p_phone text, p_company_name text,
  p_public_identifier text, p_description text, p_location text
)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_uid uuid := auth.uid();
  v_email text := (auth.jwt() ->> 'email');
  v_account_id bigint;
begin
  if v_uid is null then
    raise exception 'not_authenticated';
  end if;
  if exists (select 1 from public.profiles where id = v_uid) then
    raise exception 'profile_already_exists';
  end if;
  insert into public.accounts (name, public_identifier, description, location)
  values (p_company_name, lower(btrim(p_public_identifier)),
          nullif(btrim(p_description), ''), nullif(btrim(p_location), ''))
  returning id into v_account_id;
  insert into public.profiles
    (id, name, email, phone, role, account_id, consent_accepted, consent_at)
  values (v_uid, btrim(p_name), lower(btrim(v_email)), nullif(btrim(p_phone), ''),
          'admin', v_account_id, true, now());
  return jsonb_build_object(
    'account_id', v_account_id,
    'company', jsonb_build_object(
      'name', p_company_name, 'public_identifier', lower(btrim(p_public_identifier))
    )
  );
end;
$$;

-- Cadastro do perfil da cliente (role client), logo depois do signUp.
create or replace function public.bt_client_signup(
  p_name text, p_phone text, p_whatsapp_reminder_opt_in boolean
)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_uid uuid := auth.uid();
  v_email text := (auth.jwt() ->> 'email');
begin
  if v_uid is null then
    raise exception 'not_authenticated';
  end if;
  if exists (select 1 from public.profiles where id = v_uid) then
    raise exception 'profile_already_exists';
  end if;
  insert into public.profiles
    (id, name, email, phone, role, account_id,
     consent_accepted, consent_at,
     whatsapp_reminder_opt_in, whatsapp_reminder_opt_in_at)
  values (v_uid, btrim(p_name), lower(btrim(v_email)),
          nullif(btrim(p_phone), ''), 'client', null,
          true, now(),
          coalesce(p_whatsapp_reminder_opt_in, false),
          case when coalesce(p_whatsapp_reminder_opt_in, false) then now() end);
  return jsonb_build_object('ok', true);
end;
$$;

-- Horários livres de um dia (grade de 15 min, sem sobreposição).
-- Sem professional_id, vale qualquer profissional do serviço.
create or replace function public.bt_available_slots(
  p_identifier text, p_service_id bigint,
  p_professional_id bigint, p_date date
)
returns setof timestamptz
language plpgsql stable security definer
set search_path = public
as $$
declare
  v_account public.accounts;
  v_service public.services;
  v_dow int := extract(dow from p_date)::int;  -- 0 = domingo
  v_day_start timestamptz :=
    (p_date::timestamp at time zone 'America/Sao_Paulo');
  v_slot timestamptz;
  v_end timestamptz;
  v_prof record;
begin
  select * into v_account from public.accounts
   where public_identifier = lower(btrim(p_identifier));
  if not found then
    raise exception 'company_not_found';
  end if;
  select * into v_service from public.services
   where id = p_service_id and account_id = v_account.id and is_active;
  if not found then
    raise exception 'service_not_found';
  end if;
  -- Janela de agendamento: de 1h a partir de agora até 30 dias.
  if p_date < (now() at time zone 'America/Sao_Paulo')::date
     or p_date > ((now() at time zone 'America/Sao_Paulo')::date + 30) then
    return;
  end if;
  for v_prof in
    select pr.id from public.professionals pr
    join public.professional_services ps
      on ps.professional_id = pr.id and ps.service_id = p_service_id
    where pr.account_id = v_account.id and pr.is_active
      and (p_professional_id is null or pr.id = p_professional_id)
  loop
    for v_slot in
      select gs from generate_series(
        v_day_start,
        v_day_start + interval '1 day' - interval '15 minutes',
        interval '15 minutes'
      ) gs
      where exists (
        select 1 from public.professional_hours h
        where h.professional_id = v_prof.id and h.day_of_week = v_dow
          and (extract(hour from gs at time zone 'America/Sao_Paulo') * 60
               + extract(minute from gs at time zone 'America/Sao_Paulo'))
              between h.start_minute and h.end_minute - v_service.duration_minutes
      )
      and gs >= now() + interval '1 hour'
      and not exists (
        select 1 from public.appointments ap
        where ap.professional_id = v_prof.id
          and ap.status in ('agendado', 'aguardando_sinal')
          and ap.starts_at < gs + (v_service.duration_minutes || ' minutes')::interval
          and ap.ends_at > gs
      )
    loop
      return next v_slot;
    end loop;
  end loop;
  return;
end;
$$;

-- Dias com ao menos um horário livre na janela de 30 dias.
create or replace function public.bt_available_days(
  p_identifier text, p_service_id bigint, p_professional_id bigint
)
returns setof date
language plpgsql stable security definer
set search_path = public
as $$
declare
  v_day date;
  v_start date := (now() at time zone 'America/Sao_Paulo')::date;
begin
  for v_day in
    select d from generate_series(v_start, v_start + 30, interval '1 day') d
  loop
    if exists (
      select 1 from public.bt_available_slots(
        p_identifier, p_service_id, p_professional_id, v_day) limit 1
    ) then
      return next v_day;
    end if;
  end loop;
  return;
end;
$$;

-- Criar agendamento: revalida todas as regras dentro de uma transação.
-- Devolve o agendamento com os campos do sinal (ou isento).
create or replace function public.bt_create_appointment(
  p_identifier text, p_service_id bigint,
  p_professional_id bigint, p_starts_at timestamptz,
  p_whatsapp_reminder_opt_in boolean
)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_client public.profiles;
  v_account public.accounts;
  v_service public.services;
  v_prof_id bigint;
  v_ends timestamptz;
  v_deposit jsonb;
  v_amount int; v_status text := 'agendado'; v_dep_status text := 'isento';
  v_due timestamptz; v_appt public.appointments;
begin
  select * into v_client from public.profiles where id = auth.uid();
  if not found or v_client.role <> 'client' then
    raise exception 'client_required';
  end if;
  select * into v_account from public.accounts
   where public_identifier = lower(btrim(p_identifier));
  if not found then
    raise exception 'company_not_found';
  end if;
  select * into v_service from public.services
   where id = p_service_id and account_id = v_account.id and is_active;
  if not found then
    raise exception 'service_not_found';
  end if;
  if p_starts_at < now() + interval '1 hour'
     or p_starts_at > now() + interval '30 days' then
    raise exception 'appointment_time_out_of_range';
  end if;
  v_ends := p_starts_at + (v_service.duration_minutes || ' minutes')::interval;
  -- Escolhe o profissional: o informado, ou o primeiro livre do serviço.
  if p_professional_id is not null then
    select id into v_prof_id from public.professionals
     where id = p_professional_id and account_id = v_account.id and is_active
       and exists (select 1 from public.professional_services
                    where professional_id = p_professional_id
                      and service_id = p_service_id);
    if v_prof_id is null then
      raise exception 'professional_not_found';
    end if;
  else
    select pr.id into v_prof_id
      from public.professionals pr
      join public.professional_services ps
        on ps.professional_id = pr.id and ps.service_id = p_service_id
     where pr.account_id = v_account.id and pr.is_active
       and not exists (
         select 1 from public.appointments ap
          where ap.professional_id = pr.id
            and ap.status in ('agendado', 'aguardando_sinal')
            and ap.starts_at < v_ends and ap.ends_at > p_starts_at
       )
     order by pr.id limit 1;
    if v_prof_id is null then
      raise exception 'no_professional_available';
    end if;
  end if;
  -- Trava de sobreposição (a transação serializa a checagem + inserção).
  if exists (
    select 1 from public.appointments ap
     where ap.professional_id = v_prof_id
       and ap.status in ('agendado', 'aguardando_sinal')
       and ap.starts_at < v_ends and ap.ends_at > p_starts_at
  ) then
    raise exception 'slot_unavailable';
  end if;
  -- Horário dentro do atendimento do profissional no dia.
  if not exists (
    select 1 from public.professional_hours h
     where h.professional_id = v_prof_id
       and h.day_of_week = extract(dow from p_starts_at at time zone 'America/Sao_Paulo')::int
       and (extract(hour from p_starts_at at time zone 'America/Sao_Paulo') * 60
            + extract(minute from p_starts_at at time zone 'America/Sao_Paulo'))
           between h.start_minute
               and h.end_minute - v_service.duration_minutes
  ) then
    raise exception 'outside_working_hours';
  end if;
  v_deposit := public.bt_calculate_deposit(
    v_account.id, v_service.id, v_service.price_cents);
  v_amount := (v_deposit ->> 'amount_cents')::int;
  if (v_deposit ->> 'requires_payment')::boolean then
    v_status := 'aguardando_sinal';
    v_dep_status := 'pendente';
    v_due := now() + ((v_deposit ->> 'deadline_minutes')::int || ' minutes')::interval;
  end if;
  if p_whatsapp_reminder_opt_in is not null then
    update public.profiles
       set whatsapp_reminder_opt_in = p_whatsapp_reminder_opt_in,
           whatsapp_reminder_opt_in_at =
             case when p_whatsapp_reminder_opt_in then now() end
     where id = v_client.id;
  end if;
  insert into public.appointments (
    account_id, client_id, professional_id, service_id,
    starts_at, ends_at, status, service_name,
    service_duration_minutes, service_price_cents,
    deposit_amount_cents, deposit_status, deposit_due_at
  ) values (
    v_account.id, v_client.id, v_prof_id, v_service.id,
    p_starts_at, v_ends, v_status, v_service.name,
    v_service.duration_minutes, v_service.price_cents,
    v_amount, v_dep_status, v_due
  ) returning * into v_appt;
  if v_amount > 0 then
    insert into public.deposit_payments
      (appointment_id, account_id, amount_cents, status, provider, expires_at)
    values (v_appt.id, v_account.id, v_amount, 'pendente',
            v_account.pix_provider, v_due);
  end if;
  return jsonb_build_object(
    'id', v_appt.id,
    'account_id', v_appt.account_id,
    'client_id', v_appt.client_id,
    'professional_id', v_appt.professional_id,
    'service_id', v_appt.service_id,
    'starts_at', v_appt.starts_at,
    'ends_at', v_appt.ends_at,
    'status', v_appt.status,
    'service_name', v_appt.service_name,
    'service_duration_minutes', v_appt.service_duration_minutes,
    'service_price_cents', v_appt.service_price_cents,
    'deposit_amount_cents', v_appt.deposit_amount_cents,
    'deposit_status', v_appt.deposit_status,
    'deposit_due_at', v_appt.deposit_due_at,
    'deposit_provider', v_account.pix_provider,
    'deposit_pix_copy_paste', null,
    'deposit_simulated', (v_account.pix_provider = 'simulado'),
    'company_name', v_account.name,
    'public_identifier', v_account.public_identifier
  );
end;
$$;

-- Cancelar agendamento. O prazo que separa cancelamento gratuito de
-- tardio é o `cancel_min_hours` DA EMPRESA (padrão 8h): com menos do que
-- isso para o início, é tardio e exige confirmação explícita.
create or replace function public.bt_cancel_appointment(
  p_appointment_id bigint, p_confirm_late boolean
)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_appt public.appointments;
  v_account public.accounts;
  v_cancel_hours int;
  v_late boolean;
begin
  select * into v_appt from public.appointments
   where id = p_appointment_id and client_id = auth.uid()
     and status in ('agendado', 'aguardando_sinal');
  if not found then
    raise exception 'appointment_not_found';
  end if;
  select * into v_account from public.accounts
   where id = v_appt.account_id;
  v_cancel_hours := coalesce(v_account.cancel_min_hours, 8);
  v_late := v_appt.starts_at < now()
    + (v_cancel_hours || ' hours')::interval;
  if v_late and not coalesce(p_confirm_late, false) then
    raise exception 'late_cancellation_confirmation_required';
  end if;
  update public.appointments
     set status = 'cancelado', is_late_cancellation = v_late
   where id = v_appt.id;
  return jsonb_build_object(
    'id', v_appt.id,
    'status', 'cancelado',
    'is_late_cancellation', v_late,
    'cancel_min_hours', v_cancel_hours,
    'late_cancel_fee_cents', coalesce(v_account.late_cancel_fee_cents, 500),
    'message', 'appointment_cancelled'
  );
end;
$$;

-- Remarcar agendamento (autoatendimento da cliente). O prazo mínimo é o
-- `reschedule_min_hours` DA EMPRESA (padrão 8h): com menos do que isso
-- para o início original, a remarcação pelo app não é permitida — a
-- cliente fala com o salão.
-- O sinal já combinado não muda (valor, situação e prazo).
create or replace function public.bt_reschedule_appointment(
  p_appointment_id bigint, p_starts_at timestamptz
)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_appt public.appointments;
  v_account public.accounts;
  v_reschedule_hours int;
  v_ends timestamptz;
begin
  select * into v_appt from public.appointments
   where id = p_appointment_id and client_id = auth.uid()
     and status in ('agendado', 'aguardando_sinal');
  if not found then
    raise exception 'appointment_not_found';
  end if;
  select * into v_account from public.accounts
   where id = v_appt.account_id;
  v_reschedule_hours := coalesce(v_account.reschedule_min_hours, 8);
  if v_appt.starts_at < now()
     + (v_reschedule_hours || ' hours')::interval then
    raise exception 'reschedule_too_late';
  end if;
  if p_starts_at < now() + interval '1 hour'
     or p_starts_at > now() + interval '30 days' then
    raise exception 'appointment_time_out_of_range';
  end if;
  v_ends := p_starts_at
    + (v_appt.service_duration_minutes || ' minutes')::interval;
  if exists (
    select 1 from public.appointments ap
     where ap.professional_id = v_appt.professional_id
       and ap.id <> v_appt.id
       and ap.status in ('agendado', 'aguardando_sinal')
       and ap.starts_at < v_ends and ap.ends_at > p_starts_at
  ) then
    raise exception 'slot_unavailable';
  end if;
  if not exists (
    select 1 from public.professional_hours h
     where h.professional_id = v_appt.professional_id
       and h.day_of_week = extract(dow from p_starts_at at time zone 'America/Sao_Paulo')::int
       and (extract(hour from p_starts_at at time zone 'America/Sao_Paulo') * 60
            + extract(minute from p_starts_at at time zone 'America/Sao_Paulo'))
           between h.start_minute
               and h.end_minute - v_appt.service_duration_minutes
  ) then
    raise exception 'outside_working_hours';
  end if;
  update public.appointments
     set starts_at = p_starts_at, ends_at = v_ends
   where id = v_appt.id;
  return jsonb_build_object(
    'id', v_appt.id,
    'status', v_appt.status,
    'starts_at', p_starts_at,
    'ends_at', v_ends,
    'deposit_amount_cents', v_appt.deposit_amount_cents,
    'deposit_status', v_appt.deposit_status,
    'deposit_due_at', v_appt.deposit_due_at,
    'message', 'appointment_rescheduled'
  );
end;
$$;

-- Marcar falta: só o dono, só agendamento passado com situação
-- `agendado`. A falta conta no painel do dono (faltas nos últimos 30d).
create or replace function public.bt_mark_no_show(p_appointment_id bigint)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_account_id bigint := (select account_id from public.bt_my_profile());
  v_appt public.appointments;
begin
  if v_account_id is null then
    raise exception 'admin_required';
  end if;
  select * into v_appt from public.appointments
   where id = p_appointment_id and account_id = v_account_id
     and status = 'agendado' and starts_at < now();
  if not found then
    raise exception 'appointment_not_found';
  end if;
  update public.appointments set status = 'falta' where id = v_appt.id;
  return jsonb_build_object('id', v_appt.id, 'status', 'falta');
end;
$$;

-- Simulação do pagamento do sinal (só demonstração; desativar quando
-- ligar o provedor de Pix de verdade).
create or replace function public.bt_deposit_simulate(p_appointment_id bigint)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_appt public.appointments;
begin
  select * into v_appt from public.appointments
   where id = p_appointment_id and client_id = auth.uid()
     and status = 'aguardando_sinal' and deposit_status = 'pendente';
  if not found then
    raise exception 'appointment_not_found';
  end if;
  update public.appointments
     set status = 'agendado', deposit_status = 'pago', deposit_paid_at = now()
   where id = v_appt.id;
  update public.deposit_payments
     set status = 'pago', paid_at = now()
   where appointment_id = v_appt.id and status = 'pendente';
  return jsonb_build_object(
    'id', v_appt.id, 'status', 'agendado', 'deposit_status', 'pago'
  );
end;
$$;

-- Dashboard do dono: indicadores do salão.
-- Todos os números saem da mesma fonte (tabela appointments + cadastros),
-- então o painel bate com as listas. Chaves antigas mantidas.
create or replace function public.bt_owner_dashboard()
returns jsonb
language plpgsql stable security definer
set search_path = public
as $$
declare
  v_account_id bigint := (select account_id from public.bt_my_profile());
  v_today date := (now() at time zone 'America/Sao_Paulo')::date;
  v_now_local timestamp := now() at time zone 'America/Sao_Paulo';
  v_avail_minutes int := 0;
  v_booked_minutes int := 0;
  v_result jsonb;
begin
  if v_account_id is null then
    raise exception 'admin_required';
  end if;
  -- Minutos de atendimento de hoje (profissionais ativos) e minutos
  -- já ocupados por agendamentos ativos de hoje.
  select coalesce(sum(h.end_minute - h.start_minute), 0)::int
    into v_avail_minutes
    from public.professionals pr
    join public.professional_hours h on h.professional_id = pr.id
   where pr.account_id = v_account_id and pr.is_active
     and h.day_of_week = extract(dow from v_now_local)::int;
  select coalesce(
      sum(extract(epoch from (ap.ends_at - ap.starts_at)) / 60), 0)::int
    into v_booked_minutes
    from public.appointments ap
   where ap.account_id = v_account_id
     and (ap.starts_at at time zone 'America/Sao_Paulo')::date = v_today
     and ap.status in ('agendado', 'aguardando_sinal');
  select jsonb_build_object(
    'appointments_today', count(*) filter (
      where (starts_at at time zone 'America/Sao_Paulo')::date = v_today
        and status in ('agendado', 'aguardando_sinal')),
    'appointments_week', count(*) filter (
      where (starts_at at time zone 'America/Sao_Paulo')::date
            between v_today and v_today + 6
        and status in ('agendado', 'aguardando_sinal')),
    'estimated_revenue_cents', coalesce(sum(service_price_cents) filter (
      where status = 'agendado'
        and date_trunc('month', starts_at at time zone 'America/Sao_Paulo')
            = date_trunc('month', now() at time zone 'America/Sao_Paulo')), 0),
    'revenue_expected_cents', coalesce(sum(service_price_cents) filter (
      where status = 'agendado' and starts_at >= now()
        and date_trunc('month', starts_at at time zone 'America/Sao_Paulo')
            = date_trunc('month', now() at time zone 'America/Sao_Paulo')), 0),
    'revenue_realized_cents', coalesce(sum(service_price_cents) filter (
      where status = 'agendado' and starts_at < now()
        and date_trunc('month', starts_at at time zone 'America/Sao_Paulo')
            = date_trunc('month', now() at time zone 'America/Sao_Paulo')), 0),
    'cancellation_rate', case
      when count(*) filter (
        where starts_at >= now() - interval '30 days') = 0 then 0
      else count(*) filter (
        where status = 'cancelado'
          and starts_at >= now() - interval '30 days')::float
        / count(*) filter (where starts_at >= now() - interval '30 days')
    end,
    'occupancy_today', case
      when v_avail_minutes <= 0 then 0
      else least(v_booked_minutes::float / v_avail_minutes, 1)
    end,
    'free_minutes_today', greatest(v_avail_minutes - v_booked_minutes, 0),
    'no_shows_30d', count(*) filter (
      where status = 'falta' and starts_at >= now() - interval '30 days'),
    'cancellations_30d', count(*) filter (
      where status = 'cancelado'
        and starts_at >= now() - interval '30 days'),
    'late_cancellations_30d', count(*) filter (
      where status = 'cancelado' and is_late_cancellation
        and starts_at >= now() - interval '30 days'),
    'expired_deposits_30d', count(*) filter (
      where status = 'liberado'
        and starts_at >= now() - interval '30 days'),
    'new_clients_30d', (
      select count(*)::int from (
        select client_id from public.appointments
         where account_id = v_account_id and status <> 'cancelado'
         group by client_id
        having min(starts_at) >= now() - interval '30 days'
           and max(starts_at) >= now() - interval '30 days'
      ) n),
    'returning_clients_30d', (
      select count(*)::int from (
        select client_id from public.appointments
         where account_id = v_account_id and status <> 'cancelado'
         group by client_id
        having min(starts_at) < now() - interval '30 days'
           and max(starts_at) >= now() - interval '30 days'
      ) r),
    'top_services', coalesce((
      select jsonb_agg(row_to_json(t)) from (
        select service_name, count(*)::int as appointment_count
          from public.appointments
         where account_id = v_account_id
           and starts_at >= now() - interval '30 days'
           and status <> 'cancelado'
         group by service_name order by count(*) desc limit 5
      ) t), '[]'::jsonb),
    'revenue_by_service', coalesce((
      select jsonb_agg(row_to_json(t)) from (
        select service_name,
               sum(service_price_cents)::int as revenue_cents,
               count(*)::int as appointment_count
          from public.appointments
         where account_id = v_account_id and status = 'agendado'
           and starts_at >= now() - interval '30 days'
         group by service_name
         order by sum(service_price_cents) desc limit 5
      ) t), '[]'::jsonb),
    'revenue_by_professional', coalesce((
      select jsonb_agg(row_to_json(t)) from (
        select pr.name as professional_name,
               sum(ap.service_price_cents)::int as revenue_cents,
               count(*)::int as appointment_count
          from public.appointments ap
          join public.professionals pr on pr.id = ap.professional_id
         where ap.account_id = v_account_id and ap.status = 'agendado'
           and ap.starts_at >= now() - interval '30 days'
         group by pr.name
         order by sum(ap.service_price_cents) desc limit 5
      ) t), '[]'::jsonb),
    'upcoming_today', coalesce((
      select jsonb_agg(row_to_json(t)) from (
        select ap.id, ap.professional_id, ap.service_name,
               pr.name as professional_name, ap.starts_at, ap.ends_at
          from public.appointments ap
          join public.professionals pr on pr.id = ap.professional_id
         where ap.account_id = v_account_id
           and (ap.starts_at at time zone 'America/Sao_Paulo')::date = v_today
           and ap.status in ('agendado', 'aguardando_sinal')
         order by ap.starts_at limit 5
      ) t), '[]'::jsonb)
  ) into v_result
  from public.appointments where account_id = v_account_id;
  return v_result;
end;
$$;

-- Lembretes devidos: agendamentos confirmados de amanhã, de clientes
-- com opt-in e telefone, sem lembrete já registrado.
create or replace function public.bt_reminders_due()
returns setof jsonb
language sql stable security definer
set search_path = public
as $$
  select jsonb_build_object(
    'appointment_id', ap.id,
    'client_id', ap.client_id,
    'client_name', pf.name,
    'client_phone', pf.phone,
    'company_name', ac.name,
    'service_name', ap.service_name,
    'starts_at', ap.starts_at
  )
  from public.appointments ap
  join public.profiles pf on pf.id = ap.client_id
  join public.accounts ac on ac.id = ap.account_id
  where ap.status = 'agendado'
    and (ap.starts_at at time zone 'America/Sao_Paulo')::date
        = ((now() at time zone 'America/Sao_Paulo')::date + 1)
    and pf.whatsapp_reminder_opt_in = true
    and pf.phone is not null and btrim(pf.phone) <> ''
    and not exists (
      select 1 from public.reminder_logs rl
      where rl.appointment_id = ap.id and rl.channel = 'whatsapp'
    );
$$;

-- Registra o lembrete enviado (ou simulado / falhou).
create or replace function public.bt_mark_reminder_sent(
  p_appointment_id bigint, p_status text, p_message text, p_provider text
)
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_client uuid;
begin
  select client_id into v_client from public.appointments
   where id = p_appointment_id;
  if not found then
    raise exception 'appointment_not_found';
  end if;
  insert into public.reminder_logs
    (appointment_id, client_id, channel, status, provider, message_text, sent_at)
  values (p_appointment_id, v_client, 'whatsapp', p_status,
          coalesce(p_provider, 'simulado'), p_message, now())
  on conflict (appointment_id, channel) do nothing;
  return jsonb_build_object('ok', true);
end;
$$;

-- Libera horários com sinal vencido (roda no cron da VPS).
create or replace function public.bt_expire_unpaid_deposits()
returns int
language plpgsql security definer
set search_path = public
as $$
declare
  v_count int;
begin
  with expired as (
    update public.appointments
       set status = 'liberado', deposit_status = 'vencido'
     where status = 'aguardando_sinal'
       and deposit_status = 'pendente'
       and deposit_due_at < now()
    returning id
  )
  update public.deposit_payments
     set status = 'vencido'
   where appointment_id in (select id from expired) and status = 'pendente';
  select count(*) into v_count from public.appointments
   where status = 'liberado' and deposit_status = 'vencido';
  return v_count;
end;
$$;

-- Exclusão de conta (LGPD): cancela os futuros, anonimiza os passados.
-- A remoção do usuário do Auth é feita pelo painel do Supabase.
create or replace function public.bt_delete_account()
returns jsonb
language plpgsql security definer
set search_path = public
as $$
declare
  v_uid uuid := auth.uid();
  v_cancelled int := 0; v_anonymized int := 0;
begin
  if v_uid is null then
    raise exception 'not_authenticated';
  end if;
  update public.appointments
     set status = 'cancelado'
   where client_id = v_uid
     and status in ('agendado', 'aguardando_sinal')
     and starts_at > now();
  get diagnostics v_cancelled = row_count;
  -- Os agendamentos passados continuam apontando para o perfil, mas o
  -- perfil é anonimizado abaixo: o salão mantém o histórico, sem os
  -- dados pessoais da cliente.
  select count(*) into v_anonymized from public.appointments
   where client_id = v_uid and starts_at <= now();
  update public.profiles
     set name = 'Cliente excluído', email = 'excluido@beautytime.local',
         phone = null, whatsapp_reminder_opt_in = false,
         deleted_at = now()
   where id = v_uid;
  return jsonb_build_object(
    'cancelled_future_appointments', v_cancelled,
    'anonymized_past_appointments', v_anonymized
  );
end;
$$;

-- Permissões: anon e authenticated podem chamar as RPCs públicas.
grant execute on function public.bt_calculate_deposit(bigint, bigint, int)
  to anon, authenticated;
grant execute on function public.bt_available_slots(text, bigint, bigint, date)
  to anon, authenticated;
grant execute on function public.bt_available_days(text, bigint, bigint)
  to anon, authenticated;
grant execute on function
  public.bt_admin_signup(text, text, text, text, text, text)
  to authenticated;
grant execute on function
  public.bt_client_signup(text, text, boolean) to authenticated;
grant execute on function
  public.bt_create_appointment(text, bigint, bigint, timestamptz, boolean)
  to authenticated;
grant execute on function
  public.bt_cancel_appointment(bigint, boolean) to authenticated;
grant execute on function public.bt_deposit_simulate(bigint) to authenticated;
grant execute on function public.bt_owner_dashboard() to authenticated;
grant execute on function
  public.bt_reschedule_appointment(bigint, timestamptz) to authenticated;
grant execute on function public.bt_mark_no_show(bigint) to authenticated;
grant execute on function public.bt_delete_account() to authenticated;
-- Estas duas só o cron da VPS chama (com a service_role key): nunca
-- exponha a service_role key no frontend.
grant execute on function public.bt_reminders_due() to service_role;
grant execute on function
  public.bt_mark_reminder_sent(bigint, text, text, text) to service_role;
grant execute on function public.bt_expire_unpaid_deposits() to service_role;

-- Permissões de tabela (acrescentado em 05/12/2026 — faltava no esquema
-- original: sem o GRANT, o PostgREST devolve 42501 "permission denied
-- for table" mesmo com as políticas de RLS criadas).
grant select on public.accounts, public.services, public.professionals,
  public.professional_hours, public.professional_services to anon;
grant select, insert, update, delete on public.accounts, public.profiles,
  public.services, public.professionals, public.professional_hours,
  public.professional_services, public.appointments, public.deposit_payments,
  public.reminder_logs, public.event_logs to authenticated;
