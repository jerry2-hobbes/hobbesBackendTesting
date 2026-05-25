-- Add private, user-owned Ask Hobbes chat threads.
CREATE TABLE IF NOT EXISTS public.ask_hobbes_chats (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    user_id UUID NOT NULL,
    title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ask_hobbes_chats_org_user_updated
    ON public.ask_hobbes_chats (organization_id, user_id, updated_at DESC);

ALTER TABLE public.ask_hobbes_history
    ADD COLUMN IF NOT EXISTS chat_id UUID,
    ADD COLUMN IF NOT EXISTS turn_index INTEGER;

-- Existing Ask Hobbes history rows were flat Q&A entries. Backfill them into
-- inferred legacy chats using a conservative 15-minute idle window per user/org.
-- Future chats do not use this heuristic; they are assigned explicit chat IDs
-- by the API.
WITH ordered_legacy_rows AS (
    SELECT
        h.id AS history_id,
        h.organization_id,
        h.user_id,
        h.prompt,
        h.created_at,
        CASE
            WHEN LAG(h.created_at) OVER (
                PARTITION BY h.organization_id, h.user_id
                ORDER BY h.created_at ASC, h.id ASC
            ) IS NULL THEN 1
            WHEN h.created_at - LAG(h.created_at) OVER (
                PARTITION BY h.organization_id, h.user_id
                ORDER BY h.created_at ASC, h.id ASC
            ) > INTERVAL '15 minutes' THEN 1
            ELSE 0
        END AS starts_new_chat
    FROM public.ask_hobbes_history h
    WHERE h.chat_id IS NULL
),
legacy_rows AS (
    SELECT
        history_id,
        organization_id,
        user_id,
        prompt,
        created_at,
        SUM(starts_new_chat) OVER (
            PARTITION BY organization_id, user_id
            ORDER BY created_at ASC, history_id ASC
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) AS inferred_chat_number
    FROM ordered_legacy_rows
),
legacy_chats AS (
    SELECT
        gen_random_uuid() AS chat_id,
        organization_id,
        user_id,
        inferred_chat_number,
        COALESCE(
            LEFT(
                NULLIF(
                    BTRIM((ARRAY_AGG(prompt ORDER BY created_at ASC, history_id ASC))[1]),
                    ''
                ),
                120
            ),
            'Untitled chat'
        ) AS title,
        MIN(created_at) AS created_at,
        MAX(created_at) AS updated_at
    FROM legacy_rows
    GROUP BY organization_id, user_id, inferred_chat_number
),
inserted_chats AS (
    INSERT INTO public.ask_hobbes_chats (
        id,
        organization_id,
        user_id,
        title,
        created_at,
        updated_at
    )
    SELECT
        chat_id,
        organization_id,
        user_id,
        title,
        created_at,
        updated_at
    FROM legacy_chats
    RETURNING id
),
numbered_legacy_turns AS (
    SELECT
        legacy_rows.history_id,
        legacy_chats.chat_id,
        ROW_NUMBER() OVER (
            PARTITION BY legacy_rows.organization_id, legacy_rows.user_id, legacy_rows.inferred_chat_number
            ORDER BY legacy_rows.created_at ASC, legacy_rows.history_id ASC
        ) - 1 AS turn_index
    FROM legacy_rows
    JOIN legacy_chats
      ON legacy_chats.organization_id = legacy_rows.organization_id
     AND legacy_chats.user_id = legacy_rows.user_id
     AND legacy_chats.inferred_chat_number = legacy_rows.inferred_chat_number
)
UPDATE public.ask_hobbes_history h
SET
    chat_id = numbered_legacy_turns.chat_id,
    turn_index = numbered_legacy_turns.turn_index
FROM numbered_legacy_turns
WHERE numbered_legacy_turns.history_id = h.id
  AND EXISTS (
      SELECT 1
      FROM inserted_chats
      WHERE inserted_chats.id = numbered_legacy_turns.chat_id
  );

ALTER TABLE public.ask_hobbes_history
    ALTER COLUMN chat_id SET NOT NULL,
    ALTER COLUMN turn_index SET NOT NULL;

ALTER TABLE public.ask_hobbes_history
    DROP CONSTRAINT IF EXISTS ask_hobbes_history_chat_id_fkey,
    ADD CONSTRAINT ask_hobbes_history_chat_id_fkey
        FOREIGN KEY (chat_id)
        REFERENCES public.ask_hobbes_chats(id)
        ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS idx_ask_hobbes_history_chat_turn
    ON public.ask_hobbes_history (chat_id, turn_index);

ALTER TABLE public.ask_hobbes_chats ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'ask_hobbes_chats'
          AND policyname = 'Users can view their ask hobbes chats'
    ) THEN
        CREATE POLICY "Users can view their ask hobbes chats"
            ON public.ask_hobbes_chats
            FOR SELECT
            USING (EXISTS (
                SELECT 1
                FROM public.organization_members om
                WHERE om.organization_id = ask_hobbes_chats.organization_id
                  AND om.user_id = ask_hobbes_chats.user_id
                  AND (
                      om.user_id = auth.uid()
                      OR om.user_id IN (
                          SELECT users.id
                          FROM public.users
                          WHERE users.firebase_uid = auth.uid()::text
                      )
                  )
            )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'ask_hobbes_chats'
          AND policyname = 'Users can create their ask hobbes chats'
    ) THEN
        CREATE POLICY "Users can create their ask hobbes chats"
            ON public.ask_hobbes_chats
            FOR INSERT
            WITH CHECK (EXISTS (
                SELECT 1
                FROM public.organization_members om
                WHERE om.organization_id = ask_hobbes_chats.organization_id
                  AND om.user_id = ask_hobbes_chats.user_id
                  AND (
                      om.user_id = auth.uid()
                      OR om.user_id IN (
                          SELECT users.id
                          FROM public.users
                          WHERE users.firebase_uid = auth.uid()::text
                      )
                  )
            )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'ask_hobbes_chats'
          AND policyname = 'Users can update their ask hobbes chats'
    ) THEN
        CREATE POLICY "Users can update their ask hobbes chats"
            ON public.ask_hobbes_chats
            FOR UPDATE
            USING (EXISTS (
                SELECT 1
                FROM public.organization_members om
                WHERE om.organization_id = ask_hobbes_chats.organization_id
                  AND om.user_id = ask_hobbes_chats.user_id
                  AND (
                      om.user_id = auth.uid()
                      OR om.user_id IN (
                          SELECT users.id
                          FROM public.users
                          WHERE users.firebase_uid = auth.uid()::text
                      )
                  )
            )
            )
            WITH CHECK (EXISTS (
                SELECT 1
                FROM public.organization_members om
                WHERE om.organization_id = ask_hobbes_chats.organization_id
                  AND om.user_id = ask_hobbes_chats.user_id
                  AND (
                      om.user_id = auth.uid()
                      OR om.user_id IN (
                          SELECT users.id
                          FROM public.users
                          WHERE users.firebase_uid = auth.uid()::text
                      )
                  )
            )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'ask_hobbes_chats'
          AND policyname = 'Users can delete their ask hobbes chats'
    ) THEN
        CREATE POLICY "Users can delete their ask hobbes chats"
            ON public.ask_hobbes_chats
            FOR DELETE
            USING (EXISTS (
                SELECT 1
                FROM public.organization_members om
                WHERE om.organization_id = ask_hobbes_chats.organization_id
                  AND om.user_id = ask_hobbes_chats.user_id
                  AND (
                      om.user_id = auth.uid()
                      OR om.user_id IN (
                          SELECT users.id
                          FROM public.users
                          WHERE users.firebase_uid = auth.uid()::text
                      )
                  )
            )
            );
    END IF;
END$$;

DROP POLICY IF EXISTS "Users can view ask hobbes history from their organization"
    ON public.ask_hobbes_history;
DROP POLICY IF EXISTS "Users can view their ask hobbes history"
    ON public.ask_hobbes_history;
CREATE POLICY "Users can view their ask hobbes history"
    ON public.ask_hobbes_history
    FOR SELECT
    USING (EXISTS (
        SELECT 1
        FROM public.organization_members om
        WHERE om.organization_id = ask_hobbes_history.organization_id
          AND om.user_id = ask_hobbes_history.user_id
          AND (
              om.user_id = auth.uid()
              OR om.user_id IN (
                  SELECT users.id
                  FROM public.users
                  WHERE users.firebase_uid = auth.uid()::text
              )
          )
    )
    );

DROP POLICY IF EXISTS "Users can create ask hobbes history for their organization"
    ON public.ask_hobbes_history;
DROP POLICY IF EXISTS "Users can create their ask hobbes history"
    ON public.ask_hobbes_history;
CREATE POLICY "Users can create their ask hobbes history"
    ON public.ask_hobbes_history
    FOR INSERT
    WITH CHECK (EXISTS (
        SELECT 1
        FROM public.organization_members om
        WHERE om.organization_id = ask_hobbes_history.organization_id
          AND om.user_id = ask_hobbes_history.user_id
          AND (
              om.user_id = auth.uid()
              OR om.user_id IN (
                  SELECT users.id
                  FROM public.users
                  WHERE users.firebase_uid = auth.uid()::text
              )
          )
    )
    );

DROP POLICY IF EXISTS "Users can delete ask hobbes history from their organization"
    ON public.ask_hobbes_history;
DROP POLICY IF EXISTS "Users can delete their ask hobbes history"
    ON public.ask_hobbes_history;
CREATE POLICY "Users can delete their ask hobbes history"
    ON public.ask_hobbes_history
    FOR DELETE
    USING (EXISTS (
        SELECT 1
        FROM public.organization_members om
        WHERE om.organization_id = ask_hobbes_history.organization_id
          AND om.user_id = ask_hobbes_history.user_id
          AND (
              om.user_id = auth.uid()
              OR om.user_id IN (
                  SELECT users.id
                  FROM public.users
                  WHERE users.firebase_uid = auth.uid()::text
              )
          )
    )
    );

COMMENT ON TABLE public.ask_hobbes_chats IS
    'Private user-owned Ask Hobbes chat threads.';

COMMENT ON COLUMN public.ask_hobbes_history.chat_id IS
    'Thread containing this Ask Hobbes turn.';

COMMENT ON COLUMN public.ask_hobbes_history.turn_index IS
    'Zero-based turn ordering inside the Ask Hobbes chat.';
