-- Sign-up finds an owner by how they proved who they are (github:<id>).
CREATE INDEX IF NOT EXISTS owners_via ON owners (verified_via);
