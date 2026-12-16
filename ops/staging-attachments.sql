BEGIN;

DO $$
BEGIN
    IF NOT (SELECT relrowsecurity FROM pg_class WHERE oid = 'storage.objects'::regclass) THEN
        RAISE EXCEPTION 'Storage object RLS must already be enabled';
    END IF;
END $$;

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('attachments', 'attachments', false, 3145728, ARRAY['image/png', 'image/webp']);

CREATE POLICY jc_attachments_select ON storage.objects FOR SELECT TO authenticated
USING (
    bucket_id = 'attachments'
    AND owner_id = (SELECT auth.uid()::text)
    AND name LIKE (SELECT auth.uid()::text) || '/%'
);
CREATE POLICY jc_attachments_insert ON storage.objects FOR INSERT TO authenticated
WITH CHECK (
    bucket_id = 'attachments'
    AND owner_id = (SELECT auth.uid()::text)
    AND name ~ ('^' || (SELECT auth.uid()::text) || '/[A-Za-z0-9_-]{32}[.](png|webp)$')
);
CREATE POLICY jc_attachments_delete ON storage.objects FOR DELETE TO authenticated
USING (
    bucket_id = 'attachments'
    AND owner_id = (SELECT auth.uid()::text)
    AND name LIKE (SELECT auth.uid()::text) || '/%'
);

COMMIT;
