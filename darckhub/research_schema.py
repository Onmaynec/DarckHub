"""Добавочная схема Research Workspace (версии 1–3)."""
SCHEMA_VERSION = 4
TABLES = {
    'research_publications', 'research_revisions', 'research_drafts',
    'research_revision_tags', 'research_draft_tags', 'research_sources', 'research_git_links',
    'research_wiki_pages', 'research_wiki_revisions', 'research_snippets',
    'research_snippet_revisions', 'research_note_folders', 'research_notes',
    'research_bookmarks', 'research_comments', 'research_reviews', 'research_reports',
    'research_moderation', 'research_snippet_revision_tags', 'research_note_tags',
    'research_experiments', 'research_draft_experiments', 'research_draft_sources',
    'research_draft_git_links', 'research_discussions',
}

# Публичная карточка читает только закреплённую ревизию, а не изменяемый черновик.
SCHEMA = """
CREATE TABLE IF NOT EXISTS research_publications (
    id INTEGER PRIMARY KEY,
    author_id INTEGER NOT NULL REFERENCES users(id),
    scope TEXT NOT NULL CHECK(scope IN ('public','personal','repository')),
    repo_id INTEGER REFERENCES repositories(id),
    state TEXT NOT NULL DEFAULT 'draft' CHECK(state IN ('draft','published','archived')),
    hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)),
    published_revision INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    CHECK((scope='repository' AND repo_id IS NOT NULL) OR (scope<>'repository' AND repo_id IS NULL)),
    CHECK((state='draft' AND published_revision IS NULL) OR
          (state IN ('published','archived') AND published_revision IS NOT NULL)),
    FOREIGN KEY(id,published_revision) REFERENCES research_revisions(publication_id,revision)
);
CREATE TABLE IF NOT EXISTS research_revisions (
    publication_id INTEGER NOT NULL REFERENCES research_publications(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision>0),
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
    abstract TEXT NOT NULL CHECK(length(abstract)<=600),
    category TEXT NOT NULL CHECK(category IN ('development','systems','networks','data','ai','security','science','engineering')),
    kind TEXT NOT NULL CHECK(kind IN ('article','report','guide','experiment','case-study','fix-note')),
    body TEXT NOT NULL CHECK(length(body)<=65536),
    license TEXT NOT NULL DEFAULT '' CHECK(length(license)<=120),
    created_at INTEGER NOT NULL,
    PRIMARY KEY(publication_id,revision)
);
CREATE TRIGGER IF NOT EXISTS research_revision_immutable
BEFORE UPDATE ON research_revisions
BEGIN
    SELECT RAISE(ABORT,'published revision is immutable');
END;
CREATE TABLE IF NOT EXISTS research_drafts (
    publication_id INTEGER PRIMARY KEY REFERENCES research_publications(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version>0),
    base_revision INTEGER,
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
    abstract TEXT NOT NULL CHECK(length(abstract)<=600),
    category TEXT NOT NULL CHECK(category IN ('development','systems','networks','data','ai','security','science','engineering')),
    kind TEXT NOT NULL CHECK(kind IN ('article','report','guide','experiment','case-study','fix-note')),
    body TEXT NOT NULL DEFAULT '' CHECK(length(body)<=65536),
    license TEXT NOT NULL DEFAULT '' CHECK(length(license)<=120),
    updated_at INTEGER NOT NULL,
    FOREIGN KEY(publication_id,base_revision) REFERENCES research_revisions(publication_id,revision)
);
CREATE INDEX IF NOT EXISTS research_publications_author ON research_publications(author_id,hidden,state,updated_at DESC);
CREATE INDEX IF NOT EXISTS research_publications_catalog ON research_publications(scope,hidden,state,published_revision);
CREATE INDEX IF NOT EXISTS research_publications_repo ON research_publications(repo_id,state,hidden);
CREATE INDEX IF NOT EXISTS research_revisions_catalog ON research_revisions(category,kind,created_at DESC);
CREATE TABLE IF NOT EXISTS research_revision_tags (
    publication_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    tag TEXT NOT NULL CHECK(length(tag) BETWEEN 1 AND 32),
    PRIMARY KEY(publication_id,revision,tag),
    FOREIGN KEY(publication_id,revision) REFERENCES research_revisions(publication_id,revision) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_revision_tags_tag ON research_revision_tags(tag,publication_id,revision);
CREATE TABLE IF NOT EXISTS research_draft_tags (
    publication_id INTEGER NOT NULL REFERENCES research_drafts(publication_id) ON DELETE CASCADE,
    tag TEXT NOT NULL CHECK(length(tag) BETWEEN 1 AND 32),
    PRIMARY KEY(publication_id,tag)
);
CREATE TABLE IF NOT EXISTS research_sources (
    id INTEGER PRIMARY KEY, publication_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 160),
    author TEXT NOT NULL DEFAULT '' CHECK(length(author)<=160),
    url TEXT NOT NULL DEFAULT '' CHECK(length(url)<=1024),
    accessed_on TEXT NOT NULL DEFAULT '' CHECK(length(accessed_on)<=10),
    license TEXT NOT NULL DEFAULT '' CHECK(length(license)<=120),
    FOREIGN KEY(publication_id,revision) REFERENCES research_revisions(publication_id,revision) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_sources_revision ON research_sources(publication_id,revision,id);
CREATE TABLE IF NOT EXISTS research_git_links (
    id INTEGER PRIMARY KEY, publication_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    repo_id INTEGER NOT NULL REFERENCES repositories(id),
    commit_oid TEXT NOT NULL CHECK(length(commit_oid) IN (40,64)),
    file_path TEXT NOT NULL DEFAULT '' CHECK(length(file_path)<=240),
    UNIQUE(publication_id,revision,repo_id,commit_oid,file_path),
    FOREIGN KEY(publication_id,revision) REFERENCES research_revisions(publication_id,revision) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS research_wiki_pages (
    id INTEGER PRIMARY KEY, repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    slug TEXT NOT NULL CHECK(length(slug) BETWEEN 1 AND 120),
    parent_id INTEGER, head_revision INTEGER,
    created_by INTEGER NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
    UNIQUE(repo_id,slug), UNIQUE(repo_id,id), CHECK(parent_id IS NULL OR parent_id<>id),
    FOREIGN KEY(repo_id,parent_id) REFERENCES research_wiki_pages(repo_id,id),
    FOREIGN KEY(id,head_revision) REFERENCES research_wiki_revisions(page_id,revision)
);
CREATE TABLE IF NOT EXISTS research_wiki_revisions (
    page_id INTEGER NOT NULL REFERENCES research_wiki_pages(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision>0),
    author_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
    body TEXT NOT NULL CHECK(length(body)<=65536), created_at INTEGER NOT NULL,
    PRIMARY KEY(page_id,revision)
);
CREATE TABLE IF NOT EXISTS research_snippets (
    id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES users(id),
    scope TEXT NOT NULL CHECK(scope IN ('public','personal','repository')),
    repo_id INTEGER REFERENCES repositories(id),
    hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)),
    head_revision INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    CHECK((scope='repository' AND repo_id IS NOT NULL) OR (scope<>'repository' AND repo_id IS NULL)),
    FOREIGN KEY(id,head_revision) REFERENCES research_snippet_revisions(snippet_id,revision)
);
CREATE INDEX IF NOT EXISTS research_snippets_author ON research_snippets(author_id,updated_at DESC);
CREATE INDEX IF NOT EXISTS research_snippets_repo ON research_snippets(repo_id,hidden);
CREATE TABLE IF NOT EXISTS research_snippet_revisions (
    snippet_id INTEGER NOT NULL REFERENCES research_snippets(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision>0),
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
    description TEXT NOT NULL DEFAULT '' CHECK(length(description)<=600),
    language TEXT NOT NULL CHECK(length(language) BETWEEN 1 AND 32),
    code TEXT NOT NULL CHECK(length(code)<=65536),
    created_at INTEGER NOT NULL, PRIMARY KEY(snippet_id,revision)
);
CREATE TABLE IF NOT EXISTS research_note_folders (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 80),
    UNIQUE(owner_id,name), UNIQUE(owner_id,id)
);
CREATE TABLE IF NOT EXISTS research_notes (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    folder_id INTEGER, title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
    body TEXT NOT NULL CHECK(length(body)<=65536), archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    FOREIGN KEY(owner_id,folder_id) REFERENCES research_note_folders(owner_id,id)
);
CREATE INDEX IF NOT EXISTS research_notes_owner ON research_notes(owner_id,archived,updated_at DESC);
CREATE TABLE IF NOT EXISTS research_bookmarks (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    publication_id INTEGER REFERENCES research_publications(id) ON DELETE CASCADE,
    repo_id INTEGER REFERENCES repositories(id) ON DELETE CASCADE,
    wiki_page_id INTEGER REFERENCES research_wiki_pages(id) ON DELETE CASCADE,
    snippet_id INTEGER REFERENCES research_snippets(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    CHECK((publication_id IS NOT NULL)+(repo_id IS NOT NULL)+(wiki_page_id IS NOT NULL)+(snippet_id IS NOT NULL)=1)
);
CREATE UNIQUE INDEX IF NOT EXISTS research_bookmarks_publication ON research_bookmarks(owner_id,publication_id) WHERE publication_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS research_bookmarks_repo ON research_bookmarks(owner_id,repo_id) WHERE repo_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS research_bookmarks_wiki ON research_bookmarks(owner_id,wiki_page_id) WHERE wiki_page_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS research_bookmarks_snippet ON research_bookmarks(owner_id,snippet_id) WHERE snippet_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS research_bookmarks_owner ON research_bookmarks(owner_id,created_at DESC);
CREATE TABLE IF NOT EXISTS research_comments (
    id INTEGER PRIMARY KEY, publication_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    author_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 6000),
    hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)),
    created_at INTEGER NOT NULL, UNIQUE(publication_id,id),
    FOREIGN KEY(publication_id,revision) REFERENCES research_revisions(publication_id,revision) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_comments_revision ON research_comments(publication_id,revision,hidden,id);
CREATE TABLE IF NOT EXISTS research_reviews (
    id INTEGER PRIMARY KEY, publication_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    author_id INTEGER NOT NULL REFERENCES users(id),
    observations TEXT NOT NULL CHECK(length(observations)<=6000),
    limitations TEXT NOT NULL DEFAULT '' CHECK(length(limitations)<=6000),
    recommendation TEXT NOT NULL DEFAULT '' CHECK(length(recommendation)<=6000),
    created_at INTEGER NOT NULL,
    UNIQUE(publication_id,revision,author_id),
    FOREIGN KEY(publication_id,revision) REFERENCES research_revisions(publication_id,revision) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS research_reports (
    id INTEGER PRIMARY KEY, reporter_id INTEGER NOT NULL REFERENCES users(id),
    publication_id INTEGER NOT NULL REFERENCES research_publications(id) ON DELETE CASCADE,
    comment_id INTEGER, reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),
    created_at INTEGER NOT NULL, resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1)),
    FOREIGN KEY(publication_id,comment_id) REFERENCES research_comments(publication_id,id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS research_reports_publication_pending ON research_reports(reporter_id,publication_id) WHERE resolved=0 AND comment_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS research_reports_comment_pending ON research_reports(reporter_id,comment_id) WHERE resolved=0 AND comment_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS research_reports_queue ON research_reports(resolved,id);
CREATE TABLE IF NOT EXISTS research_moderation (
    id INTEGER PRIMARY KEY, admin_id INTEGER NOT NULL REFERENCES users(id),
    publication_id INTEGER NOT NULL REFERENCES research_publications(id),
    comment_id INTEGER,
    action TEXT NOT NULL CHECK(action IN ('hide','resolve','restore')),
    reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 500), created_at INTEGER NOT NULL,
    FOREIGN KEY(publication_id,comment_id) REFERENCES research_comments(publication_id,id)
);
"""

# Добавочная миграция после этапов A/B. SCHEMA выше не меняется.
MIGRATION_2 = """
ALTER TABLE research_notes ADD COLUMN version INTEGER NOT NULL DEFAULT 1 CHECK(version>0);
CREATE TABLE research_snippet_revision_tags (
    snippet_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    tag TEXT NOT NULL CHECK(length(tag) BETWEEN 1 AND 32),
    PRIMARY KEY(snippet_id,revision,tag),
    FOREIGN KEY(snippet_id,revision) REFERENCES research_snippet_revisions(snippet_id,revision) ON DELETE CASCADE
);
CREATE INDEX research_snippet_tags_filter ON research_snippet_revision_tags(tag,snippet_id,revision);
CREATE TABLE research_note_tags (
    note_id INTEGER NOT NULL REFERENCES research_notes(id) ON DELETE CASCADE,
    tag TEXT NOT NULL CHECK(length(tag) BETWEEN 1 AND 32),
    PRIMARY KEY(note_id,tag)
);
CREATE INDEX research_note_tags_filter ON research_note_tags(tag,note_id);
CREATE TRIGGER research_wiki_revision_immutable BEFORE UPDATE ON research_wiki_revisions
BEGIN
    SELECT RAISE(ABORT,'wiki revision is immutable');
END;
CREATE TRIGGER research_snippet_revision_immutable BEFORE UPDATE ON research_snippet_revisions
BEGIN
    SELECT RAISE(ABORT,'snippet revision is immutable');
END;
"""
TRIGGERS = {'research_revision_immutable','research_wiki_revision_immutable','research_snippet_revision_immutable'}

# Этап D. Не изменяем DDL версий 1 и 2.
EXPERIMENT_COLUMNS = """
    question TEXT NOT NULL DEFAULT '' CHECK(length(question)<=4000),
    hypothesis TEXT NOT NULL DEFAULT '' CHECK(length(hypothesis)<=4000),
    method TEXT NOT NULL DEFAULT '' CHECK(length(method)<=4000),
    environment TEXT NOT NULL DEFAULT '' CHECK(length(environment)<=4000),
    expected_result TEXT NOT NULL DEFAULT '' CHECK(length(expected_result)<=4000),
    observed_result TEXT NOT NULL DEFAULT '' CHECK(length(observed_result)<=4000),
    limitations TEXT NOT NULL DEFAULT '' CHECK(length(limitations)<=4000),
    results TEXT NOT NULL DEFAULT '' CHECK(length(results)<=4000)
"""
MIGRATION_3 = """
CREATE TABLE research_experiments (
    publication_id INTEGER NOT NULL, revision INTEGER NOT NULL,
""" + EXPERIMENT_COLUMNS + """,
    PRIMARY KEY(publication_id,revision),
    FOREIGN KEY(publication_id,revision) REFERENCES research_revisions(publication_id,revision) ON DELETE CASCADE
);
CREATE TABLE research_draft_experiments (
    publication_id INTEGER PRIMARY KEY REFERENCES research_drafts(publication_id) ON DELETE CASCADE,
""" + EXPERIMENT_COLUMNS + """
);
CREATE TABLE research_draft_sources (
    id INTEGER PRIMARY KEY,
    publication_id INTEGER NOT NULL REFERENCES research_drafts(publication_id) ON DELETE CASCADE,
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 160),
    author TEXT NOT NULL DEFAULT '' CHECK(length(author)<=160),
    url TEXT NOT NULL DEFAULT '' CHECK(length(url)<=1024),
    accessed_on TEXT NOT NULL DEFAULT '' CHECK(length(accessed_on)<=10),
    license TEXT NOT NULL DEFAULT '' CHECK(length(license)<=120)
);
CREATE INDEX research_draft_sources_publication ON research_draft_sources(publication_id,id);
ALTER TABLE research_git_links ADD COLUMN sha256 TEXT NOT NULL DEFAULT ''
    CHECK(length(sha256) IN (0,64));
CREATE TABLE research_draft_git_links (
    id INTEGER PRIMARY KEY,
    publication_id INTEGER NOT NULL REFERENCES research_drafts(publication_id) ON DELETE CASCADE,
    repo_id INTEGER NOT NULL REFERENCES repositories(id),
    commit_oid TEXT NOT NULL CHECK(length(commit_oid) IN (40,64)),
    file_path TEXT NOT NULL DEFAULT '' CHECK(length(file_path)<=240),
    sha256 TEXT NOT NULL DEFAULT '' CHECK(length(sha256) IN (0,64)),
    UNIQUE(publication_id,repo_id,commit_oid,file_path)
);
CREATE INDEX research_draft_git_links_publication ON research_draft_git_links(publication_id,id);
CREATE INDEX research_git_links_revision ON research_git_links(publication_id,revision,id);
CREATE TABLE research_discussions (
    publication_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    closed INTEGER NOT NULL CHECK(closed IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version>0),
    updated_at INTEGER NOT NULL,
    PRIMARY KEY(publication_id,revision),
    FOREIGN KEY(publication_id,revision) REFERENCES research_revisions(publication_id,revision) ON DELETE CASCADE
);
ALTER TABLE research_reports ADD COLUMN reported_revision INTEGER
    CHECK(reported_revision IS NULL OR reported_revision>0);
UPDATE research_reports SET reported_revision=COALESCE(
    (SELECT revision FROM research_comments c WHERE c.id=research_reports.comment_id AND c.publication_id=research_reports.publication_id),
    (SELECT published_revision FROM research_publications p WHERE p.id=research_reports.publication_id));
CREATE TRIGGER research_experiment_immutable BEFORE UPDATE ON research_experiments
BEGIN SELECT RAISE(ABORT,'experiment snapshot is immutable'); END;
CREATE TRIGGER research_source_immutable BEFORE UPDATE ON research_sources
BEGIN SELECT RAISE(ABORT,'source snapshot is immutable'); END;
CREATE TRIGGER research_git_link_immutable BEFORE UPDATE ON research_git_links
BEGIN SELECT RAISE(ABORT,'Git link snapshot is immutable'); END;
CREATE TRIGGER research_review_immutable BEFORE UPDATE ON research_reviews
BEGIN SELECT RAISE(ABORT,'review is immutable'); END;
CREATE TRIGGER research_report_revision_check BEFORE INSERT ON research_reports
WHEN NEW.reported_revision IS NOT NULL AND (
    NOT EXISTS (SELECT 1 FROM research_revisions v WHERE v.publication_id=NEW.publication_id AND v.revision=NEW.reported_revision)
    OR (NEW.comment_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM research_comments c WHERE c.publication_id=NEW.publication_id AND c.id=NEW.comment_id AND c.revision=NEW.reported_revision)))
BEGIN SELECT RAISE(ABORT,'report revision mismatch'); END;
"""
TRIGGERS.update({'research_experiment_immutable','research_source_immutable','research_git_link_immutable',
                 'research_review_immutable','research_report_revision_check'})
