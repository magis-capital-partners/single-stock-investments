-- Activate versioned private responses only after invalidation is installed.
-- An import stages immutable revisions before changing the publication pointer.
CREATE TRIGGER IF NOT EXISTS fl_reader_change
AFTER UPDATE OF published_revision, letter_date, reporting_period, publication_date, fund_id ON fl_letters
WHEN (new.published_revision IS NOT NULL OR old.published_revision IS NOT NULL)
 AND (new.published_revision IS NOT old.published_revision OR new.letter_date IS NOT old.letter_date
   OR new.reporting_period IS NOT old.reporting_period OR new.publication_date IS NOT old.publication_date
   OR new.fund_id IS NOT old.fund_id)
BEGIN
  UPDATE fl_settings SET value=lower(hex(randomblob(16))) WHERE key='reader_epoch';
END;
CREATE TRIGGER IF NOT EXISTS fl_reader_insert
AFTER INSERT ON fl_letters WHEN new.published_revision IS NOT NULL
BEGIN
  UPDATE fl_settings SET value=lower(hex(randomblob(16))) WHERE key='reader_epoch';
END;
CREATE TRIGGER IF NOT EXISTS fl_reader_remove
AFTER DELETE ON fl_letters WHEN old.published_revision IS NOT NULL
BEGIN
  UPDATE fl_settings SET value=lower(hex(randomblob(16))) WHERE key='reader_epoch';
END;
CREATE TRIGGER IF NOT EXISTS fl_reader_fund
AFTER UPDATE ON fl_funds WHEN new.name IS NOT old.name OR new.manager IS NOT old.manager OR new.strategy IS NOT old.strategy
BEGIN
  UPDATE fl_settings SET value=lower(hex(randomblob(16))) WHERE key='reader_epoch';
END;
INSERT OR IGNORE INTO fl_settings(key,value) VALUES('reader_epoch',lower(hex(randomblob(16))));
