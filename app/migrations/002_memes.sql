-- Meme library (v1: imported from /data/memes by a command; no UI) and result files.

CREATE TABLE memes (
    id           text PRIMARY KEY,
    file         text NOT NULL,            -- absolute path of the clip
    title        text NOT NULL,
    description  text NOT NULL,
    emotion      text NOT NULL,
    when_to_use  text NOT NULL,
    tags         text[] NOT NULL DEFAULT '{}',
    source       text NOT NULL DEFAULT '',
    duration_s   numeric NOT NULL,
    has_audio    boolean NOT NULL,
    width        int NOT NULL,
    height       int NOT NULL,
    embedding    real[],                   -- normalised sentence embedding of the texts
    embed_model  text,
    active       boolean NOT NULL DEFAULT true,
    imported_at  timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE jobs ADD COLUMN result_subs_path text, ADD COLUMN result_srt_path text;
