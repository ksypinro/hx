# Migration review checklist

- [ ] Applies cleanly to an empty database and to a copy of production's schema.
- [ ] `down` restores the previous schema; data loss is stated if any.
- [ ] No table rewrite or long lock on a large table during business hours.
- [ ] New columns: type, nullability and default are explicit.
- [ ] New foreign keys have an index on the referencing column.
- [ ] Application code deployed BEFORE the migration still works after it,
      and code deployed AFTER it still works before it runs.
- [ ] Backfills are idempotent and resumable.
