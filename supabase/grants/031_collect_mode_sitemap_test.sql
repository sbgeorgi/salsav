-- 019 test: apply patch inside a DO block, compare modes on live funders + fixtures, then RAISE to roll back.
do $t$
declare r text; v_before jsonb; v_after jsonb; v_md5 text;
begin
  select jsonb_object_agg(id, grants.collect_mode(adapter, adapter_config)) into v_before from grants.funders;
  execute $ddl$CREATE OR REPLACE FUNCTION grants.collect_mode(p_adapter text, p_cfg jsonb)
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
$function$$ddl$;
  select jsonb_object_agg(id, grants.collect_mode(adapter, adapter_config)) into v_after from grants.funders;
  select md5(prosrc) into v_md5 from pg_proc where oid = 'grants.collect_mode(text,jsonb)'::regprocedure;
  r := 'md5=' || v_md5
    || ' changed=' || (select count(*) from jsonb_each_text(v_before) b join jsonb_each_text(v_after) a using (key) where a.value <> b.value)
    || ' sitemap=' || grants.collect_mode('html', '{"sitemap":{"match":"x"}}')
    || ' sitemap_null=' || grants.collect_mode('html', '{"sitemap":null}')
    || ' sitemap_false=' || grants.collect_mode('html', '{"sitemap":false}')
    || ' list=' || grants.collect_mode('html', '{"list":{"url":"x"}}')
    || ' self=' || grants.collect_mode('html', '{"self":{"deadline_regex":"x"}}')
    || ' page=' || grants.collect_mode('html', '{}')
    || ' rss=' || grants.collect_mode('rss', '{}')
    || ' none=' || grants.collect_mode('foo', '{}');
  raise exception 'TEST %', r;
end $t$;
