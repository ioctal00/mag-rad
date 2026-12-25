-- Po završetku učitavanja novog skupa, na svakom regionalnom koordinatoru.
CREATE VIEW public.mr_joined_events_repartition AS
SELECT e.event_id, e.tenant_id, e.user_id, e.value, e.created_at,
       gu.user_segment, gu.user_status
FROM public.events AS e
JOIN public.global_users AS gu
  ON gu.tenant_id = e.tenant_id AND gu.user_id = e.user_id;

ANALYZE events;
ANALYZE users;
ANALYZE global_users;
ANALYZE tenants;
