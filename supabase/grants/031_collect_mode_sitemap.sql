-- collect_mode: html with an adapter_config.sitemap object is calls mode (engine fetchHtml reads the sitemap first).
-- Without it set_collection files sitemap funders as page, demands a page-watch blocker note, and idle backoff skips them.
CREATE OR REPLACE FUNCTION grants.collect_mode(p_adapter text, p_cfg jsonb)
 RETURNS text
 LANGUAGE sql
 IMMUTABLE
 SET search_path TO ''
AS $function$
  select case
    when p_adapter in ('grants_gov', 'eu_ft', 'sam_gov', 'json_api', 'rss') then 'calls'
    when p_adapter = 'html' and jsonb_typeof(p_cfg->'sitemap') = 'object' then 'calls'  -- engine fetchHtml reads sitemap first
    when p_adapter = 'html' and coalesce(p_cfg->'list', 'null'::jsonb) not in ('null'::jsonb, 'false'::jsonb) then 'calls'
    when p_adapter = 'html' and coalesce(p_cfg->'self', 'null'::jsonb) not in ('null'::jsonb, 'false'::jsonb) then 'cycle'
    when p_adapter = 'html' then 'page'
    else 'none' end
$function$;
revoke execute on function grants.collect_mode(text, jsonb) from public, anon, authenticated;
