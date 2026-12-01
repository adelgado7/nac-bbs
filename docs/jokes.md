# NAC-BBS Joke Commands

NAC-BBS includes a local catalog of 100 family-friendly jokes. The catalog is seeded into the existing `bbs.db` database at startup and works offline.

## Commands

- `JOTD`: everyone gets the same joke for the BBS local calendar date. The date-to-joke choice is stored so it stays stable for that day.
- `JOKE`: receive the next joke you have not seen. The BBS remembers your progress using a SHA-256 hash of your public key, not the raw key. The list starts over after you have seen every active joke.
- `PUNCHLINE`: if the complete joke did not fit in one reply, request its waiting punchline.

The BBS measures the full UTF-8 reply against the 140-byte reply budget. It sends the complete joke when it fits; otherwise it sends the setup and asks for `PUNCHLINE`.

JOTD and JOKE deliveries count as seen for that sender's current rotation. JOTD is shared by date; JOKE is personalized.

## Adding jokes

Add a `(category, setup, punchline)` entry to `JOKE_SEED` in `jokes_v1.py` with a new unused ID/order. The seed rows are inserted with `INSERT OR IGNORE`, so new entries are added to an existing BBS database at startup without replacing saved jokes or user history. Keep setup and punchline text short and check that each response stays within the radio byte budget.
