-- rollback: live definition captured 2026-12-09 (md5 cdadd0dd1591030ebffa2305bcb11f23)
CREATE OR REPLACE FUNCTION grants.collect_mode(p_adapter text, p_cfg jsonb)
 RETURNS text
 LANGUAGE sql
 IMMUTABLE
 SET search_path TO ''
AS $function$
  select case
    when p_adapter in ('grants_gov', 'eu_ft', 'sam_gov', 'json_api', 'rss') then 'calls'
    when p_adapter = 'html' and coalesce(p_cfg->'list', 'null'::jsonb) not in ('null'::jsonb, 'false'::jsonb) then 'calls'
    when p_adapter = 'html' and coalesce(p_cfg->'self', 'null'::jsonb) not in ('null'::jsonb, 'false'::jsonb) then 'cycle'
    when p_adapter = 'html' then 'page'
    else 'none' end
$function$;
