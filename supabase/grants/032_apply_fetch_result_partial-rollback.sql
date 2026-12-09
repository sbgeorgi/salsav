-- rollback: inverse patch
do $p$
declare d text; n int;
begin
  if (select md5(prosrc) from pg_proc where oid = 'grants.apply_fetch_result(jsonb)'::regprocedure) <> '2c176dbd52fef4dbb2a82967e4d7b57d' then
    raise exception 'apply_fetch_result is not the expected version (md5 2c176dbd52fef4dbb2a82967e4d7b57d)';
  end if;
  d := pg_get_functiondef('grants.apply_fetch_result(jsonb)'::regprocedure);
  n := (length(d) - length(replace(d, '    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      if o->>''partial'' = ''true'' then  -- listing-only sighting (sitemap beyond detail.max): keep stored fields, refresh last_seen_at
        update grants.opportunities set last_seen_at = now(),
               status = case when f.adapter = ''html'' and status in (''open'', ''forecasted'') and deadline < v_today then ''closed'' else status end
         where funder_id = f.id and external_id = nullif(o->>''external_id'', '''');
        continue when found;
      end if;
      insert into grants.opportunities(', ''))) / length('    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      if o->>''partial'' = ''true'' then  -- listing-only sighting (sitemap beyond detail.max): keep stored fields, refresh last_seen_at
        update grants.opportunities set last_seen_at = now(),
               status = case when f.adapter = ''html'' and status in (''open'', ''forecasted'') and deadline < v_today then ''closed'' else status end
         where funder_id = f.id and external_id = nullif(o->>''external_id'', '''');
        continue when found;
      end if;
      insert into grants.opportunities(');
  if n <> 1 then raise exception 'patch anchor found % times', n; end if;
  execute replace(d, '    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      if o->>''partial'' = ''true'' then  -- listing-only sighting (sitemap beyond detail.max): keep stored fields, refresh last_seen_at
        update grants.opportunities set last_seen_at = now(),
               status = case when f.adapter = ''html'' and status in (''open'', ''forecasted'') and deadline < v_today then ''closed'' else status end
         where funder_id = f.id and external_id = nullif(o->>''external_id'', '''');
        continue when found;
      end if;
      insert into grants.opportunities(', '    for o in select * from jsonb_array_elements(p->''opportunities'') loop
      insert into grants.opportunities(');
  if (select md5(prosrc) from pg_proc where oid = 'grants.apply_fetch_result(jsonb)'::regprocedure) <> '8427c43068a00152b186963bae245ec5' then
    raise exception 'patched md5 mismatch';
  end if;
end $p$;
revoke execute on function grants.apply_fetch_result(jsonb) from public, anon, authenticated;
