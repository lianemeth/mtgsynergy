-- A card can produce the same event twice, so no set of columns identifies a row.
ALTER TABLE event_index ADD COLUMN id bigserial PRIMARY KEY;
