-- SPDX-License-Identifier: Apache-2.0
--
-- The frontend's tables that the backend reads and writes, for running the
-- backend alone. The web app creates the real ones with `prisma db push` from
-- frontend/prisma/schema.prisma, which stays the source of truth; without
-- them every setting read fails and falls back to its default, and a
-- conversation cannot be stored.
CREATE SCHEMA IF NOT EXISTS frontend;
CREATE TABLE IF NOT EXISTS frontend."user" (
    id text PRIMARY KEY,
    name text NOT NULL,
    email text NOT NULL UNIQUE,
    "emailVerified" boolean NOT NULL DEFAULT false,
    image text,
    birthday text,
    "createdAt" timestamp(3) NOT NULL DEFAULT now(),
    "updatedAt" timestamp(3) NOT NULL DEFAULT now(),
    role text,
    banned boolean DEFAULT false,
    "banReason" text,
    "banExpires" timestamp(3)
);
CREATE TABLE IF NOT EXISTS frontend.conversations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id text NOT NULL REFERENCES frontend."user" (id) ON DELETE CASCADE,
    title text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS frontend.messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id uuid NOT NULL
        REFERENCES frontend.conversations (id) ON DELETE CASCADE,
    role text NOT NULL,
    content text NOT NULL DEFAULT '',
    sql_code text,
    sql_response text,
    target_db text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS frontend.prompts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    content text NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS frontend.configurations (
    key text PRIMARY KEY,
    value text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS frontend.acronyms (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL UNIQUE,
    description text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS frontend.conversation_analytics (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id text NOT NULL REFERENCES frontend."user" (id) ON DELETE CASCADE,
    source text NOT NULL DEFAULT 'app',
    question text NOT NULL DEFAULT '',
    question_timestamp timestamptz NOT NULL DEFAULT now(),
    response text,
    response_timestamp timestamptz,
    sql text,
    target_db text
);
INSERT INTO frontend."user" (id, name, email)
VALUES ('korean-eval', 'Korean eval', 'korean-eval@example.com')
ON CONFLICT DO NOTHING;
