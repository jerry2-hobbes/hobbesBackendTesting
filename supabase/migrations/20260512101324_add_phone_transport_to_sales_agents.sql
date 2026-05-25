ALTER TABLE public.sales_agents
  ADD COLUMN IF NOT EXISTS phone_transport TEXT NOT NULL DEFAULT 'websocket';

ALTER TABLE public.sales_agents
  DROP CONSTRAINT IF EXISTS sales_agents_phone_transport_check;

ALTER TABLE public.sales_agents
  ADD CONSTRAINT sales_agents_phone_transport_check
  CHECK (phone_transport IN ('websocket', 'realtime-pipecat'));

COMMENT ON COLUMN public.sales_agents.phone_transport IS
  'Voice transport used by public widget sessions. websocket uses the existing Pipecat STT/LLM/TTS pipeline; realtime-pipecat uses the backend Pipecat OpenAI Realtime pipeline.';
