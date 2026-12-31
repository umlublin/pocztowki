-- Opcjonalna migracja dla baz bez tej kolumny. Aplikacja dodaje ją także przy zapisie.
ALTER TABLE wydanie ADD COLUMN wydanie_podsumowanie TEXT;
