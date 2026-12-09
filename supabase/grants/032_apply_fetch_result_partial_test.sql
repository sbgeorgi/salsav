-- test: partial sightings keep stored title/status, refresh last_seen_at; full rows still overwrite. RAISE rolls back.
do $t$
declare f grants.funders%rowtype; x grants.opportunities%rowtype; y grants.opportunities%rowtype; n grants.opportunities%rowtype; v_md5 text; r text; d text; k int;
begin
  select fu.* into f from grants.funders fu where fu.adapter = 'html'
     and exists (select 1 from grants.opportunities op where op.funder_id = fu.id and op.external_id is not null and op.last_seen_at < now() - interval '1 hour')
   order by fu.name limit 1;
  select * into x from grants.opportunities where funder_id = f.id and external_id is not null and last_seen_at < now() - interval '1 hour' order by external_id limit 1;
  if (select md5(prosrc) from pg_proc where oid = 'grants.apply_fetch_result(jsonb)'::regprocedure) <> '8427c43068a00152b186963bae245ec5' then
    raise exception 'apply_fetch_result is not the expected version (md5 8427c43068a00152b186963bae245ec5)';
  end if;
  d := pg_get_functiondef('grants.apply_fetch_result(jsonb)'::regprocedure);
  k := (length(d) - length(replace(d, '    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      insert into grants.opportunities(', ''))) / length('    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      insert into grants.opportunities(');
  if k <> 1 then raise exception 'patch anchor found % times', k; end if;
  execute replace(d, '    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      insert into grants.opportunities(', '    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      if o->>''partial'' = ''true'' then  -- listing-only sighting (sitemap beyond detail.max): keep stored fields, refresh last_seen_at
        update grants.opportunities set last_seen_at = now(),
               status = case when f.adapter = ''html'' and status in (''open'', ''forecasted'') and deadline < v_today then ''closed'' else status end
         where funder_id = f.id and external_id = nullif(o->>''external_id'', '''');
        continue when found;
      end if;
      insert into grants.opportunities(');
  if (select md5(prosrc) from pg_proc where oid = 'grants.apply_fetch_result(jsonb)'::regprocedure) <> '2c176dbd52fef4dbb2a82967e4d7b57d' then
    raise exception 'patched md5 mismatch';
  end if;
  select md5(prosrc) into v_md5 from pg_proc where oid = 'grants.apply_fetch_result(jsonb)'::regprocedure;
  perform grants.apply_fetch_result(jsonb_build_object('id', f.id, 'kind', 'ok', 'http_status', 200, 'content_hash', f.content_hash,
    'run', gen_random_uuid(), 'opportunities', jsonb_build_array(
      jsonb_build_object('external_id', x.external_id, 'title', 'slug title', 'url', x.url, 'partial', true),
      jsonb_build_object('external_id', 'zz-test-partial-new', 'title', 'New slug', 'url', 'https://example.org/new', 'partial', true),
      jsonb_build_object('external_id', 'zz-test-full', 'title', 'Full title', 'url', 'https://example.org/full', 'status', 'open'))));
  select * into y from grants.opportunities where funder_id = f.id and external_id = x.external_id;
  select * into n from grants.opportunities where funder_id = f.id and external_id = 'zz-test-partial-new';
  r := format('md5=%s funder=%s ext=%s | before title=%s status=%s seen=%s dl_text=%s | after title=%s status=%s seen_now=%s dl_text=%s | new title=%s status=%s | full=%s',
    v_md5, f.name, x.external_id, left(x.title, 40), x.status, x.last_seen_at, x.deadline_text, left(y.title, 40), y.status, y.last_seen_at = now(), y.deadline_text,
    n.title, n.status, (select title from grants.opportunities where funder_id = f.id and external_id = 'zz-test-full'));
  perform grants.apply_fetch_result(jsonb_build_object('id', f.id, 'kind', 'ok', 'http_status', 200, 'content_hash', f.content_hash,
    'run', gen_random_uuid(), 'opportunities', jsonb_build_array(jsonb_build_object('external_id', x.external_id, 'title', 'Changed full title', 'url', x.url))));
  r := r || ' | nonpartial_overwrite=' || (select title from grants.opportunities where funder_id = f.id and external_id = x.external_id);
  raise exception 'TEST %', r;
end $t$;
