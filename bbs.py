import asyncio
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import mailbox_v1
import boards_v1


DEVICE = (
    "/dev/serial/by-id/"
    "usb-RAKwireless_WisCore_RAK4631_Board_"
    "E0F5CFB4A54536EA-if00"
)

BASE_DIR = Path.home() / "meshcore-bbs"
DB_FILE = BASE_DIR / "bbs.db"
WEATHER_CACHE = BASE_DIR / "weather_cache.json"

# Courtesy advert behavior. When NAC-BBS hears a direct client advert,
# it answers with one zero-hop advert so the client also learns NAC-BBS.
# The per-client cooldown prevents advert ping-pong or repeated chatter.
COURTESY_ADVERT_COOLDOWN_SECONDS = 30 * 60
COURTESY_ADVERT_DELAY_SECONDS = 1.0
MESHCORE_CLIENT_TYPE = 1

# Community directory behavior.
DIR_REPLY_MAX_BYTES = 150
PLAN_MAX_LENGTH = 120


def stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------
# Database
# ---------------------------------------------------------

def get_db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()

    # Existing incoming-message log
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            received_at TEXT NOT NULL,
            sender_key TEXT NOT NULL,
            message TEXT NOT NULL,
            snr REAL
        )
    """)

    # Registered BBS users
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            public_key TEXT PRIMARY KEY,
            display_name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            advertised_name TEXT,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            plan TEXT
        )
    """)

    # Existing databases predate the optional .plan field. Add it in
    # place without disturbing registered users or mailbox data.
    user_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }

    if "plan" not in user_columns:
        conn.execute("ALTER TABLE users ADD COLUMN plan TEXT")

    # Persistent mailbox
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mail (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_key TEXT NOT NULL,
            recipient_key TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL,
            read_at TEXT,
            FOREIGN KEY (sender_key)
                REFERENCES users(public_key),
            FOREIGN KEY (recipient_key)
                REFERENCES users(public_key)
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mail_recipient_unread
        ON mail(recipient_key, read_at)
    """)

    # Current MeshCore device roster. One row per public key.
    # Mailbox identity remains private in the users table and is joined
    # only when needed for local/admin reporting.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS devices (
            public_key TEXT PRIMARY KEY,
            public_id TEXT NOT NULL UNIQUE,
            advertised_name TEXT,
            node_type INTEGER,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            last_event_type TEXT NOT NULL,
            last_snr REAL,
            last_advert_path_len INTEGER,
            sighting_count INTEGER NOT NULL DEFAULT 1
        )
    """)

    # Append-only observation history. This is intentionally metadata
    # only; message bodies are not copied into the sightings log.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sightings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            observed_at TEXT NOT NULL,
            public_key TEXT NOT NULL,
            public_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            advertised_name TEXT,
            mailbox_name TEXT,
            node_type INTEGER,
            snr REAL,
            advert_path_len INTEGER,
            FOREIGN KEY (public_key)
                REFERENCES devices(public_key)
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_devices_last_seen
        ON devices(last_seen_at)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sightings_observed_at
        ON sightings(observed_at)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sightings_public_key
        ON sightings(public_key, observed_at)
    """)

    mailbox_v1.ensure_schema(conn)
    boards_v1.ensure_schema(conn)

    conn.commit()
    conn.close()


def store_incoming_message(sender_key, snr):
    conn = get_db()

    conn.execute(
        """
        INSERT INTO messages (
            received_at,
            sender_key,
            message,
            snr
        )
        VALUES (?, ?, ?, ?)
        """,
        (
            datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
            sender_key,
            "[REDACTED]",
            snr,
        ),
    )

    conn.commit()
    conn.close()


# ---------------------------------------------------------
# MeshCore device observation logger
# ---------------------------------------------------------

def public_node_id(public_key):
    """Return a stable non-raw identifier suitable for future exports."""
    return hashlib.sha256(
        public_key.encode("utf-8")
    ).hexdigest()[:12]


def record_device_sighting(
    public_key,
    event_type,
    advertised_name=None,
    node_type=None,
    snr=None,
    advert_path_len=None,
):
    """Record one heard-device observation without copying message text."""
    if not public_key:
        return

    observed_at = datetime.now().astimezone().isoformat(
        timespec="seconds"
    )
    public_id = public_node_id(public_key)

    user = get_user_by_key(public_key)
    mailbox_name = user["display_name"] if user else None

    conn = get_db()

    conn.execute(
        """
        INSERT INTO devices (
            public_key,
            public_id,
            advertised_name,
            node_type,
            first_seen_at,
            last_seen_at,
            last_event_type,
            last_snr,
            last_advert_path_len,
            sighting_count
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        ON CONFLICT(public_key) DO UPDATE SET
            advertised_name = COALESCE(
                excluded.advertised_name,
                devices.advertised_name
            ),
            node_type = COALESCE(
                excluded.node_type,
                devices.node_type
            ),
            last_seen_at = excluded.last_seen_at,
            last_event_type = excluded.last_event_type,
            last_snr = COALESCE(
                excluded.last_snr,
                devices.last_snr
            ),
            last_advert_path_len = COALESCE(
                excluded.last_advert_path_len,
                devices.last_advert_path_len
            ),
            sighting_count = devices.sighting_count + 1
        """,
        (
            public_key,
            public_id,
            advertised_name,
            node_type,
            observed_at,
            observed_at,
            event_type,
            snr,
            advert_path_len,
        ),
    )

    conn.execute(
        """
        INSERT INTO sightings (
            observed_at,
            public_key,
            public_id,
            event_type,
            advertised_name,
            mailbox_name,
            node_type,
            snr,
            advert_path_len
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            observed_at,
            public_key,
            public_id,
            event_type,
            advertised_name,
            mailbox_name,
            node_type,
            snr,
            advert_path_len,
        ),
    )

    conn.commit()
    conn.close()


# ---------------------------------------------------------
# User registration
# ---------------------------------------------------------

def get_user_by_key(public_key):
    conn = get_db()

    row = conn.execute(
        """
        SELECT *
        FROM users
        WHERE public_key = ?
        """,
        (public_key,),
    ).fetchone()

    conn.close()
    return row


def get_user_by_name(display_name):
    conn = get_db()

    row = conn.execute(
        """
        SELECT *
        FROM users
        WHERE display_name = ? COLLATE NOCASE
        """,
        (display_name.strip(),),
    ).fetchone()

    conn.close()
    return row


def register_user(
    public_key,
    display_name,
    advertised_name=None,
):
    display_name = display_name.strip()

    if not display_name:
        return False, "Name cannot be blank."

    if len(display_name) > 32:
        return False, "Name must be 32 characters or less."

    existing_name = get_user_by_name(display_name)

    if (
        existing_name
        and existing_name["public_key"] != public_key
    ):
        return False, "That BBS name is already registered."

    now = datetime.now().astimezone().isoformat(
        timespec="seconds"
    )

    conn = get_db()

    existing_user = conn.execute(
        """
        SELECT public_key
        FROM users
        WHERE public_key = ?
        """,
        (public_key,),
    ).fetchone()

    if existing_user:
        conn.execute(
            """
            UPDATE users
            SET display_name = ?,
                advertised_name = ?,
                last_seen_at = ?
            WHERE public_key = ?
            """,
            (
                display_name,
                advertised_name,
                now,
                public_key,
            ),
        )

        action = "updated"

    else:
        conn.execute(
            """
            INSERT INTO users (
                public_key,
                display_name,
                advertised_name,
                created_at,
                last_seen_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                public_key,
                display_name,
                advertised_name,
                now,
                now,
            ),
        )

        action = "registered"

    conn.commit()
    conn.close()

    return (
        True,
        f"{display_name} {action} with NAC-BBS."
    )


def get_directory_pages():
    """Return alphabetized directory pages within the MeshCore text limit."""
    conn = get_db()
    rows = conn.execute(
        """
        SELECT display_name
        FROM users
        ORDER BY display_name COLLATE NOCASE
        """
    ).fetchall()
    conn.close()

    names = [row["display_name"] for row in rows]
    total = len(names)

    def build_pages(estimated_page_count):
        pages = []
        current_lines = []
        page_number = 1

        for index, name in enumerate(names, start=1):
            entry = f"{index}. {name}"
            trial_lines = current_lines + [entry]
            header = (
                f"NAC-BBS Directory {page_number}/"
                f"{estimated_page_count} ({total} users)"
            )
            # Reserve room for a continuation line while packing pages.
            candidate = "\n".join(
                [header, *trial_lines, f"More: DIR {page_number + 1}"]
            )

            if (
                len(candidate.encode("utf-8")) <= DIR_REPLY_MAX_BYTES
                or not current_lines
            ):
                current_lines = trial_lines
            else:
                pages.append(current_lines)
                page_number += 1
                current_lines = [entry]

        if current_lines or not pages:
            pages.append(current_lines)

        return pages

    estimated_page_count = 1
    for _ in range(10):
        pages = build_pages(estimated_page_count)
        actual_page_count = len(pages)
        if actual_page_count == estimated_page_count:
            break
        estimated_page_count = actual_page_count

    return pages, total


def directory_reply(page=1):
    pages, total = get_directory_pages()
    total_pages = len(pages)

    if page < 1 or page > total_pages:
        return (
            f"Directory has {total_pages} page(s). "
            f"Use DIR 1 through DIR {total_pages}."
        )

    lines = [
        f"NAC-BBS Directory {page}/{total_pages} "
        f"({total} registered)"
    ]
    lines.extend(pages[page - 1])

    if page < total_pages:
        lines.append(f"More: DIR {page + 1}")

    reply = "\n".join(lines)
    if len(reply.encode("utf-8")) > DIR_REPLY_MAX_BYTES:
        # Defensive fallback if an unusually large directory page label
        # grows beyond the reserved space.
        return (
            f"Directory has {total_pages} pages. "
            f"Use DIR {page + 1} to continue."
            if page < total_pages
            else f"Directory page {page}/{total_pages} is too long."
        )

    return reply

def set_user_plan(public_key, plan):
    """Set, replace, or clear a registered user's short public .plan."""
    plan = plan.strip()

    if len(plan) > PLAN_MAX_LENGTH:
        return (
            f"Plan too long. Maximum is "
            f"{PLAN_MAX_LENGTH} characters."
        )

    conn = get_db()
    conn.execute(
        """
        UPDATE users
        SET plan = ?
        WHERE public_key = ?
        """,
        (plan or None, public_key),
    )
    conn.commit()
    conn.close()

    if plan:
        return "Your .plan has been updated."

    return "Your .plan has been cleared."


def who_reply(display_name):
    user = get_user_by_name(display_name)

    if not user:
        return f"No registered user named {display_name}."

    lines = [
        user["display_name"],
        "Registered NAC-BBS user",
        "",
    ]

    plan = user["plan"]

    if plan:
        lines.extend([
            "Plan:",
            plan,
        ])
    else:
        lines.append("No plan set.")

    return "\n".join(lines)



def update_last_seen(public_key, advertised_name=None):
    conn = get_db()

    conn.execute(
        """
        UPDATE users
        SET last_seen_at = ?,
            advertised_name = COALESCE(?, advertised_name)
        WHERE public_key = ?
        """,
        (
            datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
            advertised_name,
            public_key,
        ),
    )

    conn.commit()
    conn.close()


# ---------------------------------------------------------
# Mailbox
# ---------------------------------------------------------

def mailbox_status(public_key):
    conn = get_db()

    unread = conn.execute(
        """
        SELECT COUNT(*) AS count
        FROM mail
        WHERE recipient_key = ?
          AND read_at IS NULL
        """,
        (public_key,),
    ).fetchone()["count"]

    total = conn.execute(
        """
        SELECT COUNT(*) AS count
        FROM mail
        WHERE recipient_key = ?
        """,
        (public_key,),
    ).fetchone()["count"]

    conn.close()

    return unread, total


def store_mail(sender_key, recipient_key, message):
    conn = get_db()

    conn.execute(
        """
        INSERT INTO mail (
            sender_key,
            recipient_key,
            message,
            created_at
        )
        VALUES (?, ?, ?, ?)
        """,
        (
            sender_key,
            recipient_key,
            message,
            datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
        ),
    )

    conn.commit()
    conn.close()


def read_next_mail(public_key):
    conn = get_db()

    row = conn.execute(
        """
        SELECT
            mail.id,
            mail.sender_key,
            mail.message,
            mail.created_at,
            users.display_name AS sender_name
        FROM mail
        JOIN users
          ON users.public_key = mail.sender_key
        WHERE mail.recipient_key = ?
          AND mail.read_at IS NULL
        ORDER BY mail.id ASC
        LIMIT 1
        """,
        (public_key,),
    ).fetchone()

    if not row:
        conn.close()
        return None

    conn.execute(
        """
        UPDATE mail
        SET read_at = ?
        WHERE id = ?
        """,
        (
            datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
            row["id"],
        ),
    )

    conn.commit()
    conn.close()

    return row


# ---------------------------------------------------------
# Weather
# ---------------------------------------------------------

def get_weather_reply():
    if not WEATHER_CACHE.exists():
        return "WX unavailable. No cached NWS forecast yet."

    try:
        data = json.loads(
            WEATHER_CACHE.read_text()
        )
    except Exception:
        return "WX unavailable. Weather cache could not be read."

    updated_at = data.get("updated_at")
    current = data.get("current", {})
    forecast = data.get("forecast", [])

    lines = ["NAC WX"]

    temp = current.get("temperature_f")
    desc = current.get("description")

    if temp is not None or desc:
        parts = []

        if temp is not None:
            parts.append(f"{temp}F")

        if desc:
            parts.append(desc)

        lines.append(
            "Now: " + ", ".join(parts)
        )

    for period in forecast[:2]:
        name = period.get("name")
        temperature = period.get("temperature")
        unit = period.get("temperature_unit", "F")
        short = period.get("short_forecast")

        parts = []

        if temperature is not None:
            parts.append(f"{temperature}{unit}")

        if short:
            parts.append(short)

        if name and parts:
            lines.append(
                f"{name}: " + ", ".join(parts)
            )

    if updated_at:
        try:
            update_time = datetime.fromisoformat(
                updated_at
            )

            age = (
                datetime.now().astimezone()
                - update_time
            )

            lines.append(
                "Updated: "
                + update_time.strftime(
                    "%b %d %I:%M %p"
                )
            )

            if age.total_seconds() > 8 * 3600:
                lines.append(
                    "Forecast may be stale; "
                    "Internet update unavailable."
                )

        except Exception:
            pass

    return "\n".join(lines)


def get_weather_summary():
    """Return a short one-line weather summary for greetings."""
    if not WEATHER_CACHE.exists():
        return "Weather: unavailable."

    try:
        data = json.loads(WEATHER_CACHE.read_text())
    except Exception:
        return "Weather: unavailable."

    current = data.get("current", {})
    temp = current.get("temperature_f")
    desc = current.get("description")

    parts = []

    if temp is not None:
        parts.append(f"{temp}F")

    if desc:
        parts.append(desc)

    if not parts:
        return "Weather: unavailable."

    return "Weather: " + ", ".join(parts)


# ---------------------------------------------------------
# Commands
# ---------------------------------------------------------

def _process_admin_board_command(text, public_key, conn):
    """Run a board-management command after the role check succeeds."""
    parts = text.split(None, 3)
    if len(parts) < 3 or parts[2].upper() == "HELP":
        return (
            "ADMIN BOARD CREATE <name>|<description>; "
            "LIST; ARCHIVE <name>; RESTORE <name>"
        )

    action = parts[2].upper()
    remainder = parts[3].strip() if len(parts) > 3 else ""

    if action == "LIST" and not remainder:
        return boards_v1.list_boards(conn, include_archived=True)

    if action == "CREATE":
        if not remainder:
            return "Usage: ADMIN BOARD CREATE <name>|<description>"
        if "|" in remainder:
            name, description = remainder.split("|", 1)
        else:
            name, description = remainder, ""
        board_id, reply = boards_v1.create_board(
            conn, name, description, created_by=public_key
        )
        if board_id is not None:
            boards_v1.audit(conn, public_key, "create_board", str(board_id), name)
        return reply

    if action in {"ARCHIVE", "RESTORE"} and remainder:
        status = "archived" if action == "ARCHIVE" else "active"
        changed, reply = boards_v1.set_board_status(conn, remainder, status)
        if changed:
            board = boards_v1.find_board(conn, remainder)
            boards_v1.audit(conn, public_key, f"{action.lower()}_board",
                            str(board["id"]), board["name"])
        return reply

    return (
        "Use ADMIN BOARD CREATE <name>|<description>, LIST, "
        "ARCHIVE <name>, or RESTORE <name>."
    )


def _is_superadmin(public_key, conn):
    return _bbs_role(public_key, conn) == "superadmin"


def _bbs_role(public_key, conn):
    has_roles = conn.execute("""SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'admin_roles'""").fetchone()
    if not has_roles:
        return None
    row = conn.execute(
        "SELECT role FROM admin_roles WHERE public_key = ?",
        (public_key,),
    ).fetchone()
    return row["role"] if row else None


def _can_moderate(public_key, conn):
    return _bbs_role(public_key, conn) in {"superadmin", "admin", "sysop"}


def _process_moderation_command(text, public_key, conn):
    """Moderate individual board posts without deleting their history."""
    parts = text.split(None, 3)
    if len(parts) < 3 or parts[2].upper() == "HELP":
        return (
            "ADMIN MOD LIST [page]; HIDE <id>|<reason>; "
            "RESTORE <id>; hides retain audit history."
        )

    action = parts[2].upper()
    payload = parts[3].strip() if len(parts) > 3 else ""
    if action == "LIST":
        try:
            page = int(payload or "1")
        except ValueError:
            return "Usage: ADMIN MOD LIST [page]"
        return boards_v1.list_posts_for_moderation(conn, page)

    if action in {"HIDE", "RESTORE"} and payload:
        if "|" in payload:
            post_text, reason = payload.split("|", 1)
        else:
            post_text, reason = payload, ""
        try:
            post_id = int(post_text.strip())
        except ValueError:
            return f"Usage: ADMIN MOD {action} <post-id>" + ("|<reason>" if action == "HIDE" else "")
        _, reply = boards_v1.moderate_post(
            conn, public_key, post_id, action.lower(), reason
        )
        return reply

    return "Use ADMIN MOD LIST [page], HIDE <id>|<reason>, or RESTORE <id>."


def _process_admin_role_command(text, public_key, conn):
    """Allow superadmins to assign or remove moderator roles over the air."""
    parts = text.split(None, 3)
    if len(parts) < 3 or parts[2].upper() == "HELP":
        return "ADMIN ROLE LIST [page]; GRANT <name>|sysop; REVOKE <name>."
    if not conn.execute("""SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'admin_roles'""").fetchone():
        return "Admin roles are not installed on this BBS."

    action = parts[2].upper()
    payload = parts[3].strip() if len(parts) > 3 else ""
    if action == "LIST":
        try:
            page = int(payload or "1")
        except ValueError:
            return "Usage: ADMIN ROLE LIST [page]"
        if page < 1:
            return "Use ADMIN ROLE LIST [page]."
        size = 3
        total = conn.execute("SELECT COUNT(*) FROM admin_roles").fetchone()[0]
        pages = max(1, (total + size - 1) // size)
        if page > pages:
            return f"Roles: {total}. Use ADMIN ROLE LIST 1-{pages}."
        rows = conn.execute("""SELECT u.display_name, a.role
            FROM admin_roles a JOIN users u ON u.public_key = a.public_key
            ORDER BY u.display_name COLLATE NOCASE LIMIT ? OFFSET ?""",
            (size, (page - 1) * size)).fetchall()
        if not rows:
            return "No administrator roles are assigned."
        lines = [f"BBS roles {page}/{pages}:"]
        lines.extend(f"{row['display_name'][:20]}={row['role']}" for row in rows)
        if page < pages:
            lines.append(f"More: ADMIN ROLE LIST {page + 1}")
        return boards_v1.radio_limit("; ".join(lines))

    if action == "GRANT" and "|" in payload:
        name, role = (piece.strip() for piece in payload.split("|", 1))
        role = role.lower()
        if role not in {"sysop", "admin"}:
            return "Assign sysop or admin here; superadmin changes use the local terminal."
        if not name:
            return "Usage: ADMIN ROLE GRANT <registered name>|sysop"
        target = conn.execute("""SELECT public_key, display_name FROM users
            WHERE display_name = ? COLLATE NOCASE""", (name,)).fetchone()
        if target is None:
            return "Registered user not found. Check the exact BBS display name."
        existing = conn.execute("SELECT role FROM admin_roles WHERE public_key = ?",
                                 (target["public_key"],)).fetchone()
        old_role = existing["role"] if existing else "user"
        if old_role == role:
            return f"{target['display_name']} already has role {role}."
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with conn:
            conn.execute("""INSERT INTO admin_roles
                (public_key, role, granted_at, granted_by) VALUES (?, ?, ?, ?)
                ON CONFLICT(public_key) DO UPDATE SET role=excluded.role,
                    granted_at=excluded.granted_at, granted_by=excluded.granted_by""",
                (target["public_key"], role, stamp, public_key))
            boards_v1.audit(conn, public_key, "grant_role", target["public_key"],
                            f"{old_role} -> {role}")
        return f"Assigned {role} to {target['display_name']}."

    if action == "REVOKE" and payload:
        target = conn.execute("""SELECT u.public_key, u.display_name, a.role
            FROM users u JOIN admin_roles a ON a.public_key = u.public_key
            WHERE u.display_name = ? COLLATE NOCASE""", (payload,)).fetchone()
        if target is None:
            return "Moderator not found. Check the exact BBS display name."
        if target["role"] == "superadmin":
            return "Superadmin roles can only be changed from the local terminal."
        with conn:
            conn.execute("DELETE FROM admin_roles WHERE public_key = ?",
                         (target["public_key"],))
            boards_v1.audit(conn, public_key, "revoke_role", target["public_key"],
                            f"Removed role {target['role']}")
        return f"Removed {target['role']} role from {target['display_name']}."

    return "Use ADMIN ROLE LIST [page], GRANT <name>|sysop, or REVOKE <name>."

def process_command(
    text,
    public_key,
    advertised_name,
):
    stripped = text.strip()
    upper = stripped.upper()
    user = get_user_by_key(public_key)

    if upper == "BOARDS" or upper.startswith("BOARDS "):
        page_text = stripped[6:].strip() if upper != "BOARDS" else "1"
        try:
            page = int(page_text)
        except ValueError:
            return "Usage: BOARDS [page]"
        conn = get_db()
        try:
            return boards_v1.list_boards(conn, page)
        finally:
            conn.close()

    if upper.startswith("BOARD "):
        board_arg = stripped[6:].strip()
        page = 1
        candidate = board_arg.rsplit(None, 1)
        if len(candidate) == 2 and candidate[1].isdigit():
            board_arg, page_text = candidate
            page = int(page_text)
        board_name = board_arg.strip()
        if not board_name:
            return "Usage: BOARD <name> [page]"
        conn = get_db()
        try:
            return boards_v1.board_preview(conn, board_name, page)
        finally:
            conn.close()

    if upper.startswith("BREAD"):
        args = stripped.split()
        if len(args) not in (2, 3) or not args[1].isdigit():
            return "Usage: BREAD <post-id> [part]"
        part = 1
        if len(args) == 3:
            if not args[2].isdigit():
                return "Usage: BREAD <post-id> [part]"
            part = int(args[2])
        conn = get_db()
        try:
            return boards_v1.read_post(conn, int(args[1]), part)
        finally:
            conn.close()

    if upper.startswith("POST "):
        payload = stripped[5:].strip()
        if "|" not in payload:
            return "Usage: POST <board>|<message>"
        board_name, body = payload.split("|", 1)
        conn = get_db()
        try:
            return boards_v1.post_message(conn, public_key, board_name, body)
        finally:
            conn.close()

    if upper.startswith("ADMIN BOARD"):
        conn = get_db()
        try:
            if not _is_superadmin(public_key, conn):
                return "Superadmin access required."
            return _process_admin_board_command(stripped, public_key, conn)
        finally:
            conn.close()

    if upper.startswith("ADMIN MOD"):
        conn = get_db()
        try:
            if not _can_moderate(public_key, conn):
                return "Sysop or admin access required."
            return _process_moderation_command(stripped, public_key, conn)
        finally:
            conn.close()

    if upper.startswith("ADMIN ROLE"):
        conn = get_db()
        try:
            if not _is_superadmin(public_key, conn):
                return "Superadmin access required."
            return _process_admin_role_command(stripped, public_key, conn)
        finally:
            conn.close()

    if upper in {"HELLO", "HI", "HEY"}:
        now = datetime.now()
        lines = []

        if user:
            lines.append(f"Hello {user['display_name']}!")
        else:
            lines.append("Hello from NAC-BBS!")

        lines.append("Nacogdoches, Texas")
        lines.append(now.strftime("%b %d, %Y - %I:%M %p"))
        lines.append(get_weather_summary())

        if user:
            unread, _ = mailbox_status(public_key)

            if unread == 1:
                lines.append("You have 1 unread message.")
            else:
                lines.append(f"You have {unread} unread messages.")

            if unread:
                lines.append("Send READ to read mail, or HELP for the menu.")
            else:
                lines.append("Send HELP for the menu.")
        else:
            lines.append("New here? Send REGISTER Your Name")
            lines.append("Send HELP for the menu.")

        return "\n".join(lines)

    if upper in {"HELP", "HELP 1"}:
        return (
            "NAC-BBS HELP 1/2\n"
            "HELLO ABOUT TIME WX BYE\n"
            "REGISTER <name>; DIR [page]; WHO <name>\n"
            "PLAN [text|CLEAR]; HELP 2 (mail/boards)"
        )

    if upper == "HELP 2":
        return (
            "NAC-BBS HELP 2/2\n"
            "MAIL [command]; SEND name|text\n"
            "BOARDS [page]; BOARD <name> [page]\n"
            "POST <board>|<text>; BREAD <id> [part]\n"
            "HELP MAIL/BOARD"
        )

    if upper == "HELP BOARD":
        return (
            "BOARDS [page]: list.\n"
            "BOARD <name> [page]: browse.\n"
            "BREAD <id> [part]: read.\n"
            "POST <board>|<text>: public post.\n"
            "ADMIN BOARD: admin tools."
        )

    if upper == "HELP MOD":
        conn = get_db()
        try:
            if not _can_moderate(public_key, conn):
                return "Moderator help is available to assigned sysops/admins."
            return _process_moderation_command("ADMIN MOD HELP", public_key, conn)
        finally:
            conn.close()

    if upper == "HELP ADMIN":
        conn = get_db()
        try:
            if not _is_superadmin(public_key, conn):
                return "Superadmin access required."
            return "ADMIN ROLE LIST; GRANT name|sysop; REVOKE name. ADMIN BOARD HELP."
        finally:
            conn.close()

    if upper == "HELP":
        return "Send HELP 1, HELP 2, HELP MAIL, or HELP BOARD."

    if upper == "BYE":
        return (
            "NAC-BBS: Nice talking with you! "
            "Stop by and say hello when you're back. Take care!"
        )

    if upper == "ABOUT":
        return (
            "NAC-BBS is an experimental "
            "EastTexasMeshNet MeshCore BBS "
            "in Nacogdoches, Texas."
        )

    if upper == "TIME":
        return datetime.now().strftime(
            "NAC-BBS time: %Y-%m-%d %H:%M:%S"
        )

    if upper == "WX":
        return get_weather_reply()

    if upper.startswith("REGISTER "):
        display_name = stripped[9:].strip()

        success, reply = register_user(
            public_key,
            display_name,
            advertised_name,
        )

        return reply

    if upper == "DIR" or upper.startswith("DIR "):
        if upper == "DIR":
            page = 1
        else:
            page_text = stripped[4:].strip()

            try:
                page = int(page_text)
            except ValueError:
                return "Usage: DIR or DIR <page>"

        return directory_reply(page)

    if upper.startswith("WHO "):
        display_name = stripped[4:].strip()

        if not display_name:
            return "Usage: WHO <name>"

        return who_reply(display_name)

    if upper == "WHO":
        return "Usage: WHO <name>"

    if upper == "PLAN":
        if not user:
            return (
                "You are not registered. "
                "Use REGISTER <name> first."
            )

        if user["plan"]:
            return f"Your .plan: {user['plan']}"

        return "You have no .plan set. Use PLAN <text>."

    if upper == "PLAN CLEAR":
        if not user:
            return (
                "You are not registered. "
                "Use REGISTER <name> first."
            )

        return set_user_plan(public_key, "")

    if upper.startswith("PLAN "):
        if not user:
            return (
                "You are not registered. "
                "Use REGISTER <name> first."
            )

        plan = stripped[5:].strip()

        if not plan:
            return "Usage: PLAN <text> or PLAN CLEAR"

        return set_user_plan(public_key, plan)


    mailbox_response = mailbox_v1.handle(stripped, public_key, user, get_db)
    if mailbox_response is not None:
        return mailbox_response

    if upper == "MAIL":
        if not user:
            return (
                "You are not registered. "
                "Use REGISTER <name> first."
            )

        unread, total = mailbox_status(
            public_key
        )

        return (
            f"Mailbox for {user['display_name']}: "
            f"{unread} unread, {total} total."
        )

    if upper == "READ":
        if not user:
            return (
                "You are not registered. "
                "Use REGISTER <name> first."
            )

        message = read_next_mail(public_key)

        if not message:
            return "No unread mail."

        created = datetime.fromisoformat(
            message["created_at"]
        )

        return (
            f"From {message['sender_name']} "
            f"{created.strftime('%b %d %I:%M %p')}: "
            f"{message['message']}"
        )

    if upper.startswith("SEND "):
        if not user:
            return (
                "You are not registered. "
                "Use REGISTER <name> first."
            )

        body = stripped[5:].strip()

        if "|" not in body:
            return (
                "Usage: SEND <name>|<message>"
            )

        recipient_name, message = body.split(
            "|",
            1,
        )

        recipient_name = recipient_name.strip()
        message = message.strip()

        if not recipient_name or not message:
            return (
                "Usage: SEND <name>|<message>"
            )

        if len(message) > 500:
            return (
                "Message too long. "
                "Maximum is 500 characters."
            )

        recipient = get_user_by_name(
            recipient_name
        )

        if not recipient:
            return (
                f"No registered user named "
                f"{recipient_name}."
            )

        store_mail(
            public_key,
            recipient["public_key"],
            message,
        )

        return (
            f"Message saved for "
            f"{recipient['display_name']}."
        )

    return (
        "Unknown command. Send HELP."
    )


# ---------------------------------------------------------
# MeshCore identity resolution
# ---------------------------------------------------------

def resolve_contact(
    contacts,
    prefix,
):
    for public_key, contact in contacts.items():
        if public_key.startswith(prefix):
            return public_key, contact

    return None, None


# ---------------------------------------------------------
# Main
# ---------------------------------------------------------

async def main():
    from meshcore import MeshCore, EventType

    init_db()

    print(f"[{stamp()}] Starting NAC-BBS")
    print(f"[{stamp()}] Connecting to {DEVICE}")

    meshcore = await MeshCore.create_serial(
        DEVICE,
        115200,
        debug=False,
    )

    print(f"[{stamp()}] Connected.")

    result = await meshcore.commands.send_appstart()

    if result.type == EventType.ERROR:
        print(f"[{stamp()}] APPSTART failed:")
        print(result.payload)
        await meshcore.disconnect()
        return

    print(
        f"[{stamp()}] Radio: "
        f"{result.payload.get('name', 'Unknown')}"
    )

    print(
        f"[{stamp()}] Location: "
        f"{result.payload.get('adv_lat')}, "
        f"{result.payload.get('adv_lon')}"
    )

    print(
        f"[{stamp()}] Advert location policy: "
        f"{result.payload.get('adv_loc_policy', 'Unknown')}"
    )

    contacts_result = (
        await meshcore.commands.get_contacts()
    )

    if contacts_result.type == EventType.ERROR:
        contacts = {}
        print(
            f"[{stamp()}] Could not load contacts."
        )
    else:
        contacts = contacts_result.payload

        print(
            f"[{stamp()}] Loaded "
            f"{len(contacts)} contacts."
        )

    # Track the last courtesy advert sent for each client public key.
    courtesy_advert_times = {}

    # Temporary delivery diagnostics. A MSG_SENT response means the
    # companion accepted the send command; a matching ACK is separate.
    pending_reply_acks = {}
    recent_ack_codes = {}
    timed_out_reply_acks = {}

    def normalize_ack_code(value):
        if isinstance(value, (bytes, bytearray)):
            return bytes(value).hex()
        if isinstance(value, str):
            return value.lower().removeprefix("0x")
        return ""

    async def handle_ack(event):
        payload = event.payload or {}
        code = normalize_ack_code(payload.get("code"))
        if not code:
            print(f"[{stamp()}] ACK event had no code.")
            return

        now = asyncio.get_running_loop().time()
        for old_code, seen_at in list(recent_ack_codes.items()):
            if now - seen_at > 120:
                recent_ack_codes.pop(old_code, None)
        recent_ack_codes[code] = now

        trip_time = payload.get("trip_time")
        trip_text = (
            f"; round trip {trip_time} ms"
            if trip_time is not None
            else ""
        )

        pending = pending_reply_acks.pop(code, None)
        if pending:
            print(
                f"[{stamp()}] DELIVERY ACK received for reply "
                f"to {pending['sender']}{trip_text}."
            )
            return

        timed_out = timed_out_reply_acks.pop(code, None)
        if timed_out:
            print(
                f"[{stamp()}] LATE DELIVERY ACK received for reply "
                f"to {timed_out['sender']}{trip_text}."
            )
            return

        print(
            f"[{stamp()}] Unmatched delivery ACK: {code}{trip_text}."
        )

    async def report_ack_timeout(code, sender_name, timeout_seconds):
        await asyncio.sleep(timeout_seconds)
        pending = pending_reply_acks.pop(code, None)
        if pending:
            timed_out_reply_acks[code] = pending
            print(
                f"[{stamp()}] No delivery ACK for reply to "
                f"{sender_name} within {timeout_seconds:.0f}s "
                f"(expected ACK {code})."
            )

    async def refresh_contacts():
        nonlocal contacts

        result = (
            await meshcore.commands.get_contacts()
        )

        if result.type != EventType.ERROR:
            contacts = result.payload

    async def scheduled_advertisements():
        while True:
            now = datetime.now().astimezone()

            if now.minute < 30:
                next_run = now.replace(
                    minute=30,
                    second=0,
                    microsecond=0,
                )
            else:
                next_run = (
                    now + timedelta(hours=1)
                ).replace(
                    minute=0,
                    second=0,
                    microsecond=0,
                )

            delay = (next_run - now).total_seconds()
            await asyncio.sleep(delay)

            print(
                f"[{stamp()}] Sending scheduled "
                f"NAC-BBS flood advertisement..."
            )

            result = await meshcore.commands.send_advert(
                flood=True,
            )

            if result.type == EventType.ERROR:
                print(
                    f"[{stamp()}] ERROR sending scheduled "
                    f"advertisement:"
                )
                print(result.payload)
            else:
                print(
                    f"[{stamp()}] Scheduled NAC-BBS "
                    f"flood advertisement sent."
                )

    async def handle_contact_message(event):
        msg = event.payload

        sender_prefix = msg.get(
            "pubkey_prefix",
            "",
        )

        text = msg.get("text", "")
        snr = msg.get("SNR")

        print()
        print("----------------------------------------")
        print(f"[{stamp()}] DIRECT MESSAGE")
        print(f"From key prefix: {sender_prefix}")
        print(f"SNR:  {snr}")
        message_bytes = len(text.encode("utf-8"))
        preview = "".join(
            character
            for character in str(text)
            if character.isprintable()
        )[:10]
        print(f"Message length: {message_bytes} bytes")
        print(f"Message preview (first 10 chars): {preview!r}")
        print("----------------------------------------")

        public_key, contact = resolve_contact(
            contacts,
            sender_prefix,
        )

        if not public_key:
            print(
                f"[{stamp()}] Sender not in "
                f"contact cache. Refreshing..."
            )

            await refresh_contacts()

            public_key, contact = resolve_contact(
                contacts,
                sender_prefix,
            )

        if not public_key:
            print(
                f"[{stamp()}] Could not resolve "
                f"full public key."
            )
            return

        advertised_name = contact.get(
            "adv_name",
            "",
        )
        registered_user = get_user_by_key(public_key)
        sender_name = (
            registered_user["display_name"]
            if registered_user
            else advertised_name
        )
        sender_name = "".join(
            character
            for character in str(sender_name or "Unknown")
            if character.isprintable()
        )[:32].strip()
        print(
            f"[{stamp()}] Resolved sender: "
            f"{sender_name or 'Unknown'} "
            f"(key prefix {sender_prefix})"
        )

        record_device_sighting(
            public_key,
            "DIRECT_MESSAGE",
            advertised_name=advertised_name,
            node_type=contact.get("type"),
            snr=snr,
        )

        # Store reception metadata only, never the incoming command or mail body.
        store_incoming_message(
            public_key,
            snr,
        )

        if get_user_by_key(public_key):
            update_last_seen(
                public_key,
                advertised_name,
            )

        reply = process_command(
            text,
            public_key,
            advertised_name,
        )

        reply_bytes = len(reply.encode("utf-8"))
        print(
            f"[{stamp()}] Reply prepared: {reply_bytes} bytes "
            "(content omitted)."
        )

        send_result = (
            await meshcore.commands.send_msg(
                contact,
                reply,
            )
        )

        if send_result.type == EventType.ERROR:
            error_payload = send_result.payload or {}
            error_code = error_payload.get("error_code")
            error_name = error_payload.get("code_string")
            print(
                f"[{stamp()}] ERROR sending reply: "
                f"code={error_code!r}, reason={error_name!r}"
            )
        else:
            payload = send_result.payload or {}
            route_type = payload.get("type")
            route_label = {
                0: "direct",
                1: "flood",
            }.get(route_type, f"unknown ({route_type})")
            print(
                f"[{stamp()}] Reply send mode: {route_label}."
            )
            expected_ack = normalize_ack_code(
                payload.get("expected_ack")
            )
            if not expected_ack:
                print(
                    f"[{stamp()}] Companion accepted reply send "
                    "but returned no expected ACK code."
                )
            else:
                suggested_ms = payload.get("suggested_timeout")
                try:
                    timeout_seconds = max(
                        30.0,
                        float(suggested_ms) / 1000.0 * 1.5,
                    )
                except (TypeError, ValueError):
                    timeout_seconds = 60.0
                timeout_seconds = min(timeout_seconds, 180.0)

                recent_at = recent_ack_codes.get(expected_ack)
                now = asyncio.get_running_loop().time()
                if recent_at is not None and now - recent_at <= 120:
                    print(
                        f"[{stamp()}] DELIVERY ACK already observed "
                        f"for reply to {sender_name} "
                        f"(expected ACK {expected_ack})."
                    )
                else:
                    pending_reply_acks[expected_ack] = {
                        "sender": sender_name or "Unknown",
                    }
                    print(
                        f"[{stamp()}] Companion accepted reply send; "
                        f"awaiting delivery ACK {expected_ack} "
                        f"(timeout {timeout_seconds:.0f}s)."
                    )
                    asyncio.create_task(
                        report_ack_timeout(
                            expected_ack,
                            sender_name or "Unknown",
                            timeout_seconds,
                        )
                    )

    async def handle_advertisement(event):
        advert_key = event.payload.get(
            "public_key",
            "",
        )

        print(
            f"[{stamp()}] Advertisement: "
            f"{advert_key[:12]}"
        )

        await refresh_contacts()

        public_key, contact = resolve_contact(
            contacts,
            advert_key,
        )

        if not public_key or not contact:
            print(
                f"[{stamp()}] Advertiser not found in "
                f"contact cache after refresh."
            )
            return

        name = contact.get(
            "adv_name",
            public_key[:12],
        )
        node_type = contact.get("type")
        path_len = None

        # The Companion exposes the route taken by the most recently
        # received advert separately from the normal stored route.
        get_advert_path = getattr(
            meshcore.commands,
            "get_advert_path",
            None,
        )

        if get_advert_path is not None:
            path_result = await get_advert_path(contact)

            if (
                path_result is not None
                and path_result.type != EventType.ERROR
            ):
                path_len = path_result.payload.get(
                    "path_len"
                )

        record_device_sighting(
            public_key,
            "ADVERTISEMENT",
            advertised_name=name,
            node_type=node_type,
            advert_path_len=path_len,
        )

        # Courtesy adverts are only useful for client/companion nodes.
        if node_type != MESHCORE_CLIENT_TYPE:
            return

        if path_len is None:
            print(
                f"[{stamp()}] Could not determine advert "
                f"path for {name}; no courtesy advert sent."
            )
            return

        # path_len == 0 means the advertiser was heard directly.
        # A non-zero path arrived through repeaters, so a zero-hop
        # courtesy advert would not reach that remote client.
        if path_len != 0:
            print(
                f"[{stamp()}] {name} advert path is "
                f"{path_len}; not a direct neighbor. "
                f"No zero-hop courtesy advert."
            )
            return

        now = asyncio.get_running_loop().time()
        last_sent = courtesy_advert_times.get(public_key)

        if last_sent is not None:
            elapsed = now - last_sent

            if elapsed < COURTESY_ADVERT_COOLDOWN_SECONDS:
                remaining = int(
                    COURTESY_ADVERT_COOLDOWN_SECONDS
                    - elapsed
                )

                print(
                    f"[{stamp()}] Direct advert from {name}; "
                    f"courtesy advert cooldown has "
                    f"{remaining}s remaining."
                )
                return

        await asyncio.sleep(
            COURTESY_ADVERT_DELAY_SECONDS
        )

        print(
            f"[{stamp()}] Direct client advert from {name}; "
            f"sending NAC-BBS zero-hop courtesy advert..."
        )

        result = await meshcore.commands.send_advert(
            flood=False,
        )

        if result.type == EventType.ERROR:
            print(
                f"[{stamp()}] ERROR sending zero-hop "
                f"courtesy advert for {name}:"
            )
            print(result.payload)
            return

        courtesy_advert_times[public_key] = now

        print(
            f"[{stamp()}] Zero-hop courtesy advert "
            f"sent for {name}."
        )

    async def handle_new_contact(event):
        print(
            f"[{stamp()}] New contact discovered."
        )

        await refresh_contacts()

    meshcore.subscribe(
        EventType.CONTACT_MSG_RECV,
        handle_contact_message,
    )

    meshcore.subscribe(
        EventType.ADVERTISEMENT,
        handle_advertisement,
    )

    meshcore.subscribe(
        EventType.NEW_CONTACT,
        handle_new_contact,
    )

    meshcore.subscribe(
        EventType.ACK,
        handle_ack,
    )

    await meshcore.start_auto_message_fetching()

    print(f"[{stamp()}] Sending NAC-BBS flood advertisement...")

    advert_result = await meshcore.commands.send_advert(
        flood=True,
    )

    if advert_result.type == EventType.ERROR:
        print(
            f"[{stamp()}] ERROR sending advertisement:"
        )
        print(advert_result.payload)
    else:
        print(
            f"[{stamp()}] NAC-BBS flood advertisement sent."
        )

    advert_task = asyncio.create_task(
        scheduled_advertisements()
    )

    print()
    print(f"[{stamp()}] NAC-BBS is online.")
    print(
        "Commands: HELLO, HELP, ABOUT, TIME, WX, "
        "REGISTER, MAIL, READ, SEND, DIR, WHO, PLAN, "
        "BOARDS, BOARD, BREAD, POST, BYE"
    )
    print("Scheduled flood adverts: :00 and :30 each hour.")
    print(
        "Courtesy zero-hop advert: direct clients, "
        "30-minute per-client cooldown."
    )
    print("Press Ctrl+C to stop.")
    print()

    try:
        while True:
            await asyncio.sleep(3600)

    except KeyboardInterrupt:
        print()
        print(f"[{stamp()}] Shutting down...")

    finally:
        advert_task.cancel()

        try:
            await advert_task
        except asyncio.CancelledError:
            pass

        await meshcore.stop_auto_message_fetching()
        await meshcore.disconnect()

        print(
            f"[{stamp()}] Disconnected."
        )


if __name__ == "__main__":
    asyncio.run(main())
