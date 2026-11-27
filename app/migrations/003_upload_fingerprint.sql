-- "The same file again" (TASK-03, section 7): the tus fingerprint (name, size, mtime) of the
-- browser file, and a "discarded" status for drafts removed by «Заменить файл».
ALTER TABLE uploads ADD COLUMN fingerprint text;
CREATE INDEX uploads_fp_idx ON uploads (owner_id, fingerprint);
ALTER TABLE uploads DROP CONSTRAINT uploads_status_check,
    ADD CONSTRAINT uploads_status_check CHECK (status IN ('uploading', 'finished', 'cancelled', 'expired', 'discarded'));
ALTER TABLE jobs DROP CONSTRAINT jobs_status_check,
    ADD CONSTRAINT jobs_status_check CHECK (status IN
    ('uploaded', 'rejected', 'queued', 'processing', 'done', 'failed', 'expired', 'discarded'));
