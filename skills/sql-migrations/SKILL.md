---
name: sql-migrations
description: Create or review a database schema migration (add/drop a column or table, an index, a backfill) for SQL databases. Use when a change touches a database schema, a migrations/ folder, or a .sql file.
---
# SQL migrations

- One migration per change, in the project's migrations/ folder, named with
  the next sequence number and a verb: `0042_add_orders_currency.sql`.
- Every migration has an `up` and a `down`. If the down step would lose
  data, say so in a comment at the top of the file.
- Never edit a migration that has already been applied anywhere; write a new
  one that corrects it.
- Adding a NOT NULL column to a table with rows needs a default, or three
  steps: add it nullable, backfill, then set NOT NULL.
- Large tables: create indexes concurrently where the database supports it,
  and backfill in batches.

Before you finish, go through `skill(name="sql-migrations",
file="reference/checklist.md")`.
