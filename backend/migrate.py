#!/usr/bin/env python3
"""Migrations-Runner für BastelZentrale.

Führt backend/migrations/*.sql in Reihenfolge aus.
Benötigt EINEN der folgenden Wege (kein Web-Login nötig):

  A) DATABASE_URL  (Postgres-Connection-String, empfohlen für DDL)
     Format: postgresql://postgres:PASSWORT@db.<ref>.supabase.co:5432/postgres
     In .env eintragen:  DATABASE_URL=postgresql://...

  B) SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY  (nur für Daten, NICHT für DDL)
     -> erzeugt Tabellen NICHT, gibt Hinweis.

Installation:  pip install psycopg2-binary
Aufruf:        python backend/migrate.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

BASE = Path(__file__).resolve().parent
MIGRATIONS = BASE / "migrations"


def load_env() -> None:
    if load_dotenv:
        # .env im Projekt-Wurzelverzeichnis suchen
        for candidate in (BASE / ".env", BASE.parent / ".env"):
            if candidate.exists():
                load_dotenv(candidate)
                return


def run_with_postgres(url: str) -> int:
    try:
        import psycopg2
    except ImportError:
        print("[FEHLER] psycopg2 nicht installiert. Bitte ausführen:")
        print("         pip install psycopg2-binary")
        return 1

    files = sorted(MIGRATIONS.glob("*.sql"))
    if not files:
        print("[FEHLER] Keine .sql-Dateien in", MIGRATIONS)
        return 1

    try:
        conn = psycopg2.connect(url)
    except Exception as exc:
        print(f"[FEHLER] Verbindung fehlgeschlagen: {exc}")
        print("         Prüfe DATABASE_URL (Host/Passwort/Port).")
        return 1

    conn.autocommit = False
    cur = conn.cursor()
    for sql_file in files:
        print(f"[MIGRATION] Führe aus: {sql_file.name}")
        sql = sql_file.read_text(encoding="utf-8")
        try:
            cur.execute(sql)
            conn.commit()
            print(f"            OK")
        except Exception as exc:
            conn.rollback()
            print(f"            FEHLER: {exc}")
            return 1
    cur.close()
    conn.close()
    print("\n[fertig] Alle Migrationen erfolgreich ausgeführt.")
    return 0


def main() -> int:
    load_env()
    url = os.getenv("DATABASE_URL", "").strip()

    if not url:
        print("=" * 60)
        print(" KEIN DATABASE_URL GEFUNDEN")
        print("=" * 60)
        print()
        print("Zum Erstellen der Tabellen (DDL) wird der Postgres-"
              "Connection-String benötigt.")
        print()
        print("1) In Supabase: Project Settings -> Database ->")
        print("   Connection string -> URI (Session/Pooler)")
        print("   (Passwort = das beim Anlegen gesetzte DB-Passwort)")
        print()
        print("2) In .env eintragen:")
        print("   DATABASE_URL=postgresql://postgres:PASSWORT@db.<ref>.supabase.co:5432/postgres")
        print()
        print("3) Erneut ausführen:  python backend/migrate.py")
        print()
        print("Alternative (einmalig, ohne Script): SQL-Inhalt aus")
        print("backend/migrations/001_init.sql im Supabase SQL Editor einfügen.")
        return 2

    return run_with_postgres(url)


if __name__ == "__main__":
    sys.exit(main())