CREATE VIEW public.mr_joined_events_repartition AS
SELECT e.event_id,e.tenant_id,e.user_id,e.value,e.created_at,gu.user_segment,gu.user_status
FROM public.events e JOIN public.global_users gu
ON gu.tenant_id=e.tenant_id AND gu.user_id=e.user_id;