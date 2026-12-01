"""Offline joke catalog and sender-aware delivery for NAC-BBS."""
from datetime import datetime
import hashlib

MAX_REPLY_BYTES = 140

# Keep the seed in code so a fresh BBS database initializes offline.
JOKE_SEED = (
    ('radio', 'Why did the repeater get invited to every party?', 'It always knew how to get the message across.'),
    ('radio', 'Why did the ham bring a ladder to the radio club?', 'He heard the next meeting was on a higher frequency.'),
    ('radio', 'What did the repeater say after hearing the same story twice?', 'I heard you the first time, but I repeated it anyway.'),
    ('radio', 'Why did the operator bring a notebook to the net?', 'He wanted to keep a record of the contacts.'),
    ('radio', 'Why did the antenna start a garden?', 'It wanted to improve its ground plane.'),
    ('radio', 'What is a repeater’s favorite kind of music?', 'Anything with a good return signal.'),
    ('radio', 'Why was the radio operator calm during the storm?', 'He knew how to stay grounded.'),
    ('radio', 'Why did the signal bring a map?', 'It wanted to find a better path.'),
    ('radio', 'What did one antenna say to the other?', 'I feel like we have a strong connection.'),
    ('radio', 'Why did the ham bring a sandwich to the shack?', 'He was expecting a long transmission.'),
    ('radio', 'Why did the radio club start a choir?', 'They already knew how to work on the same frequency.'),
    ('radio', 'What did the repeater say to the weak signal?', 'You can make it; I’ll give you a little boost.'),
    ('radio', 'Why did the operator check the coax twice?', 'He did not want to lose the connection.'),
    ('radio', 'What do you call a radio with excellent manners?', 'A polite transmitter.'),
    ('radio', 'Why did the antenna wear a raincoat?', 'It heard there might be some static weather.'),
    ('radio', 'Why did the ham take a ruler to the tower site?', 'He wanted to measure up to the antenna.'),
    ('radio', 'What did the radio say when it needed a break?', 'I’m going off air for a little while.'),
    ('radio', 'Why did the signal get promoted?', 'It always made a strong impression.'),
    ('radio', 'Why did the repeater join the debate team?', 'It was good at making a point and sending it back.'),
    ('radio', 'What is an antenna’s favorite exercise?', 'A little stretching before it goes on the air.'),
    ('radio', 'Why did the operator bring a flashlight to the shack?', 'To find the light on the radio.'),
    ('radio', 'Why did the radio club open a bakery?', 'They wanted to make more local connections.'),
    ('radio', 'What did the packet say after a successful trip?', 'That was a smooth route.'),
    ('radio', 'Why was the tower such a good listener?', 'It always had its ears up.'),
    ('radio', 'Why did the ham set an alarm before the net?', 'He did not want to miss his time slot.'),
    ('tech', 'Why did the computer go to the doctor?', 'It had a bad case of the bytes.'),
    ('tech', 'Why did the server bring an umbrella?', 'It heard there was a chance of cloud.'),
    ('tech', 'Why did the keyboard get promoted?', 'It had all the right keys.'),
    ('tech', 'Why did the laptop sit by the window?', 'It wanted a better outlook.'),
    ('tech', 'What did the backup drive say to the computer?', 'I’ve got your back.'),
    ('tech', 'Why did the printer join the gym?', 'It wanted to work on its paper jam.'),
    ('tech', 'Why did the computer take a nap?', 'It needed to catch up on its cache.'),
    ('tech', 'What did the router say when it was introduced?', 'Let’s make a connection.'),
    ('tech', 'Why did the programmer bring a ladder?', 'The project had too many levels.'),
    ('tech', 'Why was the password so relaxed?', 'It had plenty of characters to lean on.'),
    ('tech', 'Why did the spreadsheet get invited to dinner?', 'It always brought a table.'),
    ('tech', 'Why did the hard drive go to school?', 'It wanted to improve its memory.'),
    ('tech', 'Why was the mouse so confident?', 'It knew how to point things out.'),
    ('tech', 'Why did the computer like the library?', 'It could check out a few bytes.'),
    ('tech', 'Why did the phone wear glasses?', 'It lost its contacts.'),
    ('tech', 'Why did the website get a sweater?', 'It had too many cold calls.'),
    ('tech', 'What did the USB cable say after a long day?', 'I’m feeling a little wired.'),
    ('tech', 'Why did the database get a calendar?', 'It wanted to keep track of its records.'),
    ('tech', 'Why did the old computer tell great stories?', 'It had a lot of history.'),
    ('tech', 'Why did the technician bring a broom?', 'The desktop was getting cluttered.'),
    ('tech', 'Why did the app bring a suitcase?', 'It was moving to another platform.'),
    ('tech', 'What did the computer say when it finished dinner?', 'That was a byte-sized feast.'),
    ('tech', 'Why did the firewall get a medal?', 'It stood up for the network.'),
    ('tech', 'Why did the website go to the beach?', 'It wanted to surf the net.'),
    ('tech', 'Why did the tech support person carry a pencil?', 'To draw a line under the problem.'),
    ('tech', 'Why did the robot bring a lunchbox?', 'It needed a little byte to eat.'),
    ('general', 'Why did the scarecrow get a promotion?', 'He was outstanding in his field.'),
    ('general', 'Why did the calendar feel popular?', 'It had a lot of dates.'),
    ('general', 'Why did the bicycle fall over?', 'It was two tired.'),
    ('general', 'Why did the baker work so hard?', 'He kneaded the dough.'),
    ('general', 'Why did the coffee file a police report?', 'It got mugged.'),
    ('general', 'Why did the tomato blush?', 'It saw the salad dressing.'),
    ('general', 'Why did the book go to the doctor?', 'It had a bad spine.'),
    ('general', 'Why did the pencil go to the party?', 'It wanted to draw a crowd.'),
    ('general', 'Why did the orange stop rolling?', 'It ran out of juice.'),
    ('general', 'Why did the clock get a time-out?', 'It was tocking too much.'),
    ('general', 'Why did the musician bring a ladder?', 'To reach the high notes.'),
    ('general', 'Why did the gardener get a standing ovation?', 'The audience thought his work was growing on them.'),
    ('general', 'Why did the cookie visit the dentist?', 'It needed a filling.'),
    ('general', 'Why did the cow become an astronaut?', 'It wanted to see the moooon.'),
    ('general', 'Why did the bicycle take a nap?', 'It was exhausted from going around in circles.'),
    ('general', 'Why did the librarian bring a ladder?', 'The best stories were on the top shelf.'),
    ('general', 'Why did the snowman look through the carrots?', 'He was picking his nose.'),
    ('general', 'What do you call a sleeping bull?', 'A bulldozer.'),
    ('general', 'Why did the banana go to the doctor?', 'It was not peeling well.'),
    ('general', 'Why did the dog sit in the shade?', 'It did not want to become a hot dog.'),
    ('general', 'Why did the duck bring a suitcase?', 'It was ready to quack up and leave.'),
    ('general', 'Why did the fish blush?', 'It saw the ocean’s bottom.'),
    ('general', 'Why did the egg hide?', 'It was a little chicken.'),
    ('general', 'Why did the shoe go to school?', 'It wanted to be a little smarter on its feet.'),
    ('general', 'Why did the tree use a computer?', 'It wanted to log in.'),
    ('general', 'Why did the baker carry a ruler?', 'To measure up to the recipe.'),
    ('general', 'Why did the moon skip dinner?', 'It was already full.'),
    ('general', 'Why did the frog take the bus?', 'His car got toad away.'),
    ('general', 'Why did the grape stop in the road?', 'It ran out of jam.'),
    ('general', 'Why did the farmer tell a joke to the corn?', 'He wanted to hear it ear to ear.'),
    ('general', 'Why did the sandwich go to the gym?', 'It wanted to get a little more bread.'),
    ('general', 'What did the left eye say to the right eye?', 'Between us, something smells.'),
    ('general', 'Why did the clock go to the principal’s office?', 'It kept tocking back.'),
    ('general', 'Why did the suitcase get promoted?', 'It always carried its share.'),
    ('general', 'Why did the painter bring a ladder?', 'The job had a lot of high points.'),
    ('general', 'Why did the baker take a nap?', 'He was feeling crumby.'),
    ('general', 'Why did the cheese look in the mirror?', 'It wanted to see how mature it was.'),
    ('general', 'Why did the owl get good grades?', 'It was a real night scholar.'),
    ('general', 'Why did the sheep start a band?', 'It had a lot of baaa-s.'),
    ('general', 'Why did the lemon stop arguing?', 'It did not want to make things more sour.'),
    ('general', 'Why did the umbrella get a compliment?', 'It always had people covered.'),
    ('general', 'Why did the train bring a suitcase?', 'It was going on a track trip.'),
    ('general', 'Why did the chef write a letter?', 'He had a recipe for success.'),
    ('general', 'Why did the book wear a jacket?', 'It wanted a good cover story.'),
    ('general', 'Why did the broom get a day off?', 'It had swept enough for one week.'),
    ('general', 'Why did the penguin bring a suitcase?', 'It was dressed for a cool trip.'),
    ('general', 'Why did the chair apply for a job?', 'It wanted to take a seat at the table.'),
    ('general', 'Why did the candle get invited back?', 'It really brightened the room.'),
    ('general', 'Why did the potato sit in the sun?', 'It wanted to become a sweet potato.'),
)


def ensure_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jokes (
            id INTEGER PRIMARY KEY,
            category TEXT NOT NULL,
            setup TEXT NOT NULL,
            punchline TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS joke_delivery_history (
            sender_hash TEXT NOT NULL,
            joke_id INTEGER NOT NULL REFERENCES jokes(id),
            cycle INTEGER NOT NULL,
            delivered_at TEXT NOT NULL,
            command TEXT NOT NULL CHECK(command IN ('JOKE', 'JOTD')),
            PRIMARY KEY(sender_hash, cycle, joke_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS joke_of_the_day (
            local_date TEXT PRIMARY KEY,
            joke_id INTEGER NOT NULL REFERENCES jokes(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pending_punchline (
            sender_hash TEXT PRIMARY KEY,
            joke_id INTEGER NOT NULL REFERENCES jokes(id),
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_joke_history_sender_cycle
        ON joke_delivery_history(sender_hash, cycle, joke_id)
    """)
    conn.executemany("""
        INSERT OR IGNORE INTO jokes(id, category, setup, punchline)
        VALUES (?, ?, ?, ?)
    """, [(i, category, setup, punchline)
          for i, (category, setup, punchline) in enumerate(JOKE_SEED, 1)])


def _sender_hash(public_key):
    """Use a stable one-way key so history does not store raw public keys."""
    return hashlib.sha256(public_key.lower().encode("utf-8")).hexdigest()


def _current_cycle(conn, sender_hash):
    row = conn.execute("""
        SELECT COALESCE(MAX(cycle), 1) AS cycle
        FROM joke_delivery_history WHERE sender_hash = ?
    """, (sender_hash,)).fetchone()
    return row["cycle"]


def _remember(conn, sender_hash, joke_id, command, cycle):
    conn.execute("""
        INSERT OR IGNORE INTO joke_delivery_history(
            sender_hash, joke_id, cycle, delivered_at, command
        ) VALUES (?, ?, ?, ?, ?)
    """, (
        sender_hash,
        joke_id,
        cycle,
        datetime.now().astimezone().isoformat(timespec="seconds"),
        command,
    ))


def _daily_joke(conn):
    local_date = datetime.now().astimezone().date().isoformat()
    row = conn.execute("""
        SELECT jokes.id, jokes.setup, jokes.punchline
        FROM joke_of_the_day
        JOIN jokes ON jokes.id = joke_of_the_day.joke_id
        WHERE joke_of_the_day.local_date = ? AND jokes.active = 1
    """, (local_date,)).fetchone()
    if row:
        return row

    available = conn.execute("""
        SELECT id, setup, punchline FROM jokes
        WHERE active = 1 ORDER BY id
    """).fetchall()
    if not available:
        return None

    # Deterministic for all users and stable once saved for this date.
    day_seed = int(hashlib.sha256(local_date.encode("ascii")).hexdigest(), 16)
    selected = available[day_seed % len(available)]
    with conn:
        conn.execute("""
            INSERT OR IGNORE INTO joke_of_the_day(local_date, joke_id)
            VALUES (?, ?)
        """, (local_date, selected["id"]))
    return conn.execute("""
        SELECT jokes.id, jokes.setup, jokes.punchline
        FROM joke_of_the_day
        JOIN jokes ON jokes.id = joke_of_the_day.joke_id
        WHERE joke_of_the_day.local_date = ?
    """, (local_date,)).fetchone()


def _next_unseen(conn, sender_hash):
    cycle = _current_cycle(conn, sender_hash)
    row = conn.execute("""
        SELECT jokes.id, jokes.setup, jokes.punchline
        FROM jokes
        WHERE jokes.active = 1
          AND NOT EXISTS (
              SELECT 1 FROM joke_delivery_history AS seen
              WHERE seen.sender_hash = ? AND seen.cycle = ?
                AND seen.joke_id = jokes.id
          )
        ORDER BY jokes.id
        LIMIT 1
    """, (sender_hash, cycle)).fetchone()
    if row:
        return row, cycle

    # The sender has seen every active joke. Begin a fresh rotation.
    cycle += 1
    row = conn.execute("""
        SELECT id, setup, punchline FROM jokes
        WHERE active = 1 ORDER BY id LIMIT 1
    """).fetchone()
    return row, cycle


def _format_joke(conn, sender_hash, joke, command, cycle):
    if joke is None:
        return "No jokes are available right now."

    joke_id = joke["id"]
    setup = joke["setup"]
    punchline = joke["punchline"]
    label = "JOTD" if command == "JOTD" else "JOKE"
    complete = f"{label}: {setup} {punchline}"

    with conn:
        _remember(conn, sender_hash, joke_id, command, cycle)
        if len(complete.encode("utf-8")) <= MAX_REPLY_BYTES:
            conn.execute("DELETE FROM pending_punchline WHERE sender_hash = ?",
                         (sender_hash,))
            return complete

        prompt = f"{label}: {setup} Send PUNCHLINE."
        if len(prompt.encode("utf-8")) > MAX_REPLY_BYTES:
            # Do not truncate a setup. The existing catalog should keep these short.
            return "Joke setup exceeds the radio reply limit."
        conn.execute("""
            INSERT INTO pending_punchline(sender_hash, joke_id, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(sender_hash) DO UPDATE SET
                joke_id=excluded.joke_id, created_at=excluded.created_at
        """, (
            sender_hash,
            joke_id,
            datetime.now().astimezone().isoformat(timespec="seconds"),
        ))
        return prompt


def joke_reply(conn, public_key, command):
    """Return the shared daily joke or this sender's next unseen joke."""
    sender_hash = _sender_hash(public_key)
    command = command.upper()
    with conn:
        if command == "JOTD":
            joke = _daily_joke(conn)
            cycle = _current_cycle(conn, sender_hash)
        else:
            joke, cycle = _next_unseen(conn, sender_hash)
    return _format_joke(conn, sender_hash, joke, command, cycle)


def punchline_reply(conn, public_key):
    sender_hash = _sender_hash(public_key)
    row = conn.execute("""
        SELECT jokes.punchline
        FROM pending_punchline
        JOIN jokes ON jokes.id = pending_punchline.joke_id
        WHERE pending_punchline.sender_hash = ?
    """, (sender_hash,)).fetchone()
    if row is None:
        return "No punchline waiting. Send JOKE or JOTD."

    with conn:
        conn.execute("DELETE FROM pending_punchline WHERE sender_hash = ?",
                     (sender_hash,))
    return f"Punchline: {row['punchline']}"
