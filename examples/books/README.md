# Example: books

A ready-made `books` collection: `collections/books.json` (data) and `collections/books.schema.json`
(JSON Schema). Import it into a fresh ledger:

```bash
mkdir my-ledger && cd my-ledger
ledgit init --seed ../examples/books/collections
ledgit query books --where "year<1970" --sort -year --table
```
