begin;

insert into storage.buckets (id, name, public, file_size_limit)
values ('qr-private-files', 'qr-private-files', false, 52428800)
on conflict (id) do update set public = false, file_size_limit = excluded.file_size_limit;

-- Even a permissive policy elsewhere in the project cannot open this bucket to clients.
create policy qr_files_deny_clients on storage.objects
as restrictive for all to anon, authenticated
using (bucket_id <> 'qr-private-files') with check (bucket_id <> 'qr-private-files');

create table public.qr_shared_files (
    id uuid primary key,
    owner_id uuid not null references auth.users (id) on delete restrict,
    share_token text not null unique check (share_token ~ '^[A-Za-z0-9_-]{43}$'),
    original_name text not null,
    display_name text not null,
    mime_type text not null,
    size_bytes bigint not null check (size_bytes between 1 and 52428800),
    password_hash text,
    max_downloads integer check (max_downloads between 1 and 1000000),
    download_count bigint not null default 0 check (download_count >= 0),
    expires_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz not null default now(),
    state text not null default 'staging' check (state in ('staging', 'ready', 'deleting'))
);

create index qr_files_owner_created on public.qr_shared_files (owner_id, created_at desc, id);

create table public.qr_access_grants (
    id uuid primary key,
    file_id uuid not null references public.qr_shared_files (id) on delete cascade,
    proof_hash text not null check (proof_hash ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz not null default (now() + interval '30 minutes'),
    started_at timestamptz
);

create index qr_grants_expiry on public.qr_access_grants (expires_at);
create index qr_grants_file on public.qr_access_grants (file_id);

create table public.qr_rate_windows (
    scope_key text not null,
    window_end timestamptz not null,
    hits integer not null,
    primary key (scope_key, window_end)
);

create index qr_rate_expiry on public.qr_rate_windows (window_end);

alter table public.qr_shared_files enable row level security;
alter table public.qr_access_grants enable row level security;
alter table public.qr_rate_windows enable row level security;

revoke all on public.qr_shared_files, public.qr_access_grants, public.qr_rate_windows
from public, anon, authenticated;
grant select, insert, update, delete on public.qr_shared_files, public.qr_access_grants,
public.qr_rate_windows to service_role;

create function public.qr_rate_limit(p_key text, p_limit integer, p_seconds integer)
returns integer language plpgsql set search_path = '' as $$
declare
    current_time_value timestamptz := clock_timestamp();
    deadline timestamptz := to_timestamp((floor(extract(epoch from current_time_value) / p_seconds) + 1) * p_seconds);
    updated integer;
begin
    insert into public.qr_rate_windows as windows (scope_key, window_end, hits)
    values (p_key, deadline, 1)
    on conflict (scope_key, window_end) do update set hits = windows.hits + 1
    where windows.hits < p_limit
    returning hits into updated;

    if random() < 0.01 then
        delete from public.qr_rate_windows where (scope_key, window_end) in (
            select scope_key, window_end from public.qr_rate_windows
            where window_end <= current_time_value limit 250 for update skip locked
        );
        delete from public.qr_access_grants where id in (
            select id from public.qr_access_grants where expires_at <= current_time_value
            limit 250 for update skip locked
        );
    end if;
    if updated is null then
        return greatest(1, ceil(extract(epoch from deadline - clock_timestamp()))::integer);
    end if;
    return 0;
end;
$$;

-- One authorized browser session counts once, including all Range and resume requests.
create function public.qr_authorize_access(p_id uuid, p_proof text, p_consume boolean)
returns uuid language plpgsql set search_path = '' as $$
declare
    grant_row public.qr_access_grants%rowtype;
    file_row public.qr_shared_files%rowtype;
begin
    select * into grant_row from public.qr_access_grants where id = p_id and proof_hash = p_proof;
    if not found or grant_row.expires_at <= clock_timestamp() then
        return null;
    end if;

    -- Serialize first access across grants for the same file and lock in file-then-grant order.
    select * into file_row from public.qr_shared_files where id = grant_row.file_id for update;
    if not found or file_row.state <> 'ready' or file_row.revoked_at is not null
          or file_row.expires_at <= clock_timestamp() then
        return null;
    end if;
    select * into grant_row from public.qr_access_grants where id = p_id and proof_hash = p_proof for update;
    if not found or grant_row.expires_at <= clock_timestamp() then
        return null;
    end if;
    if grant_row.started_at is null then
        if file_row.max_downloads is not null and file_row.download_count >= file_row.max_downloads then
            return null;
        end if;
        if p_consume then
            update public.qr_shared_files set download_count = download_count + 1 where id = file_row.id;
            update public.qr_access_grants set started_at = clock_timestamp() where id = p_id;
        end if;
    end if;
    return file_row.id;
end;
$$;

revoke execute on function public.qr_rate_limit(text, integer, integer),
public.qr_authorize_access(uuid, text, boolean) from public, anon, authenticated;
grant execute on function public.qr_rate_limit(text, integer, integer),
public.qr_authorize_access(uuid, text, boolean) to service_role;

commit;
