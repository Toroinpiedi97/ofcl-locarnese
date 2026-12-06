-- ==============================================================================
-- OFCL Migration 0007: Viste Pubbliche Live per /stato e /changelog-dati
-- Espone in modo sicuro (zero PII, zero actor UUID, zero segreti/errori raw)
-- lo stato dei connettori comunali e il registro pubblico di pubblicazione.
-- ==============================================================================

-- 1. Vista Stato Connettori & Ultimo Run CRAWL (per /stato)
create or replace view api.connector_status as
with latest_crawl as (
  select pr.id as last_run_id,
         pr.started_at as last_run_started_at,
         pr.finished_at as last_run_finished_at,
         pr.status as last_run_status,
         pr.git_sha as last_run_git_sha
  from raw.pipeline_run pr
  where pr.stage = 'CRAWL'
  order by pr.started_at desc
  limit 1
),
doc_counts as (
  select d.ust_code,
         count(distinct d.id) as total_documents,
         count(distinct v.id) as total_versions,
         count(distinct v.id) filter (where v.status = 'PUBLISHED') as published_versions,
         count(distinct v.id) filter (where v.status in ('DOWNLOADED', 'NEEDS_REVIEW', 'VALIDATED')) as pending_versions,
         max(v.fetched_at) as last_fetched_at
  from raw.document d
  left join raw.document_version v on v.document_id = d.id
  where d.contains_personal_data = false
  group by d.ust_code
)
select m.ust_code,
       m.slug as municipality_slug,
       m.name as municipality_name,
       coalesce(dc.total_documents, 0)::integer as total_documents,
       coalesce(dc.total_versions, 0)::integer as total_versions,
       coalesce(dc.published_versions, 0)::integer as published_versions,
       coalesce(dc.pending_versions, 0)::integer as pending_versions,
       dc.last_fetched_at,
       lc.last_run_id,
       lc.last_run_started_at,
       lc.last_run_finished_at,
       coalesce(lc.last_run_status, 'SCHEDULED') as last_run_status,
       lc.last_run_git_sha
from ref.municipality m
left join doc_counts dc on dc.ust_code = m.ust_code
left join latest_crawl lc on true
where m.active = true
order by m.ust_code asc;

-- 2. Vista Changelog Pubblico Anonimizzato (per /changelog-dati)
-- Esclude rigorosamente actor (UUID curatore) e azioni sensibili nLPD (MARK_PERSONAL_DATA, REJECT).
create or replace view api.public_changelog as
select ca.id,
       ca.action,
       ca.target_table,
       ca.target_id,
       ca.reason,
       ca.at,
       case
         when ca.action = 'PUBLISH' then 'Pubblicazione fascicolo validato'
         when ca.action = 'UNPUBLISH' then 'Sospensione cautelativa pubblicazione'
         when ca.action = 'CORRECT_VALUE' then 'Rettifica cella contabile con quadratura MCA2'
         else ca.action
       end as summary_label
from audit.curator_action ca
where ca.action in ('PUBLISH', 'UNPUBLISH', 'CORRECT_VALUE')
order by ca.at desc;

-- 3. Permessi di sola lettura pubblica sulle nuove viste api.*
grant select on api.connector_status to anon, authenticated;
grant select on api.public_changelog to anon, authenticated;
