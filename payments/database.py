import os
import sqlite3
import logging


DEFAULT_DATABASE = "database.db"


def create_database(name: str = DEFAULT_DATABASE) -> None:
    with sqlite3.connect(name) as conn:
        logging.info("Creating new {}...".format(name))
        conn.execute(
            "CREATE TABLE payments (uuid TEXT, fiat_value DECIMAL, btc_value DECIMAL, method TEXT, address TEXT, time DECIMAL, webhook TEXT, rhash TEXT)"
        )
    # The database holds invoice and webhook data; keep it owner-only.
    try:
        os.chmod(name, 0o600)
    except OSError as e:
        logging.warning("Could not restrict permissions on {}: {}".format(
            name, e))
    return


def _get_database_schema_version(name: str = DEFAULT_DATABASE) -> int:
    with sqlite3.connect(name) as conn:
        return int(conn.execute(
            "SELECT version FROM schema_version").fetchone()[0])


def _set_database_schema_version(version: int,
                                 name: str = DEFAULT_DATABASE) -> None:
    with sqlite3.connect(name) as conn:
        conn.execute("UPDATE schema_version SET version = ?", (version,))


def _log_migrate_database(from_version: int, to_version: int,
                          message: str) -> None:
    logging.info(
        "Migrating database from {} to {}: {}".format(
            from_version, to_version, message)
    )


def migrate_database(name: str = DEFAULT_DATABASE) -> None:
    with sqlite3.connect(name) as conn:
        version_table_exists = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name = 'schema_version'"
        ).fetchone()
        if version_table_exists:
            schema_version = _get_database_schema_version(name)
        else:
            schema_version = 0

    if schema_version < 1:
        _log_migrate_database(0, 1, "Creating new table for schema version")
        with sqlite3.connect(name) as conn:
            conn.execute("CREATE TABLE schema_version (version INT)")
            conn.execute("INSERT INTO schema_version (version) VALUES (1)")

    if schema_version < 2:
        _log_migrate_database(1, 2, "Creating new table for generated addresses")
        with sqlite3.connect(name) as conn:
            conn.execute("CREATE TABLE addresses (n INTEGER, address TEXT, xpub TEXT)")
        _set_database_schema_version(2, name)

    if schema_version < 3:
        _log_migrate_database(2, 3, "Adding base currency column to payments table")
        with sqlite3.connect(name) as conn:
            conn.execute("ALTER TABLE payments ADD fiat_currency TEXT")
        _set_database_schema_version(3, name)

    if schema_version < 4:
        _log_migrate_database(3, 4, "Renaming fiat to base in payments table")
        with sqlite3.connect(name) as conn:
            conn.execute("ALTER TABLE payments RENAME fiat_value TO base_value")
            conn.execute("ALTER TABLE payments RENAME fiat_currency TO base_currency")
        _set_database_schema_version(4, name)

    if schema_version < 5:
        _log_migrate_database(4, 5, "Split off bolt11_invoice from address in payments table")
        rows = load_invoices_from_db("1", name=name)
        lightning_uuids = []
        for row in rows:
            if row["method"] in ["lightning", "clightning", "lnd"]:
                lightning_uuids.append(row["uuid"])
        with sqlite3.connect(name) as conn:
            conn.execute("ALTER TABLE payments ADD bolt11_invoice TEXT")
            # Could use batch UPDATE here maybe.
            # Assume number of rows will be small enough for this to be
            # good enough.
            for uuid in lightning_uuids:
                conn.execute(
                    "UPDATE payments "
                    "SET bolt11_invoice = address, address = NULL "
                    "WHERE uuid = ?", (uuid,))
        _set_database_schema_version(5, name)

    if schema_version < 6:
        _log_migrate_database(4, 5, "Add message column to payments table")
        with sqlite3.connect(name) as conn:
            conn.execute("ALTER TABLE payments ADD message TEXT")
        _set_database_schema_version(6, name)

    if schema_version < 7:
        _log_migrate_database(
            6, 7, "Add completed flag and enforce unique address index")
        with sqlite3.connect(name) as conn:
            conn.execute(
                "ALTER TABLE payments ADD completed INTEGER DEFAULT 0")
            # Drop any duplicate generated addresses (the symptom of the
            # pre-fix allocation race), keeping the earliest row, then make
            # (xpub, n) unique so two concurrent invoices can never be
            # issued the same derivation index / address.
            conn.execute(
                "DELETE FROM addresses WHERE rowid NOT IN "
                "(SELECT MIN(rowid) FROM addresses GROUP BY xpub, n)")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_addresses_xpub_n "
                "ON addresses (xpub, n)")
        _set_database_schema_version(7, name)

    if schema_version < 8:
        _log_migrate_database(7, 8, "Add order_id column to payments table")
        with sqlite3.connect(name) as conn:
            conn.execute("ALTER TABLE payments ADD order_id TEXT")
        _set_database_schema_version(8, name)

    #if schema_version < 9:
    #   do next migration

    new_version = _get_database_schema_version(name)
    if schema_version != new_version:
        logging.info(
            "Finished migrating database schema from version {} to {}".format(
                schema_version, new_version
            )
        )


def write_to_database(invoice: dict, name: str = DEFAULT_DATABASE) -> None:
    with sqlite3.connect(name) as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO payments (uuid, base_currency, base_value, "
            "btc_value, method, address, time, webhook, rhash, "
            "bolt11_invoice, message, order_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                invoice["uuid"],
                invoice["base_currency"],
                invoice["base_value"],
                invoice["btc_value"],
                invoice["method"],
                invoice["address"],
                invoice["time"],
                invoice["webhook"],
                invoice["rhash"],
                invoice["bolt11_invoice"],
                invoice["message"],
                invoice.get("order_id")
            ),
        )
    return


def claim_invoice_completion(uuid: str,
                             name: str = DEFAULT_DATABASE) -> bool:
    """Atomically mark an invoice completed.

    Returns True only for the first caller to win the claim; every later
    call for the same uuid returns False. This makes the irreversible
    side effects of /completepayment (e.g. the Liquid swap payout) run at
    most once, even under concurrent or replayed requests.
    """
    with sqlite3.connect(name) as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE payments SET completed = 1 "
            "WHERE uuid = ? AND (completed IS NULL OR completed = 0)",
            (uuid,))
        return cur.rowcount == 1


def load_invoices_from_db(where_sql: str, params: tuple = (),
                          name: str = DEFAULT_DATABASE) -> list:
    with sqlite3.connect(name) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT * FROM payments WHERE " + where_sql, params).fetchall()
    return rows


def load_invoice_from_db(uuid: str, name: str = "database.db") -> dict:
    rows = load_invoices_from_db("uuid = ?", (uuid,), name=name)
    if len(rows) > 0:
        return [dict(ix) for ix in rows][0]
    else:
        return None


def add_generated_address(index: int, address: str, xpub: str,
                          name: str = DEFAULT_DATABASE) -> None:
    with sqlite3.connect(name) as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO addresses (n, address, xpub) VALUES (?,?,?)",
            (
                index,
                address,
                xpub,
            ),
        )
    return


def get_next_address_index(xpub: str, name: str = DEFAULT_DATABASE) -> int:
    with sqlite3.connect(name) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        addresses = cur.execute(
            "SELECT n FROM addresses WHERE xpub = ? "
            "ORDER BY n DESC LIMIT 1", (xpub,)
        ).fetchall()

    if len(addresses) == 0:
        return 0
    else:
        return max([dict(addr)["n"] for addr in addresses]) + 1
