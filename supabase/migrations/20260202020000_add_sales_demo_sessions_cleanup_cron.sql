-- Enable pg_cron extension
create extension if not exists pg_cron with schema extensions;

-- Purge sales_demo_sessions older than 24 hours, daily at 3am UTC
select cron.schedule(
  'clean-sales-demo-sessions',
  '0 3 * * *',
  $$delete from public.sales_demo_sessions where created_at < now() - interval '24 hours'$$
);
