-- Migration: Copy existing interviewer assets to org-level knowledge assets table,
-- backfill knowledge_asset_ids on interviewers, and drop the old table.
--
-- This migration depends on 20260302000000_create_organization_knowledge_assets.sql

-- Step 1: Copy completed assets from onboarding_interviewer_assets to organization_knowledge_assets.
-- Dedup by (filename OR url) + organization_id to avoid duplicates when the same file
-- was uploaded across multiple interviewers in the same org.
INSERT INTO organization_knowledge_assets (
  organization_id,
  asset_type,
  title,
  filename,
  storage_path,
  url,
  file_size_bytes,
  summary,
  processing_status,
  processing_error,
  extracted_content,
  facets,
  created_at,
  updated_at,
  processed_at
)
SELECT DISTINCT ON (
  COALESCE(oia.filename, ''),
  COALESCE(oia.url, ''),
  oi.organization_id
)
  oi.organization_id,
  CASE
    WHEN oia.asset_type = 'sales_deck' THEN 'pdf'
    ELSE oia.asset_type
  END,
  COALESCE(oia.filename, oia.url),  -- title defaults to filename or URL
  oia.filename,
  oia.storage_path,
  oia.url,
  oia.file_size_bytes,
  NULL,  -- summary will be null; can be populated later
  oia.processing_status,
  oia.processing_error,
  oia.extracted_content,
  oia.facets,
  oia.created_at,
  oia.created_at,  -- updated_at = created_at for migrated records
  oia.processed_at
FROM onboarding_interviewer_assets oia
JOIN onboarding_interviewers oi ON oia.interviewer_id = oi.id
WHERE oia.processing_status = 'completed'
ORDER BY
  COALESCE(oia.filename, ''),
  COALESCE(oia.url, ''),
  oi.organization_id,
  oia.created_at ASC;  -- keep earliest record per dedup group

-- Step 2: Backfill knowledge_asset_ids on existing interviewers.
-- Maps each interviewer's old assets to the newly created org-level asset IDs.
UPDATE onboarding_interviewers oi
SET knowledge_asset_ids = sub.asset_ids
FROM (
  SELECT
    oia.interviewer_id,
    array_agg(DISTINCT oka.id) AS asset_ids
  FROM onboarding_interviewer_assets oia
  JOIN onboarding_interviewers oi2 ON oia.interviewer_id = oi2.id
  JOIN organization_knowledge_assets oka ON (
    oka.organization_id = oi2.organization_id
    AND (
      (oka.filename IS NOT NULL AND oka.filename = oia.filename)
      OR (oka.url IS NOT NULL AND oka.url = oia.url)
    )
  )
  WHERE oia.processing_status = 'completed'
  GROUP BY oia.interviewer_id
) sub
WHERE oi.id = sub.interviewer_id;

-- Step 3: Drop the old table.
-- All data has been migrated to organization_knowledge_assets.
DROP TABLE IF EXISTS onboarding_interviewer_assets CASCADE;
