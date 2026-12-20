# Checklist: CRUD API (an HTTP service that stores and returns records)

## Intake questions

- Who may read and change each record (auth, ownership)?
- What makes two records the same (unique keys), and what happens on a duplicate create?
- How are lists returned: page size, sort order, filters?
- What happens to an update that races another update (last write wins, version check, 409)?
- What does delete mean: gone, soft-deleted, or blocked while other records point to it?

## Input variants

- Case and whitespace in keys and names (`Alice`, `alice`, ` alice `).
- Unicode look-alikes and normalization (`é` as one or two code points).
- Wrong types (`"5"` for `5`, `null`, an array for an object) and missing or extra fields.
- Empty values, zero, negative numbers, huge numbers, very long strings, huge bodies.
- Duplicate JSON keys; the same item twice in one request.
- IDs: not found, malformed, someone else's, deleted.
- Paging values: 0, negative, past the end, a huge page size.

## Paths

- Create, read, update, delete, list: success and each error status.
- Validation error, not found, conflict (duplicate or concurrent update), unauthorized.
- Storage error (database locked or down).
- Timeouts per phase: request body read, database call.
